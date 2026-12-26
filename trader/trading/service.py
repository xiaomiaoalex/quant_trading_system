"""Unified spot trading application service.

One account transaction owns the command record, order intent, balance hold,
ledger entries, execution facts and outbox event. Network calls happen outside
the transaction. Exchange outcomes are facts, never local state transitions.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any, Awaitable, Callable

from trader.trading import books as book_ledger
from trader.trading import core as trading_core
from trader.trading import order_spec
from trader.trading.models import (
    TERMINAL,
    AccountRiskView,
    AccountState,
    BookLedger,
    CancelOrderCommand,
    CommandReceipt,
    CommandRecord,
    Conflict,
    ExchangeOrderResult,
    ExchangeOutcome,
    Execution,
    Hold,
    NotReady,
    OrderAggregate,
    OrderObservation,
    PlaceOrderCommand,
    ReconcileSnapshot,
    TradingError,
    advance_order_status,
    json_value,
)
from trader.trading.order_spec import validate_order_command
from trader.trading.risk import (
    RiskPolicy,
    RiskRejected,
    SpotRiskEngine,
    available_balance,
    valuation_complete,
)
from trader.trading.strategy_management import managed_active

TERMINAL_COMMAND = {"CONFIRMED", "FAILED"}
# Terminal foreign orders carry no live exposure. FILLED is deliberately absent:
# a fill without execution evidence must keep blocking.
NON_EXPOSURE_TERMINAL = {"CANCELLED", "EXPIRED", "REJECTED"}
PERSISTENT_DIFFERENCES = {
    "EXECUTION_KEY_CONFLICT",
    "BALANCE_MISMATCH",
    "UNKNOWN_EXECUTION",
    "UNKNOWN_ORDER",
    "BOOK_ATTRIBUTION_UNKNOWN",
}
# Differences an operator may settle, and only with explicit evidence. Derived
# codes (UNKNOWN_COMMAND, ORDER_STATE_UNKNOWN, snapshot freshness) are released
# by venue evidence instead; an operator command can never fake those.
RESOLVABLE_CODES = {
    "BALANCE_MISMATCH",
    "EXECUTION_KEY_CONFLICT",
    "UNKNOWN_EXECUTION",
    "UNKNOWN_ORDER",
    "BOOK_ATTRIBUTION_UNKNOWN",
}
# Control actions the unified service understands. RESOLVE is an operator
# command: the control process only records it, the execution process applies
# the evidenced settlement.
CONTROL_ACTIONS = {
    "BLOCK_NEW_RISK",
    "RESUME_NEW_RISK",
    "CANCEL_ALL",
    "RECONNECT",
    "RESOLVE",
}


def _canonical(value: Any) -> str:
    return json.dumps(json_value(value), sort_keys=True, separators=(",", ":"), allow_nan=False)


LOCAL_EXECUTION_FLAGS = frozenset({"applied", "in_opening"})


def _execution_identity(value: dict[str, Any]) -> str:
    """Canonical execution fact without local bookkeeping flags.

    ``applied`` records whether this process has already booked the fill and
    ``in_opening`` whether the opening balance already absorbed it. Both are
    local state, not exchange evidence; comparing them would turn every
    replayed fill into a false ``EXECUTION_KEY_CONFLICT``.
    """
    return _canonical(
        {key: item for key, item in value.items() if key not in LOCAL_EXECUTION_FLAGS}
    )


def _place_payload(command: PlaceOrderCommand) -> dict[str, Any]:
    # decision_id is tracing metadata, not an economic order parameter. The
    # book and price source define where the risk and the price belong, so a
    # retry with a changed book/source is a conflicting command, not a retry.
    return {
        "account_id": command.account_id,
        "symbol": command.symbol,
        "base_asset": command.base_asset,
        "quote_asset": command.quote_asset,
        "side": command.side,
        "qty": command.qty,
        "price": command.price,
        "deployment_id": command.deployment_id,
        "order_type": command.order_type,
        "time_in_force": command.time_in_force,
        "book_id": command.book_id,
        "price_source": command.price_source,
        "settlement": command.settlement,
    }


def _allocate_payload(
    account_id: str, book_id: str, asset: str, amount: Decimal, reason: str
) -> dict[str, Any]:
    return {
        "account_id": account_id,
        "book_id": book_id,
        "asset": asset,
        "amount": amount,
        "reason": reason,
    }


def _cancel_payload(command: CancelOrderCommand) -> dict[str, Any]:
    return {"account_id": command.account_id, "cl_ord_id": command.cl_ord_id}


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


class PlaceNotSent(NotReady):
    """The execution boundary refused a PLACE before calling the venue adapter."""


class TradingService:
    def __init__(
        self,
        store,
        exchange,
        policy: RiskPolicy | None = None,
        clock: Callable[[], int] | None = None,
        defer_send: bool = False,
        order_prefix: str = "qts-",
        placement_gate: Callable[[str], Awaitable[tuple[str, int]]] | None = None,
    ):
        self.store = store
        self.exchange = exchange
        self.risk = SpotRiskEngine(policy)
        self.policy = self.risk.policy
        self.clock = clock or (lambda: 0)
        self.defer_send = defer_send
        self.order_prefix = order_prefix
        self.placement_gate = placement_gate

    # ------------------------------------------------------------------ commands
    async def place(self, command: PlaceOrderCommand, actor: str = "system") -> CommandReceipt:
        validate_order_command(command)
        payload_hash = _digest(_place_payload(command))
        cl_ord_id = self.cl_ord_id_for(command.account_id, command.command_id)
        now = self.clock()

        async with self.store.transaction(command.account_id) as state:
            self._migrate_books(state)
            existing = state.commands.get(command.command_id)
            if existing is not None:
                if existing.payload_hash != payload_hash:
                    raise Conflict("COMMAND_ID_REUSED_WITH_DIFFERENT_PARAMETERS")
                return self._receipt(state, existing)

            # An uncertain send blocks every further new risk: the venue may
            # already hold an order this account cannot see or account for.
            if self._pending_unknown_commands(state):
                raise NotReady("UNKNOWN_COMMAND_PENDING")
            if self.defer_send and managed_active(state):
                raise RiskRejected("MANAGED_STRATEGY_ACTIVE")
            for managed in state.control.get("managed_strategies", {}).values():
                if command.book_id == managed["book_id"] and (
                    self.defer_send or actor != f"strategy:{command.deployment_id}"
                ):
                    raise RiskRejected("MANAGED_BOOK_RESERVED")

            # Admission, the account hold, the book hold and the order intent
            # commit atomically; a failure in any layer rolls everything back.
            trading_core.reserve_order(state, command, cl_ord_id, self.policy, now)
            record = CommandRecord(
                command_id=command.command_id,
                cl_ord_id=cl_ord_id,
                kind="PLACE",
                payload_hash=payload_hash,
                status="QUEUED",
                actor=actor,
            )
            state.commands[command.command_id] = record
            self._emit(
                state,
                "order.queued",
                cl_ord_id,
                command.decision_id or command.command_id,
                {
                    "command_id": command.command_id,
                    "symbol": command.symbol,
                    "side": command.side,
                    "qty": command.qty,
                    "price": command.price,
                    "order_type": command.order_type,
                    "book_id": command.book_id,
                    "price_source": command.price_source,
                    "price_at_ms": command.price_at_ms,
                    "price_reference_id": command.price_reference_id,
                },
                now,
            )
            trading_core.assert_book_conservation(state)

        # Only the caller that wins the QUEUED -> SENDING transition may call the venue.
        if self.defer_send:
            return await self._current_receipt(command.account_id, command.command_id)
        if not await self._mark_sending(
            command.account_id, command.command_id, require_no_unknown=True
        ):
            return await self._current_receipt(command.account_id, command.command_id)

        await self._send_place(command, cl_ord_id)
        return await self._current_receipt(command.account_id, command.command_id)

    async def allocate(
        self,
        command_id: str,
        account_id: str,
        book_id: str,
        asset: str,
        amount: Decimal,
        actor: str = "system",
        reason: str = "",
    ) -> CommandReceipt:
        """Explicitly move assets from UNALLOCATED into one strategy book.

        The control process only records the command; the execution owner
        applies it. Allocation never changes the account total and is
        idempotent by ``command_id`` + payload.
        """
        payload = _allocate_payload(account_id, book_id, asset, amount, reason)
        self._validate_allocation_request(payload)
        payload_hash = _digest(payload)
        now = self.clock()
        if not self.defer_send:
            # Registering the target book is not an economic change: the account
            # total stays the same and no asset moves. It is committed on its
            # own so a refused transfer still leaves the (empty) book visible
            # to the operator instead of silently vanishing.
            await self._register_book(account_id, book_id)
        async with self.store.transaction(account_id) as state:
            self._migrate_books(state)
            existing = state.commands.get(command_id)
            if existing is not None:
                if existing.payload_hash != payload_hash:
                    raise Conflict("COMMAND_ID_REUSED_WITH_DIFFERENT_PARAMETERS")
                return self._receipt(state, existing)
            if any(
                item["book_id"] == book_id
                for item in state.control.get("managed_strategies", {}).values()
            ):
                raise TradingError("MANAGED_BOOK_RESERVED")
            record = CommandRecord(
                command_id=command_id,
                cl_ord_id="",
                kind="ALLOCATE",
                payload_hash=payload_hash,
                status="QUEUED",
                actor=actor,
                request=payload,
            )
            state.commands[command_id] = record
            if self.defer_send:
                self._emit(
                    state,
                    "book.allocation_queued",
                    "",
                    command_id,
                    payload,
                    now,
                    notify=False,
                )
                self._refresh_status(state)
                return self._receipt(state, record)
            self._apply_allocation(state, record)
            self._emit(
                state,
                "book.allocated",
                "",
                command_id,
                {**payload, "actor": actor},
                now,
                notify=False,
            )
            self._refresh_status(state)
            trading_core.assert_book_conservation(state)
        return await self._current_receipt(account_id, command_id)

    async def cancel(
        self,
        command_id: str,
        account_id: str,
        cl_ord_id: str,
        actor: str = "system",
    ) -> CommandReceipt:
        request = CancelOrderCommand(
            command_id=command_id, account_id=account_id, cl_ord_id=cl_ord_id
        )
        payload_hash = _digest(_cancel_payload(request))
        now = self.clock()

        async with self.store.transaction(account_id) as state:
            self._migrate_books(state)
            existing = state.commands.get(command_id)
            if existing is not None:
                if existing.payload_hash != payload_hash:
                    raise Conflict("COMMAND_ID_REUSED_WITH_DIFFERENT_PARAMETERS")
                return self._receipt(state, existing)
            if cl_ord_id not in state.orders:
                raise TradingError("ORDER_NOT_FOUND")
            record = CommandRecord(
                command_id=command_id,
                cl_ord_id=cl_ord_id,
                kind="CANCEL",
                payload_hash=payload_hash,
                status="QUEUED",
                actor=actor,
            )
            state.commands[command_id] = record
            self._emit(
                state, "cancel.queued", cl_ord_id, command_id, {"command_id": command_id}, now
            )

        if self.defer_send:
            return await self._current_receipt(account_id, command_id)
        if not await self._mark_sending(account_id, command_id):
            return await self._current_receipt(account_id, command_id)

        order = await self.store.read(account_id)
        symbol = order.orders[cl_ord_id].command.symbol if cl_ord_id in order.orders else ""
        result = await self.exchange.cancel_order(account_id, cl_ord_id, command_id, symbol)
        await self._apply_cancel_result(account_id, command_id, result)
        return await self._current_receipt(account_id, command_id)

    async def control(
        self,
        command_id: str,
        account_id: str,
        action: str,
        actor: str = "system",
        *,
        code: str = "",
        evidence: dict[str, Any] | None = None,
        _resume: bool = False,
    ) -> CommandReceipt:
        """Persist control intent; the execution owner resumes idempotent actions."""
        if action not in CONTROL_ACTIONS:
            raise TradingError("UNSUPPORTED_CONTROL_ACTION")
        if action == "RESOLVE":
            if not code:
                raise TradingError("RESOLVE_REQUIRES_CODE")
            if code not in RESOLVABLE_CODES:
                # Static policy, no facts involved: a command that can never
                # succeed is refused instead of being queued.
                raise TradingError("RESOLVE_CODE_NOT_MANUALLY_RESOLVABLE")
            if not isinstance(evidence, dict) or not evidence:
                # Structural check only; the facts are verified by the account
                # owner when the command is applied.
                raise TradingError("RESOLVE_REQUIRES_EVIDENCE")
        payload: dict[str, Any] = {"account_id": account_id, "action": action}
        # A supplied reason is part of the command identity and audit trail for
        # every control action. Silently dropping it for CANCEL_ALL/RECONNECT
        # would make the persisted reason disagree with the accepted request.
        if isinstance(evidence, dict):
            reason = str(evidence.get("reason") or "").strip()
            if reason:
                payload["reason"] = reason
        if action == "RESOLVE":
            # The evidence is part of the command identity: the same command id
            # with different evidence is a conflicting command, not a retry.
            payload["code"] = code
            payload["evidence"] = json_value(evidence) if evidence is not None else None
        payload_hash = _digest(payload)
        now = self.clock()
        async with self.store.transaction(account_id) as state:
            self._migrate_books(state)
            existing = state.commands.get(command_id)
            if existing is not None:
                if existing.payload_hash != payload_hash:
                    raise Conflict("COMMAND_ID_REUSED_WITH_DIFFERENT_PARAMETERS")
                if not _resume or existing.status != "QUEUED":
                    return self._receipt(state, existing)
            else:
                state.commands[command_id] = CommandRecord(
                    command_id=command_id,
                    cl_ord_id="",
                    kind="CONTROL",
                    payload_hash=payload_hash,
                    actor=actor,
                )
                active = [
                    order.cl_ord_id
                    for order in state.orders.values()
                    if order.status not in TERMINAL
                ]
                state.control.setdefault("requests", {})[command_id] = {
                    "action": action,
                    "active_orders": active,
                }
                if action == "RESOLVE":
                    state.control["requests"][command_id]["code"] = code
                    state.control["requests"][command_id]["evidence"] = (
                        json_value(evidence) if evidence is not None else None
                    )
                if payload.get("reason"):
                    state.control["requests"][command_id]["reason"] = payload["reason"]
                requested_payload: dict[str, Any] = {
                    "action": action,
                    "active_orders": active,
                }
                if payload.get("reason"):
                    requested_payload["reason"] = payload["reason"]
                self._emit(
                    state,
                    "control.requested",
                    "",
                    command_id,
                    requested_payload,
                    now,
                )
            request = state.control.get("requests", {}).get(command_id, {})
            active = request.get("active_orders", [])
            # Blocking takes effect at acceptance, even with an execution outage.
            if action == "BLOCK_NEW_RISK":
                state.control["new_risk_blocked"] = True
            if self.defer_send or action == "RECONNECT":
                return self._receipt(state, state.commands[command_id])
            if action == "RESUME_NEW_RISK":
                state.control["new_risk_blocked"] = False
            # RESOLVE needs its own transaction (evidence check + adjustment),
            # so it is applied after this one commits.
            if action not in {"CANCEL_ALL", "RESOLVE"}:
                state.commands[command_id].status = "CONFIRMED"
                self._emit(state, "control.applied", "", command_id, {"action": action}, now)
                self._refresh_status(state)
                return self._receipt(state, state.commands[command_id])

        if action == "RESOLVE":
            # Direct (non-deferred) assembly: this process owns the account, so
            # it applies the evidenced settlement itself. The deferred path
            # applies the same command in ``resume_queued``.
            current = await self.store.read(account_id)
            return await self._apply_resolve_command(
                account_id,
                current.commands[command_id],
                current.control.get("requests", {}).get(command_id, {}),
            )

        outcomes = []
        for cl_ord_id in active:
            child = await self.cancel(
                f"{command_id}:{cl_ord_id}", account_id, cl_ord_id, actor=actor
            )
            outcomes.append({"cl_ord_id": cl_ord_id, "status": child.status})
        statuses = {item["status"] for item in outcomes}
        final = (
            "UNKNOWN"
            if "UNKNOWN" in statuses
            else (
                "FAILED"
                if "FAILED" in statuses
                else "QUEUED"
                if statuses & {"QUEUED", "SENDING"}
                else "CONFIRMED"
            )
        )
        async with self.store.transaction(account_id) as state:
            record = state.commands[command_id]
            record.status = final
            record.error = "" if final in {"QUEUED", "CONFIRMED"} else "CANCEL_ALL_INCOMPLETE"
            self._emit(
                state,
                "control.applied",
                "",
                command_id,
                {"action": action, "outcomes": outcomes},
                now,
            )
            self._refresh_status(state)
        return await self._current_receipt(account_id, command_id)

    # ------------------------------------------------------------------ recovery
    async def resume_queued(
        self, account_id: str, *, allow_places: bool = True
    ) -> list[CommandReceipt]:
        """Drain durable commands; uncertain sends are never automatically repeated."""
        if self.defer_send:
            raise NotReady("CONTROL_PROCESS_CANNOT_EXECUTE")
        state = await self.store.read(account_id)
        receipts = []
        # An uncertain send is tracked per command: it blocks every further
        # new risk until the venue or an evidenced operator decision settles
        # that very command. Cancels stay allowed; they reduce risk.
        unknown_pending = self._pending_unknown_commands(state)
        # Execute place/cancel first, then reevaluate parent control receipts.
        records = sorted(state.commands.values(), key=lambda record: record.kind == "CONTROL")
        for record in records:
            if record.status != "QUEUED":
                continue
            if record.kind == "STRATEGY":
                continue
            if record.kind == "CONTROL":
                request = state.control.get("requests", {}).get(record.command_id)
                if request and request["action"] != "RECONNECT":
                    if request["action"] == "RESOLVE":
                        receipts.append(
                            await self._apply_resolve_command(account_id, record, request)
                        )
                    else:
                        # The accepted payload hash includes the reason. In the
                        # split Control/Execution topology the control intent is
                        # persisted by another process, so resuming without the
                        # persisted reason would look like the same command id
                        # with different parameters and wedge it in QUEUED.
                        persisted_reason = str(request.get("reason") or "")
                        receipts.append(
                            await self.control(
                                record.command_id,
                                account_id,
                                request["action"],
                                actor=record.actor,
                                evidence={"reason": persisted_reason} if persisted_reason else None,
                                _resume=True,
                            )
                        )
                continue
            if record.kind == "ALLOCATE":
                receipts.append(await self._apply_allocation_command(account_id, record))
                continue
            if record.kind == "PLACE":
                if not allow_places:
                    continue
                if unknown_pending:
                    continue
            if not await self._mark_sending(
                account_id,
                record.command_id,
                require_no_unknown=record.kind == "PLACE",
            ):
                continue
            order = state.orders.get(record.cl_ord_id)
            if order is None:
                raise Conflict("QUEUED_ORDER_MISSING")
            if record.kind == "PLACE":
                await self._send_place(order.command, order.cl_ord_id)
                receipt = await self._current_receipt(account_id, record.command_id)
                if receipt.status == "UNKNOWN":
                    # The send is uncertain: no further new risk may follow.
                    unknown_pending = True
                receipts.append(receipt)
                continue
            result = await self.exchange.cancel_order(
                account_id, record.cl_ord_id, record.command_id, order.command.symbol
            )
            await self._apply_cancel_result(account_id, record.command_id, result)
            receipts.append(await self._current_receipt(account_id, record.command_id))
        return receipts

    async def _send_place(self, command: PlaceOrderCommand, cl_ord_id: str) -> None:
        try:
            result = await self.exchange.place_order(command, cl_ord_id)
        except PlaceNotSent as exc:
            await self._refuse_unsent(command.account_id, command.command_id, "SENDING", str(exc))
            raise
        await self._apply_place_result(command.account_id, command.command_id, result)

    async def _refuse_unsent(
        self, account_id: str, command_id: str, expected: str, reason: str
    ) -> None:
        async with self.store.transaction(account_id) as state:
            record = state.commands.get(command_id)
            if record is None or record.kind != "PLACE" or record.status != expected:
                return
            self._fail_admission(state, record, reason)

    def _fail_admission(self, state: AccountState, record: CommandRecord, reason: str) -> None:
        order = state.orders[record.cl_ord_id]
        if (
            order.status != "PENDING_ACCEPTANCE"
            or order.broker_order_id
            or order.booked_qty
            or order.observed_qty
        ):
            raise Conflict("UNSENT_ORDER_HAS_VENUE_EVIDENCE")
        record.status = "FAILED"
        record.error = reason
        advance_order_status(order, "REJECTED")
        self._release_remaining_hold(state, order)
        self._emit(
            state,
            "order.admission_failed",
            order.cl_ord_id,
            record.command_id,
            {"reason": reason},
            self.clock(),
            source="execution",
        )
        self._refresh_status(state)

    def _queued_holds_intact(self, state: AccountState, order: OrderAggregate) -> bool:
        command = order.command
        book = state.books.get(command.book_id)
        hold = state.holds.get(order.cl_ord_id)
        if (
            hold is not None
            and hold.asset == (command.quote_asset if command.side == "BUY" else command.base_asset)
            and hold.amount.is_finite()
            and hold.amount > 0
            and book is not None
            and book.holds.get(order.cl_ord_id) == hold
        ):
            return True
        self._add_unresolved(state, "ORDER_HOLD_UNRECONSTRUCTED", {"cl_ord_id": order.cl_ord_id})
        return False

    async def _admit_queued_place(
        self, account_id: str, command_id: str, *, sending: bool = False
    ) -> bool:
        """Re-check a durable PLACE against the execution owner's policy.

        The Control process already reserved at acceptance, but it may use a
        different configuration and the account can move before the command is
        drained. The execution process therefore re-evaluates the same pure
        rule with this order's own holds temporarily removed, so a queued order
        can never bypass a stricter execution-side limit.
        """
        lease = await self.placement_gate(account_id) if sending and self.placement_gate else None
        async with self.store.transaction(account_id, lease=lease) as state:
            now = self.clock()
            self._migrate_books(state)
            record = state.commands.get(command_id)
            if record is None or record.kind != "PLACE" or record.status != "QUEUED":
                return False
            if self._pending_unknown_commands(state):
                return False
            order = state.orders.get(record.cl_ord_id)
            if order is None:
                record.status = "FAILED"
                record.error = "QUEUED_ORDER_MISSING"
                self._refresh_status(state)
                return False
            if not self._queued_holds_intact(state, order):
                self._refresh_status(state)
                return False
            managed = any(
                row["book_id"] == order.command.book_id
                for row in state.control.get("managed_strategies", {}).values()
            )
            if not managed and managed_active(state):
                self._fail_admission(state, record, "MANAGED_STRATEGY_ACTIVE")
                return False
            if sending and managed and record.actor != f"strategy:{order.command.deployment_id}":
                self._fail_admission(state, record, "MANAGED_BOOK_RESERVED")
                return False
            account_hold = state.holds.pop(order.cl_ord_id, None)
            book = state.books.get(order.command.book_id)
            book_hold = book.holds.pop(order.cl_ord_id, None) if book is not None else None

            def restore() -> None:
                if account_hold is not None:
                    state.holds[order.cl_ord_id] = account_hold
                if book is not None and book_hold is not None:
                    book.holds[order.cl_ord_id] = book_hold

            try:
                hold = SpotRiskEngine(self.policy).evaluate(state, order.command, now)
            except NotReady as exc:
                if managed:
                    self._fail_admission(state, record, str(exc))
                    return False
                # A transient account state (freshness, recovery, unknown send)
                # keeps the command durable for the next drain.
                restore()
                self._refresh_status(state)
                return False
            except RiskRejected as exc:
                self._fail_admission(state, record, str(exc))
                return False
            except TradingError:
                # A book inconsistency must block, not silently send or drop.
                restore()
                self._refresh_status(state)
                return False
            state.holds[order.cl_ord_id] = hold
            book_ledger.reserve_book_hold(state, order.command.book_id, order.cl_ord_id, hold)
            if not self._queued_holds_intact(state, order):
                self._refresh_status(state)
                return False
            if sending:
                record.status = "SENDING"
            self._refresh_status(state)
            return True

    # ------------------------------------------------------------------ facts
    async def record_execution(self, execution: Execution) -> bool:
        outcome = "applied"
        async with self.store.transaction(execution.account_id) as state:
            self._migrate_books(state)
            key = execution.key
            existing = state.executions.get(key)
            if existing is not None:
                if _execution_identity(existing) != _canonical(execution.content):
                    self._add_unresolved(
                        state,
                        "EXECUTION_KEY_CONFLICT",
                        {"existing": existing, "incoming": execution.content},
                    )
                    self._emit(
                        state,
                        "reconciliation.conflict",
                        execution.cl_ord_id,
                        execution.exec_id,
                        {"execution_key": key, "code": "EXECUTION_KEY_CONFLICT"},
                        self.clock(),
                        source="reconciliation",
                    )
                    outcome = "conflict"
                elif existing.get("applied") is not False:
                    outcome = "duplicate"
                else:
                    # The fill was stored before its order was known. Now that the
                    # order exists it can be booked instead of staying an orphan.
                    rebooked = self._rebook_stored_execution(state, execution, source="exchange")
                    if rebooked == "booked":
                        self._post_execution(state, execution)
                    outcome = "applied" if rebooked == "booked" else rebooked
            else:
                order = state.orders.get(execution.cl_ord_id)
                if order is None:
                    state.executions[key] = dict(execution.content, applied=False)
                    self._add_unresolved(
                        state,
                        "UNKNOWN_EXECUTION",
                        {"execution_key": key, "cl_ord_id": execution.cl_ord_id},
                    )
                    self._emit(
                        state,
                        "execution.unmatched",
                        execution.cl_ord_id,
                        execution.exec_id,
                        {"execution_key": key},
                        self.clock(),
                        source="reconciliation",
                    )
                    outcome = "unknown"
                else:
                    try:
                        order.apply(execution)
                    except Conflict as exc:
                        state.executions[key] = dict(execution.content, applied=False)
                        self._record_quantity_conflict(state, execution, exc)
                        outcome = "conflict"
                    else:
                        self._book_execution(
                            state,
                            order,
                            execution,
                            execution.occurred_at_ms or self.clock(),
                            source="exchange",
                        )
                        self._post_execution(state, execution)
            self._refresh_status(state)

        if outcome == "conflict":
            raise Conflict("EXECUTION_KEY_CONFLICT")
        return outcome == "applied"

    async def observe(self, observation: OrderObservation) -> bool:
        async with self.store.transaction(observation.account_id) as state:
            self._migrate_books(state)
            order = state.orders.get(observation.cl_ord_id)
            if order is None:
                if observation.cl_ord_id.startswith(self.order_prefix):
                    # Our own placement can be visible on the private stream
                    # before the local transaction commits. Recovery adopts it
                    # from REST evidence; a transient WS observation must not
                    # block the account.
                    self._refresh_status(state)
                    return True
                if observation.status in NON_EXPOSURE_TERMINAL:
                    # A cancelled/expired/rejected foreign order is history, not
                    # live exposure. A real fill still arrives as an execution
                    # and blocks through UNKNOWN_EXECUTION.
                    self._refresh_status(state)
                    return True
                self._add_unresolved(
                    state,
                    "UNKNOWN_ORDER",
                    {
                        "cl_ord_id": observation.cl_ord_id,
                        "source": observation.source,
                        "status": observation.status,
                        "observed_at_ms": observation.observed_at_ms,
                    },
                )
                self._refresh_status(state)
                return False
            try:
                order.observe(observation)
            except Conflict as exc:
                self._add_unresolved(
                    state,
                    "ORDER_OBSERVATION_CONFLICT",
                    {"cl_ord_id": observation.cl_ord_id, "reason": str(exc)},
                )
                self._refresh_status(state)
                return False

            if (
                observation.status == "FILLED"
                and order.command.order_type != "MARKET"
                and order.booked_qty != order.command.qty
            ):
                self._add_unresolved(
                    state,
                    "FILL_OBSERVATION_MISMATCH",
                    {
                        "cl_ord_id": order.cl_ord_id,
                        "observed_qty": observation.cumulative_qty,
                        "booked_qty": order.booked_qty,
                    },
                )
            elif order.status in TERMINAL:
                self._release_remaining_hold(state, order)

            self._reconcile_order_evidence(state)
            self._emit(
                state,
                "order.observed",
                observation.cl_ord_id,
                observation.cl_ord_id,
                {
                    "status": observation.status,
                    "cumulative_qty": observation.cumulative_qty,
                    "broker_order_id": observation.broker_order_id,
                },
                observation.observed_at_ms or self.clock(),
                source=observation.source,
            )
            self._refresh_status(state)
            return True

    async def recover(self, snapshot: ReconcileSnapshot) -> AccountRiskView:
        now = self.clock()
        async with self.store.transaction(snapshot.account_id) as state:
            self._migrate_books(state)
            previous_generation = state.reconciliation.get("generation")
            previous_checked = state.reconciliation.get("checked_at_ms")
            stale = (
                previous_generation is not None and snapshot.generation <= int(previous_generation)
            ) or (previous_checked is not None and snapshot.checked_at_ms <= int(previous_checked))
            if stale:
                self._add_unresolved(
                    state,
                    "STALE_SNAPSHOT",
                    {"generation": snapshot.generation, "checked_at_ms": snapshot.checked_at_ms},
                )
            elif not snapshot.complete:
                self._add_unresolved(
                    state, "INCOMPLETE_SNAPSHOT", {"generation": snapshot.generation}
                )
                state.reconciliation.update(
                    checked_at_ms=snapshot.checked_at_ms,
                    generation=snapshot.generation,
                    stream_healthy=snapshot.stream_healthy,
                )
            else:
                self._apply_reconcile_snapshot(state, snapshot, now)
            trading_core.assert_book_conservation(state)
            self._refresh_status(state)

        return await self.risk_view(snapshot.account_id)

    async def resolve(
        self,
        account_id: str,
        code: str,
        actor: str = "system",
        evidence: dict[str, Any] | None = None,
    ) -> AccountRiskView:
        """Settle a persistent difference with explicit, checkable evidence.

        Clearing a reason code is never an explanation on its own. The operator
        states what explains the difference, the evidence is checked against the
        facts this account observed, and the settlement is recorded.
        """
        async with self.store.transaction(account_id) as state:
            self._migrate_books(state)
            entries = [
                entry
                for entry in state.reconciliation.get("unresolved", [])
                if entry["code"] == code
            ]
            if code not in RESOLVABLE_CODES:
                # Not an operator-settleable difference: only venue evidence
                # (a complete snapshot) may release it.
                raise TradingError("RESOLVE_CODE_NOT_MANUALLY_RESOLVABLE")
            if not entries:
                raise TradingError("RESOLVE_CODE_NOT_PENDING")
            checked = self._validate_resolution(state, code, entries, evidence)
            now = self.clock()
            if code == "BALANCE_MISMATCH":
                self._apply_balance_adjustment(state, entries, checked, actor, now)
                self._resolve_unresolved(state, "BALANCE_MISMATCH")
            elif code == "BOOK_ATTRIBUTION_UNKNOWN":
                book_ledger.resolve_attribution(state, checked["orders"])
                self._resolve_unresolved(state, code)
            else:
                self._resolve_unresolved(state, code)
            self._emit(
                state,
                "reconciliation.resolved",
                "",
                code,
                {"code": code, "resolved_by": actor, "evidence": json_value(checked)},
                now,
                source="operator",
            )
            trading_core.assert_book_conservation(state)
            self._refresh_status(state)
        return await self.risk_view(account_id)

    def _validate_resolution(
        self,
        state: AccountState,
        code: str,
        entries: list[dict[str, Any]],
        evidence: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Check the operator's evidence against the facts this account observed."""
        if not isinstance(evidence, dict) or not evidence:
            raise TradingError("RESOLVE_REQUIRES_EVIDENCE")
        kind = str(evidence.get("kind", "")).strip()
        reference = str(evidence.get("reference", "")).strip()
        reason = str(evidence.get("reason", "")).strip()
        if not kind or not reference or not reason:
            raise TradingError("RESOLVE_EVIDENCE_INCOMPLETE")
        checked = dict(evidence)
        checked["kind"] = kind
        checked["reference"] = reference
        checked["reason"] = reason
        if code == "BALANCE_MISMATCH":
            self._validate_balance_evidence(entries, checked)
        elif code == "BOOK_ATTRIBUTION_UNKNOWN":
            self._validate_book_attribution_evidence(state, entries, checked)
        return checked

    def _validate_book_attribution_evidence(
        self,
        state: AccountState,
        entries: list[dict[str, Any]],
        evidence: dict[str, Any],
    ) -> None:
        """Every unattributed order needs its own explicit target book.

        Only fully filled orders may be attributed: a cancelled/partial order
        can still receive a late fill, which would make the attribution stale.
        """
        pending = {
            str((entry.get("detail") or {}).get("cl_ord_id") or ""): entry for entry in entries
        }
        pending.pop("", None)
        orders = evidence.get("orders")
        if not isinstance(orders, dict) or not orders:
            raise TradingError("RESOLVE_EVIDENCE_INCOMPLETE")
        if set(orders) != set(pending):
            raise TradingError("RESOLVE_EVIDENCE_ORDER_MISMATCH")
        for cl_ord_id, book_id in orders.items():
            order = state.orders.get(cl_ord_id)
            if order is None:
                raise TradingError("RESOLVE_EVIDENCE_ORDER_UNKNOWN")
            if order.status != "FILLED":
                raise TradingError("RESOLVE_EVIDENCE_ORDER_NOT_SETTLED")
            if cl_ord_id in state.holds or any(
                cl_ord_id in book.holds for book in state.books.values()
            ):
                raise TradingError("RESOLVE_EVIDENCE_ORDER_NOT_SETTLED")
            if book_id == book_ledger.UNALLOCATED:
                continue
            try:
                book_ledger.validate_strategy_book_id(book_id)
            except TradingError as exc:
                raise TradingError("RESOLVE_EVIDENCE_BOOK_UNKNOWN") from exc
            if book_id not in state.books:
                raise TradingError("RESOLVE_EVIDENCE_BOOK_UNKNOWN")
        evidence["orders"] = {str(key): str(value) for key, value in orders.items()}

    @staticmethod
    def _observed_balance_differences(entries: list[dict[str, Any]]) -> dict[str, Any]:
        observed: dict[str, Any] = {}
        for entry in entries:
            for asset, values in (entry.get("detail") or {}).items():
                observed[asset] = values
        return observed

    def _validate_balance_evidence(
        self, entries: list[dict[str, Any]], evidence: dict[str, Any]
    ) -> None:
        """The evidence has to explain every observed difference, asset by asset."""
        observed = self._observed_balance_differences(entries)
        assets = evidence.get("assets")
        if not isinstance(assets, dict) or not assets:
            raise TradingError("RESOLVE_EVIDENCE_INCOMPLETE")
        if set(assets) != set(observed):
            raise TradingError("RESOLVE_EVIDENCE_AMOUNT_MISMATCH")
        for asset, values in observed.items():
            given = assets.get(asset)
            if not isinstance(given, dict):
                raise TradingError("RESOLVE_EVIDENCE_AMOUNT_MISMATCH")
            for key in ("internal", "venue", "difference"):
                try:
                    claimed = Decimal(str(given.get(key)))
                    actual = Decimal(str(values.get(key)))
                except (ArithmeticError, TypeError, ValueError):
                    raise TradingError("RESOLVE_EVIDENCE_AMOUNT_MISMATCH") from None
                if claimed != actual:
                    raise TradingError("RESOLVE_EVIDENCE_AMOUNT_MISMATCH")

    def _apply_balance_adjustment(
        self,
        state: AccountState,
        entries: list[dict[str, Any]],
        evidence: dict[str, Any],
        actor: str,
        now: int,
    ) -> None:
        """Settle an observed difference with an explicit, evidenced entry.

        The venue observation is never copied into the authoritative balance:
        the difference becomes an adjustment entry that carries the operator's
        evidence, so the ledger keeps explaining itself.
        """
        observed = self._observed_balance_differences(entries)
        evidence_id = _digest(json_value(evidence))[:16]
        existing_ids = {item.get("entry_id") for item in state.ledger}
        for asset, values in sorted(observed.items()):
            internal = Decimal(str(values.get("internal", "0")))
            current = state.balances.get(asset, Decimal(0))
            if current != internal:
                # The account moved on since the observation; the old evidence
                # no longer describes this difference.
                raise TradingError("RESOLVE_EVIDENCE_STALE")
            delta = Decimal(str(values.get("difference", "0")))
            entry_id = f"adjustment:{evidence_id}:{asset}"
            if entry_id in existing_ids:
                continue
            state.ledger.append(
                {
                    "entry_id": entry_id,
                    "execution_key": "",
                    "account_id": state.account_id,
                    "cl_ord_id": "",
                    "book_id": book_ledger.UNALLOCATED,
                    "asset": asset,
                    "delta": str(delta),
                    "kind": "external_adjustment",
                    "occurred_at_ms": now,
                    "evidence": {
                        "kind": evidence.get("kind"),
                        "reference": evidence.get("reference"),
                        "reason": evidence.get("reason"),
                        "resolved_by": actor,
                    },
                }
            )
            state.balances[asset] = current + delta
            # An account-level difference is not attributed to a strategy: it
            # lands in the explicit unallocated bucket so conservation holds.
            unallocated = book_ledger.ensure_unallocated(state)
            unallocated.balances[asset] = unallocated.balances.get(asset, Decimal(0)) + delta

    # ------------------------------------------------------------------ queries
    async def risk_view(self, account_id: str, now_ms: int | None = None) -> AccountRiskView:
        state = await self.store.read(account_id)
        now = self.clock() if now_ms is None else now_ms
        reasons = self._reasons(state, now)
        assets: dict[str, dict[str, Decimal]] = {}
        for asset in sorted(
            set(state.balances)
            | set(state.external_locked)
            | {hold.asset for hold in state.holds.values()}
        ):
            total = state.balances.get(asset, Decimal(0))
            external = state.external_locked.get(asset, Decimal(0))
            held = sum(
                (hold.amount for hold in state.holds.values() if hold.asset == asset),
                Decimal(0),
            )
            assets[asset] = {
                "total": total,
                "external_locked": external,
                "held": held,
                "available": total - external - held,
            }
        return AccountRiskView(
            account_id=account_id,
            status=self._status(state, reasons),
            account_version=state.version,
            generation=int(state.reconciliation.get("generation", 0)),
            checked_at_ms=state.reconciliation.get("checked_at_ms"),
            reasons=tuple(reasons),
            assets=assets,
            positions=dict(state.positions),
            valuation_complete=self._valuation_complete(state, now),
            venue_balances=dict(state.reconciliation.get("venue_balances", {}) or {}),
            balance_differences=self._balance_differences(state),
        )

    async def command(self, account_id: str, command_id: str) -> dict[str, Any] | None:
        state = await self.store.read(account_id)
        record = state.commands.get(command_id)
        if record is None:
            return None
        return self._command_projection(state, record)

    async def list_commands(
        self, account_id: str, limit: int = 50, offset: int = 0
    ) -> dict[str, Any]:
        """Return a stable, account-scoped projection of durable commands.

        No new persistence: timestamps and reason come from the command's
        persisted event trace and the durable control request. Commands with no
        event trace keep null time rather than a fabricated zero.
        """
        state = await self.store.read(account_id)
        rows = [self._command_projection(state, record) for record in state.commands.values()]
        rows.sort(
            key=lambda row: (
                row["created_at_ms"] is None,
                -(row["created_at_ms"] or 0),
                row["command_id"],
            )
        )
        total = len(rows)
        page = rows[offset : offset + limit]
        return {
            "items": page,
            "total": total,
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(page) < total,
        }

    def _command_projection(self, state, record) -> dict[str, Any]:
        requests = state.control.get("requests") or {}
        request = requests.get(record.command_id) if isinstance(requests, dict) else {}
        if not isinstance(request, dict):
            request = {}
        if record.kind == "STRATEGY":
            request = record.request
        action = request.get("action") if record.kind in {"CONTROL", "STRATEGY"} else record.kind
        evidence = request.get("evidence")
        if not isinstance(evidence, dict):
            evidence = None
        reason = request.get("reason")
        if not reason and evidence:
            reason = evidence.get("reason")
        reason = str(reason) if reason else None
        associated = [
            event
            for event in state.events
            if str((event.get("payload") or {}).get("command_id") or "") == record.command_id
            or str(event.get("trace_id") or "") == record.command_id
        ]
        times = sorted(
            int(event["occurred_at_ms"])
            for event in associated
            if isinstance(event.get("occurred_at_ms"), int) and event["occurred_at_ms"] > 0
        )
        is_cancel_all = (
            record.kind == "CONTROL"
            and isinstance(request, dict)
            and request.get("action") == "CANCEL_ALL"
        )
        captured_orders: set[str] = set()
        if isinstance(request, dict):
            active = request.get("active_orders")
            if isinstance(active, list):
                captured_orders = {str(item) for item in active}
        # Child links come from the durable CANCEL command created for an order
        # captured at acceptance, not from an arbitrary command name that
        # happens to share the "{parent}:{cl_ord_id}" prefix.
        child_ids = sorted(
            command_id
            for command_id, child in state.commands.items()
            if is_cancel_all
            and child.kind == "CANCEL"
            and child.cl_ord_id in captured_orders
            and command_id == f"{record.command_id}:{child.cl_ord_id}"
        )
        children = [self._command_child(state, state.commands[child_id]) for child_id in child_ids]
        parent_command_id = None
        # Match the exact "{parent}:{cl_ord_id}" suffix instead of splitting on
        # the first colon: the client-controlled parent command id may itself
        # contain colons, and the association must stay symmetric with the
        # children list above.
        child_suffix = f":{record.cl_ord_id}" if record.cl_ord_id else ""
        if record.kind == "CANCEL" and child_suffix and record.command_id.endswith(child_suffix):
            prefix = record.command_id[: -len(child_suffix)]
            parent = state.commands.get(prefix)
            parent_request = requests.get(prefix) if isinstance(requests, dict) else None
            parent_captured: set[str] = set()
            if isinstance(parent_request, dict):
                active = parent_request.get("active_orders")
                if isinstance(active, list):
                    parent_captured = {str(item) for item in active}
            if (
                parent is not None
                and parent.kind == "CONTROL"
                and isinstance(parent_request, dict)
                and parent_request.get("action") == "CANCEL_ALL"
                and record.cl_ord_id in parent_captured
            ):
                parent_command_id = prefix
        order = state.orders.get(record.cl_ord_id)
        return {
            "command_id": record.command_id,
            "cl_ord_id": record.cl_ord_id,
            "kind": record.kind,
            "action": action or record.kind,
            "status": record.status,
            "error": record.error,
            "actor": record.actor,
            "order_status": order.status if order else "",
            "reason": reason,
            "resolution_code": request.get("code") if record.kind == "CONTROL" else None,
            "evidence": evidence,
            "created_at_ms": times[0] if times else None,
            "updated_at_ms": times[-1] if times else None,
            "parent_command_id": parent_command_id,
            "children": children,
        }

    @staticmethod
    def _command_child(state, record) -> dict[str, Any]:
        order = state.orders.get(record.cl_ord_id)
        return {
            "command_id": record.command_id,
            "cl_ord_id": record.cl_ord_id,
            "status": record.status,
            "error": record.error,
            "order_status": order.status if order else "",
        }

    async def order(self, account_id: str, cl_ord_id: str) -> dict[str, Any] | None:
        state = await self.store.read(account_id)
        order = state.orders.get(cl_ord_id)
        if order is None:
            return None
        return self._order_dict(order)

    async def list_orders(self, account_id: str, limit: int = 200) -> list[dict[str, Any]]:
        state = await self.store.read(account_id)
        return [self._order_dict(order) for order in list(state.orders.values())[-limit:]]

    async def books(self, account_id: str) -> list[dict[str, Any]]:
        """Deterministic per-book balances, budget, positions and equity."""
        state = await self.store.read(account_id)
        now = self.clock()
        marks = state.reconciliation.get("marks", {})
        return [
            book_ledger.book_snapshot(
                state,
                state.books[book_id],
                marks=marks,
                now_ms=now,
                max_mark_age_ms=self.policy.max_mark_age_ms,
            )
            for book_id in sorted(state.books)
        ]

    async def book(self, account_id: str, book_id: str) -> dict[str, Any] | None:
        for item in await self.books(account_id):
            if item["book_id"] == book_id:
                return item
        return None

    @staticmethod
    def _order_dict(order: OrderAggregate) -> dict[str, Any]:
        return {
            "cl_ord_id": order.cl_ord_id,
            "status": order.status,
            "broker_order_id": order.broker_order_id,
            "symbol": order.command.symbol,
            "base_asset": order.command.base_asset,
            "quote_asset": order.command.quote_asset,
            "side": order.command.side,
            "qty": str(order.command.qty),
            "price": str(order.command.price),
            "order_type": order.command.order_type,
            "book_id": order.command.book_id,
            "price_source": order.command.price_source,
            "price_at_ms": order.command.price_at_ms,
            "price_reference_id": order.command.price_reference_id,
            "booked_qty": str(order.booked_qty),
            "observed_qty": str(order.observed_qty),
            "remaining_qty": str(order.remaining_qty),
            "deployment_id": order.command.deployment_id,
        }

    async def metrics(self, account_id: str, now_ms: int | None = None) -> dict[str, Any]:
        state = await self.store.read(account_id)
        now = self.clock() if now_ms is None else now_ms
        checked = state.reconciliation.get("checked_at_ms")
        executions = self._execution_evidence(state)
        ledger = self._ledger_evidence(state)
        events = self._event_evidence(state)
        return {
            "status": self._status(state, self._reasons(state, now)),
            "unknown_commands": sum(
                1 for record in state.commands.values() if record.status == "UNKNOWN"
            ),
            "unbooked_fills": sum(
                1 for order in state.orders.values() if order.observed_qty > order.booked_qty
            ),
            "balance_anomalies": sum(1 for amount in state.balances.values() if amount < 0),
            "active_holds": len(state.holds),
            "reconciliation_age_ms": None if checked is None else max(0, now - int(checked)),
            "outbox_backlog": len(await self.store.pending_outbox(account_id)),
            "unresolved": [entry["code"] for entry in state.reconciliation.get("unresolved", [])],
            "unresolved_entries": [
                dict(entry) for entry in state.reconciliation.get("unresolved", [])
            ],
            "venue_balances": dict(state.reconciliation.get("venue_balances", {}) or {}),
            "balance_differences": list(self._balance_differences(state).values()),
            "book_count": len(state.books),
            "books": {
                book_id: {
                    "balances": {
                        asset: str(amount) for asset, amount in sorted(book.balances.items())
                    },
                    "holds": len(book.holds),
                }
                for book_id, book in sorted(state.books.items())
            },
            # The observation window needs facts, not only counters: monotonic
            # execution/ledger/event counts plus digests of their stable
            # identities make a silent re-booking or duplicate append visible.
            "evidence": {
                "executions": executions,
                "ledger": ledger,
                "events": events,
                "commands_by_status": self._status_counts(state.commands.values()),
                "orders_by_status": self._status_counts(state.orders.values()),
                "send_outcomes": self._send_outcomes(state),
                "last_execution_at_ms": self._last(
                    int(item.get("occurred_at_ms", 0) or 0) for item in state.executions.values()
                ),
                "last_event_at_ms": self._last(
                    int(item.get("occurred_at_ms", 0) or 0) for item in state.events
                ),
            },
            # Persisted by PrivateTradingSession after a successful proof; this
            # is the reviewable private-WS coverage fact, not a health guess.
            "coverage": dict(state.reconciliation.get("coverage") or {}),
            "runtime": dict(state.control.get("runtime") or {}),
            "strategy": dict((state.control.get("runtime") or {}).get("strategy") or {}),
        }

    @staticmethod
    def _status_counts(records) -> dict[str, int]:
        counts: dict[str, int] = {}
        for record in records:
            status = str(getattr(record, "status", "") or "")
            counts[status] = counts.get(status, 0) + 1
        return dict(sorted(counts.items()))

    @staticmethod
    def _last(values) -> int | None:
        found = [value for value in values if value]
        return max(found) if found else None

    @staticmethod
    def _execution_evidence(state: AccountState) -> dict[str, Any]:
        keys = sorted(state.executions)
        payload = json.dumps(keys, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return {
            "count": len(keys),
            "keys_sha256": hashlib.sha256(payload).hexdigest(),
        }

    @staticmethod
    def _ledger_evidence(state: AccountState) -> dict[str, Any]:
        ids = sorted(str(entry.get("entry_id", "")) for entry in state.ledger)
        payload = json.dumps(ids, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return {
            "count": len(ids),
            "entry_ids_sha256": hashlib.sha256(payload).hexdigest(),
        }

    @staticmethod
    def _event_evidence(state: AccountState) -> dict[str, Any]:
        ids = sorted(str(event.get("event_id", "")) for event in state.events)
        payload = json.dumps(ids, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return {
            "count": len(ids),
            "event_ids_sha256": hashlib.sha256(payload).hexdigest(),
        }

    @staticmethod
    def _send_outcomes(state: AccountState) -> dict[str, Any]:
        """Count venue outcomes per command.

        A command may leave SENDING only once (QUEUED -> SENDING CAS). More than
        one outcome event for the same command is therefore an unexpected
        resend, even if both outcomes were identical.
        """
        send_types = {"order.accepted", "order.rejected", "order.unknown"}
        per_command: dict[str, int] = {}
        for event in state.events:
            if str(event.get("event_type", "")) not in send_types:
                continue
            command_id = str(event.get("trace_id", "") or "")
            if not command_id:
                continue
            per_command[command_id] = per_command.get(command_id, 0) + 1
        repeated = sorted(command_id for command_id, count in per_command.items() if count > 1)
        return {
            "commands_with_outcome": len(per_command),
            "outcomes_total": sum(per_command.values()),
            "repeated_send_commands": repeated,
        }

    @staticmethod
    def _balance_differences(state: AccountState) -> dict[str, Any]:
        """Difference between the authoritative balance and the venue observation.

        The venue value is an observation, never the authoritative balance: an
        unexplained difference stays visible instead of being absorbed.
        """
        venue = state.reconciliation.get("venue_balances", {}) or {}
        differences: dict[str, Any] = {}
        for asset in sorted(set(state.balances) | set(venue)):
            internal = state.balances.get(asset, Decimal(0))
            observed = Decimal(str(venue.get(asset, "0")))
            if internal != observed:
                differences[asset] = {
                    "internal": str(internal),
                    "venue": str(observed),
                    "difference": str(observed - internal),
                }
        return differences

    # ------------------------------------------------------------------ outbox
    async def dispatch_outbox(
        self,
        account_id: str,
        notifier: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> int:
        pending = await self.store.pending_outbox(account_id)
        delivered: list[str] = []
        try:
            for item in pending:
                try:
                    await notifier(item["data"])
                except Exception:
                    # Notification failure never changes booked accounting; retry later.
                    break
                delivered.append(item["event_id"])
        finally:
            if delivered:
                await self.store.mark_outbox_delivered(account_id, delivered)
        return len(delivered)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def cl_ord_id_for(account_id: str, command_id: str) -> str:
        return "qts-" + hashlib.sha256(f"{account_id}:{command_id}".encode()).hexdigest()[:24]

    async def _mark_sending(
        self, account_id: str, command_id: str, *, require_no_unknown: bool = False
    ) -> bool:
        """Win the QUEUED -> SENDING CAS.

        ``require_no_unknown`` re-checks the blocking state inside the same
        transaction as the transition: a new risk is never sent while another
        command's send is uncertain, even if that happened after the caller
        read the account.
        """
        if require_no_unknown:
            try:
                return await self._admit_queued_place(account_id, command_id, sending=True)
            except NotReady as exc:
                await self._refuse_unsent(account_id, command_id, "QUEUED", str(exc))
                raise
        async with self.store.transaction(account_id) as state:
            self._migrate_books(state)
            record = state.commands.get(command_id)
            if record is None or record.status != "QUEUED":
                return False
            if record.kind == "PLACE":
                return False
            record.status = "SENDING"
            return True

    async def _current_receipt(self, account_id: str, command_id: str) -> CommandReceipt:
        state = await self.store.read(account_id)
        record = state.commands[command_id]
        return self._receipt(state, record)

    def _receipt(self, state: AccountState, record: CommandRecord) -> CommandReceipt:
        order = state.orders.get(record.cl_ord_id)
        return CommandReceipt(
            command_id=record.command_id,
            cl_ord_id=record.cl_ord_id,
            kind=record.kind,
            status=record.status,
            order_status=order.status if order else "",
            error=record.error,
        )

    async def _apply_place_result(
        self, account_id: str, command_id: str, result: ExchangeOrderResult
    ) -> None:
        now = self.clock()
        async with self.store.transaction(account_id) as state:
            self._migrate_books(state)
            record = state.commands.get(command_id)
            if record is None or record.status != "SENDING":
                return
            order = state.orders[record.cl_ord_id]
            if result.outcome == ExchangeOutcome.ACCEPTED:
                record.status = "CONFIRMED"
                # Only this command's own uncertainty is settled here; another
                # command's unknown send keeps blocking new risk.
                self._resolve_unresolved(state, "UNKNOWN_COMMAND", scope=command_id)
                observation = OrderObservation(
                    account_id=account_id,
                    cl_ord_id=order.cl_ord_id,
                    status=result.status or "OPEN",
                    cumulative_qty=(
                        result.cumulative_qty if result.cumulative_qty > 0 else order.booked_qty
                    ),
                    broker_order_id=result.broker_order_id,
                    observed_at_ms=now,
                )
                try:
                    order.observe(observation)
                except Conflict:
                    self._add_unresolved(
                        state,
                        "ORDER_OBSERVATION_CONFLICT",
                        {"cl_ord_id": order.cl_ord_id, "reason": "accepted_observation"},
                    )
                self._emit(
                    state,
                    "order.accepted",
                    order.cl_ord_id,
                    command_id,
                    {"broker_order_id": result.broker_order_id, "status": order.status},
                    now,
                    source="exchange",
                )
            elif result.outcome == ExchangeOutcome.REJECTED:
                record.status = "FAILED"
                record.error = result.reason or "REJECTED"
                self._resolve_unresolved(state, "UNKNOWN_COMMAND", scope=command_id)
                try:
                    advance_order_status(order, "REJECTED")
                except Conflict as exc:
                    self._add_unresolved(
                        state,
                        "ORDER_OBSERVATION_CONFLICT",
                        {"cl_ord_id": order.cl_ord_id, "reason": str(exc)},
                    )
                self._release_remaining_hold(state, order)
                self._emit(
                    state,
                    "order.rejected",
                    order.cl_ord_id,
                    command_id,
                    {"reason": record.error},
                    now,
                    source="exchange",
                )
            else:
                # UNKNOWN, UNAVAILABLE and NOT_FOUND all mean the venue may or
                # may not have accepted the order: the command stays UNKNOWN,
                # its hold is kept and it is never sent again.
                record.status = "UNKNOWN"
                record.error = result.reason or result.outcome.value
                self._add_unresolved(
                    state,
                    "UNKNOWN_COMMAND",
                    {"command_id": command_id, "cl_ord_id": order.cl_ord_id},
                    scope=command_id,
                )
                self._emit(
                    state,
                    "order.unknown",
                    order.cl_ord_id,
                    command_id,
                    {"outcome": result.outcome.value, "reason": record.error},
                    now,
                    source="exchange",
                )
            self._reconcile_order_evidence(state)
            self._refresh_status(state)

    async def _apply_cancel_result(
        self, account_id: str, command_id: str, result: ExchangeOrderResult
    ) -> None:
        now = self.clock()
        async with self.store.transaction(account_id) as state:
            self._migrate_books(state)
            record = state.commands.get(command_id)
            if record is None or record.status != "SENDING":
                return
            if result.outcome == ExchangeOutcome.ACCEPTED:
                record.status = "CONFIRMED"
                # Cancellation is confirmed only by a terminal order observation.
                self._emit(
                    state,
                    "cancel.requested",
                    record.cl_ord_id,
                    command_id,
                    {"broker_order_id": result.broker_order_id},
                    now,
                    source="exchange",
                )
            elif result.outcome == ExchangeOutcome.REJECTED:
                record.status = "FAILED"
                record.error = result.reason or "REJECTED"
                self._emit(
                    state,
                    "cancel.rejected",
                    record.cl_ord_id,
                    command_id,
                    {"reason": record.error},
                    now,
                    source="exchange",
                )
            else:
                record.status = "UNKNOWN"
                record.error = result.reason or result.outcome.value
                self._emit(
                    state,
                    "cancel.unknown",
                    record.cl_ord_id,
                    command_id,
                    {"outcome": result.outcome.value, "reason": record.error},
                    now,
                    source="exchange",
                )
            self._refresh_status(state)

    async def _apply_resolve_command(
        self, account_id: str, record: CommandRecord, request: dict[str, Any]
    ) -> CommandReceipt:
        """Apply an operator resolution on the execution side of the queue.

        The control process only records the command; the account owner checks
        the evidence against its own facts and settles the difference.
        """
        if not await self._mark_sending(account_id, record.command_id):
            return await self._current_receipt(account_id, record.command_id)
        code = str(request.get("code", ""))
        evidence = request.get("evidence")
        try:
            await self.resolve(account_id, code, actor=record.actor, evidence=evidence)
        except Exception as exc:
            # Evidence rejection and infrastructure failure both end the
            # command explicitly; it must never stay SENDING forever.
            reason = str(exc) if isinstance(exc, TradingError) else f"RESOLVE_FAILED: {exc}"
            await self._fail_command(account_id, record.command_id, reason)
            if isinstance(exc, TradingError):
                return await self._current_receipt(account_id, record.command_id)
            raise
        async with self.store.transaction(account_id) as state:
            current = state.commands.get(record.command_id)
            if current is not None:
                current.status = "CONFIRMED"
                current.error = ""
        return await self._current_receipt(account_id, record.command_id)

    async def _fail_command(self, account_id: str, command_id: str, reason: str) -> None:
        async with self.store.transaction(account_id) as state:
            current = state.commands.get(command_id)
            if current is not None:
                current.status = "FAILED"
                current.error = reason

    def _apply_position(
        self,
        state: AccountState,
        command: PlaceOrderCommand,
        execution: Execution,
        book_id: str,
    ) -> None:
        trading_core.apply_position(state, command, execution, book_id)

    def _apply_ledger(
        self,
        state: AccountState,
        command: PlaceOrderCommand,
        execution: Execution,
        book_id: str,
    ) -> None:
        trading_core.apply_ledger(state, command, execution, book_id)

    def _ledger_entry(
        self,
        state: AccountState,
        execution: Execution,
        leg: str,
        asset: str,
        delta: Decimal,
        kind: str,
        book_id: str,
    ) -> None:
        trading_core.ledger_entry(state, execution, leg, asset, delta, kind, book_id)

    def _release_hold(
        self,
        state: AccountState,
        command: PlaceOrderCommand,
        execution: Execution,
        cl_ord_id: str,
        book_id: str,
    ) -> None:
        trading_core.release_hold(state, command, execution, cl_ord_id, self.policy, book_id)

    def _release_remaining_hold(self, state: AccountState, order: OrderAggregate) -> None:
        trading_core.release_order_hold(state, order)

    def _reconcile_order_evidence(self, state: AccountState) -> None:
        # These are account-wide derived gates. Rebuild from every aggregate so
        # settling one order can never clear another order's missing executions.
        self._resolve_unresolved(state, "UNBOOKED_EXECUTIONS")
        self._resolve_unresolved(state, "FILL_OBSERVATION_MISMATCH")
        self._resolve_unresolved(state, "TERMINAL_EXECUTION_MISMATCH")
        for order in state.orders.values():
            if order.status in {"CANCELLED", "EXPIRED"} and order.booked_qty > order.observed_qty:
                self._add_unresolved(
                    state,
                    "TERMINAL_EXECUTION_MISMATCH",
                    {
                        "cl_ord_id": order.cl_ord_id,
                        "observed_qty": order.observed_qty,
                        "booked_qty": order.booked_qty,
                    },
                )
            if order.observed_qty > order.booked_qty:
                self._add_unresolved(state, "UNBOOKED_EXECUTIONS", {"cl_ord_id": order.cl_ord_id})
            if (
                order.status == "FILLED"
                and order.command.order_type != "MARKET"
                and order.booked_qty != order.command.qty
            ):
                self._add_unresolved(
                    state, "FILL_OBSERVATION_MISMATCH", {"cl_ord_id": order.cl_ord_id}
                )
            quote_settled = order.is_quote_settled_market_buy()
            completes = (order.booked_qty == order.command.qty and not quote_settled) or (
                quote_settled and order.booked_quote >= order.quote_budget
            )
            settled = (
                quote_settled
                and order.status == "FILLED"
                and order.booked_qty > 0
                and order.booked_qty >= order.observed_qty
            )
            if completes or settled:
                # A quote-settled MARKET BUY is not complete just because the
                # requested base quantity was covered; it completes when its
                # quote budget is exhausted or a terminal venue observation
                # arrives. LIMIT/BASE keep the exact-base completion rule.
                if order.status not in TERMINAL:
                    advance_order_status(order, "FILLED")
                self._release_remaining_hold(state, order)

    def _book_execution(
        self,
        state: AccountState,
        order: OrderAggregate,
        execution: Execution,
        occurred_at_ms: int,
        source: str,
    ) -> None:
        """Book a fill whose order aggregate already accepted it."""
        book_id = book_ledger.execution_book_id(state, order)
        requested = getattr(order.command, "book_id", "")
        if book_id == book_ledger.UNALLOCATED and not (
            book_ledger.is_strategy_book(requested) and requested in state.books
        ):
            # The venue fact is booked into the explicit unallocated bucket so
            # conservation holds, while its strategy attribution stays unknown
            # and blocks new risk until an operator supplies evidence.
            book_ledger.record_unattributed_order(
                state, order.cl_ord_id, requested, "EXECUTION_WITHOUT_KNOWN_BOOK"
            )
            self._add_unresolved(
                state,
                "BOOK_ATTRIBUTION_UNKNOWN",
                {
                    "cl_ord_id": order.cl_ord_id,
                    "book_id": str(requested or ""),
                    "execution_key": execution.key,
                },
                scope=order.cl_ord_id,
            )
        first_entry = len(state.ledger)
        self._apply_ledger(state, order.command, execution, book_id)
        self._apply_position(state, order.command, execution, book_id)
        self._release_hold(state, order.command, execution, execution.cl_ord_id, book_id)
        self._offset_opening_balances(state, execution, state.ledger[first_entry:], book_id)
        state.executions[execution.key] = execution.content
        self._emit(
            state,
            "execution.booked",
            execution.cl_ord_id,
            execution.exec_id,
            {
                "execution_key": execution.key,
                "book_id": book_id,
                "qty": execution.qty,
                "price": execution.price,
                "fee": execution.fee,
                "fee_asset": execution.fee_asset,
            },
            occurred_at_ms,
            source=source,
        )
        self._reconcile_order_evidence(state)
        self._refresh_unbooked_execution_evidence(state)

    def _offset_opening_balances(
        self,
        state: AccountState,
        execution: Execution,
        booked_entries: list[dict[str, Any]],
        book_id: str,
    ) -> None:
        """A fill that predates the opening snapshot is already inside that snapshot.

        Booking it later would count the same movement twice, so the opening
        residual is reduced by an explicit compensating entry instead of being
        rewritten. Fills that happened after the opening snapshot are unaffected.
        """
        stored = state.executions.get(execution.key) or {}
        if stored.get("in_opening") is not True:
            return
        deltas: dict[str, Decimal] = {}
        for entry in booked_entries:
            asset = entry["asset"]
            deltas[asset] = deltas.get(asset, Decimal(0)) + Decimal(entry["delta"])
        for asset in sorted(deltas):
            delta = deltas[asset]
            if delta == 0:
                continue
            self._ledger_entry(
                state,
                execution,
                f"opening_offset:{asset}",
                asset,
                -delta,
                "opening_balance",
                book_id,
            )

    def _rebook_stored_execution(
        self,
        state: AccountState,
        execution: Execution,
        venue_orders: dict[str, Any] | None = None,
        source: str = "exchange",
    ) -> str:
        """Book a stored-but-unapplied fill once its order is known.

        Returns one of ``booked``, ``unknown`` (still no order) or ``conflict``.
        """
        order = state.orders.get(execution.cl_ord_id)
        if order is None and venue_orders is not None:
            order = self._adopt_venue_order(state, venue_orders, execution.cl_ord_id)
        if order is None:
            return "unknown"
        try:
            order.apply(execution)
        except Conflict as exc:
            self._record_quantity_conflict(state, execution, exc)
            return "conflict"
        self._book_execution(
            state,
            order,
            execution,
            execution.occurred_at_ms or self.clock(),
            source=source,
        )
        return "booked"

    def _record_quantity_conflict(
        self, state: AccountState, execution: Execution, exc: Conflict
    ) -> None:
        already_raised = any(
            entry["code"] == "EXECUTION_QUANTITY_CONFLICT"
            for entry in state.reconciliation.get("unresolved", [])
        )
        if already_raised:
            return
        self._add_unresolved(
            state,
            "EXECUTION_QUANTITY_CONFLICT",
            {
                "execution_key": execution.key,
                "cl_ord_id": execution.cl_ord_id,
                "reason": str(exc),
            },
        )
        self._emit(
            state,
            "reconciliation.conflict",
            execution.cl_ord_id,
            execution.exec_id,
            {"execution_key": execution.key, "code": "EXECUTION_QUANTITY_CONFLICT"},
            self.clock(),
            source="reconciliation",
        )

    @staticmethod
    def _is_marker_only_conflict(entry: dict[str, Any]) -> bool:
        detail = entry.get("detail") or {}
        existing = detail.get("existing")
        incoming = detail.get("incoming")
        if not isinstance(existing, dict) or not isinstance(incoming, dict):
            return False
        return _execution_identity(existing) == _canonical(incoming)

    @staticmethod
    def _execution_from_content(content: dict[str, Any]) -> Execution:
        return Execution(
            account_id=content["account_id"],
            cl_ord_id=content["cl_ord_id"],
            symbol=content["symbol"],
            exec_id=content["exec_id"],
            qty=Decimal(str(content["qty"])),
            price=Decimal(str(content["price"])),
            fee=Decimal(str(content.get("fee", "0"))),
            fee_asset=content.get("fee_asset", ""),
            occurred_at_ms=int(content.get("occurred_at_ms") or 0),
            venue=content.get("venue", "binance_spot"),
        )

    def _refresh_unbooked_execution_evidence(self, state: AccountState) -> None:
        """UNKNOWN_EXECUTION is derived from fills still waiting for their order."""
        self._resolve_unresolved(state, "UNKNOWN_EXECUTION")
        for key, content in state.executions.items():
            if content.get("applied") is not False:
                continue
            if content.get("cl_ord_id") in state.orders:
                continue
            self._add_unresolved(
                state,
                "UNKNOWN_EXECUTION",
                {"execution_key": key, "cl_ord_id": content["cl_ord_id"]},
            )
            break

    def _post_execution(self, state: AccountState, execution: Execution) -> None:
        """Post-write invariant check. A failure rolls the whole account transaction back."""
        key = execution.key
        if key not in state.executions or state.executions[key].get("applied") is False:
            raise TradingError("EXECUTION_NOT_PERSISTED")
        entry_ids = [entry["entry_id"] for entry in state.ledger]
        if len(entry_ids) != len(set(entry_ids)):
            raise TradingError("DUPLICATE_LEDGER_ENTRY")
        if any(not amount.is_finite() for amount in state.balances.values()):
            raise TradingError("NON_FINITE_BALANCE")
        trading_core.assert_book_conservation(state)

    def _apply_reconcile_snapshot(
        self, state: AccountState, snapshot: ReconcileSnapshot, now: int
    ) -> None:
        had_balances = bool(state.balances)
        expected = dict(state.balances)

        open_ids = {observation.cl_ord_id for observation in snapshot.open_orders}
        venue_orders = {order.cl_ord_id: order for order in snapshot.venue_orders}

        seen_execution_keys: set[str] = set()
        for execution in snapshot.executions:
            key = execution.key
            seen_execution_keys.add(key)
            existing = state.executions.get(key)
            if existing is not None:
                if _execution_identity(existing) != _canonical(execution.content):
                    self._add_unresolved(
                        state,
                        "EXECUTION_KEY_CONFLICT",
                        {"existing": existing, "incoming": execution.content},
                    )
                elif existing.get("applied") is False:
                    # Stored before the order was known; the snapshot may now
                    # prove the order and let the fill be booked.
                    self._rebook_stored_execution(
                        state, execution, venue_orders, source="rest_alignment"
                    )
                continue
            order = state.orders.get(execution.cl_ord_id)
            if order is None:
                order = self._adopt_venue_order(state, venue_orders, execution.cl_ord_id)
                if order is None:
                    state.executions[key] = dict(execution.content, applied=False)
                    self._add_unresolved(
                        state,
                        "UNKNOWN_EXECUTION",
                        {"execution_key": key, "cl_ord_id": execution.cl_ord_id},
                    )
                    continue
            order.apply(execution)
            self._book_execution(
                state,
                order,
                execution,
                execution.occurred_at_ms or now,
                source="rest_alignment",
            )

        # Fills older than the venue lookback never come back in a snapshot; the
        # durable local record is the only place that can settle them.
        for key, content in list(state.executions.items()):
            if key in seen_execution_keys or content.get("applied") is not False:
                continue
            self._rebook_stored_execution(
                state,
                self._execution_from_content(content),
                venue_orders,
                source="rest_alignment",
            )

        # Orders that the venue reports but this system never owned stay
        # unknown. Orders inside our own client-order namespace are adopted
        # above, so they are no longer foreign.
        foreign_ids = {
            observation.cl_ord_id
            for observation in snapshot.open_orders
            if observation.cl_ord_id not in state.orders
        }

        # Keep execution-key conflicts as evidence; reconciliation-owned codes are rebuilt.
        kept: list[dict[str, Any]] = []
        for entry in state.reconciliation.get("unresolved", []):
            code = entry["code"]
            if code == "UNKNOWN_ORDER":
                # An unknown order that no longer exists in a complete snapshot is
                # resolved by evidence; anything still open stays blocked.
                detail = entry.get("detail", {}) or {}
                known_ids = set(detail.get("cl_ord_ids", []))
                if detail.get("cl_ord_id"):
                    known_ids.add(detail["cl_ord_id"])
                remaining = sorted(known_ids & foreign_ids)
                if remaining:
                    kept.append(
                        {
                            "code": code,
                            "detail": {"cl_ord_ids": remaining},
                            "at_ms": entry.get("at_ms", now),
                        }
                    )
                continue
            if code == "UNKNOWN_EXECUTION":
                # Derived from the stored fills, rebuilt below.
                continue
            if code == "EXECUTION_KEY_CONFLICT" and self._is_marker_only_conflict(entry):
                # Recorded by an older build that compared the local `applied`
                # marker as if it were exchange evidence. The facts are equal.
                continue
            if (
                code in PERSISTENT_DIFFERENCES
                or code == "FILL_OBSERVATION_MISMATCH"
                or code == "EXECUTION_QUANTITY_CONFLICT"
            ):
                kept.append(entry)
        state.reconciliation["unresolved"] = kept
        self._refresh_unbooked_execution_evidence(state)

        for observation in snapshot.open_orders:
            order = state.orders.get(observation.cl_ord_id)
            if order is None:
                order = self._adopt_venue_order(state, venue_orders, observation.cl_ord_id)
                if order is None:
                    self._add_unknown_orders(state, {observation.cl_ord_id})
                    continue
            try:
                order.observe(observation)
            except Conflict as exc:
                self._add_unresolved(
                    state,
                    "ORDER_OBSERVATION_CONFLICT",
                    {"cl_ord_id": observation.cl_ord_id, "reason": str(exc)},
                )
                continue
            if (
                observation.status == "FILLED"
                and order.command.order_type != "MARKET"
                and order.booked_qty != order.command.qty
            ):
                self._add_unresolved(
                    state,
                    "FILL_OBSERVATION_MISMATCH",
                    {
                        "cl_ord_id": order.cl_ord_id,
                        "observed_qty": observation.cumulative_qty,
                        "booked_qty": order.booked_qty,
                    },
                )
            elif order.status in TERMINAL:
                self._release_remaining_hold(state, order)

        after = dict(state.balances)
        venue_balances = {asset: Decimal(value) for asset, value in snapshot.balances.items()}
        mismatch: dict[str, Any] = {}
        if had_balances:
            assets = set(expected) | set(after) | set(snapshot.balances)
            mismatch = {
                asset: {
                    "internal": str(after.get(asset, Decimal(0))),
                    "venue": str(snapshot.balances.get(asset, Decimal(0))),
                    "difference": str(
                        snapshot.balances.get(asset, Decimal(0)) - after.get(asset, Decimal(0))
                    ),
                }
                for asset in assets
                if after.get(asset, Decimal(0)) != snapshot.balances.get(asset, Decimal(0))
            }
            if mismatch:
                # Replace the previous observation: the difference that the
                # operator has to explain is the one this snapshot shows.
                self._resolve_unresolved(state, "BALANCE_MISMATCH")
                self._add_unresolved(state, "BALANCE_MISMATCH", mismatch)
        else:
            # The first reconciliation of an empty ledger defines the opening
            # state: whatever the venue already held is booked explicitly.
            self._record_opening_balances(state, snapshot, now, after)

        if not mismatch:
            # The snapshot agrees with the ledger, so the account total already
            # equals the venue balance. Keep stable zero entries on both the
            # account and the unallocated partition for deterministic queries.
            for asset in venue_balances:
                state.balances.setdefault(asset, Decimal(0))
                book_ledger.ensure_unallocated(state).balances.setdefault(asset, Decimal(0))
        # The venue balance stays an observation: an unexplained difference
        # remains visible instead of being absorbed into the ledger.
        state.reconciliation["venue_balances"] = {
            asset: str(value) for asset, value in venue_balances.items()
        }
        state.reconciliation["venue_checked_at_ms"] = snapshot.checked_at_ms
        state.reconciliation["venue_generation"] = snapshot.generation
        state.external_locked = {
            asset: Decimal(value) for asset, value in snapshot.external_locked.items()
        }
        state.reconciliation["marks"] = dict(snapshot.marks)
        state.reconciliation["stream_healthy"] = snapshot.stream_healthy
        state.reconciliation["checked_at_ms"] = snapshot.checked_at_ms
        state.reconciliation["generation"] = snapshot.generation
        state.reconciliation["complete"] = snapshot.complete

        # Adopted orders are rebuilt from venue evidence, so their reservation
        # has to be rebuilt as well before any new risk is admitted.
        self._restore_order_holds(state)

        # Commands whose venue visibility was ambiguous are resolved by the snapshot.
        for record in state.commands.values():
            if record.kind == "PLACE" and record.status in {"SENDING", "UNKNOWN"}:
                order = state.orders.get(record.cl_ord_id)
                visible = order is not None and (
                    order.broker_order_id
                    or order.booked_qty > 0
                    or order.status in TERMINAL
                    or order.cl_ord_id in open_ids
                )
                if visible:
                    record.status = "CONFIRMED"
                    self._resolve_unresolved(state, "UNKNOWN_COMMAND", scope=record.command_id)
                else:
                    self._add_unresolved(
                        state,
                        "UNKNOWN_COMMAND",
                        {"command_id": record.command_id, "cl_ord_id": record.cl_ord_id},
                        scope=record.command_id,
                    )

        if snapshot.complete:
            for order in state.orders.values():
                if order.status not in TERMINAL and order.cl_ord_id not in open_ids:
                    record = next(
                        (
                            value
                            for value in state.commands.values()
                            if value.cl_ord_id == order.cl_ord_id and value.kind == "PLACE"
                        ),
                        None,
                    )
                    if record is not None and record.status == "QUEUED":
                        continue  # known-unsent; safe to send once after recovery
                    self._add_unresolved(
                        state,
                        "ORDER_STATE_UNKNOWN",
                        {"cl_ord_id": order.cl_ord_id, "status": order.status},
                    )

        self._reconcile_order_evidence(state)
        self._emit(
            state,
            "account.reconciled",
            "",
            "",
            {
                "generation": snapshot.generation,
                "checked_at_ms": snapshot.checked_at_ms,
                "balances": snapshot.balances,
            },
            now,
            source="rest_alignment",
            notify=False,
        )

    def _migrate_books(self, state: AccountState) -> None:
        """Persist migration evidence inside a writable account transaction."""
        book_ledger.migrate_book_ledger(state)
        marker = state.reconciliation.get(book_ledger.BOOK_LEDGER_KEY, {})
        for cl_ord_id, detail in sorted(marker.get("unattributed_orders", {}).items()):
            self._add_unresolved(
                state,
                "BOOK_ATTRIBUTION_UNKNOWN",
                {"cl_ord_id": cl_ord_id, **detail},
                scope=cl_ord_id,
            )
        if marker.get("inconsistent"):
            self._add_unresolved(state, "BOOK_LEDGER_INCONSISTENT", marker["inconsistent"])
        if marker.get("legacy_unknown_commands"):
            self._add_unresolved(
                state,
                "LEGACY_UNKNOWN_COMMAND_UNATTRIBUTED",
                {"subjects": list(marker["legacy_unknown_commands"])},
            )
        # Migration records evidence only. It must not re-derive the account
        # readiness here: doing so would turn a precise admission reason such
        # as VALUATION_STALE_OR_MISSING into a generic ACCOUNT_NOT_RECONCILED
        # before the risk engine can evaluate the command. The migration
        # evidence is still enforced by the unresolved/book checks inside
        # SpotRiskEngine, and normal write paths refresh the status themselves.

    @staticmethod
    def _validate_allocation_request(payload: dict[str, Any]) -> None:
        book_ledger.validate_strategy_book_id(payload.get("book_id"))
        asset = payload.get("asset")
        if (
            not isinstance(asset, str)
            or not asset
            or asset != asset.strip()
            or any(char.isspace() for char in asset)
        ):
            raise TradingError("ALLOCATION_ASSET_REQUIRED")
        try:
            amount = Decimal(str(payload.get("amount")))
        except (ArithmeticError, TypeError, ValueError):
            raise TradingError("ALLOCATION_AMOUNT_INVALID") from None
        if not amount.is_finite() or amount <= 0:
            raise TradingError("ALLOCATION_AMOUNT_INVALID")
        reason = payload.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise TradingError("ALLOCATION_REASON_REQUIRED")

    async def _register_book(self, account_id: str, book_id: str) -> None:
        """Create an empty strategy book without moving any asset.

        Registration is idempotent and carries no economic meaning: an empty
        book has no budget, so no order can be admitted against it.
        """
        book_ledger.validate_strategy_book_id(book_id)
        async with self.store.transaction(account_id) as state:
            self._migrate_books(state)
            if book_id not in state.books:
                state.books[book_id] = BookLedger(book_id=book_id)

    def _apply_allocation(self, state: AccountState, record: CommandRecord) -> None:
        request = record.request or {}
        if not request:
            raise TradingError("ALLOCATION_REQUEST_MISSING")
        if any(
            item["book_id"] == request["book_id"]
            for item in state.control.get("managed_strategies", {}).values()
        ):
            raise TradingError("MANAGED_BOOK_RESERVED")
        try:
            amount = Decimal(str(request.get("amount")))
        except (ArithmeticError, TypeError, ValueError):
            raise TradingError("ALLOCATION_AMOUNT_INVALID") from None
        trading_core.allocate_to_book(
            state,
            str(request.get("book_id", "")),
            str(request.get("asset", "")),
            amount,
        )
        record.status = "CONFIRMED"
        record.error = ""

    async def _apply_allocation_command(
        self, account_id: str, record: CommandRecord
    ) -> CommandReceipt:
        now = self.clock()
        async with self.store.transaction(account_id) as state:
            self._migrate_books(state)
            current = state.commands.get(record.command_id)
            if current is not None and current.status == "QUEUED":
                # Allocation moves real assets out of UNALLOCATED. Before the
                # first authoritative snapshot the account has no balances, so
                # applying it would permanently fail a valid operator command.
                # Keep it durable and QUEUED until reconciliation has run.
                if state.reconciliation.get("checked_at_ms") is None:
                    return self._receipt(state, current)
            if current is None or current.status != "QUEUED":
                if current is None:
                    return CommandReceipt(
                        command_id=record.command_id,
                        cl_ord_id="",
                        kind="ALLOCATE",
                        status="FAILED",
                        error="ALLOCATION_COMMAND_MISSING",
                    )
                return self._receipt(state, current)
            try:
                self._apply_allocation(state, current)
            except TradingError as exc:
                current.status = "FAILED"
                current.error = str(exc)
                self._emit(
                    state,
                    "book.allocation_failed",
                    "",
                    current.command_id,
                    {"book_id": current.request.get("book_id", ""), "error": str(exc)},
                    now,
                    notify=False,
                )
                self._refresh_status(state)
                return self._receipt(state, current)
            self._emit(
                state,
                "book.allocated",
                "",
                current.command_id,
                {**current.request, "actor": current.actor},
                now,
                notify=False,
            )
            self._refresh_status(state)
            trading_core.assert_book_conservation(state)
        return await self._current_receipt(account_id, record.command_id)

    def _reasons(self, state: AccountState, now: int) -> list[str]:
        reasons = [entry["code"] for entry in state.reconciliation.get("unresolved", [])]
        reasons.extend(book_ledger.book_reasons(state))
        if any(
            entry["code"] == "UNKNOWN_COMMAND"
            for entry in state.reconciliation.get("unresolved", [])
        ):
            # An uncertain send blocks new risk; the code says which one.
            reasons.append("UNKNOWN_COMMAND_PENDING")
        checked = state.reconciliation.get("checked_at_ms")
        if checked is None:
            reasons.append("ACCOUNT_NOT_RECONCILED")
        elif not 0 <= now - int(checked) <= self.policy.max_reconciliation_age_ms:
            reasons.append("ACCOUNT_SNAPSHOT_STALE")
        if state.reconciliation.get("stream_healthy", True) is not True:
            reasons.append("PRIVATE_STREAM_UNHEALTHY")
        if state.control.get("new_risk_blocked"):
            reasons.append("NEW_RISK_BLOCKED")
        if not self._valuation_complete(state, now):
            reasons.append("VALUATION_INCOMPLETE")
        if any(amount < 0 for amount in state.balances.values()):
            reasons.append("NEGATIVE_BALANCE")
        # Preserve insertion order while removing duplicates.
        return list(dict.fromkeys(reasons))

    def _status(self, state: AccountState, reasons: list[str]) -> str:
        if state.reconciliation.get("checked_at_ms") is None:
            return "RECOVERING"
        return "BLOCKED" if reasons else "READY"

    def _valuation_complete(self, state: AccountState, now: int) -> bool:
        return valuation_complete(state, now, self.policy.max_mark_age_ms)

    def _add_unresolved(
        self, state: AccountState, code: str, detail: Any, scope: str | None = None
    ) -> None:
        """Record a blocking difference.

        ``scope`` names the subject the difference belongs to (a command id).
        Entries with a scope are tracked per subject, so settling one command
        never clears another command's difference.
        """
        entries = state.reconciliation.setdefault("unresolved", [])
        if any(entry["code"] == code and entry.get("scope") == scope for entry in entries):
            return
        entry = {"code": code, "detail": json_value(detail), "at_ms": self.clock()}
        if scope is not None:
            entry["scope"] = scope
        entries.append(entry)

    def _resolve_unresolved(self, state: AccountState, code: str, scope: str | None = None) -> None:
        """Clear differences of one code.

        Without a scope the code is cleared account-wide, which is only correct
        for codes that genuinely describe the whole account. With a scope only
        that subject's entry is cleared.
        """
        entries = state.reconciliation.get("unresolved", [])
        state.reconciliation["unresolved"] = [
            entry
            for entry in entries
            if not (entry["code"] == code and (scope is None or entry.get("scope") == scope))
        ]

    @staticmethod
    def _pending_unknown_commands(state: AccountState) -> bool:
        """True while an uncertain send still blocks new risk."""
        if any(
            entry["code"] == "UNKNOWN_COMMAND"
            for entry in state.reconciliation.get("unresolved", [])
        ):
            return True
        return any(
            record.status == "UNKNOWN" and record.kind == "PLACE"
            for record in state.commands.values()
        )

    def _add_unknown_orders(self, state: AccountState, cl_ord_ids: set[str]) -> None:
        """Track venue orders that this system does not own."""
        if not cl_ord_ids:
            return
        entries = state.reconciliation.setdefault("unresolved", [])
        existing = next((entry for entry in entries if entry["code"] == "UNKNOWN_ORDER"), None)
        ids = sorted(cl_ord_ids)
        if existing is None:
            entries.append(
                {
                    "code": "UNKNOWN_ORDER",
                    "detail": {"cl_ord_ids": ids},
                    "at_ms": self.clock(),
                }
            )
            return
        detail = existing.setdefault("detail", {})
        detail["cl_ord_ids"] = sorted(set(detail.get("cl_ord_ids", [])) | cl_ord_ids)

    def _restore_order_holds(self, state: AccountState) -> None:
        """Make every live order own the funds the venue has locked for it.

        ``available_balance`` subtracts local holds only while the snapshot
        carries the venue's total balance, so a live order without a hold makes
        already-locked funds look spendable and keeps its notional out of the
        exposure limits. An adopted order therefore rebuilds its reservation
        from the reference price. When that price cannot support a hold, new
        risk stays blocked instead of trading against funds that are not there.
        """
        blocked = False
        for cl_ord_id, order in state.orders.items():
            if order.status in NON_EXPOSURE_TERMINAL:
                continue
            record = state.commands.get(order.command.command_id)
            if record is not None and record.kind == "PLACE" and record.status == "QUEUED":
                if not self._queued_holds_intact(state, order):
                    blocked = True
                continue
            quote_buy = order.is_quote_settled_market_buy()
            if (
                quote_buy
                and order.status == "FILLED"
                and order.booked_qty > 0
                and order.booked_qty >= order.observed_qty
            ):
                continue
            if not quote_buy and order.remaining_qty <= 0:
                continue
            book_id = book_ledger.execution_book_id(state, order)
            book = state.books.get(book_id)
            if cl_ord_id in state.holds:
                if (
                    quote_buy
                    and book_id != book_ledger.UNALLOCATED
                    and (book is None or book.holds.get(cl_ord_id) != state.holds[cl_ord_id])
                ):
                    blocked = True
                    self._add_unresolved(
                        state, "ORDER_HOLD_UNRECONSTRUCTED", {"cl_ord_id": cl_ord_id}
                    )
                continue
            price = order.command.price
            asset = order.command.base_asset
            amount = order.remaining_qty
            if quote_buy:
                asset = order.command.quote_asset
                fees = sum(
                    (
                        Decimal(fill["fee"])
                        for fill in state.executions.values()
                        if fill["cl_ord_id"] == cl_ord_id
                        and fill.get("applied", True)
                        and fill["fee_asset"] == asset
                    ),
                    Decimal(0),
                )
                amount = (
                    order.quote_budget
                    - order.booked_quote
                    + max(Decimal(0), order.quote_budget * self.policy.fee_rate - fees)
                )
            elif order.command.side == "BUY":
                asset = order.command.quote_asset
                amount = amount * price * (Decimal(1) + self.policy.fee_rate)
            if (
                (order.command.side == "BUY" and (not price.is_finite() or price <= 0))
                or not amount.is_finite()
                or amount <= 0
                or (quote_buy and book is not None and cl_ord_id in book.holds)
            ):
                blocked = True
                self._add_unresolved(
                    state,
                    "ORDER_HOLD_UNRECONSTRUCTED",
                    {"cl_ord_id": cl_ord_id, "symbol": order.command.symbol},
                )
                continue
            state.holds[cl_ord_id] = Hold(asset, amount)
            if quote_buy and book_id != book_ledger.UNALLOCATED:
                book_ledger.reserve_book_hold(state, book_id, cl_ord_id, state.holds[cl_ord_id])
        # An adopted order has no strategy book, so the layer that reports a
        # spendable balance must show the same reservation.
        book_ledger.mirror_account_holds(state)
        if not blocked:
            self._resolve_unresolved(state, "ORDER_HOLD_UNRECONSTRUCTED")

    def _adopt_venue_order(
        self,
        state: AccountState,
        venue_orders: dict[str, Any],
        cl_ord_id: str,
    ) -> OrderAggregate | None:
        """Rebuild a lost order record from the venue's own evidence.

        Only orders inside our client-order namespace are adopted: the venue
        reports them, their fills are authoritative, and the account is
        dedicated to this system. Foreign client-order ids stay unknown and
        keep blocking new risk. The funds this order still locks are restored
        by ``_restore_order_holds`` once the snapshot has been applied.
        """
        venue_order = venue_orders.get(cl_ord_id)
        if venue_order is None:
            return None
        if cl_ord_id in state.orders:
            return state.orders[cl_ord_id]
        # The venue proved the order exists, so the intent is rebuilt from its
        # evidence. Book and price source stay empty on purpose: the strategy
        # attribution is unknown and must not be guessed.
        command = order_spec.adopted_venue_command(
            command_id=f"adopted:{cl_ord_id}",
            account_id=state.account_id,
            symbol=venue_order.symbol,
            base_asset=venue_order.base_asset,
            quote_asset=venue_order.quote_asset,
            side=venue_order.side,
            qty=venue_order.qty,
            price=venue_order.price,
            order_type=venue_order.order_type,
        )
        order = OrderAggregate(
            cl_ord_id=cl_ord_id,
            command=command,
            broker_order_id=venue_order.broker_order_id,
        )
        state.orders[cl_ord_id] = order
        # A recovered venue order has no strategy book evidence. It may still
        # fill; keep it explicit and blocking instead of guessing attribution.
        book_ledger.record_unattributed_order(
            state, cl_ord_id, "", "ADOPTED_VENUE_ORDER_WITHOUT_BOOK"
        )
        self._add_unresolved(
            state,
            "BOOK_ATTRIBUTION_UNKNOWN",
            {"cl_ord_id": cl_ord_id, "book_id": "", "source": "rest_alignment"},
            scope=cl_ord_id,
        )
        self._emit(
            state,
            "order.adopted",
            cl_ord_id,
            "",
            {
                "broker_order_id": venue_order.broker_order_id,
                "symbol": venue_order.symbol,
                "side": venue_order.side,
                "qty": str(venue_order.qty),
                "price": str(venue_order.price),
                "filled_qty": str(venue_order.filled_qty),
                "status": venue_order.status,
                "created_at_ms": venue_order.created_at_ms,
            },
            venue_order.created_at_ms or self.clock(),
            source="rest_alignment",
        )
        return order

    def _record_opening_balances(
        self,
        state: AccountState,
        snapshot: ReconcileSnapshot,
        now: int,
        computed: dict[str, Decimal],
    ) -> None:
        """Make the ledger self-consistent with the venue's opening balances.

        The first reconciliation of an empty ledger defines the opening state.
        Whatever the venue already held cannot be attributed to a fill, so it
        is booked as an explicit opening balance instead of being hidden.
        """
        for content in state.executions.values():
            if content.get("applied") is False:
                # This fill is not explained by the ledger yet, so the venue
                # balances about to become the opening state already include it.
                content["in_opening"] = True
        assets = set(computed) | set(snapshot.balances)
        unallocated = book_ledger.ensure_unallocated(state)
        for asset in sorted(assets):
            venue = snapshot.balances.get(asset, Decimal(0))
            delta = venue - computed.get(asset, Decimal(0))
            if delta == 0:
                state.balances.setdefault(asset, computed.get(asset, Decimal(0)))
                unallocated.balances.setdefault(asset, Decimal(0))
                continue
            state.ledger.append(
                {
                    "entry_id": f"opening:{asset}",
                    "execution_key": "",
                    "account_id": state.account_id,
                    "cl_ord_id": "",
                    "book_id": book_ledger.UNALLOCATED,
                    "asset": asset,
                    "delta": str(delta),
                    "kind": "opening_balance",
                    "occurred_at_ms": now,
                }
            )
            # Opening assets are never assigned to a strategy book implicitly;
            # they remain in the explicit unallocated partition.
            state.balances[asset] = computed.get(asset, Decimal(0)) + delta
            unallocated.balances[asset] = unallocated.balances.get(asset, Decimal(0)) + delta

    def _refresh_status(self, state: AccountState) -> None:
        checked = state.reconciliation.get("checked_at_ms")
        if checked is None:
            state.status = "RECOVERING"
            return
        reasons = self._reasons(state, self.clock())
        state.status = "BLOCKED" if reasons else "READY"

    def _emit(
        self,
        state: AccountState,
        event_type: str,
        cl_ord_id: str,
        trace_id: str,
        payload: dict[str, Any],
        occurred_at_ms: int,
        source: str = "api",
        notify: bool = True,
    ) -> None:
        event_id = f"{event_type}:{cl_ord_id}:{occurred_at_ms}:{len(state.events)}"
        event = {
            "event_id": event_id,
            "event_type": event_type,
            "schema_version": 1,
            "trace_id": trace_id,
            "account_id": state.account_id,
            "cl_ord_id": cl_ord_id,
            "occurred_at_ms": occurred_at_ms,
            "source": source,
            "payload": json_value(payload),
        }
        state.events.append(event)
        if notify:
            state.outbox.append({"event_id": event_id, "data": event, "delivered": False})

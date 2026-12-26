"""Demo-only strategy intents and their account-scoped read model."""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal
from functools import cache
from typing import TYPE_CHECKING

from . import books
from .models import (
    TERMINAL,
    AccountState,
    BookLedger,
    CommandReceipt,
    CommandRecord,
    Conflict,
    NotReady,
    TradingError,
)
from .risk import RiskRejected, _managed_mark
from .strategy_catalog import list_installed_strategies
from .strategy_performance import performance_view, settled_performance

if TYPE_CHECKING:
    from .risk import RiskPolicy
    from .service import TradingService

ACCOUNT = "binance_spot_demo"
ACTIVE = {"STARTING", "RUNNING", "BLOCKED"}
_TRANSITIONS = {
    "LOAD": {"NOT_LOADED"},
    "CONFIGURE": {"LOADED", "STOPPED"},
    "ALLOCATE": {"LOADED", "STOPPED"},
    "START": {"LOADED", "STOPPED"},
    "STOP": ACTIVE,
}


@cache
def catalog() -> dict[str, dict]:
    enabled = {"ema_cross_btc", "rsi_grid", "dca_btc"}
    return {
        item["strategy_id"]: item
        for item in list_installed_strategies()
        if item["strategy_id"] in enabled
        and item["module_path"] == "trader.strategies." + item["strategy_id"]
    }


def pending(state: AccountState, strategy_id: str) -> str | None:
    return next(
        (
            record.command_id
            for record in state.commands.values()
            if record.kind == "STRATEGY"
            and record.status == "QUEUED"
            and record.request["strategy_id"] == strategy_id
        ),
        None,
    )


def managed_active(state: AccountState) -> bool:
    return any(
        row["status"] in ACTIVE for row in state.control.get("managed_strategies", {}).values()
    ) or any(
        record.kind == "STRATEGY"
        and record.status == "QUEUED"
        and record.request["action"] == "START"
        for record in state.commands.values()
    )


def mark_price(state: AccountState, now: int, policy: RiskPolicy) -> Decimal | None:
    try:
        return _managed_mark(state, now, policy.max_mark_age_ms)
    except RiskRejected:
        return None


def _unmanaged_orders_pending(state: AccountState) -> bool:
    deployments = {
        row["book_id"]: row["deployment_id"]
        for name, row in state.control.get("managed_strategies", {}).items()
        if name in catalog()
        and row.get("deployment_id")
        and row.get("book_id") == books.book_id_for(name)
    }
    managed = {
        order.cl_ord_id: order.command.book_id
        for order in state.orders.values()
        if order.command.book_id in deployments
        and order.command.deployment_id == deployments[order.command.book_id]
    }
    return (
        any(
            order.status not in TERMINAL and order.cl_ord_id not in managed
            for order in state.orders.values()
        )
        or any(
            record.kind == "PLACE"
            and record.status in {"QUEUED", "SENDING", "UNKNOWN"}
            and record.cl_ord_id not in managed
            for record in state.commands.values()
        )
        or any(order_id not in managed for order_id in state.holds)
        or any(
            managed.get(order_id) != book_id
            for book_id, book in state.books.items()
            for order_id in book.holds
        )
    )


def _positive(value: str, precision: int) -> None:
    if (
        not isinstance(value, str)
        or not re.fullmatch(rf"[0-9]{{1,10}}(?:\.[0-9]{{1,{precision}}})?", value)
        or Decimal(value) <= 0
    ):
        raise TradingError("INVALID_STRATEGY_SIZE")


def validate_intent(state: AccountState, data: dict, now: int, *, consuming: bool = False) -> None:
    runtime = state.control.get("runtime") or {}
    strategy_id = data["strategy_id"]
    action = data["action"]
    if state.account_id != ACCOUNT or data["account_id"] != ACCOUNT:
        raise TradingError("EXECUTION_ACCOUNT_MISMATCH")
    row = state.control.get("managed_strategies", {}).get(strategy_id, {})
    if data["expected_revision"] != row.get("revision", 0):
        raise Conflict("STRATEGY_REVISION_CHANGED")
    if consuming and action == "STOP":
        target = data.get("target_deployment_id")
        if not target or target != row.get("deployment_id"):
            raise Conflict("STRATEGY_DEPLOYMENT_CHANGED")
        if row.get("status") not in ACTIVE:
            raise Conflict("STRATEGY_INVALID_TRANSITION")
        return
    if (
        runtime.get("execution_environment") != "demo"
        or runtime.get("deployment_role") != "DEMO"
        or runtime.get("strategy")
        or not runtime.get("strategy_manager")
        or not runtime.get("owner")
        or runtime["owner"] != data["owner"]
        or not runtime.get("token")
        or str(runtime["token"]) != data["lease_token"]
        or not 0 <= now - runtime["observed_at_ms"] <= 30_000
    ):
        raise NotReady("STRATEGY_EXECUTION_NOT_CURRENT")
    if strategy_id not in catalog() or action not in _TRANSITIONS:
        raise TradingError("STRATEGY_NOT_ALLOWED")
    if row.get("status", "NOT_LOADED") not in _TRANSITIONS[action]:
        raise Conflict("STRATEGY_INVALID_TRANSITION")
    if data["code_hash"] != catalog()[strategy_id]["code_hash"]:
        raise Conflict("STRATEGY_CODE_CHANGED")
    if action == "STOP":
        if not row.get("deployment_id"):
            raise Conflict("STRATEGY_DEPLOYMENT_CHANGED")
        return
    if runtime.get("ready") is not True or runtime.get("reasons"):
        raise NotReady("STRATEGY_RUNTIME_BLOCKED")
    book_id = books.book_id_for(strategy_id)
    if any(
        order.command.book_id == book_id and order.status not in TERMINAL
        for order in state.orders.values()
    ) or (book_id in state.books and state.books[book_id].holds):
        raise Conflict("STRATEGY_BOOK_HAS_OPEN_ORDERS")
    if action in {"LOAD", "CONFIGURE"}:
        _positive(data.get("order_qty"), 5)
        _positive(data.get("max_exposure_usdt"), 2)
    if action == "ALLOCATE":
        _positive(data.get("amount_usdt"), 2)
    if action == "START":
        if row["code_hash"] != data["code_hash"]:
            raise Conflict("STRATEGY_RECONFIGURE_REQUIRED")
        if _unmanaged_orders_pending(state):
            raise Conflict("STRATEGY_UNMANAGED_ORDERS_PENDING")


async def enqueue(service: TradingService, data: dict, *, actor: str) -> CommandReceipt:
    if not service.defer_send or not actor or data["account_id"] != ACCOUNT:
        raise TradingError("STRATEGY_CONTROL_REQUIRED")
    digest = hashlib.sha256(json.dumps([actor, data], sort_keys=True).encode()).hexdigest()
    command_id = data["command_id"]
    token = data["lease_token"]
    if not re.fullmatch(r"[1-9][0-9]{0,18}", token) or int(token) > 2**63 - 1:
        raise NotReady("STRATEGY_EXECUTION_NOT_CURRENT")
    async with service.store.transaction(ACCOUNT, lease=(data["owner"], int(token))) as state:
        previous = state.commands.get(command_id)
        if previous:
            if previous.kind != "STRATEGY" or previous.payload_hash != digest:
                raise Conflict("COMMAND_ID_REUSED_WITH_DIFFERENT_PARAMETERS")
            return service._receipt(state, previous)
        now = service.clock()
        validate_intent(state, data, now)
        if pending(state, data["strategy_id"]):
            raise Conflict("STRATEGY_COMMAND_PENDING")
        if data["action"] != "STOP" and service._reasons(state, now):
            raise NotReady("STRATEGY_ACCOUNT_BLOCKED")
        intent = {
            **data,
            "requested_at_ms": now,
            "manager_id": state.control["runtime"]["strategy_manager"],
        }
        if data["action"] == "STOP":
            target = state.control["managed_strategies"][data["strategy_id"]]
            intent["target_deployment_id"] = target["deployment_id"]
        record = CommandRecord(
            command_id=command_id,
            cl_ord_id="",
            kind="STRATEGY",
            payload_hash=digest,
            actor=actor,
            request=intent,
        )
        state.commands[command_id] = record
        service._emit(
            state, "strategy.queued", "", command_id, {**intent, "actor": actor}, now, notify=False
        )
        return service._receipt(state, record)


def strategy_view(state: AccountState, now: int, policy: RiskPolicy) -> dict:
    runtime = state.control["runtime"]
    mark = mark_price(state, now, policy)
    items = []
    for strategy_id, entry in catalog().items():
        row = state.control.get("managed_strategies", {}).get(strategy_id, {})
        book_id = books.book_id_for(strategy_id)
        book = state.books.get(book_id, BookLedger(book_id))
        position = book.balances.get("BTC", Decimal(0))
        deployment = row.get("deployment_id")
        orders = {
            order.cl_ord_id
            for order in state.orders.values()
            if deployment
            and order.command.deployment_id == deployment
            and order.command.book_id == book_id
        }
        fills = {
            key
            for key, item in state.executions.items()
            if item["cl_ord_id"] in orders and item.get("applied", True) is True
        }
        performance = row.get("performance")
        if performance and fills and row.get("stopped_at_ms") is not None:
            entries = [
                entry
                for entry in state.ledger
                if entry.get("book_id") == book_id
                and entry.get("cl_ord_id") in orders
                and entry.get("execution_key") in fills
            ]
            performance = settled_performance(
                performance, at_ms=row["stopped_at_ms"], entries=entries
            )
        error = row.get("last_error")
        if not error and mark is None and row.get("status") in {"STARTING", "RUNNING"}:
            error = "STRATEGY_MARK_UNAVAILABLE"
        items.append(
            {
                **{key: entry[key] for key in ("strategy_id", "name", "version", "code_hash")},
                "status": row.get("status", "NOT_LOADED"),
                "revision": row.get("revision", 0),
                "book_id": book_id,
                "deployment_id": deployment,
                "order_qty": row.get("order_qty"),
                "max_exposure_usdt": row.get("max_exposure_usdt"),
                "available_usdt": str(books.book_available(book, "USDT")),
                "position_btc": str(position),
                "exposure_usdt": str(position * mark) if mark else None,
                "started_at_ms": row.get("started_at_ms"),
                "stopped_at_ms": row.get("stopped_at_ms"),
                "warmup_state": row.get("warmup_state"),
                "warmup_remaining": row.get("warmup_remaining"),
                "last_bar_ms": row.get("last_bar_ms"),
                "bars": row.get("bars", 0),
                "signals": row.get("signals", 0),
                "orders": len(orders),
                "fills": len(fills),
                "last_signal": row.get("last_signal"),
                "last_error": error,
                "pending_command_id": pending(state, strategy_id),
                "performance": performance_view(performance),
            }
        )
    return {
        "account_id": state.account_id,
        "owner": runtime["owner"],
        "lease_token": str(runtime["token"]),
        "observed_at_ms": runtime["observed_at_ms"],
        "items": items,
        "unallocated_usdt": str(books.book_available(state.books[books.UNALLOCATED], "USDT")),
        "mark_price": str(mark) if mark else None,
    }

"""Pure spot admission rules; called inside the account's storage transaction."""

import json
import os
import re
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal, DecimalException, Inexact, InvalidOperation, localcontext
from typing import Mapping

from trader.trading import books as book_ledger
from trader.trading.models import (
    SETTLEMENT_QUOTE,
    TERMINAL,
    AccountState,
    BookLedger,
    Hold,
    NotReady,
    PlaceOrderCommand,
    TradingError,
)
from trader.trading.order_spec import validate_order_command


class RiskRejected(TradingError):
    pass


@dataclass(frozen=True)
class RiskPolicy:
    max_reconciliation_age_ms: int = 60_000
    max_mark_age_ms: int = 60_000
    fee_rate: Decimal = Decimal("0.001")
    max_gross_notional: Decimal | None = None
    max_symbol_notional: Decimal | None = None

    def __post_init__(self):
        if not self.fee_rate.is_finite() or self.fee_rate < 0:
            raise ValueError("Invalid fee rate")
        if self.max_reconciliation_age_ms <= 0 or self.max_mark_age_ms <= 0:
            raise ValueError("Freshness bounds must be positive")
        for limit in (self.max_gross_notional, self.max_symbol_notional):
            if limit is not None and (not limit.is_finite() or limit < 0):
                raise ValueError("Invalid notional limit")


def available_balance(state: AccountState, asset: str) -> Decimal:
    """Total inventory less each order hold once; never subtract exchange free again."""
    total = state.balances.get(asset, Decimal(0))
    external = state.external_locked.get(asset, Decimal(0))
    holds = [h.amount for h in state.holds.values() if h.asset == asset]
    if any(not x.is_finite() or x < 0 for x in [total, external, *holds]):
        raise RiskRejected("INVALID_ACCOUNT_AMOUNTS")
    return total - external - sum(holds, Decimal(0))


def risk_policy_from_env(environ: Mapping[str, str] | None = None) -> RiskPolicy:
    """The verifiable configuration path into the new stack's admission rules.

    ``QTS_RISK_POLICY_JSON`` accepts only the explicit ``RiskPolicy`` fields;
    unknown keys are refused by the shared pure core instead of being ignored.
    The old ``RiskService`` persistence remains a legacy configuration API and
    is never a second admission decision.
    """
    env = os.environ if environ is None else environ
    raw = str(env.get("QTS_RISK_POLICY_JSON", "") or "").strip()
    try:
        config = json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        raise ValueError(f"QTS_RISK_POLICY_JSON is not valid JSON: {exc}") from exc
    if not isinstance(config, dict):
        raise ValueError("QTS_RISK_POLICY_JSON must be an object")
    try:
        fee_rate = Decimal(str(env.get("QTS_FEE_RATE", "0.001")))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("QTS_FEE_RATE must be a decimal") from None
    from trader.trading.core import policy_from_config

    return policy_from_config(config, fee_rate)


def _managed_amount(value: object, code: str = "MANAGED_STRATEGY_CONFIG_INVALID") -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", value):
        raise RiskRejected(code)
    amount = Decimal(value)
    if amount <= 0:
        raise RiskRejected(code)
    return amount


def managed_sell_quantity(book: BookLedger, configured: Decimal) -> Decimal:
    available = book_ledger.book_available(book, "BTC")
    quantity = min(available, configured).quantize(Decimal("0.00001"), rounding=ROUND_DOWN)
    if quantity <= 0:
        raise RiskRejected("BOOK_INSUFFICIENT_AVAILABLE_BALANCE")
    return quantity


def _managed_strategy_limit(state: AccountState, command: PlaceOrderCommand) -> Decimal | None:
    """Only a declared book opts into the additional Demo admission rules."""
    registry = state.control.get("managed_strategies", {})
    if not isinstance(registry, dict):
        raise RiskRejected("MANAGED_STRATEGY_CONFIG_INVALID")
    if not registry:
        return None
    matches = []
    for strategy_id, row in registry.items():
        if not isinstance(row, dict) or not book_ledger.is_strategy_book(row.get("book_id")):
            raise RiskRejected("MANAGED_STRATEGY_CONFIG_INVALID")
        if row["book_id"] == command.book_id:
            matches.append((strategy_id, row))
    if not matches:
        return None
    if len(matches) != 1:
        raise RiskRejected("MANAGED_STRATEGY_CONFIG_INVALID")
    strategy_id, row = matches[0]
    deployment = row.get("deployment_id")
    identities = (strategy_id, deployment, row.get("owner"), row.get("manager_id"))
    if (
        any(not isinstance(key, str) or not key or key != key.strip() for key in identities)
        or row.get("strategy_id", strategy_id) != strategy_id
        or sum(item.get("deployment_id") == deployment for item in registry.values()) != 1
    ):
        raise RiskRejected("MANAGED_STRATEGY_CONFIG_INVALID")
    if row.get("status") != "RUNNING":
        raise RiskRejected("MANAGED_STRATEGY_NOT_RUNNING")
    runtime = state.control.get("runtime")
    if (
        state.account_id != "binance_spot_demo"
        or not isinstance(runtime, dict)
        or runtime.get("execution_environment") != "demo"
        or runtime.get("deployment_role") != "DEMO"
        or runtime.get("owner") != row["owner"]
        or runtime.get("strategy_manager") != row["manager_id"]
        or type(runtime.get("token")) is not int
        or runtime["token"] <= 0
        or row.get("lease_token") != str(runtime["token"])
    ):
        raise RiskRejected("MANAGED_STRATEGY_RUNTIME_MISMATCH")
    quantity = _managed_amount(row.get("order_qty"))
    if command.side == "SELL":
        book = state.books.get(command.book_id)
        if book is None:
            raise RiskRejected("BOOK_NOT_FOUND")
        quantity = managed_sell_quantity(book, quantity)
    if (
        command.deployment_id != deployment
        or (command.symbol, command.base_asset, command.quote_asset) != ("BTCUSDT", "BTC", "USDT")
        or command.order_type != "MARKET"
        or command.settlement != SETTLEMENT_QUOTE
        or not isinstance(command.price, Decimal)
        or not isinstance(command.qty, Decimal)
        or command.qty != quantity
    ):
        raise RiskRejected("MANAGED_STRATEGY_ORDER_MISMATCH")
    for record in state.commands.values():
        if record.kind != "STRATEGY" or record.status != "QUEUED":
            continue
        if not isinstance(record.request, dict):
            raise RiskRejected("MANAGED_STRATEGY_CONFIG_INVALID")
        if record.request.get("action") != "STOP":
            continue
        target = record.request.get("strategy_id")
        if not isinstance(target, str) or not target or target != target.strip():
            raise RiskRejected("MANAGED_STRATEGY_CONFIG_INVALID")
        if target == strategy_id:
            raise RiskRejected("MANAGED_STRATEGY_STOP_PENDING")
    return _managed_amount(row.get("max_exposure_usdt"))


def _managed_mark(state: AccountState, now_ms: int, max_age_ms: int) -> Decimal:
    marks = state.reconciliation.get("marks")
    mark = marks.get("BTCUSDT") if isinstance(marks, dict) else None
    at_ms = mark.get("at_ms") if isinstance(mark, dict) else None
    if type(at_ms) is not int or at_ms < 0 or not 0 <= now_ms - at_ms <= max_age_ms:
        raise RiskRejected("MANAGED_STRATEGY_MARK_INVALID")
    price = mark.get("price")
    if isinstance(price, Decimal) or type(price) is int:
        amount = Decimal(price)
        if not amount.is_finite() or amount <= 0:
            raise RiskRejected("MANAGED_STRATEGY_MARK_INVALID")
        return amount
    return _managed_amount(price, "MANAGED_STRATEGY_MARK_INVALID")


def _check_managed_exposure(
    state: AccountState, book: BookLedger, command: PlaceOrderCommand, mark: Decimal, limit: Decimal
) -> None:
    """Value BTC plus unspent quote, counting a queued order only once on re-admission."""
    inventory = book.balances.get("BTC", Decimal(0))
    if not isinstance(inventory, Decimal) or not inventory.is_finite() or inventory < 0:
        raise RiskRejected("MANAGED_STRATEGY_EXPOSURE_INVALID")
    try:
        with localcontext() as context:
            context.traps[Inexact] = True
            exposure = inventory * mark + command.qty * command.price
            for order in state.orders.values():
                prior = order.command
                if prior.book_id != command.book_id or prior.side != "BUY":
                    continue
                held = order.cl_ord_id in state.holds or order.cl_ord_id in book.holds
                if not held and (order.status in TERMINAL or prior == command):
                    continue
                if (
                    not order.is_quote_settled_market_buy()
                    or prior.quote_asset != "USDT"
                    or not isinstance(order.booked_quote, Decimal)
                    or not order.booked_quote.is_finite()
                ):
                    raise RiskRejected("MANAGED_STRATEGY_EXPOSURE_INVALID")
                budget = order.quote_budget
                if not budget.is_finite() or budget <= 0 or not 0 <= order.booked_quote <= budget:
                    raise RiskRejected("MANAGED_STRATEGY_EXPOSURE_INVALID")
                exposure += budget - order.booked_quote
    except DecimalException:
        raise RiskRejected("MANAGED_STRATEGY_EXPOSURE_INVALID") from None
    if exposure > limit:
        raise RiskRejected("MANAGED_STRATEGY_EXPOSURE_LIMIT")


class SpotRiskEngine:
    def __init__(self, policy: RiskPolicy | None = None):
        self.policy = policy or RiskPolicy()

    def evaluate(self, state: AccountState, command: PlaceOrderCommand, now_ms: int) -> Hold:
        if state.account_id != command.account_id:
            raise RiskRejected("ACCOUNT_MISMATCH")
        if state.control.get("new_risk_blocked"):
            raise NotReady("NEW_RISK_BLOCKED")
        checked = state.reconciliation.get("checked_at_ms")
        if state.status != "READY" or checked is None:
            raise NotReady("ACCOUNT_NOT_RECONCILED")
        if not 0 <= now_ms - int(checked) <= self.policy.max_reconciliation_age_ms:
            raise NotReady("ACCOUNT_SNAPSHOT_STALE")
        if state.reconciliation.get("stream_healthy", True) is not True:
            raise NotReady("PRIVATE_STREAM_UNHEALTHY")
        if state.reconciliation.get("unresolved", []):
            raise NotReady("UNRESOLVED_ACCOUNT_DIFFERENCES")
        book_reasons = book_ledger.book_reasons(state)
        if book_reasons:
            # An unattributed fact or an inconsistent book partition blocks new
            # risk even before the evidence is persisted by a write transaction.
            raise NotReady(book_reasons[0])
        if state.control.get("new_risk_blocked"):
            raise NotReady("NEW_RISK_BLOCKED")
        try:
            validate_order_command(command)
        except TradingError as exc:
            raise RiskRejected(str(exc)) from None
        managed_limit = _managed_strategy_limit(state, command)
        if (state.control.get("runtime") or {}).get("strategy_manager") and (
            command.symbol,
            command.base_asset,
            command.quote_asset,
        ) != ("BTCUSDT", "BTC", "USDT"):
            raise RiskRejected("SYMBOL_NOT_IN_STRATEGY_SCOPE")
        if (
            not command.qty.is_finite()
            or not command.price.is_finite()
            or command.qty <= 0
            or command.price <= 0
        ):
            raise RiskRejected("INVALID_ORDER_AMOUNTS")
        book = self._book_for_command(state, command)
        if managed_limit is not None and command.side == "BUY":
            mark = _managed_mark(state, now_ms, self.policy.max_mark_age_ms)
            _check_managed_exposure(state, book, command, mark, managed_limit)
        amount = command.qty
        asset = command.base_asset
        if command.side == "BUY":
            asset = command.quote_asset
            amount = command.qty * command.price * (Decimal(1) + self.policy.fee_rate)
        if available_balance(state, asset) < amount:
            raise RiskRejected("INSUFFICIENT_AVAILABLE_BALANCE")
        try:
            book_available = book_ledger.book_available(book, asset)
        except TradingError as exc:
            raise NotReady("BOOK_LEDGER_INCONSISTENT") from exc
        if book_available < amount:
            raise RiskRejected("BOOK_INSUFFICIENT_AVAILABLE_BALANCE")
        if command.side == "BUY":
            self._check_valuation(state, command, now_ms)
            self._check_exposure(state, command, now_ms)
        return Hold(asset, amount)

    def _book_for_command(self, state: AccountState, command: PlaceOrderCommand):
        """Book existence and same-book opposite in-flight conflict come first."""
        book = state.books.get(command.book_id)
        if book is None:
            raise RiskRejected("BOOK_NOT_FOUND")
        for order in state.orders.values():
            if order.command.book_id != command.book_id:
                continue
            if order.command.symbol != command.symbol or order.command.side == command.side:
                continue
            # Any non-terminal order is still in flight, even when its base
            # request is fully covered: a quote-settled MARKET BUY may still
            # spend the rest of its quote budget. A terminal order only stays
            # active while a reservation remains.
            active = (
                order.status not in TERMINAL
                or order.cl_ord_id in state.holds
                or order.cl_ord_id in book.holds
            )
            if active:
                raise RiskRejected("BOOK_OPPOSITE_ORDER_IN_FLIGHT")
        return book

    def _check_valuation(self, state: AccountState, command: PlaceOrderCommand, now_ms: int):
        if not valuation_complete(state, now_ms, self.policy.max_mark_age_ms):
            raise NotReady("VALUATION_STALE_OR_MISSING")
        marks = state.reconciliation.get("marks", {})
        symbols = {symbol for symbol, qty in state.positions.items() if qty != 0}
        for order in state.orders.values():
            if state.balances.get(order.command.base_asset, Decimal(0)) != 0:
                symbols.add(order.command.symbol)
        for symbol in symbols:
            mark = marks.get(symbol)
            if mark is None or not 0 <= now_ms - int(mark["at_ms"]) <= self.policy.max_mark_age_ms:
                raise NotReady("VALUATION_STALE_OR_MISSING")
            price = Decimal(str(mark["price"]))
            if not price.is_finite() or price <= 0:
                raise NotReady("INVALID_VALUATION")

    def _check_exposure(self, state: AccountState, command: PlaceOrderCommand, now_ms: int):
        if self.policy.max_gross_notional is None and self.policy.max_symbol_notional is None:
            return
        instruments = {o.command.symbol: o.command for o in state.orders.values()}
        instruments[command.symbol] = command
        marks = state.reconciliation.get("marks", {})
        exposure: dict[str, Decimal] = {}
        represented_assets = {command.quote_asset}
        for symbol, instrument in instruments.items():
            if instrument.quote_asset != command.quote_asset:
                raise RiskRejected("UNSUPPORTED_CROSS_QUOTE_VALUATION")
            represented_assets.add(instrument.base_asset)
            quantity = state.balances.get(instrument.base_asset, Decimal(0))
            if quantity:
                mark = marks.get(symbol)
                if (
                    mark is None
                    or not 0 <= now_ms - int(mark["at_ms"]) <= self.policy.max_mark_age_ms
                ):
                    raise NotReady("VALUATION_STALE_OR_MISSING")
                price = Decimal(str(mark["price"]))
                if not price.is_finite() or price <= 0:
                    raise NotReady("INVALID_VALUATION")
                exposure[symbol] = quantity * price
        if any(
            qty != 0 and asset not in represented_assets for asset, qty in state.balances.items()
        ):
            raise NotReady("UNVALUED_ASSET")
        try:
            with localcontext() as context:
                context.traps[Inexact] = True
                for order_id, order in state.orders.items():
                    prior = order.command
                    if prior.side != "BUY":
                        continue
                    if order.is_quote_settled_market_buy():
                        book = state.books.get(book_ledger.execution_book_id(state, order))
                        held = order_id in state.holds or (
                            book is not None and order_id in book.holds
                        )
                        if not held and (order.status in TERMINAL or prior == command):
                            continue
                        budget = order.quote_budget
                        spent = order.booked_quote
                        if (
                            not budget.is_finite()
                            or budget <= 0
                            or not isinstance(spent, Decimal)
                            or not spent.is_finite()
                            or not 0 <= spent <= budget
                        ):
                            raise RiskRejected("INVALID_ACCOUNT_AMOUNTS")
                        pending = budget - spent
                    elif order_id in state.holds:
                        pending = order.remaining_qty * prior.price
                    else:
                        continue
                    exposure[prior.symbol] = exposure.get(prior.symbol, Decimal(0)) + pending
                exposure[command.symbol] = (
                    exposure.get(command.symbol, Decimal(0)) + command.qty * command.price
                )
        except DecimalException:
            raise RiskRejected("INVALID_ACCOUNT_AMOUNTS") from None
        if (
            self.policy.max_symbol_notional is not None
            and exposure[command.symbol] > self.policy.max_symbol_notional
        ):
            raise RiskRejected("SYMBOL_EXPOSURE_LIMIT")
        if (
            self.policy.max_gross_notional is not None
            and sum(exposure.values(), Decimal(0)) > self.policy.max_gross_notional
        ):
            raise RiskRejected("GROSS_EXPOSURE_LIMIT")


def evaluate(state: AccountState, command: PlaceOrderCommand, now_ms: int) -> Hold:
    return SpotRiskEngine().evaluate(state, command, now_ms)


def valuation_complete(state: AccountState, now_ms: int, max_age_ms: int) -> bool:
    """Every nonzero asset requires a finite, fresh USDT conversion mark."""
    marks = state.reconciliation.get("marks", {})
    symbols = {symbol for symbol, qty in state.positions.items() if qty != 0}
    symbols.update(
        asset + "USDT" for asset, qty in state.balances.items() if asset != "USDT" and qty != 0
    )
    try:
        for symbol in symbols:
            mark = marks.get(symbol)
            if mark is None or not 0 <= now_ms - int(mark["at_ms"]) <= max_age_ms:
                return False
            price = Decimal(str(mark["price"]))
            if not price.is_finite() or price <= 0:
                return False
    except (DecimalException, KeyError, TypeError, ValueError, OverflowError):
        return False
    return all(amount.is_finite() for amount in state.balances.values())

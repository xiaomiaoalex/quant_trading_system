"""Single-owner strategy scheduling for the opt-in Spot Demo execution worker."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from decimal import Decimal
from uuid import uuid4

from trader.core.application.strategy_protocol import MarketData
from trader.trading import books, core
from trader.trading.models import AccountState, BookLedger, CommandRecord, NotReady, TradingError
from trader.trading.research import load_plugin
from trader.trading.risk import RiskRejected
from trader.trading.runtime import TradingRuntime
from trader.trading.strategy import UnifiedStrategyRunner
from trader.trading.strategy_management import (
    ACCOUNT,
    catalog,
    mark_price,
    pending,
    validate_intent,
)
from trader.trading.strategy_performance import update_performance

logger = logging.getLogger(__name__)
MINUTE = 60_000


class DemoStrategyManager:
    def __init__(
        self, runtime: TradingRuntime, history: Callable[[int], Awaitable[list[MarketData]]]
    ):
        if (
            runtime.execution_environment != "demo"
            or runtime.deployment_role != "DEMO"
            or runtime.account_id != ACCOUNT
            or runtime.strategy_runner is not None
            or runtime.allowed_symbols is None
            or not runtime.symbol_allowed("BTCUSDT")
            or runtime.strategy_manager_id
        ):
            raise ValueError("DEMO_STRATEGY_MANAGER_UNSAFE_TOPOLOGY")
        self.runtime = runtime
        self.history = history
        self.instance = uuid4().hex
        runtime.strategy_manager_id = self.instance
        self.runners: dict[str, UnifiedStrategyRunner] = {}
        self.lock = asyncio.Lock()

    def _transaction(self):
        token = self.runtime.lease_token
        if token is None:
            raise NotReady("EXECUTION_INSTANCE_CONFLICT")
        return self.runtime.store.transaction(ACCOUNT, lease=(self.runtime.owner, token))

    async def _runner(self, name: str, qty: str, deployment: str) -> UnifiedStrategyRunner:
        config = (
            {"base_order_size": qty, "dip_multiplier": "1"}
            if name == "dca_btc"
            else {"order_size": qty}
        )
        plugin = load_plugin(catalog()[name]["module_path"], config)
        await plugin.initialize(config)
        if plugin.strategy_id != name or not plugin.validate().is_valid:
            raise TradingError("STRATEGY_PLUGIN_CONFIGURATION_INVALID")
        return UnifiedStrategyRunner(
            self.runtime,
            deployment_id=deployment,
            plugin=plugin,
            instruments={"BTCUSDT": ("BTC", "USDT")},
            strategy_id=name,
        )

    def _apply(
        self,
        state: AccountState,
        record: CommandRecord,
        now: int,
        runner: UnifiedStrategyRunner | None,
    ) -> None:
        service = self.runtime.service
        data = record.request
        validate_intent(state, data, now, consuming=True)
        action = data["action"]
        name = data["strategy_id"]
        if action != "STOP":
            if (
                data["manager_id"] != self.instance
                or not 0 <= now - data["requested_at_ms"] <= 30_000
            ):
                raise NotReady("STRATEGY_INTENT_EXPIRED")
            if (
                not self.runtime.strategy_start_allowed
                or service._reasons(state, now)
                or self.runtime._dr_reasons()
            ):
                raise NotReady("STRATEGY_ACCOUNT_BLOCKED")
        managed = state.control.setdefault("managed_strategies", {})
        book_id = books.book_id_for(name)
        row = managed.get(name, {})
        if action in {"LOAD", "CONFIGURE"}:
            if not runner:
                raise TradingError("STRATEGY_PLUGIN_CONFIGURATION_INVALID")
            state.books.setdefault(book_id, BookLedger(book_id))
            row.update(
                status="LOADED",
                book_id=book_id,
                code_hash=data["code_hash"],
                order_qty=data["order_qty"],
                max_exposure_usdt=data["max_exposure_usdt"],
            )
        elif action == "ALLOCATE":
            core.allocate_to_book(state, book_id, "USDT", Decimal(data["amount_usdt"]))
            service._emit(
                state,
                "book.allocated",
                "",
                record.command_id,
                {
                    "book_id": book_id,
                    "actor": record.actor,
                    "asset": "USDT",
                    "amount": data["amount_usdt"],
                    "reason": "STRATEGY_ALLOCATION",
                },
                now,
                notify=False,
            )
        elif action == "START":
            book = state.books[book_id]
            mark = mark_price(state, now, self.runtime.policy)
            if mark is None or not runner:
                raise NotReady("STRATEGY_MARK_UNAVAILABLE")
            if any(
                asset not in {"BTC", "USDT"} and value for asset, value in book.balances.items()
            ):
                raise TradingError("STRATEGY_BOOK_ASSET_UNSUPPORTED")
            qty = Decimal(row["order_qty"])
            notional = qty * mark
            if notional > Decimal(row["max_exposure_usdt"]):
                raise TradingError("STRATEGY_SIZE_ABOVE_LIMIT")
            if books.book_available(book, "BTC") < qty and books.book_available(
                book, "USDT"
            ) < notional * (1 + self.runtime.policy.fee_rate):
                raise TradingError("STRATEGY_BOOK_INSUFFICIENT")
            row.update(
                status="STARTING",
                deployment_id=runner.deployment_id,
                started_at_ms=now,
                stopped_at_ms=None,
                owner=data["owner"],
                lease_token=data["lease_token"],
                manager_id=self.instance,
                performance=None,
                bars=0,
                signals=0,
                last_bar_ms=None,
                last_signal=None,
                last_error=None,
                warmup_state=runner.warmup_state.value,
                warmup_remaining=runner.warmup_remaining,
            )
        elif action == "STOP":
            row.update(status="STOPPED", stopped_at_ms=now)
        row["revision"] = data["expected_revision"] + 1
        managed[name] = row

    async def _consume(self, record: CommandRecord, rows: dict) -> None:
        data = record.request
        name = data["strategy_id"]
        action = data["action"]
        runner = None
        failure = None
        if action in {"LOAD", "CONFIGURE", "START"}:
            try:
                qty = data["order_qty"] if action != "START" else rows[name]["order_qty"]
                deployment = "demo-" + hashlib.sha256(record.command_id.encode()).hexdigest()[:24]
                runner = await self._runner(name, qty, deployment)
            except (KeyError, ValueError, TypeError, ArithmeticError):
                failure = "STRATEGY_PLUGIN_CONFIGURATION_INVALID"
        async with self._transaction() as state:
            current = state.commands[record.command_id]
            if current.status != "QUEUED":
                return
            published = state.control.get("runtime") or {}
            if (
                published.get("strategy_manager") != self.instance
                or published.get("owner") != self.runtime.owner
                or published.get("token") != self.runtime.lease_token
                or published.get("execution_environment") != "demo"
                or published.get("deployment_role") != "DEMO"
                or published.get("strategy")
            ):
                raise NotReady("STRATEGY_MANAGER_REPLACED")
            now = self.runtime.clock()
            try:
                if failure:
                    raise TradingError(failure)
                self._apply(state, current, now, runner)
            except TradingError as exc:
                current.status, current.error = "FAILED", str(exc)
            else:
                current.status = "CONFIRMED"
            core.assert_book_conservation(state)
            self.runtime.service._emit(
                state,
                "strategy." + current.status.lower(),
                "",
                current.command_id,
                {
                    "actor": current.actor,
                    "strategy_id": name,
                    "action": action,
                    "error": current.error,
                },
                now,
                notify=False,
            )
        if current.status == "CONFIRMED" and action == "START":
            self.runners[name] = runner
        elif runner:
            await runner.plugin.shutdown()
        if current.status == "CONFIRMED" and action == "STOP":
            old = self.runners.get(name)
            if old and old.deployment_id == current.request["target_deployment_id"]:
                self.runners.pop(name)
                await old.plugin.shutdown()

    async def _block(self, name: str, deployment: str, reason: str) -> None:
        async with self._transaction() as state:
            row = state.control["managed_strategies"][name]
            if row["deployment_id"] != deployment or row["status"] not in {"STARTING", "RUNNING"}:
                return
            row.update(status="BLOCKED", last_error=reason)
            if row["warmup_state"] != "WARM":
                row["warmup_state"] = "BLOCKED"
            self.runtime.service._emit(
                state,
                "strategy.blocked",
                "",
                deployment,
                {"strategy_id": name, "reason": reason},
                self.runtime.clock(),
                notify=False,
            )

    async def _advance(self, name: str, row: dict) -> None:
        runtime = self.runtime
        deployment = row["deployment_id"]
        runner = self.runners.get(name)
        if (
            not runner
            or runner.deployment_id != deployment
            or row["manager_id"] != self.instance
            or row["lease_token"] != str(runtime.lease_token)
            or row["owner"] != runtime.owner
        ):
            await self._block(name, deployment, "STRATEGY_RESTART_REQUIRED")
            return
        if not runtime.strategy_start_allowed:
            return
        now = runtime.clock()
        if row["last_bar_ms"] is not None and now < row["last_bar_ms"] + MINUTE:
            return
        await runtime.require_trading_ready()
        warming = row["status"] == "STARTING"
        required = max(1, runner.warmup_events) if warming else 1
        window = await asyncio.wait_for(self.history(required), timeout=10)
        expected = runtime.clock() // MINUTE * MINUTE
        if now // MINUTE * MINUTE != expected:
            return
        if not warming and expected != row["last_bar_ms"] + MINUTE:
            raise TradingError("STRATEGY_BAR_GAP")
        if not warming and window and window[-1].available_at_ms == row["last_bar_ms"]:
            return
        if len(window) != required or any(
            bar.symbol != "BTCUSDT"
            or bar.kline_interval != "1m"
            or bar.available_at_ms != expected - (required - index - 1) * MINUTE
            for index, bar in enumerate(window)
        ):
            raise TradingError("STRATEGY_BAR_GAP")
        bar = window[-1]
        await runtime.require_ownership(ACCOUNT)
        await runtime.require_trading_ready()
        state = await runtime.store.read(ACCOUNT)
        current = state.control["managed_strategies"][name]
        now = runtime.clock()
        if (
            current["deployment_id"] != deployment
            or current["revision"] != row["revision"]
            or current["status"] != row["status"]
            or current["last_bar_ms"] != row["last_bar_ms"]
            or pending(state, name)
            or mark_price(state, now, runtime.policy) is None
            or runtime.service._reasons(state, now)
        ):
            return
        error = None
        if warming:

            async def source():
                return window

            runner.warmup_source = source
            if not await runner.prepare_warmup():
                raise TradingError("STRATEGY_WARMUP_FAILED")
        else:
            try:
                receipt = await runner.on_market_data(bar, event_id=bar.metadata["event_id"])
                if receipt and receipt.status in {"FAILED", "UNKNOWN"}:
                    error = "ORDER_" + receipt.status
            except RiskRejected as exc:
                error = str(exc)
        async with self._transaction() as state:
            current = state.control["managed_strategies"][name]
            if (
                current["deployment_id"] != deployment
                or current["revision"] != row["revision"]
                or current["status"] != row["status"]
                or current["last_bar_ms"] != row["last_bar_ms"]
            ):
                return
            book = state.books[current["book_id"]]
            equity = (
                book.balances.get("USDT", Decimal(0))
                + book.balances.get("BTC", Decimal(0)) * bar.kline_close
            )
            current["performance"] = update_performance(
                current["performance"], at_ms=expected, equity=equity, benchmark=bar.kline_close
            )
            current.update(
                status="RUNNING",
                last_bar_ms=expected,
                warmup_state=runner.warmup_state.value,
                warmup_remaining=runner.warmup_remaining,
            )
            if warming:
                current["performance"]["opening_btc"] = str(book.balances.get("BTC", 0))
                runtime.service._emit(
                    state,
                    "strategy.running",
                    "",
                    deployment,
                    {"strategy_id": name},
                    now,
                    notify=False,
                )
                return
            current["bars"] += 1
            if error or runner.last_signal:
                current["last_error"] = error
            if runner.last_signal:
                current["signals"] += 1
                current["last_signal"] = runner.last_signal

    async def tick(self) -> None:
        async with self.lock:
            runtime = self.runtime
            await runtime.require_ownership(ACCOUNT)
            state = await runtime.store.read(ACCOUNT)
            rows = state.control.get("managed_strategies", {})
            queued = [
                record
                for record in state.commands.values()
                if record.kind == "STRATEGY" and record.status == "QUEUED"
            ]
            for record in sorted(queued, key=lambda item: item.request["action"] != "STOP"):
                await self._consume(record, rows)
            if queued:
                state = await runtime.store.read(ACCOUNT)
            for name, row in state.control.get("managed_strategies", {}).items():
                if row["status"] not in {"STARTING", "RUNNING"}:
                    continue
                runner = self.runners.get(name)
                before = runner.instrument_warmup if runner else None
                try:
                    await self._advance(name, row)
                except NotReady:
                    consumed = runner is not None and runner.instrument_warmup != before
                    if consumed and runner:
                        self.runners.pop(name)
                        await runner.plugin.shutdown()
                    if not runtime.lease_token:
                        raise
                    if consumed:
                        await self._block(
                            name, row["deployment_id"], "STRATEGY_DECISION_INCOMPLETE"
                        )
                except Exception as exc:
                    reason = str(exc) if isinstance(exc, TradingError) else "STRATEGY_FEED_FAILED"
                    await self._block(name, row["deployment_id"], reason)

    async def run(self) -> None:
        try:
            while True:
                try:
                    await self.tick()
                except NotReady:
                    logger.info("Strategy manager waiting for execution ownership")
                except Exception:
                    logger.exception("Strategy manager tick failed")
                    await self.runtime.block("STRATEGY_MANAGER_FAILED")
                await asyncio.sleep(2)
        finally:
            for runner in self.runners.values():
                await runner.plugin.shutdown()

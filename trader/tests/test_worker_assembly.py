"""Execution-entrypoint wiring with fake streams, clocks and strategies; no network."""

import asyncio
from dataclasses import replace

import pytest

from trader.core.application.ports import BrokerBusinessError, BrokerNetworkError
from trader.core.application.strategy_protocol import MarketDataType
from trader.runtime.trading_worker_main import build_runtime
from trader.tests.test_trading_runtime import snapshot, start_runtime
from trader.tests.test_trading_service import Clock, FakeExchange, command
from trader.trading.models import NotReady, TradingError
from trader.trading.store import MemoryTradingStore


def build(**overrides):
    async def provider(account_id):
        return snapshot()

    args = dict(
        store=MemoryTradingStore(),
        exchange=FakeExchange(),
        account_id="acct",
        snapshot_provider=provider,
        clock=Clock(),
        command_interval_seconds=0,
        reconcile_interval_seconds=0,
        strategy_id="test",
    )
    args.update(overrides)
    return build_runtime(**args)


class CoveredSession:
    def __init__(self, rt):
        self.rt = rt
        self.ready = False
        self.stopped = False

    async def start(self):
        assert self.rt.service is not None
        assert self.rt.lease_token is not None
        assert not self.rt.strategy_start_allowed
        await self.rt.block("PRIVATE_STREAM_RECOVERING")
        await self.rt.service.recover(replace(snapshot(), stream_healthy=False))
        await self.rt.mark_stream_ready()
        self.ready = True
        return True

    align = start
    reconnect = start

    async def stop(self):
        self.stopped = True


def test_strategy_instruments_must_be_inside_the_coverage_symbols():
    from trader.runtime.trading_worker_main import require_instruments_within_symbols

    require_instruments_within_symbols({"BTCUSDT": ("BTC", "USDT")}, ["btcusdt"])
    with pytest.raises(ValueError, match="STRATEGY_INSTRUMENTS_NOT_IN_QTS_SYMBOLS:ETHUSDT"):
        require_instruments_within_symbols(
            {"BTCUSDT": ("BTC", "USDT"), "ETHUSDT": ("ETH", "USDT")},
            ["BTCUSDT"],
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "value", "reason"),
    [
        ("QTS_STRATEGY_MODULE", "trader.strategies.dca_btc", "STRATEGY_MODULE_INCOMPATIBLE"),
        ("QTS_STRATEGY_WARMUP_EVENTS", "bad", "STRATEGY_WARMUP_INCOMPATIBLE"),
        ("QTS_DEPLOYMENT_ID", "legacy", "STRATEGY_DEPLOYMENT_INCOMPATIBLE"),
        ("QTS_DEPLOYMENT_ROLE", "LIVE", "DEMO_STRATEGY_MANAGER_UNSAFE_TOPOLOGY"),
        ("QTS_ACCOUNT_ID", "other", "STRATEGY_MANAGER_ACCOUNT_INVALID"),
        ("BINANCE_ENV", "testnet", "BINANCE_ENV_NOT_DEMO"),
    ],
)
async def test_invalid_manager_fails_before_credentials_or_plugin(monkeypatch, key, value, reason):
    from trader.runtime import trading_worker_main as worker

    for setting, default in {
        "QTS_DEMO_STRATEGY_MANAGER": "1",
        "QTS_DEPLOYMENT_ROLE": "DEMO",
        "BINANCE_ENV": "demo",
        "QTS_ACCOUNT_ID": "binance_spot_demo",
        "QTS_SYMBOLS": "BTCUSDT",
        "QTS_INSTRUMENTS": '{"BTCUSDT":["BTC","USDT"]}',
        "QTS_STRATEGY_MODULE": "",
        "QTS_STRATEGY_CONFIG": "{}",
        "QTS_DEPLOYMENT_ID": "",
        "QTS_STRATEGY_WARMUP_EVENTS": "0",
    }.items():
        monkeypatch.setenv(setting, default)
    monkeypatch.setenv(key, value)
    monkeypatch.setattr(worker, "require_execution_credentials", lambda: pytest.fail("credentials"))
    with pytest.raises(ValueError, match=reason):
        await worker.run()


@pytest.mark.asyncio
async def test_worker_without_private_session_stays_explicitly_blocked():
    rt = build()
    try:
        assert not await start_runtime(rt)
        assert "PRIVATE_SESSION_NOT_ASSEMBLED" in (await rt.readiness())["reasons"]
        with pytest.raises(NotReady):
            await rt.place(command())
        assert rt.exchange.placed == []
    finally:
        await rt.stop()


@pytest.mark.asyncio
async def test_worker_constructs_session_after_lease_and_waits_for_recovery():
    rt = build(private_session_factory=CoveredSession)
    assert await start_runtime(rt)
    assert rt.ready
    session = rt.private_session
    await rt.place(command())
    assert len(rt.exchange.placed) == 1
    await rt.stop()
    assert session.stopped


@pytest.mark.asyncio
async def test_session_block_closes_live_command_and_strategy_gate():
    rt = build(private_session_factory=CoveredSession)
    assert await start_runtime(rt)
    try:
        await rt.block("PRIVATE_STREAM_DISCONNECTED")
        assert not rt.strategy_start_allowed
        assert "PRIVATE_STREAM_DISCONNECTED" in (await rt.readiness())["reasons"]
        with pytest.raises(NotReady):
            await rt.place(command())
        state = await rt.store.read("acct")
        assert not state.control["runtime"]["ready"]
        assert not state.reconciliation["stream_healthy"]
    finally:
        await rt.stop()


def session_factory(*, covered):
    from trader.tests.test_private_trading_session import FakeStream
    from trader.trading.private_session import PrivateTradingSession
    from trader.trading.recovery import RecoveryCoverage

    def factory(rt):
        async def coverage(generation, first, last, connected_from_ms, buffered_through_ms):
            return RecoveryCoverage(generation, "fixture_cursor", 1, 2_000_000, 2_000_000, True)

        return PrivateTradingSession(
            service=rt.service,
            account_id="acct",
            stream_factory=FakeStream,
            snapshot_provider=rt.snapshot_provider,
            exchange_clock=lambda: 1_000_000,
            on_block=rt.block,
            on_ready=rt.mark_stream_ready,
            coverage_provider=coverage if covered else None,
        )

    return factory


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["stream", "timeout", "snapshot"])
@pytest.mark.parametrize("covered", [True, False])
async def test_private_startup_disconnect_waits_for_proven_realignment(failure, covered):
    from trader.tests.test_private_trading_session import FakeStream

    streams = []
    snapshots = []
    realigned = asyncio.Event()
    retry_allowed = asyncio.Event()

    class InterruptedStream(FakeStream):
        async def start(self):
            if failure == "stream" and len(streams) == 1:
                raise ConnectionResetError("reset during subscription")
            if failure == "timeout" and len(streams) == 1:
                raise TimeoutError("subscription timed out")
            await super().start()

    def new_stream():
        stream = InterruptedStream()
        streams.append(stream)
        return stream

    async def read_snapshot(account_id):
        snapshots.append(account_id)
        if failure == "snapshot" and len(snapshots) == 1:
            raise BrokerNetworkError("interrupted snapshot")
        return snapshot()

    def session_for(runtime):
        session = session_factory(covered=covered)(runtime)
        session.stream_factory = new_stream
        return session

    worker = build(
        private_session_factory=session_for,
        snapshot_provider=read_snapshot,
        reconcile_interval_seconds=0.01,
    )
    update = worker._update_session_readiness

    async def observe_recovery():
        await update()
        if len(streams) == 2:
            realigned.set()

    worker._update_session_readiness = observe_recovery
    validate = worker._validate_lease_for_work

    async def wait_for_retry():
        await retry_allowed.wait()
        return await validate()

    worker._validate_lease_for_work = wait_for_retry
    try:
        assert not await worker.start()
        lease_token = worker.lease_token
        assert lease_token is not None and worker.started and not worker.strategy_start_allowed
        state = await worker.store.read("acct")
        assert not state.control["runtime"]["ready"]
        assert not state.reconciliation["stream_healthy"]
        reason = (
            "PRIVATE_RECOVERY_FAILED" if failure == "snapshot" else "PRIVATE_STREAM_START_FAILED"
        )
        assert reason in (await worker.readiness())["reasons"]
        with pytest.raises(NotReady):
            await worker.place(command())
        assert worker.exchange.placed == []
        retry_allowed.set()
        await asyncio.wait_for(realigned.wait(), timeout=2)
        assert worker.lease_token == lease_token
        assert streams[0] is not streams[1]
        assert len(snapshots) == (3 if failure == "snapshot" else 2)
        assert worker.strategy_start_allowed is covered
        assert (await worker.readiness())["ready"] is covered
        if not covered:
            assert "PRIVATE_STREAM_COVERAGE_UNPROVEN" in worker.last_reasons
        assert worker.exchange.placed == []
    finally:
        await worker.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "interval"),
    [(BrokerBusinessError, 20), (ConnectionResetError, 20), (BrokerNetworkError, 0)],
)
async def test_private_startup_propagates_other_failures_or_missing_retry_loop(error, interval):
    async def refused(account_id):
        raise error("snapshot unavailable")

    worker = build(
        private_session_factory=session_factory(covered=True),
        snapshot_provider=refused,
        reconcile_interval_seconds=interval,
    )
    try:
        with pytest.raises(error):
            await worker.start()
        assert not worker.strategy_start_allowed
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_worker_real_session_without_coverage_reports_precise_blocker():
    rt = build(private_session_factory=session_factory(covered=False))
    try:
        assert not await start_runtime(rt)
        assert "PRIVATE_STREAM_COVERAGE_UNPROVEN" in (await rt.readiness())["reasons"]
        assert not (await rt.store.read("acct")).control["runtime"]["ready"]
    finally:
        await rt.stop()


@pytest.mark.asyncio
async def test_worker_strategy_to_ws_fill_uses_one_ledger_and_disconnect_blocks_ticks():
    from decimal import Decimal
    from types import SimpleNamespace

    from trader.runtime.trading_worker_main import feed_market_once
    from trader.tests.test_unified_strategy_runner import Plugin

    plugin = Plugin(qty="0.1")
    rt = build(
        private_session_factory=session_factory(covered=True),
        strategy_plugin=plugin,
        instruments={"BTCUSDT": ("BTC", "USDT")},
        deployment_id="worker-strategy",
    )

    class Market:
        calls = 0

        async def get_klines(self, symbol, interval="1m", limit=200):
            Market.calls += 1
            # One closed 1m bar: open 940_000 + 60_000 = close 1_000_000 ms,
            # matching the fake runtime clock. Binance reports the inclusive
            # last millisecond as closeTime.
            return [[940_000, "100", "100", "100", "100", "1", 999_999]]

        async def get_ticker_prices(self, symbols):
            raise AssertionError("the closed-bar feed must not read tickers")

    try:
        assert await start_runtime(rt)
        await feed_market_once(rt, Market(), {"BTCUSDT": ("BTC", "USDT")})
        assert len(rt.exchange.placed) == 1
        order_id = rt.exchange.placed[0][1]
        stream = rt.private_session.stream
        fill = SimpleNamespace(
            cl_ord_id=order_id,
            exec_id="1",
            trade_id=1,
            symbol="BTCUSDT",
            qty=Decimal("0.1"),
            price=Decimal("100"),
            commission=Decimal("0.01"),
            commission_asset="USDT",
            exchange_ts_ms=1_000_000,
        )
        await stream.emit(stream.fills, fill)
        await stream.emit(stream.fills, fill)
        state = await rt.store.read("acct")
        assert state.balances["USDT"] == Decimal("989.99")
        assert state.balances["BTC"] == Decimal("0.1")
        assert state.positions["BTCUSDT"] == Decimal("0.1")
        assert len(state.executions) == 1
        assert not state.holds
        await stream.disconnect()
        assert not rt.strategy_start_allowed
        await feed_market_once(rt, Market(), {"BTCUSDT": ("BTC", "USDT")})
        assert plugin.calls == 1
    finally:
        await rt.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data_type", [item for item in MarketDataType if item is not MarketDataType.KLINE]
)
async def test_runner_rejects_every_non_kline_before_side_effects(data_type):
    from datetime import datetime, timezone
    from decimal import Decimal

    from trader.core.application.strategy_protocol import MarketData
    from trader.tests.test_unified_strategy_runner import Plugin
    from trader.trading.strategy import UnifiedStrategyRunner

    rt = build(
        private_session_factory=session_factory(covered=True),
        strategy_plugin=Plugin(),
        instruments={"BTCUSDT": ("BTC", "USDT")},
        deployment_id="worker-non-bar-gate",
    )
    assert await start_runtime(rt)
    observation = MarketData(
        symbol="BTCUSDT",
        data_type=data_type,
        price=Decimal("100"),
        timestamp=datetime.fromtimestamp(1000, tz=timezone.utc),
    )
    try:
        # Both the production assembly and the default constructor are strict.
        for candidate in (
            rt.strategy_runner,
            UnifiedStrategyRunner(
                rt,
                deployment_id="default-non-bar-gate",
                plugin=Plugin(),
                instruments={"BTCUSDT": ("BTC", "USDT")},
                book_id="book:test",
            ),
        ):
            with pytest.raises(TradingError, match="NON_BAR_MARKET_DATA"):
                await candidate.on_market_data(observation, event_id=f"non-bar-{data_type.value}")
        assert rt.exchange.placed == []
        state = await rt.store.read("acct")
        assert not state.orders
        assert not state.commands
        assert not state.holds
    finally:
        await rt.stop()


@pytest.mark.asyncio
async def test_worker_blocks_when_the_strategy_warmup_cannot_be_satisfied():
    from trader.runtime.trading_worker_main import enforce_strategy_warmup

    # An undeclared plugin is treated as stateful: without a warm-up length the
    # worker must block instead of trading cold indicators.
    class UndeclaredPlugin:
        async def on_market_data(self, data):
            return None

    plugin = UndeclaredPlugin()
    rt = build(
        private_session_factory=session_factory(covered=True),
        strategy_plugin=plugin,
        instruments={"BTCUSDT": ("BTC", "USDT")},
        deployment_id="worker-warmup",
    )
    try:
        assert await start_runtime(rt)
        assert await enforce_strategy_warmup(rt) is False
        readiness = await rt.readiness()
        assert "STRATEGY_WARMUP_NOT_CONFIGURED" in readiness["reasons"]
        assert readiness["strategy_warmup_state"] == "BLOCKED"
        assert readiness["strategy_ready"] is False
        assert not rt.strategy_start_allowed
        assert rt.exchange.placed == []
    finally:
        await rt.stop()


@pytest.mark.asyncio
async def test_worker_warms_a_declared_plugin_from_the_recollected_window():
    from trader.runtime.trading_worker_main import enforce_strategy_warmup
    from trader.tests.test_unified_strategy_runner import Plugin
    from trader.trading.strategy import WarmupState

    plugin = Plugin(stateful=True)
    plugin.warmup_events = 2
    history = []

    async def source():
        return list(history)

    rt = build(
        private_session_factory=session_factory(covered=True),
        strategy_plugin=plugin,
        instruments={"BTCUSDT": ("BTC", "USDT")},
        deployment_id="worker-warmup-history",
    )
    rt.strategy_runner.warmup_source = source
    try:
        assert await start_runtime(rt)
        from datetime import datetime, timezone
        from decimal import Decimal

        from trader.core.application.strategy_protocol import MarketData, MarketDataType

        def closed_bar(index):
            open_ms = (880 + index * 60) * 1000
            close_ms = open_ms + 60_000
            return MarketData(
                symbol="BTCUSDT",
                data_type=MarketDataType.KLINE,
                price=Decimal(str(100 + index)),
                timestamp=datetime.fromtimestamp(close_ms / 1000, tz=timezone.utc),
                available_at_ms=close_ms,
                kline_close=Decimal(str(100 + index)),
                kline_interval="1m",
                metadata={
                    "bar_id": f"bar:BTCUSDT:1m:{open_ms}",
                    "open_time_ms": open_ms,
                    "close_time_ms": close_ms,
                    "interval": "1m",
                    "complete": True,
                    "is_closed": True,
                },
            )

        history.extend([closed_bar(0), closed_bar(1)])
        assert await enforce_strategy_warmup(rt) is True
        assert rt.strategy_runner.warmup_state is WarmupState.WARM
        assert rt.strategy_runner.warmup_remaining == 0
        assert plugin.calls == 2
        assert rt.exchange.placed == []
    finally:
        await rt.stop()

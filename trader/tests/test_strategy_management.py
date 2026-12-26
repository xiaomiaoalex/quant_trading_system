from __future__ import annotations

import asyncio
from decimal import Decimal
from functools import partial
from types import SimpleNamespace

import httpx
import pytest

from trader.api.auth import AuthSettings, MemorySessionStore, hash_password
from trader.api.trading_app import create_trading_app
from trader.runtime.control_main import NoExchangeIO, QueuedTradingControl, RemoteTradingReadiness
from trader.runtime.strategy_manager import DemoStrategyManager
from trader.runtime.trading_worker_main import VenueClock, _kline_observation, managed_history
from trader.tests.test_trading_runtime import snapshot
from trader.tests.test_trading_service import Clock, FakeExchange, command
from trader.trading.models import Conflict, Execution, Hold, NotReady, TradingError
from trader.trading.runtime import TradingRuntime
from trader.trading.service import TradingService
from trader.trading.store import MemoryTradingStore
from trader.trading.strategy_management import ACCOUNT, catalog, enqueue, strategy_view


async def history(clock, count, *, close="100"):
    end = clock() // 60_000 * 60_000
    rows = []
    for opening in range(end - count * 60_000, end, 60_000):
        price = close if opening == end - 60_000 else "100"
        row = [opening, price, price, price, price, "1", opening + 59_999]
        rows.append(_kline_observation("BTCUSDT", row, "1m"))
    return rows


async def assemble(store=None):
    store = store or MemoryTradingStore()
    clock = Clock(1_800_000_000_500)

    async def provider(account_id):
        return snapshot(account_id, checked=clock())

    worker = TradingRuntime(
        store=store,
        account_id=ACCOUNT,
        clock=clock,
        snapshot_provider=provider,
        exchange=FakeExchange(),
        owner="demo-worker",
        allowed_symbols={"BTCUSDT"},
        reconcile_interval_seconds=0,
        command_interval_seconds=0,
    )
    worker.execution_environment = "demo"
    worker.deployment_role = "DEMO"
    manager = DemoStrategyManager(worker, partial(history, clock))
    assert await worker.start()
    control = TradingService(store, NoExchangeIO(), clock=clock, defer_send=True)
    return worker, manager, control


def intent(name, action, revision, **options):
    return {
        "account_id": ACCOUNT,
        "strategy_id": name,
        "action": action,
        "owner": "demo-worker",
        "lease_token": "1",
        "expected_revision": revision,
        "code_hash": catalog()[name]["code_hash"],
        "command_id": f"strategy-ui-{name}-{revision}-{action}",
        **options,
    }


def load(name="ema_cross_btc"):
    return intent(name, "LOAD", 0, order_qty="0.1", max_exposure_usdt="30")


async def apply(manager, control, request):
    receipt = await enqueue(control, request, actor="owner")
    assert receipt.status == "QUEUED"
    await manager.tick()
    detail = await control.command(ACCOUNT, receipt.command_id)
    assert detail["actor"] == "owner"
    assert detail["action"] == request["action"]
    assert detail["status"] == "CONFIRMED", detail


async def start_strategy(manager, control, name):
    await apply(manager, control, load(name))
    await apply(manager, control, intent(name, "ALLOCATE", 1, amount_usdt="40"))
    await apply(manager, control, intent(name, "START", 2))


async def strategy_item(worker, name="ema_cross_btc"):
    state = await worker.store.read(ACCOUNT)
    view = strategy_view(state, worker.clock(), worker.policy)
    return next(item for item in view["items"] if item["strategy_id"] == name)


async def next_bar(manager, price="101"):
    worker = manager.runtime
    worker.clock.now += 60_000
    now = worker.clock()
    current = snapshot(ACCOUNT, generation=now, checked=now)
    current.marks["BTCUSDT"]["price"] = Decimal(price)
    assert (await worker.service.recover(current)).ready
    await worker._publish_runtime_state()
    manager.history = partial(history, worker.clock, close=price)


@pytest.mark.asyncio
async def test_accepted_stop_survives_stale_heartbeat_but_new_requests_do_not():
    worker, manager, control = await assemble()
    try:
        await start_strategy(manager, control, "ema_cross_btc")
        await start_strategy(manager, control, "rsi_grid")
        worker.clock.now += 29_500
        stop = intent("ema_cross_btc", "STOP", 3)
        await enqueue(control, stop, actor="owner")
        worker.clock.now += 1_000
        with pytest.raises(NotReady, match="STRATEGY_EXECUTION_NOT_CURRENT"):
            await enqueue(control, intent("rsi_grid", "STOP", 3), actor="owner")
        await manager.tick()
        assert (await enqueue(control, stop, actor="owner")).status == "CONFIRMED"
        assert (await strategy_item(worker))["status"] == "STOPPED"
        assert set(manager.runners) == {"rsi_grid"}
        await next_bar(manager)
        await manager.tick()
        assert not worker.exchange.placed and not worker.exchange.cancelled
    finally:
        await worker.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [{"deployment_id": "replacement"}, {"revision": 4}])
async def test_queued_stop_cannot_target_a_replacement(changed):
    worker, manager, control = await assemble()
    try:
        name = "ema_cross_btc"
        await start_strategy(manager, control, name)
        stop = intent(name, "STOP", 3)
        await enqueue(control, stop, actor="owner")
        async with worker.store.transaction(ACCOUNT) as state:
            state.control["managed_strategies"][name].update(changed)
        await manager.tick()
        assert (await control.command(ACCOUNT, stop["command_id"]))["status"] == "FAILED"
        assert (await strategy_item(worker))["status"] != "STOPPED"
        assert name in manager.runners
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_replacement_worker_can_finish_an_authorized_stop_of_the_same_deployment():
    worker, manager, control = await assemble()
    try:
        name = "ema_cross_btc"
        await start_strategy(manager, control, name)
        stop = intent(name, "STOP", 3)
        await enqueue(control, stop, actor="owner")
        await worker.stop()
        worker.clock.now += 31_000

        async def provider(account_id):
            return snapshot(account_id, generation=2, checked=worker.clock())

        worker.owner = "replacement"
        worker.snapshot_provider = provider
        worker.strategy_manager_id = None
        replacement = DemoStrategyManager(worker, manager.history)
        assert await worker.start()
        await replacement.tick()
        assert (await control.command(ACCOUNT, stop["command_id"]))["status"] == "CONFIRMED"
        assert (await strategy_item(worker))["status"] == "STOPPED"
        assert not worker.exchange.placed and not worker.exchange.cancelled
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_start_rejects_a_real_queued_manual_order_in_another_book():
    worker, manager, control = await assemble()
    try:
        name = "ema_cross_btc"
        await apply(manager, control, load(name))
        await apply(manager, control, intent(name, "ALLOCATE", 1, amount_usdt="40"))
        await control.allocate(
            "manual-funds", ACCOUNT, "book:test", "USDT", Decimal(100), actor="owner", reason="test"
        )
        await worker.drain_commands()
        manual = command(
            "manual",
            account_id=ACCOUNT,
            deployment_id="manual",
            qty=Decimal("0.1"),
            price_source="MANUAL_LIMIT",
            price_at_ms=worker.clock(),
        )
        receipt = await control.place(manual, actor="owner")
        assert receipt.status == "QUEUED"
        with pytest.raises(Conflict, match="STRATEGY_UNMANAGED_ORDERS_PENDING"):
            await enqueue(control, intent(name, "START", 2), actor="owner")
        await manager.tick()
        assert (await strategy_item(worker))["status"] == "LOADED"
        assert not worker.exchange.placed
        assert (await worker.drain_commands())[0].status == "CONFIRMED"
        with pytest.raises(Conflict, match="STRATEGY_UNMANAGED_ORDERS_PENDING"):
            await enqueue(control, intent(name, "START", 2), actor="owner")
    finally:
        await worker.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("account_hold", [True, False])
async def test_start_rechecks_unmanaged_reservations_inside_execution_transaction(account_hold):
    worker, manager, control = await assemble()
    try:
        name = "ema_cross_btc"
        await apply(manager, control, load(name))
        await apply(manager, control, intent(name, "ALLOCATE", 1, amount_usdt="40"))
        start = intent(name, "START", 2)
        await enqueue(control, start, actor="owner")
        async with worker.store.transaction(ACCOUNT) as state:
            holds = state.holds if account_hold else state.books["UNALLOCATED"].holds
            holds["unattributed"] = Hold("USDT", Decimal(1))
        await manager.tick()
        state = await worker.store.read(ACCOUNT)
        assert state.commands[start["command_id"]].error == "STRATEGY_UNMANAGED_ORDERS_PENDING"
        assert state.control["managed_strategies"][name]["status"] == "LOADED"
        assert not manager.runners
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_managed_history_uses_pre_request_close_cutoff():
    end = 1_800_000_060_000
    elapsed = Clock(0)

    async def venue_time():
        return end - 10

    async def rows(symbol, interval, limit):
        elapsed.now += 20
        return [
            [end - 120_000, "100", "100", "100", "100", "1", end - 60_001],
            [end - 60_000, "100", "101", "100", "101", "1", end - 1],
        ]

    clock = VenueClock(venue_time, elapsed_clock=elapsed)
    history = await managed_history(clock, SimpleNamespace(get_klines=rows), 1)
    assert clock() == end + 10
    assert [bar.available_at_ms for bar in history] == [end - 60_000]


@pytest.mark.asyncio
async def test_pre_feed_readiness_fence_retries_the_same_ema_bar_exactly_once(monkeypatch):
    worker, manager, control = await assemble()
    try:
        name = "ema_cross_btc"
        await start_strategy(manager, control, name)
        before = await strategy_item(worker)
        await next_bar(manager)

        async def aligning():
            raise NotReady("PRIVATE_STREAM_ALIGNING")

        with monkeypatch.context() as patch:
            patch.setattr(manager.runners[name], "account_view", aligning)
            await manager.tick()
        paused = await strategy_item(worker)
        assert paused["last_bar_ms"] == before["last_bar_ms"]
        assert paused["performance"] == before["performance"]
        assert paused["bars"] == 0 and not worker.exchange.placed
        await manager.tick()
        await manager.tick()
        current = await strategy_item(worker)
        assert current["bars"] == current["signals"] == current["performance"]["samples"] == 1
        assert current["last_signal"] == "BUY"
        assert len(worker.exchange.placed) == 1
        await start_strategy(manager, control, "rsi_grid")
        assert (await strategy_item(worker, "rsi_grid"))["status"] == "RUNNING"
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_post_feed_not_ready_blocks_instead_of_silently_consuming_the_bar(monkeypatch):
    worker, manager, control = await assemble()
    try:
        await start_strategy(manager, control, "ema_cross_btc")
        before = await strategy_item(worker)
        await next_bar(manager)

        async def fenced(command, actor):
            raise NotReady("PRIVATE_STREAM_ALIGNING")

        with monkeypatch.context() as patch:
            patch.setattr(worker, "place", fenced)
            await manager.tick()
        await manager.tick()
        current = await strategy_item(worker)
        assert current["status"] == "BLOCKED"
        assert current["last_error"] == "STRATEGY_DECISION_INCOMPLETE"
        assert current["last_bar_ms"] == before["last_bar_ms"]
        assert current["performance"] == before["performance"]
        assert not worker.exchange.placed
    finally:
        await worker.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["timestamp", "price"])
async def test_mark_validation_agrees_for_start_and_read_model(invalid):
    worker, manager, control = await assemble()
    try:
        name = "ema_cross_btc"
        await apply(manager, control, load(name))
        await apply(manager, control, intent(name, "ALLOCATE", 1, amount_usdt="40"))
        async with worker.store.transaction(ACCOUNT) as state:
            mark = state.reconciliation["marks"]["BTCUSDT"]
            if invalid == "timestamp":
                mark["at_ms"] = worker.clock() + 0.5
            else:
                mark["price"] = "1e2"
        state = await worker.store.read(ACCOUNT)
        assert strategy_view(state, worker.clock(), worker.policy)["mark_price"] is None
        start = intent(name, "START", 2)
        await enqueue(control, start, actor="owner")
        await manager.tick()
        state = await worker.store.read(ACCOUNT)
        assert state.commands[start["command_id"]].error == "STRATEGY_MARK_UNAVAILABLE"
        assert not manager.runners
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_missing_mark_pauses_unfunded_btc_signal_without_losing_the_bar():
    worker, manager, control = await assemble()
    try:
        await start_strategy(manager, control, "ema_cross_btc")
        await next_bar(manager)
        async with worker.store.transaction(ACCOUNT) as state:
            state.reconciliation["marks"].clear()
        await manager.tick()
        paused = await strategy_item(worker)
        assert paused["last_error"] == "STRATEGY_MARK_UNAVAILABLE"
        assert paused["bars"] == paused["signals"] == paused["performance"]["samples"] == 0
        assert not worker.exchange.placed
        async with worker.store.transaction(ACCOUNT) as state:
            state.reconciliation["marks"]["BTCUSDT"] = {"price": "101", "at_ms": worker.clock()}
        await manager.tick()
        assert (await strategy_item(worker))["last_error"] is None
        assert len(worker.exchange.placed) == 1
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_rsi_rejection_remains_visible_on_a_quiet_bar():
    worker, manager, control = await assemble()
    try:
        name = "rsi_grid"
        await start_strategy(manager, control, name)
        await next_bar(manager)
        await manager.tick()
        rejected = await strategy_item(worker, name)
        assert rejected["last_error"] == "BOOK_INSUFFICIENT_AVAILABLE_BALANCE"
        assert not worker.exchange.placed
        await next_bar(manager)
        await manager.tick()
        current = await strategy_item(worker, name)
        assert current["signals"] == 1 and current["last_signal"] == "SELL"
        assert current["last_error"] == "BOOK_INSUFFICIENT_AVAILABLE_BALANCE"
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_dca_uses_the_recovered_closed_bar_once_after_a_missing_mark():
    worker, manager, control = await assemble()
    try:
        await start_strategy(manager, control, "dca_btc")
        for _ in range(4):
            await next_bar(manager, "100")
            await manager.tick()
        await next_bar(manager, "97")
        async with worker.store.transaction(ACCOUNT) as state:
            state.reconciliation["marks"]["BTCUSDT"]["at_ms"] = worker.clock() - 60_001
        await manager.tick()
        assert not worker.exchange.placed
        async with worker.store.transaction(ACCOUNT) as state:
            state.reconciliation["marks"]["BTCUSDT"]["at_ms"] = worker.clock()
        await manager.tick()
        await manager.tick()
        item = await strategy_item(worker, "dca_btc")
        assert item["bars"] == item["performance"]["samples"] == 5
        assert item["signals"] == item["orders"] == len(worker.exchange.placed) == 1
        assert worker.exchange.placed[0][0].price == Decimal(97)
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_conflicting_execution_is_not_a_managed_fill():
    worker, manager, control = await assemble()
    try:
        await start_strategy(manager, control, "ema_cross_btc")
        await next_bar(manager)
        await manager.tick()
        order, order_id = worker.exchange.placed[0]
        with pytest.raises(Conflict, match="EXECUTION_KEY_CONFLICT"):
            await worker.service.record_execution(
                Execution(ACCOUNT, order_id, order.symbol, "bad", Decimal("0.11"), order.price)
            )
        current = await strategy_item(worker)
        assert current["orders"] == 1 and current["fills"] == 0
        assert current["performance"]["pnl"] == "0"
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_late_booked_fill_settles_stopped_pnl_once_and_excludes_next_allocation():
    worker, manager, control = await assemble()
    try:
        name = "ema_cross_btc"
        await start_strategy(manager, control, name)
        await next_bar(manager)
        await manager.tick()
        order, order_id = worker.exchange.placed[0]
        await apply(manager, control, intent(name, "STOP", 3))
        worker.clock.now += 1_000
        execution = Execution(
            ACCOUNT,
            order_id,
            order.symbol,
            "late",
            order.qty,
            order.price,
            Decimal("0.01"),
            "USDT",
            worker.clock(),
        )
        assert await worker.service.record_execution(execution)
        assert not await worker.service.record_execution(execution)
        await manager.tick()
        stopped = await strategy_item(worker)
        assert stopped["fills"] == 1 and stopped["status"] == "STOPPED"
        settled = stopped["performance"]
        assert settled["equity"] == "39.99" and settled["pnl"] == "-0.01"
        assert settled["samples"] == 1 and settled["as_of_ms"] == worker.clock()
        await apply(manager, control, intent(name, "ALLOCATE", 4, amount_usdt="100"))
        async with worker.store.transaction(ACCOUNT) as state:
            state.reconciliation["marks"]["BTCUSDT"]["price"] = "110"
        funded = await strategy_item(worker)
        assert funded["available_usdt"] == "129.89"
        assert funded["performance"] == settled
        await apply(manager, control, intent(name, "START", 5))
        restarted = await strategy_item(worker)
        assert restarted["deployment_id"] != stopped["deployment_id"]
        assert restarted["fills"] == 0
        assert restarted["performance"]["initial_equity"] == "139.99"
        assert restarted["performance"]["pnl"] == "0"
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_control_does_not_execute_and_duplicate_allocation_is_atomic():
    worker, manager, control = await assemble()
    try:
        request = load()
        first = await enqueue(control, request, actor="owner")
        assert first.status == "QUEUED"
        assert not (await control.store.read(ACCOUNT)).control.get("managed_strategies")
        assert await worker.drain_commands() == []
        assert not worker.exchange.placed
        with pytest.raises(Conflict):
            await enqueue(control, {**request, "order_qty": "1"}, actor="owner")
        await manager.tick()
        assert (await enqueue(control, request, actor="owner")).status == "CONFIRMED"
        funding = intent("ema_cross_btc", "ALLOCATE", 1, amount_usdt="100")
        await asyncio.gather(*(enqueue(control, funding, actor="owner") for _ in range(6)))
        with pytest.raises(Conflict):
            await enqueue(control, {**funding, "command_id": "strategy-ui-another"}, actor="owner")
        await manager.tick()
        state = await control.store.read(ACCOUNT)
        assert state.books["book:ema_cross_btc"].balances["USDT"] == Decimal("100")
        assert state.books["UNALLOCATED"].balances["USDT"] == Decimal("900")
        with pytest.raises(Conflict):
            await enqueue(control, {**funding, "command_id": "strategy-ui-stale"}, actor="owner")
        await apply(
            manager,
            control,
            intent("ema_cross_btc", "CONFIGURE", 2, order_qty="0.2", max_exposure_usdt="50"),
        )
        assert (await control.store.read(ACCOUNT)).control["managed_strategies"]["ema_cross_btc"][
            "max_exposure_usdt"
        ] == "50"
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_independent_start_stop_and_closed_bar_metrics():
    worker, manager, control = await assemble()
    try:
        for name in ("ema_cross_btc", "rsi_grid"):
            await start_strategy(manager, control, name)
        state = await control.store.read(ACCOUNT)
        rows = state.control["managed_strategies"]
        assert {item["status"] for item in rows.values()} == {"RUNNING"}
        assert len({item["deployment_id"] for item in rows.values()}) == 2
        assert not worker.exchange.placed
        worker.clock.now += 60_000
        await worker.service.recover(snapshot(ACCOUNT, generation=2, checked=worker.clock()))
        await worker._publish_runtime_state()
        await manager.tick()
        await manager.tick()
        view = strategy_view(await control.store.read(ACCOUNT), worker.clock(), worker.policy)
        assert {item["strategy_id"] for item in view["items"]} == {
            "dca_btc",
            "ema_cross_btc",
            "rsi_grid",
        }
        running = [item for item in view["items"] if item["status"] == "RUNNING"]
        assert len(running) == 2
        assert all(item["bars"] == 1 and item["performance"]["samples"] == 1 for item in running)
        assert all(item["performance"]["sharpe"] is None for item in running)
        await worker.block("PRIVATE_STREAM_ALIGNING")
        await apply(manager, control, intent("ema_cross_btc", "STOP", 3))
        state = await control.store.read(ACCOUNT)
        assert state.control["managed_strategies"]["ema_cross_btc"]["status"] == "STOPPED"
        assert state.control["managed_strategies"]["rsi_grid"]["status"] == "RUNNING"
        assert state.books["book:ema_cross_btc"].balances["USDT"] == Decimal(40)
        assert not worker.exchange.cancelled
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_invalid_identity_or_release_never_arms_and_expired_lease_cannot_consume():
    worker, manager, control = await assemble()
    try:
        for change in (
            {"account_id": "live"},
            {"owner": "replaced"},
            {"lease_token": "22"},
            {"code_hash": "0" * 64},
            {"strategy_id": "fire_test"},
            {"order_qty": "NaN"},
            {"max_exposure_usdt": "0"},
            {"action": "DELETE"},
        ):
            with pytest.raises(TradingError):
                await enqueue(control, {**load(), **change}, actor="owner")
        assert not (await control.store.read(ACCOUNT)).commands
        await enqueue(control, load(), actor="owner")
        control.store.expire_lease(worker.lease_scope)
        before = await control.store.read(ACCOUNT)
        with pytest.raises(NotReady, match="EXECUTION_INSTANCE_CONFLICT"):
            await worker._publish_runtime_state()
        assert await control.store.read(ACCOUNT) == before
        with pytest.raises(NotReady):
            await manager.tick()
        assert not (await control.store.read(ACCOUNT)).control.get("managed_strategies")
        assert not worker.exchange.placed
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_command_acceptance_requires_the_lease_even_with_a_fresh_observation():
    worker, manager, control = await assemble()
    try:
        name = "ema_cross_btc"
        await start_strategy(manager, control, name)
        state = await control.store.read(ACCOUNT)
        control.store.expire_lease(worker.lease_scope)
        for request in (intent(name, "STOP", 3), load("dca_btc")):
            with pytest.raises(NotReady, match="EXECUTION_INSTANCE_CONFLICT"):
                await enqueue(control, request, actor="owner")
        assert await control.store.read(ACCOUNT) == state
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_authenticated_api_requires_demo_current_lease_and_csrf(monkeypatch):
    worker, manager, control = await assemble()
    monkeypatch.setenv("QTS_ACCOUNT_ID", ACCOUNT)
    monkeypatch.setenv("BINANCE_ENV", "demo")
    monkeypatch.setenv("QTS_DEMO_STRATEGY_MANAGER", "1")
    monkeypatch.setattr(
        "trader.api.models.console_foundation.time",
        SimpleNamespace(time=lambda: worker.clock() / 1000),
    )
    lease = {"valid": True, "owner": worker.owner, "token": worker.lease_token}

    async def read_lease(scope):
        assert scope == worker.lease_scope
        return lease

    readiness = RemoteTradingReadiness(control, ACCOUNT, read_lease)
    app = create_trading_app(
        trading_service=QueuedTradingControl(control, readiness),
        readiness_provider=readiness,
        sessions=MemorySessionStore(),
        auth_settings=AuthSettings(password_hash=hash_password("test-demo-session-only")),
    )
    app.state.console_lease_reader = read_lease
    path = "/v1/trading/strategies"
    target = path + "/ema_cross_btc/commands"
    data = load()
    del data["strategy_id"]
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://localhost"
        ) as client:
            assert (await client.get(path)).status_code == 401
            login = await client.post(
                "/v1/auth/login", json={"username": "owner", "password": "test-demo-session-only"}
            )
            assert (await client.post(target, json=data)).status_code == 403
            client.headers["x-csrf-token"] = login.json()["csrf_token"]
            response = await client.get(path)
            assert response.status_code == 200 and response.json()["ready"]
            assert (await client.post(target, json={**data, "module": "custom"})).status_code == 422
            assert (
                await client.post("/v1/strategies/ema_cross_btc/load", json={})
            ).status_code == 410
            monkeypatch.setenv("BINANCE_ENV", "live")
            assert (await client.post(target, json=data)).status_code == 403
            monkeypatch.setenv("BINANCE_ENV", "demo")
            lease["valid"] = False
            assert (await client.post(target, json=data)).status_code == 503
            lease["valid"] = True
            assert (await client.post(target, json=data)).status_code == 202
            await manager.tick()
            current = (await client.get(path)).json()
            assert any(item["status"] == "LOADED" for item in current["items"])
    finally:
        await worker.stop()

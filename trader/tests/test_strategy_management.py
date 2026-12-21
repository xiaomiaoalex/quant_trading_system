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
from trader.runtime.trading_worker_main import _kline_observation
from trader.tests.test_trading_runtime import snapshot
from trader.tests.test_trading_service import Clock, FakeExchange
from trader.trading.models import Conflict, NotReady, TradingError
from trader.trading.runtime import TradingRuntime
from trader.trading.service import TradingService
from trader.trading.store import MemoryTradingStore
from trader.trading.strategy_management import ACCOUNT, catalog, enqueue, strategy_view


async def assemble(store=None):
    store = store or MemoryTradingStore()
    clock = Clock(1_800_000_000_500)

    async def provider(account_id):
        return snapshot(account_id, checked=clock())

    async def history(count):
        end = clock() // 60_000 * 60_000
        return [
            _kline_observation(
                "BTCUSDT",
                [end - offset, "100", "100", "100", "100", "1", end - offset + 59_999],
                "1m",
            )
            for offset in range(count * 60_000, 0, -60_000)
        ]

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
    manager = DemoStrategyManager(worker, history)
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
        with pytest.raises(NotReady):
            await manager.tick()
        assert not (await control.store.read(ACCOUNT)).control.get("managed_strategies")
        assert not worker.exchange.placed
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

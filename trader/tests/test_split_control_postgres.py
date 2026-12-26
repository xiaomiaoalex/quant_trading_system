"""Real PostgreSQL coordination of separately assembled API and execution roles."""

import asyncio
from decimal import Decimal
from functools import partial
from types import SimpleNamespace

import pytest

from trader.api.models.console_foundation import from_published_runtime
from trader.runtime.control_main import (
    NoExchangeIO,
    QueuedTradingControl,
    RemoteTradingReadiness,
    read_execution_lease,
)
from trader.tests.test_strategy_management import apply, assemble, intent, load
from trader.tests.test_trading_postgres import pg_store
from trader.tests.test_trading_runtime import runtime, snapshot, start_runtime
from trader.tests.test_trading_service import Clock, command
from trader.trading.models import NotReady
from trader.trading.service import TradingService
from trader.trading.strategy_management import ACCOUNT


@pytest.mark.asyncio
async def test_postgres_managed_strategy_lifecycle_and_replaced_lease():
    async with pg_store() as (store, pool):
        worker, manager, control = await assemble(store)
        try:
            name = "ema_cross_btc"

            async def submit(request):
                await apply(manager, control, {**request, "lease_token": str(worker.lease_token)})

            await submit(load(name))
            await submit(intent(name, "ALLOCATE", 1, amount_usdt="40"))
            await submit(intent(name, "START", 2))
            state = await store.read(ACCOUNT)
            row = state.control["managed_strategies"][name]
            assert row["status"] == "RUNNING"
            assert row["performance"]["initial_equity"] == "40"
            assert state.books[row["book_id"]].balances["USDT"] == Decimal("40")
            assert state.books["UNALLOCATED"].balances["USDT"] == Decimal("960")
            await submit(intent(name, "STOP", 3))
            stopped = await store.read(ACCOUNT)
            assert stopped.control["managed_strategies"][name]["status"] == "STOPPED"
            confirmed = await pool.fetchval(
                """SELECT count(*) FROM trading_commands
                   WHERE account_id=$1 AND kind='STRATEGY' AND status='CONFIRMED'""",
                ACCOUNT,
            )
            assert confirmed == 4
            assert not worker.exchange.placed

            async def check_fence():
                with pytest.raises(NotReady, match="EXECUTION_INSTANCE_CONFLICT"):
                    async with manager._transaction() as stale:
                        stale.control.clear()
                with pytest.raises(NotReady, match="EXECUTION_INSTANCE_CONFLICT"):
                    await worker._publish_runtime_state()
                assert await store.read(ACCOUNT) == stopped

            await pool.execute(
                "UPDATE trading_runtime_leases SET expires_at=clock_timestamp() WHERE scope=$1",
                worker.lease_scope,
            )
            await check_fence()
            token = await store.acquire_lease(worker.lease_scope, "replacement")
            assert token != worker.lease_token
            await check_fence()
            for identity in (("replacement", worker.lease_token), (worker.owner, token)):
                with pytest.raises(NotReady, match="EXECUTION_INSTANCE_CONFLICT"):
                    async with store.transaction(ACCOUNT, lease=identity):
                        pytest.fail("stale worker reached the write boundary")
            assert await store.read(ACCOUNT) == stopped
        finally:
            await worker.stop()


@pytest.mark.asyncio
async def test_postgres_same_owner_acquisition_is_exclusive_and_never_recycles_a_token():
    async with pg_store() as (store, pool):
        scope = f"trading:{ACCOUNT}"
        owner = "same-worker"
        tokens = await asyncio.gather(*(store.acquire_lease(scope, owner) for _ in range(4)))
        assert tokens.count(None) == 3
        original = next(token for token in tokens if token is not None)
        assert await store.renew_lease(scope, owner, original)
        await pool.execute(
            "UPDATE trading_runtime_leases SET expires_at=clock_timestamp() WHERE scope=$1",
            scope,
        )
        after_expiry = await store.acquire_lease(scope, owner)
        assert after_expiry is not None and after_expiry > original
        await store.release_lease(scope, owner, after_expiry)
        after_release = await store.acquire_lease(scope, owner)
        assert after_release is not None and after_release > after_expiry
        for stale in (original, after_expiry):
            assert not await store.renew_lease(scope, owner, stale)
            with pytest.raises(NotReady, match="EXECUTION_INSTANCE_CONFLICT"):
                async with store.transaction(ACCOUNT, lease=(owner, stale)):
                    pytest.fail("stale lease reached the account")
            await store.release_lease(scope, owner, stale)
        assert await store.renew_lease(scope, owner, after_release)
        assert await pool.fetchval("SELECT count(*) FROM trading_accounts") == 0


@pytest.mark.asyncio
async def test_postgres_control_queue_execution_shutdown_and_live_owner_gate():
    async with pg_store() as (store, pool):
        rt = runtime(store=store, snap=snapshot())
        rt.command_interval_seconds = 0
        assert await start_runtime(rt)

        lease_reader = partial(read_execution_lease, pool)
        service = TradingService(store, NoExchangeIO(), clock=Clock(), defer_send=True)
        readiness = RemoteTradingReadiness(service, "acct", lease_reader)
        api = QueuedTradingControl(service, readiness)
        try:
            receipts = await asyncio.gather(*(api.place(command()) for _ in range(100)))
            assert {r.status for r in receipts} == {"QUEUED"}
            assert rt.exchange.placed == []
            assert await pool.fetchval("SELECT count(*) FROM trading_commands") == 1
            await rt.drain_commands()
            assert len(rt.exchange.placed) == 1
            assert (await service.command("acct", "cmd-1"))["status"] == "CONFIRMED"
            await rt.drain_commands()
            assert len(rt.exchange.placed) == 1
        finally:
            await rt.stop()
        assert not (await readiness.check())["ready"]


@pytest.mark.asyncio
async def test_postgres_console_facts_require_current_execution_lease(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(
        "trader.api.models.console_foundation.time", SimpleNamespace(time=lambda: clock() / 1000)
    )
    async with pg_store() as (store, pool):
        scope = "trading:acct"
        assert await read_execution_lease(pool, scope) is None
        worker = runtime(store=store, clock=clock, snap=snapshot())
        worker.execution_environment = "demo"
        worker.deployment_role = "DEMO"
        assert await start_runtime(worker)
        try:
            state = await store.read("acct")

            async def facts():
                lease = await read_execution_lease(pool, scope)
                return from_published_runtime(state, account_id="acct", release={}, lease=lease)

            current = await facts()
            assert current.status == "current"
            assert current.execution_environment == "DEMO"
            assert current.deployment_role == "DEMO"
            assert current.execution.lease_token == str(worker.lease_token)
            await pool.execute(
                "UPDATE trading_runtime_leases SET expires_at=clock_timestamp() WHERE scope=$1",
                scope,
            )
            assert (await facts()).execution_environment == "UNKNOWN"
            assert await store.acquire_lease(scope, "replacement") != worker.lease_token
            assert (await facts()).status == "unknown"
        finally:
            await worker.stop()


@pytest.fixture
def demo_bootstrap_env():
    return {
        "BINANCE_ENV": "demo",
        "QTS_ACCOUNT_ID": "binance_spot_demo",
        "QTS_DR_REQUIRED": "1",
        "QTS_COMPOSE_PROJECT": "qts_demo_test",
        "QTS_RELEASE_ID": "demo-test-1",
        "QTS_RELEASE_COMMIT": "a" * 40,
        "QTS_RELEASE_IMAGE": "ghcr.io/example/qts@sha256:" + "b" * 64,
    }


async def _bootstrap_demo(pool, mode, env):
    from scripts.bootstrap_demo_account import bootstrap

    async with pool.acquire() as connection:
        return await bootstrap(mode, connection=connection, environ=env)


@pytest.mark.asyncio
async def test_demo_bootstrap_empty_schema_verify_never_initializes_and_seed_rolls_back(
    demo_bootstrap_env, monkeypatch
):
    from scripts import bootstrap_demo_account as demo
    from trader.tests.test_phase6_independent_postgres import task_schema

    async with task_schema() as (_, pool):
        run = partial(_bootstrap_demo, pool, env=demo_bootstrap_env)
        with pytest.raises(demo.BootstrapRefused, match="TRADING_SCHEMA_MISMATCH"):
            await run("verify")
        assert await pool.fetchval("SELECT to_regclass('trading_schema_migrations')") is None

        async def fail_after_write(connection, reason):
            assert await connection.fetchval("SELECT count(*) FROM trading_commands") == 1
            raise RuntimeError("injected failure before commit")

        with monkeypatch.context() as patch:
            patch.setattr(demo, "_verify", fail_after_write)
            with pytest.raises(RuntimeError, match="injected failure"):
                await run("seed")
        assert await pool.fetchval("SELECT to_regclass('trading_accounts')") is None
        assert (await run("seed"))["new_risk_blocked"] is True
        assert (await run("verify"))["status"] == "QUEUED"


@pytest.mark.asyncio
async def test_demo_bootstrap_retry_after_preexisting_sequence_advanced_on_rollback(
    demo_bootstrap_env, monkeypatch
):
    from scripts import bootstrap_demo_account as demo

    async with pg_store() as (_, pool):
        env = demo_bootstrap_env

        async def fail_after_nextval(connection, reason):
            assert await connection.fetchval("SELECT seq FROM trading_outbox") == 1
            raise RuntimeError("rollback with existing sequence")

        with monkeypatch.context() as patch:
            patch.setattr(demo, "_verify", fail_after_nextval)
            with pytest.raises(RuntimeError, match="rollback with existing sequence"):
                await _bootstrap_demo(pool, "seed", env)
        assert await pool.fetchval("SELECT count(*) FROM trading_accounts") == 0
        await _bootstrap_demo(pool, "seed", env)
        assert await pool.fetchval("SELECT seq FROM trading_outbox") > 1
        assert (await _bootstrap_demo(pool, "verify", env))["new_risk_blocked"] is True


@pytest.mark.asyncio
async def test_demo_bootstrap_single_winner_and_read_only_verify_after_control_delivery(
    demo_bootstrap_env,
):
    from scripts.bootstrap_demo_account import BootstrapRefused

    async with pg_store() as (store, pool):
        run = partial(_bootstrap_demo, pool, env=demo_bootstrap_env)
        results = await asyncio.gather(run("seed"), run("seed"), return_exceptions=True)
        assert sum(isinstance(result, BootstrapRefused) for result in results) == 1
        seeded = next(result for result in results if isinstance(result, dict))
        assert seeded["outbox_delivered"] is False
        with pytest.raises(BootstrapRefused):
            await run("seed")
        assert await run("verify") == {**seeded, "mode": "verify"}
        account = demo_bootstrap_env["QTS_ACCOUNT_ID"]
        service = TradingService(store, NoExchangeIO(), clock=Clock(), defer_send=True)
        state = await store.read(account)
        assert state.version == 1 and state.control["new_risk_blocked"] is True
        assert list(state.commands) == [seeded["command_id"]]
        assert state.commands[seeded["command_id"]].status == "QUEUED"
        assert "NEW_RISK_BLOCKED" in (await service.risk_view(account)).reasons
        assert await read_execution_lease(pool, f"trading:{account}") is None

        async def notify(event):
            assert event["event_type"] == "control.requested"
            assert event["trace_id"] == seeded["command_id"]
            assert event["payload"]["action"] == "BLOCK_NEW_RISK"

        assert await service.dispatch_outbox(account, notify) == 1
        assert await run("verify") == {**seeded, "mode": "verify", "outbox_delivered": True}
        assert await store.read(account) == state
        assert await store.pending_outbox(account) == []


@pytest.mark.asyncio
async def test_demo_bootstrap_rejects_unsafe_identity_and_changed_binding(demo_bootstrap_env):
    from scripts.bootstrap_demo_account import BootstrapRefused

    async with pg_store() as (_, pool):
        for key, value in {
            "BINANCE_ENV": "testnet",
            "BINANCE_API_KEY_FILE": "/not-read",
            "BINANCE_SECRET_KEY": " ",
            "QTS_ACCOUNT_ID": "binance_spot",
            "QTS_DR_REQUIRED": "0",
            "QTS_COMPOSE_PROJECT": "qts_demoother",
            "QTS_RELEASE_ID": "",
            "QTS_RELEASE_COMMIT": "a" * 39,
            "QTS_RELEASE_IMAGE": "ghcr.io/example/qts:latest",
        }.items():
            with pytest.raises(BootstrapRefused):
                await _bootstrap_demo(pool, "seed", {**demo_bootstrap_env, key: value})
        await _bootstrap_demo(pool, "seed", demo_bootstrap_env)
        for key, value in {
            "QTS_COMPOSE_PROJECT": "qts_demo",
            "QTS_RELEASE_ID": "demo-test-2",
            "QTS_RELEASE_COMMIT": "c" * 40,
            "QTS_RELEASE_IMAGE": "ghcr.io/example/qts@sha256:" + "d" * 64,
        }.items():
            changed = {**demo_bootstrap_env, key: value}
            with pytest.raises(BootstrapRefused, match="BOOTSTRAP_FACT_MISMATCH"):
                await _bootstrap_demo(pool, "verify", changed)
            with pytest.raises(BootstrapRefused):
                await _bootstrap_demo(pool, "seed", changed)
        assert (await _bootstrap_demo(pool, "verify", demo_bootstrap_env))["ok"]


@pytest.mark.asyncio
async def test_demo_bootstrap_refuses_foreign_expired_lease_and_other_account(demo_bootstrap_env):
    from scripts.bootstrap_demo_account import BootstrapRefused

    async with pg_store() as (store, pool):
        run = partial(_bootstrap_demo, pool, env=demo_bootstrap_env)
        token = await store.acquire_lease("trading:other", "other", lease_seconds=-1)
        with pytest.raises(BootstrapRefused, match="UNEXPECTED_TRADING_FACTS"):
            await run("seed")
        assert await pool.fetchval("SELECT count(*) FROM trading_accounts") == 0
        await store.release_lease("trading:other", "other", token)
        await run("seed")
        token = await store.acquire_lease("trading:other", "other")
        with pytest.raises(BootstrapRefused, match="UNEXPECTED_TRADING_FACTS"):
            await run("verify")
        await store.release_lease("trading:other", "other", token)
        service = TradingService(store, NoExchangeIO(), clock=Clock(), defer_send=True)
        await service.control("another", "other", "BLOCK_NEW_RISK")
        with pytest.raises(BootstrapRefused, match="BOOTSTRAP_FACT_COUNT_INVALID"):
            await run("verify")


@pytest.mark.asyncio
async def test_demo_bootstrap_refuses_queued_resume_even_while_blocked(demo_bootstrap_env):
    from scripts.bootstrap_demo_account import BootstrapRefused

    async with pg_store() as (store, pool):
        run = partial(_bootstrap_demo, pool, env=demo_bootstrap_env)
        await run("seed")
        account = demo_bootstrap_env["QTS_ACCOUNT_ID"]
        service = TradingService(store, NoExchangeIO(), clock=Clock(), defer_send=True)
        assert (await service.control("resume", account, "RESUME_NEW_RISK")).status == "QUEUED"
        assert (await store.read(account)).control["new_risk_blocked"] is True
        with pytest.raises(BootstrapRefused, match="BOOTSTRAP_FACT_COUNT_INVALID"):
            await run("verify")

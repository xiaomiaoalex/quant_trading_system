"""Real PostgreSQL coordination of separately assembled API and execution roles."""

import asyncio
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
from trader.tests.test_trading_postgres import pg_store
from trader.tests.test_trading_runtime import runtime, snapshot, start_runtime
from trader.tests.test_trading_service import Clock, command
from trader.trading.service import TradingService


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

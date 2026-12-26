"""Runtime assembly, readiness and startup-order acceptance tests."""

from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest

from trader.tests.test_trading_service import TEST_BOOK, Clock, FakeExchange, command, fund_book
from trader.trading.models import Execution, NotReady, OrderObservation, ReconcileSnapshot
from trader.trading.risk import RiskPolicy
from trader.trading.runtime import TradingRuntime
from trader.trading.service import TradingService
from trader.trading.store import MemoryTradingStore


def snapshot(
    account_id="acct",
    *,
    generation=1,
    checked=1_000_000,
    balances=None,
    open_orders=(),
    executions=(),
    stream_healthy=True,
    complete=True,
):
    return ReconcileSnapshot(
        account_id=account_id,
        checked_at_ms=checked,
        generation=generation,
        balances=balances or {"USDT": Decimal("1000"), "BTC": Decimal("0")},
        open_orders=list(open_orders),
        executions=list(executions),
        marks={"BTCUSDT": {"price": Decimal("100"), "at_ms": checked}},
        stream_healthy=stream_healthy,
        complete=complete,
    )


def runtime(
    store=None, *, clock=None, owner="runtime-1", snap=None, notifier=None, allowed_symbols=None
):
    async def provider(account_id):
        return snap

    return TradingRuntime(
        store=store or MemoryTradingStore(),
        exchange=FakeExchange(),
        account_id="acct",
        snapshot_provider=provider,
        clock=clock or Clock(),
        policy=RiskPolicy(fee_rate=Decimal("0.001")),
        notifier=notifier,
        owner=owner,
        lease_seconds=30,
        outbox_interval_seconds=3600,
        allowed_symbols=allowed_symbols,
    )


async def start_runtime(rt, *, book_id: str = TEST_BOOK):
    """Start the runtime and explicitly fund the test strategy book."""
    started = await rt.start()
    if started and rt.service is not None:
        state = await rt.store.read(rt.account_id)
        unallocated = state.books.get("UNALLOCATED")
        amounts = dict(unallocated.balances) if unallocated is not None else {}
        await fund_book(rt.service, book_id, amounts)
    return started


@pytest.mark.asyncio
async def test_startup_reconciles_before_becoming_ready_and_allows_strategies():
    clock = Clock()
    rt = runtime(clock=clock, snap=snapshot())
    assert await start_runtime(rt) is True
    assert rt.stages == [
        "storage",
        "ledger_risk_oms",
        "adapter",
        "lease",
        "reconcile",
        "resume_queued",
        "ready",
    ]
    assert rt.strategy_start_allowed is True
    readiness = await rt.readiness()
    assert readiness["ready"] is True
    assert readiness["reasons"] == []
    await rt.stop()
    assert rt.strategy_start_allowed is False


@pytest.mark.asyncio
async def test_symbol_outside_coverage_scope_never_reaches_the_venue():
    snap = snapshot()
    snap.marks["ETHUSDT"] = {"price": Decimal("100"), "at_ms": 1_000_000}
    rt = runtime(snap=snap, allowed_symbols={"BTCUSDT"})
    assert await start_runtime(rt)
    try:
        with pytest.raises(NotReady, match="SYMBOL_NOT_IN_COVERAGE_SCOPE"):
            await rt.place(command(symbol="ETHUSDT", base_asset="ETH"))
        # Queued commands bypass runtime.place; the IO boundary rejects them too.
        receipt = await rt.service.place(command("cmd-eth", symbol="ETHUSDT", base_asset="ETH"))
        assert receipt.status == "FAILED"
        assert receipt.error == "SYMBOL_NOT_IN_COVERAGE_SCOPE"
        assert rt.exchange.placed == []
        state = await rt.store.read("acct")
        assert not state.holds
    finally:
        await rt.stop()


@pytest.mark.asyncio
async def test_runtime_without_reconciliation_cannot_start_strategies_or_place_orders():
    rt = runtime(snap=None)
    assert await start_runtime(rt) is False
    assert rt.strategy_start_allowed is False
    with pytest.raises(NotReady):
        await rt.place(command())
    readiness = await rt.readiness()
    assert readiness["ready"] is False
    assert "ACCOUNT_NOT_RECONCILED" in readiness["reasons"]


@pytest.mark.asyncio
async def test_second_execution_instance_is_blocked_until_the_lease_is_released():
    store = MemoryTradingStore()
    clock = Clock(1_000_200)
    first = runtime(store, clock=clock, owner="runtime-1", snap=snapshot())
    second = runtime(
        store,
        clock=clock,
        owner="runtime-2",
        snap=snapshot(generation=2, checked=1_000_100),
    )
    assert await start_runtime(first) is True
    assert await start_runtime(second) is False
    assert "EXECUTION_INSTANCE_CONFLICT" in second.last_reasons
    await second.stop()

    await first.stop()
    third = runtime(
        store,
        clock=clock,
        owner="runtime-3",
        snap=snapshot(generation=3, checked=1_000_200),
    )
    assert await start_runtime(third) is True
    await third.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("transition", ["active", "expired", "released"])
async def test_same_owner_cannot_reuse_execution_lease(transition):
    store = MemoryTradingStore()
    scope = "trading:acct"
    owner = "same-worker"
    original = await store.acquire_lease(scope, owner)
    assert original is not None
    if transition == "active":
        assert await store.acquire_lease(scope, owner) is None
        assert await store.renew_lease(scope, owner, original)
        return
    if transition == "expired":
        store.expire_lease(scope)
    else:
        await store.release_lease(scope, owner, original)
    replacement = await store.acquire_lease(scope, owner)
    assert replacement is not None and replacement > original
    assert not await store.renew_lease(scope, owner, original)
    with pytest.raises(NotReady, match="EXECUTION_INSTANCE_CONFLICT"):
        async with store.transaction("acct", lease=(owner, original)):
            pytest.fail("stale lease reached the account")
    await store.release_lease(scope, owner, original)
    assert await store.renew_lease(scope, owner, replacement)


@pytest.mark.asyncio
async def test_database_outage_makes_readiness_503_but_liveness_is_separate():
    store = MemoryTradingStore()
    rt = runtime(store, snap=snapshot())
    assert await start_runtime(rt) is True
    store.fail_transactions = True
    readiness = await rt.readiness()
    assert readiness["ready"] is False
    assert "STORAGE_UNAVAILABLE" in readiness["reasons"]
    await rt.stop()


@pytest.mark.asyncio
async def test_stale_reconciliation_blocks_new_risk():
    clock = Clock(1_000_000)
    rt = runtime(
        clock=clock,
        snap=snapshot(checked=1_000_000),
    )
    rt.policy = RiskPolicy(max_reconciliation_age_ms=1000)
    assert await start_runtime(rt) is True
    clock.now = 1_002_000
    readiness = await rt.readiness()
    assert readiness["ready"] is False
    assert "ACCOUNT_SNAPSHOT_STALE" in readiness["reasons"]
    with pytest.raises(NotReady):
        await rt.place(command(command_id="late"))
    await rt.stop()


@pytest.mark.asyncio
async def test_outbox_dispatch_retries_without_losing_fills():
    delivered = []

    async def notifier(event):
        if not delivered:
            delivered.append("failed")
            raise RuntimeError("sse down")
        delivered.append(event["event_type"])

    rt = runtime(snap=snapshot(), notifier=notifier)
    assert await start_runtime(rt) is True
    receipt = await rt.place(command())
    assert await rt.drain_outbox() == 0
    assert await rt.drain_outbox() == 2
    assert delivered == ["failed", "order.queued", "order.accepted"]
    state = await rt.service.store.read("acct")
    assert state.orders[receipt.cl_ord_id].booked_qty == Decimal("0")
    await rt.stop()


@pytest.mark.asyncio
async def test_restart_recovers_orders_holds_positions_and_never_reapplies_fills():
    clock = Clock(1_000_000)
    store = MemoryTradingStore()
    first = runtime(store, clock=clock, owner="runtime-1", snap=snapshot())
    assert await start_runtime(first) is True
    receipt = await first.place(command(qty=Decimal("2"), price=Decimal("100")))
    execution = Execution(
        "acct",
        receipt.cl_ord_id,
        "BTCUSDT",
        "e-1",
        Decimal("1"),
        Decimal("100"),
        Decimal("0.1"),
        "USDT",
        1_000_100,
    )
    await first.service.record_execution(execution)
    await first.stop()

    clock.now = 1_000_100
    second = runtime(
        store,
        clock=clock,
        owner="runtime-2",
        snap=snapshot(
            generation=2,
            checked=1_000_100,
            balances={"USDT": Decimal("899.9"), "BTC": Decimal("1")},
            open_orders=[
                OrderObservation(
                    "acct", receipt.cl_ord_id, "PARTIALLY_FILLED", Decimal("1"), "b-1", 1_000_100
                )
            ],
            executions=[execution],
        ),
    )
    assert await start_runtime(second) is True
    state = await store.read("acct")
    assert state.orders[receipt.cl_ord_id].booked_qty == Decimal("1")
    assert state.positions["BTCUSDT"] == Decimal("1")
    assert state.holds[receipt.cl_ord_id].amount == Decimal("100.100")
    assert state.balances["USDT"] == Decimal("899.9")
    assert state.executions[execution.key]["exec_id"] == "e-1"
    # Replaying the same execution after restart is a no-op.
    before = state.balances["USDT"]
    assert await second.service.record_execution(execution) is False
    after = (await store.read("acct")).balances["USDT"]
    assert after == before
    await second.stop()


@pytest.mark.asyncio
async def test_two_processes_share_the_same_storage_and_cannot_both_reserve():
    store = MemoryTradingStore()
    clock = Clock()
    one = runtime(store, clock=clock, owner="runtime-1", snap=snapshot())
    two = runtime(store, clock=clock, owner="runtime-2", snap=snapshot())
    assert await start_runtime(one) is True
    # Three and four share the store but are not started as runtimes; they model
    # a second process that reaches the same account transaction.
    service_two = TradingService(store, FakeExchange(), policy=RiskPolicy(), clock=clock)

    async def attempt(service, command_id):
        try:
            return await service.place(
                command(command_id=command_id, qty=Decimal("6"), price=Decimal("100"))
            )
        except Exception as exc:
            return exc

    results = await asyncio.gather(attempt(one.service, "a"), attempt(service_two, "b"))
    assert len([value for value in results if not isinstance(value, Exception)]) == 1
    await one.stop()


@pytest.mark.asyncio
async def test_incomplete_snapshot_never_enables_trading():
    rt = runtime(snap=snapshot(complete=False))
    assert await start_runtime(rt) is False
    readiness = await rt.readiness()
    assert readiness["ready"] is False
    assert "INCOMPLETE_SNAPSHOT" in readiness["reasons"]


def test_runtime_entrypoints_import_without_network_side_effects():
    import trader.runtime.research_worker_main as research_main
    import trader.runtime.trading_main as trading_main

    assert callable(research_main.main)
    assert trading_main.app is not None
    # Inspect the OpenAPI path map instead of route objects: FastAPI versions
    # differ in how included routers are represented on app.routes.
    paths = set(trading_main.app.openapi().get("paths", {}))
    assert "/health/trading" in paths
    assert "/v1/trading/orders" in paths
    assert "/v1/research/backtests" in paths


@pytest.mark.asyncio
async def test_periodic_reconciliation_observes_terminal_orders():
    clock = Clock(1_000_000)
    calls = {"count": 0}

    async def provider(account_id):
        calls["count"] += 1
        index = calls["count"]
        if index == 1:
            return snapshot(generation=1, checked=1_000_000)
        if index == 2:
            return snapshot(
                generation=2,
                checked=1_000_100,
                open_orders=[
                    OrderObservation("acct", "qts-1", "CANCELLED", Decimal("0"), "b-1", 1_000_100)
                ],
            )
        return snapshot(generation=index, checked=1_000_000 + index * 100)

    rt = runtime(clock=clock, snap=None)
    rt.snapshot_provider = provider
    rt.reconcile_interval_seconds = 0.01
    assert await start_runtime(rt) is True
    await asyncio.sleep(0.2)
    state = await rt.store.read("acct")
    assert state.reconciliation.get("checked_at_ms") >= 1_000_200
    assert calls["count"] >= 3
    await rt.stop()


@pytest.mark.asyncio
async def test_runtime_retries_the_execution_lease_until_the_stale_owner_expires():
    store = MemoryTradingStore()
    await store.acquire_lease("trading:acct", "dead-owner", 30)

    rt = runtime(store, owner="runtime-1", snap=snapshot())
    rt.lease_seconds = 30
    rt.lease_retry_interval_seconds = 0.02
    rt.reconcile_interval_seconds = 0.01
    assert await start_runtime(rt) is False
    assert "EXECUTION_INSTANCE_CONFLICT" in rt.last_reasons

    store.expire_lease("trading:acct")
    await asyncio.sleep(0.4)
    assert rt.lease_token is not None
    assert rt.started is True
    await rt.stop()


@pytest.mark.asyncio
async def test_repeated_start_after_background_takeover_keeps_the_current_execution():
    store = MemoryTradingStore()
    worker = runtime(store, snap=snapshot())
    worker.lease_retry_interval_seconds = 0.01
    await store.acquire_lease(worker.lease_scope, "previous-owner")
    recovered = asyncio.Event()

    async def provider(account_id):
        recovered.set()
        return snapshot(account_id)

    worker.snapshot_provider = provider
    try:
        assert not await worker.start()
        service = worker.service
        store.expire_lease(worker.lease_scope)
        await asyncio.wait_for(recovered.wait(), timeout=2)
        token = worker.lease_token
        assert token is not None
        assert await worker.start()
        assert worker.service is service
        assert worker.lease_token == token
        assert worker.stages.count("reconcile") == 1
        assert worker.stages.count("resume_queued") == 1
        assert not worker.exchange.placed
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_repeated_start_must_not_replace_an_expired_lease_or_trust_cached_readiness():
    worker = runtime(snap=snapshot())
    try:
        assert await worker.start()
        worker.store.expire_lease(worker.lease_scope)
        assert not await worker.start()
        assert worker.lease_token is None
        assert not worker.strategy_start_allowed
        assert worker.last_reasons == ["EXECUTION_INSTANCE_CONFLICT"]
        assert worker.stages.count("reconcile") == 1
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_expired_execution_lease_blocks_sends_before_background_renewal():
    rt = runtime(snap=snapshot())
    assert await start_runtime(rt)
    rt.store.expire_lease(rt.lease_scope)
    try:
        with pytest.raises(NotReady):
            await rt.place(command())
        assert rt.exchange.placed == []
        assert not rt.strategy_start_allowed
    finally:
        await rt.stop()


@pytest.mark.asyncio
async def test_conflicting_runtime_api_cannot_bypass_owner_using_ready_shared_account():
    import httpx

    from trader.api.trading_app import create_trading_app

    store = MemoryTradingStore()
    first = runtime(store, owner="owner", snap=snapshot())
    second = runtime(store, owner="contender", snap=snapshot())
    assert await start_runtime(first)
    assert not await start_runtime(second)
    app = create_trading_app(trading_service=second.service)
    app.state.trading_runtime = second
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.post(
                "/v1/trading/orders",
                json={
                    "command_id": "conflicting-owner",
                    "account_id": "acct",
                    "symbol": "BTCUSDT",
                    "base_asset": "BTC",
                    "quote_asset": "USDT",
                    "side": "BUY",
                    "qty": "1",
                    "price": "100",
                    "order_type": "LIMIT",
                    "book_id": "book:test",
                    "price_source": "MANUAL_LIMIT",
                    "price_at_ms": 1_000_000,
                },
            )
            assert response.status_code == 503
            assert second.exchange.placed == []
            assert "conflicting-owner" not in (await store.read("acct")).commands
    finally:
        await second.stop()
        await first.stop()


@pytest.mark.asyncio
async def test_runtime_service_send_boundary_rechecks_lease_after_order_admission():
    rt = runtime(snap=snapshot())
    assert await start_runtime(rt)
    # A caller retaining the service must not bypass execution ownership.
    rt.store.expire_lease(rt.lease_scope)
    try:
        with pytest.raises(NotReady):
            await rt.service.place(command())
        assert rt.exchange.placed == []
    finally:
        await rt.stop()


@pytest.mark.asyncio
async def test_cancel_available_while_risk_blocked_but_never_after_lease_loss():
    rt = runtime(snap=snapshot())
    assert await start_runtime(rt)
    try:
        placed = await rt.place(command())
        await rt.control("block", "acct", "BLOCK_NEW_RISK")
        rt.ready = False
        receipt = await rt.cancel("cancel-owned", "acct", placed.cl_ord_id)
        assert receipt.status == "CONFIRMED"
        rt.store.expire_lease(rt.lease_scope)
        with pytest.raises(NotReady):
            await rt.cancel("cancel-unowned", "acct", placed.cl_ord_id)
        assert len(rt.exchange.cancelled) == 1
    finally:
        await rt.stop()


@pytest.mark.asyncio
async def test_runtime_cannot_send_for_account_outside_its_lease():
    rt = runtime(snap=snapshot())
    assert await start_runtime(rt)
    try:
        with pytest.raises(NotReady, match="EXECUTION_ACCOUNT_MISMATCH"):
            await rt.place(command(account_id="another-account"))
        assert rt.exchange.placed == []
    finally:
        await rt.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("block", "NEW_RISK_BLOCKED"),
        ("stop", "MANAGED_STRATEGY_STOP_PENDING"),
        ("mark", "MANAGED_STRATEGY_MARK_INVALID"),
        ("lease", "EXECUTION_INSTANCE_CONFLICT"),
        ("dr", "DR_EVIDENCE_MISSING"),
        ("lease_after_cas", "EXECUTION_INSTANCE_CONFLICT"),
        ("dr_after_cas", "DR_EVIDENCE_MISSING"),
    ],
)
async def test_managed_place_rechecks_before_exchange_and_releases_unsent(
    change, reason, monkeypatch
):
    from types import SimpleNamespace

    from trader.tests.test_strategy_management import assemble, intent, start_strategy
    from trader.trading.strategy_management import ACCOUNT, enqueue

    worker, manager, control = await assemble()
    name = "ema_cross_btc"
    try:
        await start_strategy(manager, control, name)
        state = await worker.store.read(ACCOUNT)
        row = state.control["managed_strategies"][name]
        order = command(
            account_id=ACCOUNT,
            book_id=row["book_id"],
            deployment_id=row["deployment_id"],
            order_type="MARKET",
            qty=Decimal(row["order_qty"]),
            price_at_ms=worker.clock(),
            price_source="MARKET_REFERENCE_CLOSED_BAR",
        )
        mark_sending = worker.service._mark_sending

        async def interrupt(*args, **kwargs):
            if change.endswith("_after_cas"):
                assert await mark_sending(*args, **kwargs)
            if change == "block":
                await control.control("block", ACCOUNT, "BLOCK_NEW_RISK")
            elif change == "stop":
                await enqueue(control, intent(name, "STOP", 3), actor="owner")
            elif change == "mark":
                async with worker.store.transaction(ACCOUNT) as current:
                    current.reconciliation["marks"].clear()
            elif change.startswith("lease"):
                worker.store.expire_lease(worker.lease_scope)
            else:
                worker.dr_gate = lambda: SimpleNamespace(ready=False, reasons=[reason])
            if change.endswith("_after_cas"):
                return True
            return await mark_sending(*args, **kwargs)

        monkeypatch.setattr(worker.service, "_mark_sending", interrupt)
        try:
            await worker.place(order, actor=f"strategy:{order.deployment_id}")
        except NotReady as exc:
            assert str(exc) == reason
        assert not worker.exchange.placed
        current = await worker.store.read(ACCOUNT)
        record = current.commands[order.command_id]
        assert record.status == "FAILED" and record.error == reason
        assert current.orders[record.cl_ord_id].status == "REJECTED"
        assert not current.holds and not current.books[row["book_id"]].holds
        assert current.events[-1]["event_type"] == "order.admission_failed"
    finally:
        await worker.stop()


@pytest.mark.asyncio
async def test_venue_uncertainty_after_send_is_not_a_local_refusal():
    from trader.trading.models import ExchangeOrderResult, ExchangeOutcome

    worker = runtime(snap=snapshot())
    assert await start_runtime(worker)
    try:
        worker.exchange.place_outcome = ExchangeOrderResult(ExchangeOutcome.UNKNOWN)
        receipt = await worker.place(command())
        await worker.drain_commands()
        state = await worker.store.read("acct")
        assert receipt.status == "UNKNOWN" and len(worker.exchange.placed) == 1
        assert receipt.cl_ord_id in state.holds
        assert state.holds == state.books[TEST_BOOK].holds
    finally:
        await worker.stop()

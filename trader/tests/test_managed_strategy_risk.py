from dataclasses import replace
from decimal import Decimal

import pytest

from trader.trading import core
from trader.trading.models import (
    AccountState,
    BookLedger,
    CommandRecord,
    Execution,
    Hold,
    NotReady,
    PlaceOrderCommand,
    advance_order_status,
)
from trader.trading.risk import RiskPolicy, RiskRejected, SpotRiskEngine
from trader.trading.service import TradingService
from trader.trading.store import MemoryTradingStore

NOW = 1_000_000
ACCOUNT = "binance_spot_demo"
BOOK = "book:alpha"
OTHER = "book:beta"
BUY = PlaceOrderCommand(
    command_id="buy",
    account_id=ACCOUNT,
    symbol="BTCUSDT",
    base_asset="BTC",
    quote_asset="USDT",
    side="BUY",
    qty=Decimal("0.01"),
    price=Decimal("10000"),
    deployment_id="alpha-run",
    order_type="MARKET",
    book_id=BOOK,
    price_source="MARKET_REFERENCE_CLOSED_BAR",
    price_at_ms=NOW,
)
SELL = replace(BUY, command_id="sell", side="SELL")


def _prepare(state):
    state.status = "READY"
    state.reconciliation = {
        "checked_at_ms": NOW,
        "marks": {"BTCUSDT": {"price": "10000", "at_ms": NOW}},
    }
    state.balances = {"BTC": Decimal("1.01"), "USDT": Decimal("2000")}
    state.books = {
        BOOK: BookLedger(BOOK, {"BTC": Decimal("0.01"), "USDT": Decimal("1000")}),
        OTHER: BookLedger(OTHER, {"BTC": Decimal("1"), "USDT": Decimal("1000")}),
    }
    state.control["runtime"] = {
        "owner": "worker",
        "token": 7,
        "strategy_manager": "manager",
        "execution_environment": "demo",
        "deployment_role": "DEMO",
    }
    state.control["managed_strategies"] = {
        "alpha": {
            "book_id": BOOK,
            "status": "RUNNING",
            "deployment_id": "alpha-run",
            "order_qty": "0.010",
            "max_exposure_usdt": "200",
            "owner": "worker",
            "lease_token": "7",
            "manager_id": "manager",
        }
    }


@pytest.fixture
def state():
    account = AccountState(ACCOUNT)
    _prepare(account)
    return account


@pytest.mark.parametrize(
    "changes",
    [
        {"owner": "previous"},
        {"token": 8},
        {"token": "7"},
        {"strategy_manager": "other"},
        {"execution_environment": "live"},
        {"deployment_role": "PROD"},
    ],
)
def test_both_sides_require_the_current_demo_runtime(state, changes):
    state.control["runtime"].update(changes)
    for command in (BUY, SELL):
        with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_RUNTIME_MISMATCH"):
            SpotRiskEngine().evaluate(state, command, NOW)


def test_matching_account_ids_are_not_enough_outside_demo(state):
    state.account_id = "binance_spot"
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_RUNTIME_MISMATCH"):
        SpotRiskEngine().evaluate(state, replace(BUY, account_id=state.account_id), NOW)


@pytest.mark.parametrize("token", [True, 0, -1])
def test_lease_must_be_a_positive_integer_even_if_text_matches(state, token):
    state.control["runtime"]["token"] = token
    state.control["managed_strategies"]["alpha"]["lease_token"] = str(token)
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_RUNTIME_MISMATCH"):
        SpotRiskEngine().evaluate(state, BUY, NOW)


@pytest.mark.parametrize(
    "changes",
    [
        {"deployment_id": "manual"},
        {"symbol": "ETHUSDT"},
        {"base_asset": "ETH"},
        {"quote_asset": "USDC"},
        {"order_type": "LIMIT", "price_source": "SIGNAL_LIMIT"},
        {"settlement": "BASE"},
        {"qty": Decimal("0.005")},
    ],
)
def test_order_must_match_the_running_strategy(state, changes):
    for command in (BUY, SELL):
        with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_ORDER_MISMATCH"):
            SpotRiskEngine().evaluate(state, replace(command, **changes), NOW)


def test_extra_valuation_mark_does_not_grant_order_permission(state):
    state.reconciliation["marks"]["ETHUSDT"] = {"price": "10000", "at_ms": NOW}
    manual = replace(BUY, symbol="ETHUSDT", base_asset="ETH", book_id=OTHER)
    with pytest.raises(RiskRejected, match="SYMBOL_NOT_IN_STRATEGY_SCOPE"):
        SpotRiskEngine().evaluate(state, manual, NOW)


def test_managed_sell_is_capped_by_its_own_net_btc_without_relaxing_buy_size(state):
    book = state.books[BOOK]
    book.balances["BTC"] = Decimal("0.009991")
    state.balances["BTC"] = Decimal("1.009991")
    engine = SpotRiskEngine()
    net = Decimal("0.00999")
    assert engine.evaluate(state, replace(SELL, qty=net), NOW).amount == net
    for invalid in (SELL, replace(SELL, qty=net - Decimal("0.00001")), replace(BUY, qty=net)):
        with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_ORDER_MISMATCH"):
            engine.evaluate(state, invalid, NOW)
    book.holds["pending"] = Hold("BTC", net)
    state.holds["pending"] = Hold("BTC", net)
    with pytest.raises(RiskRejected, match="BOOK_INSUFFICIENT_AVAILABLE_BALANCE"):
        engine.evaluate(state, SELL, NOW)


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "STOPPED"},
        {"strategy_id": "beta"},
        {"owner": ""},
        {"lease_token": 7},
        {"manager_id": None},
        {"deployment_id": " "},
        {"order_qty": "NaN"},
        {"order_qty": 0.01},
        {"max_exposure_usdt": "Infinity"},
        {"max_exposure_usdt": "2_00"},
        {"max_exposure_usdt": "bad"},
        {"max_exposure_usdt": 200},
        {"max_exposure_usdt": "0"},
        {"max_exposure_usdt": "-1"},
    ],
)
def test_invalid_strategy_state_fails_closed_even_on_sell(state, changes):
    state.control["managed_strategies"]["alpha"].update(changes)
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_"):
        SpotRiskEngine().evaluate(state, SELL, NOW)


@pytest.mark.parametrize("registry", [None, [], {"alpha": None}, {"alpha": {}}])
def test_unreadable_book_ownership_is_not_an_empty_registry(state, registry):
    state.control["managed_strategies"] = registry
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_CONFIG_INVALID"):
        SpotRiskEngine().evaluate(state, BUY, NOW)


@pytest.mark.parametrize("changes", [{"deployment_id": "beta-run"}, {"book_id": OTHER}])
def test_ambiguous_book_or_deployment_is_rejected(state, changes):
    registry = state.control["managed_strategies"]
    registry["beta"] = {**registry["alpha"], **changes}
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_CONFIG_INVALID"):
        SpotRiskEngine().evaluate(state, BUY, NOW)


def test_only_a_queued_stop_for_this_strategy_blocks(state):
    stop = CommandRecord(
        "stop", "", "STRATEGY", "", request={"action": "STOP", "strategy_id": "beta"}
    )
    state.commands["stop"] = stop
    engine = SpotRiskEngine()
    assert engine.evaluate(state, BUY, NOW) == Hold("USDT", Decimal("100.1"))
    stop.request["strategy_id"] = "alpha"
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_STOP_PENDING"):
        engine.evaluate(state, SELL, NOW)
    stop.request["action"] = "START"
    assert engine.evaluate(state, BUY, NOW).asset == "USDT"
    stop.request["action"] = "STOP"
    stop.status = "CONFIRMED"
    assert engine.evaluate(state, SELL, NOW) == Hold("BTC", BUY.qty)


def test_unmanaged_books_keep_their_original_rules_without_a_manager(state):
    state.control["runtime"] = None
    other = replace(BUY, book_id=OTHER, deployment_id="manual", qty=Decimal(".02"))
    assert SpotRiskEngine().evaluate(state, other, NOW).amount == Decimal("200.2")
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_RUNTIME_MISMATCH"):
        SpotRiskEngine().evaluate(state, BUY, NOW)
    del state.control["managed_strategies"]
    assert SpotRiskEngine().evaluate(state, BUY, NOW).asset == "USDT"


def test_each_managed_book_uses_its_own_size_inventory_pending_orders_and_cap(state):
    registry = state.control["managed_strategies"]
    registry["beta"] = {
        **registry["alpha"],
        "book_id": OTHER,
        "deployment_id": "beta-run",
        "order_qty": "0.02",
        "max_exposure_usdt": "10200",
    }
    other = replace(BUY, command_id="other", book_id=OTHER, deployment_id="beta-run")
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_ORDER_MISMATCH"):
        SpotRiskEngine().evaluate(state, other, NOW)
    core.reserve_order(state, replace(other, qty=Decimal(".02")), "other-order", RiskPolicy(), NOW)
    assert SpotRiskEngine().evaluate(state, BUY, NOW).amount == Decimal("100.1")
    registry["alpha"]["max_exposure_usdt"] = "199.99"
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_EXPOSURE_LIMIT"):
        SpotRiskEngine().evaluate(state, BUY, NOW)


@pytest.mark.parametrize(
    "mark",
    [
        None,
        {},
        {"price": "10000", "at_ms": NOW - 11},
        {"price": "10000", "at_ms": NOW + 1},
        {"price": "10000", "at_ms": NOW + 0.5},
        {"price": "0", "at_ms": NOW},
        {"price": "NaN", "at_ms": NOW},
        {"price": Decimal("NaN"), "at_ms": NOW},
        {"price": "Infinity", "at_ms": NOW},
        {"price": "bad", "at_ms": NOW},
    ],
)
def test_buy_needs_reliable_mark_even_with_no_btc(state, mark):
    for book in state.books.values():
        book.balances.pop("BTC")
    state.balances.pop("BTC")
    state.reconciliation["marks"]["BTCUSDT"] = mark
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_MARK_INVALID"):
        SpotRiskEngine(RiskPolicy(max_mark_age_ms=10)).evaluate(state, BUY, NOW)


def test_mark_values_book_inventory_not_positions_and_never_traps_a_sell(state):
    engine = SpotRiskEngine(RiskPolicy(max_mark_age_ms=10))
    mark = state.reconciliation["marks"]["BTCUSDT"]
    mark["price"] = Decimal("10000")
    mark["at_ms"] = NOW - 10
    assert engine.evaluate(state, BUY, NOW) == Hold("USDT", Decimal("100.1"))
    mark["price"] = "10000.01"
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_EXPOSURE_LIMIT"):
        engine.evaluate(state, BUY, NOW)
    mark["price"] = "30000"
    assert engine.evaluate(state, SELL, NOW) == Hold("BTC", BUY.qty)
    state.reconciliation["marks"].clear()
    assert engine.evaluate(state, SELL, NOW) == Hold("BTC", BUY.qty)


def test_partial_fill_counts_only_unspent_quote_even_after_requested_base_is_covered(state):
    policy = RiskPolicy()
    engine = SpotRiskEngine(policy)
    order = _reserve_partial_quote_buy(state, policy)
    row = state.control["managed_strategies"]["alpha"]
    row["max_exposure_usdt"] = "320"
    assert engine.evaluate(state, BUY, NOW).asset == "USDT"
    row["max_exposure_usdt"] = "319.99"
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_EXPOSURE_LIMIT"):
        engine.evaluate(state, BUY, NOW)
    advance_order_status(order, "CANCELLED")
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_EXPOSURE_LIMIT"):
        engine.evaluate(state, BUY, NOW)
    core.release_order_hold(state, order)
    assert engine.evaluate(state, BUY, NOW).asset == "USDT"


def _reserve_partial_quote_buy(state, policy):
    order = core.reserve_order(state, replace(BUY, command_id="first"), "first", policy, NOW)
    fill = Execution(ACCOUNT, "first", "BTCUSDT", "fill", BUY.qty, Decimal("8000"))
    core.book_execution(state, fill, policy)
    assert order.remaining_qty == 0 and order.booked_quote == 80
    return order


@pytest.mark.parametrize(
    "limit,reason",
    [
        ("max_gross_notional", "GROSS_EXPOSURE_LIMIT"),
        ("max_symbol_notional", "SYMBOL_EXPOSURE_LIMIT"),
    ],
)
def test_account_limits_count_unspent_quote_across_books(state, limit, reason):
    order = _reserve_partial_quote_buy(state, RiskPolicy())
    other = replace(BUY, book_id=OTHER, deployment_id="manual")
    assert state.balances["BTC"] * BUY.price == 10200
    at_cap = SpotRiskEngine(RiskPolicy(**{limit: Decimal("10320")}))
    assert at_cap.evaluate(state, other, NOW) == Hold("USDT", Decimal("100.1"))
    below_cap = SpotRiskEngine(RiskPolicy(**{limit: Decimal("10310")}))
    with pytest.raises(RiskRejected, match=reason):
        below_cap.evaluate(state, other, NOW)
    core.release_order_hold(state, order)
    with pytest.raises(RiskRejected, match=reason):
        below_cap.evaluate(state, other, NOW)
    advance_order_status(order, "CANCELLED")
    assert below_cap.evaluate(state, other, NOW).asset == "USDT"


def test_missing_holds_do_not_erase_another_live_orders_budget(state):
    order = core.reserve_order(state, replace(BUY, command_id="first"), "first", RiskPolicy(), NOW)
    core.release_order_hold(state, order)
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_EXPOSURE_LIMIT"):
        SpotRiskEngine().evaluate(state, BUY, NOW)


@pytest.mark.parametrize("spent", ["-1", "100.01", "NaN"])
def test_impossible_booked_quote_cannot_reduce_exposure(state, spent):
    order = core.reserve_order(state, replace(BUY, command_id="first"), "first", RiskPolicy(), NOW)
    order.booked_quote = Decimal(spent)
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_EXPOSURE_INVALID"):
        SpotRiskEngine().evaluate(state, BUY, NOW)


def test_exposure_must_not_round_down_to_the_cap(state):
    state.reconciliation["marks"]["BTCUSDT"]["price"] = "10000.00000000000000000000000001"
    with pytest.raises(RiskRejected, match="MANAGED_STRATEGY_EXPOSURE_INVALID"):
        SpotRiskEngine().evaluate(state, BUY, NOW)


@pytest.mark.asyncio
async def test_execution_rechecks_without_double_counting_self_or_losing_other_orders():
    store = MemoryTradingStore()
    service = TradingService(store, exchange=None, clock=lambda: NOW)
    async with store.transaction(ACCOUNT) as state:
        _prepare(state)
        state.control["managed_strategies"]["alpha"]["max_exposure_usdt"] = "300"
        core.reserve_order(state, replace(BUY, command_id="first"), "first", service.policy, NOW)
        core.reserve_order(state, BUY, "second", service.policy, NOW)
        state.commands[BUY.command_id] = CommandRecord(BUY.command_id, "second", "PLACE", "")
    assert await service._admit_queued_place(ACCOUNT, BUY.command_id)
    async with store.transaction(ACCOUNT) as state:
        assert state.holds["second"] == state.books[BOOK].holds["second"]
        state.control["managed_strategies"]["alpha"]["max_exposure_usdt"] = "299"
    assert not await service._admit_queued_place(ACCOUNT, BUY.command_id)
    state = await store.read(ACCOUNT)
    assert state.commands[BUY.command_id].error == "MANAGED_STRATEGY_EXPOSURE_LIMIT"
    assert state.orders["second"].status == "REJECTED"
    assert set(state.holds) == set(state.books[BOOK].holds) == {"first"}


def test_account_book_opposite_and_kill_switch_gates_still_apply(state):
    with pytest.raises(RiskRejected, match="GROSS_EXPOSURE_LIMIT"):
        SpotRiskEngine(RiskPolicy(max_gross_notional=Decimal("10000"))).evaluate(state, BUY, NOW)
    state.external_locked["USDT"] = Decimal("1999")
    with pytest.raises(RiskRejected, match="INSUFFICIENT_AVAILABLE_BALANCE"):
        SpotRiskEngine().evaluate(state, BUY, NOW)
    state.external_locked.clear()
    state.books[BOOK].balances["BTC"] = Decimal("0")
    with pytest.raises(RiskRejected, match="BOOK_INSUFFICIENT_AVAILABLE_BALANCE"):
        SpotRiskEngine().evaluate(state, SELL, NOW)
    state.books[BOOK].balances["BTC"] = BUY.qty
    core.reserve_order(state, BUY, "first", RiskPolicy(), NOW)
    with pytest.raises(RiskRejected, match="BOOK_OPPOSITE_ORDER_IN_FLIGHT"):
        SpotRiskEngine().evaluate(state, SELL, NOW)
    state.control["new_risk_blocked"] = True
    with pytest.raises(NotReady, match="NEW_RISK_BLOCKED"):
        SpotRiskEngine().evaluate(state, SELL, NOW)

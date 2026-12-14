"""Adapter contract tests for Binance spot exchange and snapshot mapping."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

import aiohttp
import pytest

from trader.adapters.broker.spot_execution_adapter import (
    BinanceSpotExchangePort,
    BinanceSpotSnapshotProvider,
)
from trader.core.application.ports import BrokerBusinessError, BrokerNetworkError, BrokerOrder
from trader.core.domain.models.order import OrderSide, OrderStatus, OrderType
from trader.tests.test_trading_service import bootstrap, make_service
from trader.tests.test_trading_service import command as service_command
from trader.trading.models import ExchangeOutcome, PlaceOrderCommand


def broker_order(
    order_id="b-1",
    cl_ord_id="qts-1",
    status=OrderStatus.SUBMITTED,
    filled="0",
    symbol="BTCUSDT",
):
    return BrokerOrder(
        broker_order_id=order_id,
        cl_ord_id=cl_ord_id,
        symbol=symbol,
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        qty=Decimal("1"),
        filled_qty=Decimal(filled),
        average_price=Decimal("100"),
        status=status,
        created_at=datetime.now(timezone.utc),
    )


class FakeBroker:
    def __init__(self):
        self.place_error = None
        self.cancel_error = None
        self.exchange_info_error = None
        self.query_result = broker_order()
        self.account = {
            "balances": [
                {"asset": "USDT", "free": "900", "locked": "100"},
                {"asset": "BTC", "free": "0", "locked": "0"},
            ]
        }
        self.orders = [broker_order()]
        self.all_orders = list(self.orders)
        self.trades = {
            "BTCUSDT": [
                {
                    "id": 7,
                    "orderId": "b-1",
                    "price": "100",
                    "qty": "0.5",
                    "commission": "0.05",
                    "commissionAsset": "USDT",
                    "time": 1_000_100,
                }
            ]
        }
        self.place_calls = []
        self.cancel_calls = []
        self.exchange_info_calls = []
        self.exchange_info = {
            "symbols": [
                {
                    "symbol": "BTCUSDT",
                    "status": "TRADING",
                    "isSpotTradingAllowed": True,
                    "quoteAssetPrecision": 2,
                    "filters": [
                        {"filterType": "LOT_SIZE", "stepSize": "0.00001"},
                        {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                        {"filterType": "NOTIONAL", "minNotional": "10"},
                    ],
                }
            ]
        }

    async def _fetch_account(self):
        return self.account

    async def get_exchange_info(self, symbol=None):
        self.exchange_info_calls.append(symbol)
        if self.exchange_info_error is not None:
            raise self.exchange_info_error
        return self.exchange_info

    async def place_order(self, **kwargs):
        self.place_calls.append(kwargs)
        if self.place_error is not None:
            raise self.place_error
        return broker_order(order_id="b-9", cl_ord_id=kwargs["cl_ord_id"])

    async def cancel_order(self, **kwargs):
        self.cancel_calls.append(kwargs)
        if self.cancel_error is not None:
            raise self.cancel_error
        return True

    async def get_order(self, **kwargs):
        return self.query_result

    async def get_open_orders(self, symbol=None):
        return self.orders

    async def get_all_orders(self, symbol, start_time_ms=None, limit=1000):
        return self.all_orders

    async def get_my_trades(self, symbol, start_time_ms=None, from_id=None, limit=1000):
        return self.trades.get(symbol, [])

    async def get_ticker_prices(self, symbols):
        return {symbol: Decimal("100") for symbol in symbols}


def command():
    return PlaceOrderCommand(
        command_id="cmd-1",
        account_id="acct",
        symbol="BTCUSDT",
        base_asset="BTC",
        quote_asset="USDT",
        side="BUY",
        qty=Decimal("1"),
        price=Decimal("100"),
        order_type="LIMIT",
        book_id="book:test",
        price_source="SIGNAL_LIMIT",
        price_at_ms=1_000_000,
    )


@pytest.mark.asyncio
async def test_snapshot_reports_open_orders_as_adoptable_venue_orders():
    broker = FakeBroker()
    provider = BinanceSpotSnapshotProvider(
        broker, account_id="acct", symbols=["BTCUSDT"], clock=lambda: 1_000_100
    )

    snapshot = await provider.build()

    # A placement in flight is visible at the venue before the local order
    # transaction commits. It must be adoptable, not reported as foreign.
    assert any(order.cl_ord_id == "qts-1" for order in snapshot.venue_orders)


@pytest.mark.asyncio
async def test_open_order_is_adoptable_even_when_order_history_omits_it():
    broker = FakeBroker()
    # The venue's open-order list is authoritative for a placement that the
    # order-history endpoint has not surfaced yet.
    broker.all_orders = []
    provider = BinanceSpotSnapshotProvider(
        broker, account_id="acct", symbols=["BTCUSDT"], clock=lambda: 1_000_100
    )

    snapshot = await provider.build()

    assert any(order.cl_ord_id == "qts-1" for order in snapshot.venue_orders)


@pytest.mark.asyncio
async def test_place_outcomes_are_translated_to_port_results():
    broker = FakeBroker()
    port = BinanceSpotExchangePort(broker)
    accepted = await port.place_order(command(), "qts-1")
    assert accepted.outcome == ExchangeOutcome.ACCEPTED
    assert accepted.broker_order_id == "b-9"
    assert broker.place_calls[0]["cl_ord_id"] == "qts-1"

    broker.place_error = BrokerBusinessError("insufficient balance")
    assert (await port.place_order(command(), "qts-2")).outcome == ExchangeOutcome.REJECTED

    broker.place_error = BrokerNetworkError("timeout")
    assert (await port.place_order(command(), "qts-3")).outcome == ExchangeOutcome.UNKNOWN

    broker.place_error = aiohttp.ClientError("connection reset")
    assert (await port.place_order(command(), "qts-4")).outcome == ExchangeOutcome.UNKNOWN

    broker.place_error = RuntimeError("unexpected")
    assert (await port.place_order(command(), "qts-5")).outcome == ExchangeOutcome.UNAVAILABLE


@pytest.mark.asyncio
async def test_cancel_and_query_outcomes():
    broker = FakeBroker()
    port = BinanceSpotExchangePort(broker)
    assert (
        await port.cancel_order("acct", "qts-1", "c-1", "BTCUSDT")
    ).outcome == ExchangeOutcome.ACCEPTED
    assert broker.cancel_calls[0]["symbol"] == "BTCUSDT"

    broker.cancel_error = BrokerBusinessError("Unknown order sent")
    assert (
        await port.cancel_order("acct", "qts-1", "c-2", "BTCUSDT")
    ).outcome == ExchangeOutcome.NOT_FOUND

    broker.cancel_error = BrokerNetworkError("timeout")
    assert (
        await port.cancel_order("acct", "qts-1", "c-3", "BTCUSDT")
    ).outcome == ExchangeOutcome.UNKNOWN

    assert (await port.query_order("acct", "qts-1", "BTCUSDT")).outcome == ExchangeOutcome.ACCEPTED
    broker.query_result = None
    assert (await port.query_order("acct", "qts-1", "BTCUSDT")).outcome == ExchangeOutcome.NOT_FOUND


@pytest.mark.asyncio
async def test_snapshot_uses_total_balance_and_reports_trades():
    broker = FakeBroker()
    provider = BinanceSpotSnapshotProvider(
        broker, account_id="acct", symbols=["BTCUSDT"], clock=lambda: 1_000_100
    )
    snapshot = await provider.build()
    assert snapshot.complete is True
    assert snapshot.balances["USDT"] == Decimal("1000")
    assert snapshot.external_locked == {}
    assert snapshot.open_orders[0].cl_ord_id == "qts-1"
    assert snapshot.open_orders[0].status == "OPEN"
    assert snapshot.marks["BTCUSDT"]["price"] == Decimal("100")
    assert len(snapshot.executions) == 1
    execution = snapshot.executions[0]
    assert execution.exec_id == "7"
    assert execution.cl_ord_id == "qts-1"
    assert execution.qty == Decimal("0.5")
    assert execution.fee == Decimal("0.05")


@pytest.mark.asyncio
async def test_snapshot_is_incomplete_when_pagination_or_order_mapping_is_missing():
    broker = FakeBroker()
    truncated = BinanceSpotSnapshotProvider(
        broker, account_id="acct", symbols=["BTCUSDT"], clock=lambda: 1_000_100, page_limit=1
    )
    assert (await truncated.build()).complete is False

    broker.orders = [broker_order(order_id="other")]
    broker.trades = {"BTCUSDT": [{"id": 1, "orderId": 999, "qty": "1", "price": "1"}]}
    unmapped = BinanceSpotSnapshotProvider(
        broker, account_id="acct", symbols=["BTCUSDT"], clock=lambda: 1_000_100
    )
    assert (await unmapped.build()).complete is False


@pytest.mark.asyncio
async def test_snapshot_timestamp_uses_the_venue_clock_when_the_clock_is_async():
    """Snapshot time must not mix the local clock with venue time."""
    broker = FakeBroker()

    async def venue_clock():
        return 2_000_500

    provider = BinanceSpotSnapshotProvider(
        broker, account_id="acct", symbols=["BTCUSDT"], clock=venue_clock
    )
    snapshot = await provider.build()
    assert snapshot.checked_at_ms == 2_000_500
    # A later snapshot must never move backwards, even with a lagging clock.
    lagging = BinanceSpotSnapshotProvider(
        broker, account_id="acct", symbols=["BTCUSDT"], clock=venue_clock
    )
    await lagging.build()
    assert (await lagging.build()).checked_at_ms >= 2_000_500


@pytest.mark.asyncio
async def test_snapshot_reports_our_own_closed_orders_but_not_foreign_ones():
    broker = FakeBroker()
    broker.orders = []
    broker.all_orders = [
        broker_order(order_id="b-2", cl_ord_id="qts-cancelled", status=OrderStatus.CANCELLED),
        broker_order(order_id="b-3", cl_ord_id="foreign-order", status=OrderStatus.FILLED),
    ]
    provider = BinanceSpotSnapshotProvider(
        broker, account_id="acct", symbols=["BTCUSDT"], clock=lambda: 1_000_100
    )
    snapshot = await provider.build()
    observed = {item.cl_ord_id: item.status for item in snapshot.open_orders}
    assert observed.get("qts-cancelled") == "CANCELLED"
    assert "foreign-order" not in observed


@pytest.mark.asyncio
async def test_market_buy_rounds_the_quote_amount_to_the_asset_precision():
    broker = FakeBroker()
    port = BinanceSpotExchangePort(broker)
    result = await port.place_order(
        PlaceOrderCommand(
            command_id="cmd-m",
            account_id="acct",
            symbol="BTCUSDT",
            base_asset="BTC",
            quote_asset="USDT",
            side="BUY",
            qty=Decimal("0.0002"),
            price=Decimal("77551.96"),
            order_type="MARKET",
            book_id="book:test",
            price_source="MARKET_REFERENCE_TICKER",
            price_at_ms=1_000_000,
        ),
        "qts-m",
    )
    assert result.outcome == ExchangeOutcome.ACCEPTED
    sent = broker.place_calls[0]
    assert sent["quote_qty"] == Decimal("15.51")
    assert sent["qty"] == Decimal("0.00020")


@pytest.mark.asyncio
async def test_market_sell_quantity_is_floored_to_the_step_size():
    broker = FakeBroker()
    port = BinanceSpotExchangePort(broker)
    await port.place_order(
        PlaceOrderCommand(
            command_id="cmd-s",
            account_id="acct",
            symbol="BTCUSDT",
            base_asset="BTC",
            quote_asset="USDT",
            side="SELL",
            qty=Decimal("0.001234567"),
            price=Decimal("77551.96"),
            order_type="MARKET",
            book_id="book:test",
            price_source="MARKET_REFERENCE_TICKER",
            price_at_ms=1_000_000,
        ),
        "qts-s",
    )
    assert broker.place_calls[0]["qty"] == Decimal("0.00123")


@pytest.mark.asyncio
async def test_limit_below_minimum_notional_is_rejected_without_sending():
    broker = FakeBroker()
    port = BinanceSpotExchangePort(broker)
    result = await port.place_order(
        PlaceOrderCommand(
            command_id="cmd-small",
            account_id="acct",
            symbol="BTCUSDT",
            base_asset="BTC",
            quote_asset="USDT",
            side="BUY",
            qty=Decimal("0.0001"),
            price=Decimal("100"),
            order_type="LIMIT",
            book_id="book:test",
            price_source="SIGNAL_LIMIT",
            price_at_ms=1_000_000,
        ),
        "qts-small",
    )
    assert result.outcome == ExchangeOutcome.REJECTED
    assert "NOTIONAL_BELOW_MINIMUM" in result.reason
    assert broker.place_calls == []


def test_expired_in_match_is_classified_as_terminal_cancel() -> None:
    """Binance STP can report EXPIRED_IN_MATCH for a resting order.

    The recovery backfill must classify that terminal status instead of raising
    and making the whole account unreadable.
    """
    from trader.adapters.broker.binance_spot_demo_broker import (
        BinanceSpotDemoBroker,
        BinanceSpotDemoBrokerConfig,
    )

    broker = BinanceSpotDemoBroker(BinanceSpotDemoBrokerConfig(api_key="test", secret_key="test"))
    assert broker._parse_order_status("EXPIRED_IN_MATCH") == OrderStatus.CANCELLED


@pytest.mark.asyncio
async def test_fetch_trades_filters_retained_history_before_the_lookback() -> None:
    """A sandbox may return retained trades even when startTime is supplied.

    Trades before the recovery window are already represented by opening
    balances; replaying them into a fresh ledger creates UNBOOKED_EXECUTIONS.
    """
    broker = FakeBroker()
    broker.trades["BTCUSDT"] = [
        {
            "id": 1,
            "orderId": "old-order",
            "price": "90",
            "qty": "0.1",
            "commission": "0.01",
            "commissionAsset": "USDT",
            "time": 1_000_000,
        },
        {
            "id": 2,
            "orderId": "new-order",
            "price": "100",
            "qty": "0.1",
            "commission": "0.01",
            "commissionAsset": "USDT",
            "time": 2_000_000,
        },
    ]
    provider = BinanceSpotSnapshotProvider(
        broker, account_id="acct", symbols=["BTCUSDT"], clock=lambda: 2_000_100
    )
    trades, complete = await provider.fetch_trades("BTCUSDT", 1_500_000)
    assert complete is True
    assert [trade["id"] for trade in trades] == [2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status", ["BREAK", "HALT", "UNKNOWN", None, " trading ", "trading", "TRADING "]
)
async def test_symbol_must_be_live_trading_before_any_send(status):
    broker = FakeBroker()
    symbol_info = {"symbol": "BTCUSDT", "quoteAssetPrecision": 2}
    if status is not None:
        symbol_info["status"] = status
    broker.exchange_info = {"symbols": [symbol_info]}
    port = BinanceSpotExchangePort(broker)

    result = await port.place_order(command(), "qts-halt")

    assert result.outcome == ExchangeOutcome.REJECTED
    assert "SYMBOL_NOT_TRADING" in result.reason
    assert broker.place_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "symbols",
    [
        [],
        [{"symbol": "ETHUSDT", "status": "TRADING", "quoteAssetPrecision": 2}],
    ],
)
async def test_exchange_info_must_describe_the_requested_symbol(symbols):
    broker = FakeBroker()
    broker.exchange_info = {"symbols": symbols}
    port = BinanceSpotExchangePort(broker)

    result = await port.place_order(command(), "qts-mismatch")

    assert result.outcome == ExchangeOutcome.REJECTED
    assert "SYMBOL_NOT_FOUND:BTCUSDT" in result.reason
    assert broker.place_calls == []


@pytest.mark.asyncio
async def test_explicitly_disabled_spot_market_is_rejected_locally():
    broker = FakeBroker()
    broker.exchange_info["symbols"][0]["isSpotTradingAllowed"] = False
    port = BinanceSpotExchangePort(broker)

    result = await port.place_order(command(), "qts-spot-disabled")

    assert result.outcome == ExchangeOutcome.REJECTED
    assert "SPOT_TRADING_NOT_ALLOWED" in result.reason
    assert broker.place_calls == []


@pytest.mark.asyncio
async def test_each_send_reads_live_exchange_info_and_recovers_after_trading_resumes():
    broker = FakeBroker()
    trading = broker.exchange_info
    halted = {"symbols": [{"symbol": "BTCUSDT", "status": "HALT", "quoteAssetPrecision": 2}]}
    port = BinanceSpotExchangePort(broker)

    first = await port.place_order(command(), "qts-1")
    assert first.outcome == ExchangeOutcome.ACCEPTED

    broker.exchange_info = halted
    blocked = await port.place_order(command(), "qts-2")
    assert blocked.outcome == ExchangeOutcome.REJECTED
    assert "SYMBOL_NOT_TRADING:HALT" in blocked.reason
    assert len(broker.place_calls) == 1

    broker.exchange_info = trading
    resumed = await port.place_order(command(), "qts-3")
    assert resumed.outcome == ExchangeOutcome.ACCEPTED
    assert len(broker.place_calls) == 2
    assert broker.exchange_info_calls == ["BTCUSDT", "BTCUSDT", "BTCUSDT"]


@pytest.mark.asyncio
async def test_cancel_and_query_are_not_gated_by_the_new_order_symbol_check():
    broker = FakeBroker()
    broker.exchange_info = {"symbols": [{"symbol": "BTCUSDT", "status": "HALT"}]}
    port = BinanceSpotExchangePort(broker)

    assert (await port.cancel_order("acct", "qts-1", "c-1", "BTCUSDT")).outcome == (
        ExchangeOutcome.ACCEPTED
    )
    assert (await port.query_order("acct", "qts-1", "BTCUSDT")).outcome == (
        ExchangeOutcome.ACCEPTED
    )
    assert broker.exchange_info_calls == []


@pytest.mark.asyncio
async def test_local_rejection_releases_the_hold_and_network_uncertainty_keeps_it():
    broker = FakeBroker()
    service = make_service(exchange=BinanceSpotExchangePort(broker))
    await bootstrap(service)

    broker.exchange_info = {"symbols": [{"symbol": "BTCUSDT", "status": "HALT"}]}
    rejected = await service.place(service_command(command_id="cmd-halt"))
    assert rejected.status == "FAILED"
    assert rejected.order_status == "REJECTED"
    assert "SYMBOL_NOT_TRADING:HALT" in rejected.error
    assert broker.place_calls == []
    assert not (await service.store.read("acct")).holds

    broker.exchange_info = {
        "symbols": [
            {
                "symbol": "BTCUSDT",
                "status": "TRADING",
                "quoteAssetPrecision": 2,
                "filters": [
                    {"filterType": "LOT_SIZE", "stepSize": "0.00001"},
                    {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                    {"filterType": "NOTIONAL", "minNotional": "10"},
                ],
            }
        ]
    }
    accepted = await service.place(service_command(command_id="cmd-live"))
    assert accepted.status == "CONFIRMED"
    assert len(broker.place_calls) == 1

    broker.exchange_info_error = BrokerNetworkError("exchange info timeout")
    uncertain = await service.place(service_command(command_id="cmd-net"))
    assert uncertain.status == "UNKNOWN"
    assert uncertain.cl_ord_id in (await service.store.read("acct")).holds
    assert len(broker.place_calls) == 1


@pytest.mark.asyncio
async def test_duplicate_matching_symbol_rows_are_ambiguous_and_never_sent():
    broker = FakeBroker()
    broker.exchange_info = {
        "symbols": [
            {"symbol": "BTCUSDT", "status": "TRADING", "isSpotTradingAllowed": True},
            {"symbol": "BTCUSDT", "status": "HALT", "isSpotTradingAllowed": True},
        ]
    }
    port = BinanceSpotExchangePort(broker)

    result = await port.place_order(command(), "qts-duplicate")

    assert result.outcome == ExchangeOutcome.REJECTED
    assert "SYMBOL_AMBIGUOUS:BTCUSDT" in result.reason
    assert broker.place_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["false", "true", 0, 1, None])
async def test_spot_permission_flag_must_be_boolean_true_when_present(flag):
    broker = FakeBroker()
    broker.exchange_info["symbols"][0]["isSpotTradingAllowed"] = flag
    port = BinanceSpotExchangePort(broker)

    result = await port.place_order(command(), "qts-flag")

    assert result.outcome == ExchangeOutcome.REJECTED
    assert "SPOT_TRADING" in result.reason
    assert broker.place_calls == []


@pytest.mark.asyncio
async def test_missing_spot_permission_flag_stays_compatible():
    broker = FakeBroker()
    del broker.exchange_info["symbols"][0]["isSpotTradingAllowed"]
    port = BinanceSpotExchangePort(broker)

    result = await port.place_order(command(), "qts-flag-absent")

    assert result.outcome == ExchangeOutcome.ACCEPTED
    assert len(broker.place_calls) == 1


@pytest.mark.asyncio
async def test_a_single_target_row_is_valid_beside_other_symbols():
    broker = FakeBroker()
    target = dict(broker.exchange_info["symbols"][0])
    broker.exchange_info = {
        "symbols": [
            {"symbol": "ETHUSDT", "status": "BREAK"},
            target,
        ]
    }
    port = BinanceSpotExchangePort(broker)

    result = await port.place_order(command(), "qts-multi")

    assert result.outcome == ExchangeOutcome.ACCEPTED
    assert len(broker.place_calls) == 1


@pytest.mark.asyncio
async def test_symbol_comparison_uses_the_broker_normalisation():
    broker = FakeBroker()
    port = BinanceSpotExchangePort(broker)

    result = await port.place_order(replace(command(), symbol="btc-usdt"), "qts-normalised")

    assert result.outcome == ExchangeOutcome.ACCEPTED
    assert len(broker.place_calls) == 1

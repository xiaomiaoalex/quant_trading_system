import json
from decimal import Decimal, localcontext
from statistics import mean, stdev

import pytest

from trader.trading.strategy_performance import (
    performance_view,
    settled_performance,
    update_performance,
)

MINUTE_MS = 60_000
START_MS = 1_700_000_000_123


def _record(state: dict | None, minute: int, equity: int, benchmark: int) -> dict:
    return update_performance(
        state,
        at_ms=START_MS + minute * MINUTE_MS,
        equity=Decimal(equity),
        benchmark=Decimal(benchmark),
    )


def test_empty_and_first_observation_have_strict_views():
    assert performance_view(None) == {
        "initial_equity": None,
        "equity": None,
        "pnl": None,
        "total_return": None,
        "max_drawdown": None,
        "sharpe": None,
        "information_ratio": None,
        "benchmark_return": None,
        "samples": 0,
        "as_of_ms": None,
        "curve": [],
    }
    state = _record(None, 0, 100, 200)
    assert performance_view(state) == {
        "initial_equity": "100",
        "equity": "100",
        "pnl": "0",
        "total_return": "0",
        "max_drawdown": "0",
        "sharpe": None,
        "information_ratio": None,
        "benchmark_return": "0",
        "samples": 0,
        "as_of_ms": START_MS,
        "curve": [{"at_ms": START_MS, "equity": "100"}],
    }


def test_gap_marks_equity_without_backfilling_or_shifting_the_minute_grid():
    first = _record(None, 0, 100, 200)
    peak = _record(first, 1, 120, 180)
    frozen = json.dumps(peak)
    state = _record(peak, 4, 90, 195)
    assert json.dumps(peak) == frozen
    assert performance_view(state)["samples"] == 1
    for minute in (4, 3, 0):
        ignored = _record(state, minute, 999, 999)
        assert ignored == state and ignored is not state
    off_grid = update_performance(
        state, at_ms=START_MS + 5 * MINUTE_MS - 1, equity=Decimal(1), benchmark=Decimal(1)
    )
    assert off_grid == state
    state = _record(state, 5, 108, 210)
    view = performance_view(state)
    assert view["samples"] == 2
    assert view["as_of_ms"] == START_MS + 5 * MINUTE_MS
    assert view["pnl"] == "8"
    assert view["total_return"] == "0.08"
    assert view["max_drawdown"] == "0.25"
    assert view["benchmark_return"] == "0.05"
    assert [point["equity"] for point in view["curve"]] == ["100", "120", "90", "108"]
    view["curve"][0]["equity"] = "999"
    assert performance_view(state)["curve"][0]["equity"] == "100"


def test_ratios_match_batch_sample_statistics_across_gap_restart_and_curve_eviction():
    state = None
    returns = []
    active = []
    for index in range(91):
        minute = index if index < 10 else index + 3
        equity = 10_000 + index * 3 + index % 5 * 11
        price = 60_000 + index * 25 + index % 7 * 53
        if index not in (0, 10):
            change = Decimal(equity - last_equity) / last_equity
            returns.append(change)
            active.append(change - Decimal(price - last_price) / last_price)
        last_equity, last_price = equity, price
        state = json.loads(json.dumps(_record(state, minute, equity, price), allow_nan=False))
        view = performance_view(state)
        assert view["samples"] == len(returns)
        if len(returns) < 30:
            assert view["sharpe"] is view["information_ratio"] is None
        else:
            for field, series in (("sharpe", returns), ("information_ratio", active)):
                expected = mean(series) / stdev(series) * Decimal(365 * 1440).sqrt()
                assert Decimal(view[field]) == pytest.approx(expected, abs=Decimal("1e-20"))
    assert len(view["curve"]) == 60
    assert view["curve"][0]["at_ms"] == START_MS + 34 * MINUTE_MS
    assert view["curve"][-1]["at_ms"] == START_MS + 93 * MINUTE_MS


def test_eviction_preserves_initial_values_peak_and_worst_drawdown():
    state = _record(None, 0, 100, 200)
    state = _record(state, 1, 200, 220)
    for minute in range(2, 70):
        state = _record(state, minute, 150, 210)
    state = _record(state, 70, 80, 180)
    for minute in range(71, 140):
        state = _record(state, minute, 90, 150)
    view = performance_view(state)
    assert view["samples"] == 139
    assert view["initial_equity"] == "100"
    assert view["pnl"] == "-10"
    assert view["total_return"] == "-0.1"
    assert view["benchmark_return"] == "-0.25"
    assert view["max_drawdown"] == "0.6"


def test_zero_variance_is_checked_separately_for_strategy_and_active_returns():
    tracking = constant = flat = None
    for minute in range(31):
        price = 100 + minute % 3
        tracking = _record(tracking, minute, 2 * price, price)
        constant = _record(constant, minute, 2**minute, 100)
        flat = _record(flat, minute, 100, price)
    assert performance_view(tracking)["sharpe"] is not None
    assert performance_view(tracking)["information_ratio"] is None
    assert performance_view(constant)["sharpe"] is None
    assert performance_view(constant)["information_ratio"] is None
    assert performance_view(flat)["sharpe"] is None
    assert performance_view(flat)["information_ratio"] is not None


def test_zero_equity_records_total_loss_but_cannot_start_a_return():
    state = _record(None, 0, 100, 200)
    state = _record(state, 1, 0, 200)
    state = _record(state, 2, 0, 190)
    view = performance_view(state)
    assert view["total_return"] == "-1"
    assert view["max_drawdown"] == "1"
    assert view["samples"] == 1


def test_zero_initial_equity_has_no_return_or_drawdown_denominator():
    view = performance_view(_record(None, 0, 0, 200))
    assert view["equity"] == view["pnl"] == "0"
    assert view["total_return"] is view["max_drawdown"] is None


def test_small_book_changes_survive_json_and_low_caller_precision():
    with localcontext(prec=6):
        state = _record(None, 0, 1_000_000_000, 60_000)
        state = update_performance(
            json.loads(json.dumps(state)),
            at_ms=START_MS + MINUTE_MS,
            equity=Decimal("1000000000.00000001"),
            benchmark=Decimal("60000.01"),
        )
        view = performance_view(state)
    assert view["pnl"] == "0.00000001"
    assert Decimal(view["total_return"]) == Decimal("1e-17")
    assert Decimal(view["benchmark_return"]) > 0


def test_stopped_equity_includes_opening_inventory_and_booked_fees_without_replaying_returns():
    state = _record(None, 0, 100, 100)
    state["opening_btc"] = "0.5"
    state = _record(state, 1, 110, 120)
    before = json.dumps(state)
    end = START_MS + 2 * MINUTE_MS
    entries = [
        {"asset": "BTC", "delta": "-0.1", "occurred_at_ms": end},
        {"asset": "USDT", "delta": "11", "occurred_at_ms": end},
        {"asset": "BTC", "delta": "-0.001", "occurred_at_ms": end},
    ]
    settled = settled_performance(state, at_ms=end - 1, entries=entries)
    assert json.dumps(state) == before
    view = performance_view(settled)
    assert view["equity"] == "108.88" and view["pnl"] == "8.88"
    assert view["total_return"] == "0.0888" and view["benchmark_return"] == "0.2"
    assert view["samples"] == 1 and view["as_of_ms"] == end
    assert view["curve"][-1] == {"at_ms": end, "equity": "108.88"}
    assert Decimal(view["max_drawdown"]) == pytest.approx(Decimal("1.12") / 110)
    assert settled["returns"] == state["returns"]
    assert settled["active_returns"] == state["active_returns"]
    assert settled_performance(state, at_ms=end - 1, entries=entries) == settled


def test_same_bar_settlement_does_not_duplicate_points_or_invent_unsupported_asset_marks():
    state = _record(None, 0, 100, 100)
    state["opening_btc"] = "0"
    charge = {"asset": "USDT", "delta": "-0.01", "occurred_at_ms": START_MS}
    settled = settled_performance(state, at_ms=START_MS, entries=[charge])
    view = performance_view(settled)
    assert view["curve"] == [{"at_ms": START_MS, "equity": "99.99"}]
    assert view["initial_equity"] == "100" and view["samples"] == 0
    charge["asset"] = "BNB"
    assert settled_performance(state, at_ms=START_MS, entries=[charge]) is None


def test_fee_free_late_fill_advances_settlement_time_without_sampling_a_flat_minute():
    state = _record(None, 0, 100, 100)
    state["opening_btc"] = "0"
    filled = START_MS + 1234
    entries = [
        {"asset": "BTC", "delta": "0.1", "occurred_at_ms": filled},
        {"asset": "USDT", "delta": "-10", "occurred_at_ms": filled},
    ]
    view = performance_view(settled_performance(state, at_ms=START_MS, entries=entries))
    assert view["as_of_ms"] == filled
    assert view["equity"] == "100" and view["pnl"] == "0" and view["samples"] == 0


@pytest.mark.parametrize(
    ("equity", "benchmark"),
    [("NaN", "1"), ("-1", "1"), ("1", "Infinity"), ("1", "0"), ("1", "-1")],
)
def test_invalid_spot_values_are_not_persisted(equity, benchmark):
    with pytest.raises(ValueError):
        update_performance(None, at_ms=0, equity=Decimal(equity), benchmark=Decimal(benchmark))

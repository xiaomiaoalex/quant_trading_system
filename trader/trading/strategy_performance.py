"""Streaming performance for one spot book without external cash flows."""

from copy import deepcopy
from decimal import Context, Decimal, localcontext

from trader.trading.datasets import INTERVAL_MS, decimal_text

_MINUTE_MS = INTERVAL_MS["1m"]
_CURVE_LIMIT = 60
_MIN_SAMPLES = 30
_MINUTES_PER_YEAR = Decimal(365 * 1440)
_CONTEXT = Context(prec=50)


def _observe(moments: dict[str, str], value: Decimal, count: int) -> None:
    """Welford update with the shared count of paired one-minute returns."""
    mean = Decimal(moments["mean"])
    delta = value - mean
    mean += delta / count
    moments["mean"] = str(mean)
    moments["m2"] = str(Decimal(moments["m2"]) + delta * (value - mean))


def _annualized_ratio(moments: dict[str, str], count: int) -> str | None:
    if count < _MIN_SAMPLES:
        return None
    variance = Decimal(moments["m2"]) / (count - 1)
    if variance <= 0:
        return None
    return decimal_text(Decimal(moments["mean"]) * (_MINUTES_PER_YEAR / variance).sqrt())


def update_performance(
    previous: dict | None, *, at_ms: int, equity: Decimal, benchmark: Decimal
) -> dict:
    """Accept only forward observations on the first mark's minute grid."""
    if type(at_ms) is not int or at_ms < 0:
        raise ValueError("Expected a non-negative millisecond timestamp")
    if not equity.is_finite() or equity < 0:
        raise ValueError("Expected finite non-negative spot equity")
    if not benchmark.is_finite() or benchmark <= 0:
        raise ValueError("Expected a finite positive benchmark price")

    with localcontext(_CONTEXT):
        point = {"at_ms": at_ms, "equity": decimal_text(equity)}
        if not previous:
            return {
                "initial_equity": point["equity"],
                "initial_benchmark": decimal_text(benchmark),
                "benchmark": decimal_text(benchmark),
                "peak_equity": point["equity"],
                "max_drawdown": "0" if equity else None,
                "samples": 0,
                "returns": {"mean": "0", "m2": "0"},
                "active_returns": {"mean": "0", "m2": "0"},
                "curve": [point],
            }

        state = deepcopy(previous)
        last = state["curve"][-1]
        elapsed = at_ms - last["at_ms"]
        if elapsed <= 0 or elapsed % _MINUTE_MS:
            return state

        last_equity = Decimal(last["equity"])
        if elapsed == _MINUTE_MS and last_equity > 0:
            last_price = Decimal(state["benchmark"])
            change = (equity - last_equity) / last_equity
            passive = (benchmark - last_price) / last_price
            state["samples"] += 1
            _observe(state["returns"], change, state["samples"])
            _observe(state["active_returns"], change - passive, state["samples"])

        peak = max(Decimal(state["peak_equity"]), equity)
        if peak > 0:
            drawdown = (peak - equity) / peak
            state["max_drawdown"] = decimal_text(max(Decimal(state["max_drawdown"] or 0), drawdown))
        state["peak_equity"] = decimal_text(peak)
        state["benchmark"] = decimal_text(benchmark)
        state["curve"] = (state["curve"] + [point])[-_CURVE_LIMIT:]
        return state


def performance_view(state: dict | None) -> dict:
    """Expose decimal strings in USDT and fractional rates, never internal moments."""
    if not state:
        return {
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

    with localcontext(_CONTEXT):
        last = state["curve"][-1]
        initial = Decimal(state["initial_equity"])
        pnl = Decimal(last["equity"]) - initial
        price = Decimal(state["benchmark"])
        start_price = Decimal(state["initial_benchmark"])
        count = state["samples"]
        return {
            "initial_equity": state["initial_equity"],
            "equity": last["equity"],
            "pnl": decimal_text(pnl),
            "total_return": decimal_text(pnl / initial) if initial else None,
            "max_drawdown": state["max_drawdown"],
            "sharpe": _annualized_ratio(state["returns"], count),
            "information_ratio": _annualized_ratio(state["active_returns"], count),
            "benchmark_return": decimal_text((price - start_price) / start_price),
            "samples": count,
            "as_of_ms": last["at_ms"],
            "curve": deepcopy(state["curve"]),
        }

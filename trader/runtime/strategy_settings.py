"""Shared opt-in checks for the Spot Demo worker and its release preflight."""

from __future__ import annotations

import json
from collections.abc import Mapping


def manager_checks(environ: Mapping[str, str]) -> list[tuple[str, str, bool]]:
    setting = environ.get("QTS_DEMO_STRATEGY_MANAGER", "")
    checks = [
        ("QTS_DEMO_STRATEGY_MANAGER", "STRATEGY_MANAGER_SETTING_INVALID", setting in {"", "0", "1"})
    ]
    if setting != "1":
        return checks
    try:
        instruments = json.loads(environ.get("QTS_INSTRUMENTS", ""))
    except ValueError:
        instruments = None
    symbols = environ.get("QTS_SYMBOLS", "").split(",")
    coverage = set(symbols)
    return checks + [
        ("BINANCE_ENV", "BINANCE_ENV_NOT_DEMO", environ.get("BINANCE_ENV") == "demo"),
        (
            "QTS_ACCOUNT_ID",
            "STRATEGY_MANAGER_ACCOUNT_INVALID",
            environ.get("QTS_ACCOUNT_ID") == "binance_spot_demo",
        ),
        (
            "QTS_STRATEGY_MODULE",
            "STRATEGY_MODULE_INCOMPATIBLE",
            not environ.get("QTS_STRATEGY_MODULE"),
        ),
        (
            "QTS_STRATEGY_CONFIG",
            "STRATEGY_CONFIG_INCOMPATIBLE",
            environ.get("QTS_STRATEGY_CONFIG", "") in {"", "{}"},
        ),
        (
            "QTS_DEPLOYMENT_ID",
            "STRATEGY_DEPLOYMENT_INCOMPATIBLE",
            not environ.get("QTS_DEPLOYMENT_ID"),
        ),
        (
            "QTS_STRATEGY_WARMUP_EVENTS",
            "STRATEGY_WARMUP_INCOMPATIBLE",
            environ.get("QTS_STRATEGY_WARMUP_EVENTS", "") in {"", "0"},
        ),
        (
            "QTS_SYMBOLS",
            "STRATEGY_MANAGER_SYMBOLS_INVALID",
            "BTCUSDT" in coverage
            and len(coverage) == len(symbols)
            and coverage <= {"BTCUSDT", "ETHUSDT", "USDCUSDT"},
        ),
        (
            "QTS_INSTRUMENTS",
            "STRATEGY_MANAGER_INSTRUMENTS_INVALID",
            instruments == {symbol: [symbol.removesuffix("USDT"), "USDT"] for symbol in coverage},
        ),
    ]

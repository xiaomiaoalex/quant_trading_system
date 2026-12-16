"""Seed once or inspect the blocked, pre-execution Binance Spot Demo account."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Mapping
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from trader.runtime.credentials import CredentialBoundaryError, assert_control_credentials_absent
from trader.trading import migrations
from trader.trading.books import migrate_book_ledger
from trader.trading.models import AccountState, CommandRecord, json_value
from trader.trading.postgres import PostgresTradingStore
from trader.trading.service import TradingService

ACCOUNT_ID = "binance_spot_demo"
COMMAND_ID = "demo-bootstrap-block-v1"
ACTOR = "demo-bootstrap"
ACTION = "BLOCK_NEW_RISK"
MODES = ("seed", "verify")
SINGLETONS = ("trading_accounts", "trading_commands", "trading_events", "trading_outbox")
EMPTY = (
    "trading_runtime_leases",
    "trading_executions",
    "trading_ledger",
    "trading_order_projection",
)
TABLES = (*SINGLETONS, *EMPTY, "trading_schema_migrations")


class BootstrapRefused(RuntimeError):
    """Only fixed, non-sensitive reason codes may cross the CLI boundary."""


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _binding(env: Mapping[str, str]) -> str:
    try:
        assert_control_credentials_absent(env)
    except CredentialBoundaryError:
        raise BootstrapRefused("CONTROL_EXCHANGE_CREDENTIALS_PRESENT") from None
    required = {
        "BINANCE_ENV": "demo",
        "QTS_ACCOUNT_ID": ACCOUNT_ID,
        "QTS_DR_REQUIRED": "1",
    }
    patterns = {
        "QTS_COMPOSE_PROJECT": r"qts_demo(?:_[a-z0-9][a-z0-9_-]*)?",
        "QTS_RELEASE_ID": r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}",
        "QTS_RELEASE_COMMIT": r"[0-9a-f]{40}",
        "QTS_RELEASE_IMAGE": (
            r"(?:[a-z0-9.-]+:[0-9]+/)?[a-z0-9]+(?:[._/-][a-z0-9]+)*@sha256:[0-9a-f]{64}"
        ),
    }
    for key, expected in required.items():
        if env.get(key) != expected:
            raise BootstrapRefused(f"{key}_INVALID")
    for key, pattern in patterns.items():
        value = env.get(key, "")
        if not re.fullmatch(pattern, value) or value.upper().startswith("REPLACE_WITH_"):
            raise BootstrapRefused(f"{key}_INVALID")
    return _digest({key: env[key] for key in (*required, *patterns)})


class _PinnedPool:
    """Keep the store's nested transactions on the schema lock's connection."""

    def __init__(self, connection):
        self.connection = connection

    def acquire(self):
        return nullcontext(self.connection)


async def _tables(connection) -> set[str]:
    rows = await connection.fetch(
        "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = current_schema()"
    )
    return {row["tablename"] for row in rows}


async def _check_schema(connection) -> None:
    existing = await _tables(connection)
    if {name for name in existing if name.startswith("trading_")} != set(TABLES):
        raise BootstrapRefused("TRADING_SCHEMA_MISMATCH")
    rows = await connection.fetch(
        "SELECT version, checksum FROM trading_schema_migrations ORDER BY version"
    )
    expected = []
    for version, filename in migrations.MIGRATIONS:
        sql = Path(migrations.__file__).with_name(filename).read_text(encoding="utf-8")
        expected.append((version, hashlib.sha256(sql.encode()).hexdigest()))
    if [tuple(row) for row in rows] != expected:
        raise BootstrapRefused("TRADING_SCHEMA_MISMATCH")


async def _require_empty(connection, tables) -> None:
    for table in tables:
        if await connection.fetchval(f"SELECT EXISTS (SELECT 1 FROM {table})"):
            raise BootstrapRefused("UNEXPECTED_TRADING_FACTS")


async def _seed(connection, reason: str) -> None:
    from trader.runtime.control_main import NoExchangeIO

    if not await connection.fetchval(
        "SELECT pg_try_advisory_xact_lock(hashtext(current_schema()), 73103)"
    ):
        raise BootstrapRefused("BOOTSTRAP_BUSY")
    existing = await _tables(connection)
    if existing and existing != set(TABLES):
        raise BootstrapRefused("NOT_A_FRESH_SCHEMA")
    store = PostgresTradingStore(_PinnedPool(connection))
    if existing:
        await _check_schema(connection)
    else:
        await store.initialize()
    await connection.execute(f"LOCK TABLE {', '.join(TABLES)} IN SHARE ROW EXCLUSIVE MODE NOWAIT")
    await _require_empty(connection, (*SINGLETONS, *EMPTY))
    service = TradingService(
        store, NoExchangeIO(), clock=lambda: time.time_ns() // 1_000_000, defer_send=True
    )
    await service.control(COMMAND_ID, ACCOUNT_ID, ACTION, actor=ACTOR, evidence={"reason": reason})


def _expected_facts(reason: str, timestamp: int, delivered: bool, sequence: int) -> dict:
    request = {"action": ACTION, "active_orders": [], "reason": reason}
    payload_hash = _digest({"account_id": ACCOUNT_ID, "action": ACTION, "reason": reason})
    command = CommandRecord(COMMAND_ID, "", "CONTROL", payload_hash, status="QUEUED", actor=ACTOR)
    event = {
        "event_id": f"control.requested::{timestamp}:0",
        "event_type": "control.requested",
        "schema_version": 1,
        "trace_id": COMMAND_ID,
        "account_id": ACCOUNT_ID,
        "cl_ord_id": "",
        "occurred_at_ms": timestamp,
        "source": "api",
        "payload": request,
    }
    state = AccountState(
        ACCOUNT_ID,
        version=1,
        control={"new_risk_blocked": True, "requests": {COMMAND_ID: request}},
        commands={COMMAND_ID: command},
        events=[event],
        outbox=[{"event_id": event["event_id"], "data": event, "delivered": False}],
    )
    migrate_book_ledger(state)
    audit = {"account_id": ACCOUNT_ID, "event_id": event["event_id"], "data": event}
    return {
        "trading_accounts": {"account_id": ACCOUNT_ID, "version": 1, "state": json_value(state)},
        "trading_commands": {
            "account_id": ACCOUNT_ID,
            "command_id": COMMAND_ID,
            "cl_ord_id": "",
            "kind": "CONTROL",
            "status": "QUEUED",
            "payload_hash": payload_hash,
            "data": json_value(command),
        },
        "trading_events": audit,
        "trading_outbox": {**audit, "seq": sequence, "delivered": delivered},
    }


async def _verify(connection, reason: str) -> bool:
    await _check_schema(connection)
    await _require_empty(connection, EMPTY)
    facts = {}
    for table in SINGLETONS:
        rows = await connection.fetch(f"SELECT to_jsonb(fact)::text FROM {table} AS fact LIMIT 2")
        if len(rows) != 1:
            raise BootstrapRefused("BOOTSTRAP_FACT_COUNT_INVALID")
        facts[table] = json.loads(rows[0][0])
    timestamp = facts["trading_events"]["data"]["occurred_at_ms"]
    delivered = facts["trading_outbox"]["delivered"]
    if type(timestamp) is not int or timestamp <= 0 or type(delivered) is not bool:
        raise BootstrapRefused("BOOTSTRAP_AUDIT_INVALID")
    sequence = facts["trading_outbox"]["seq"]
    if type(sequence) is not int or sequence < 1:
        raise BootstrapRefused("BOOTSTRAP_SEQUENCE_INVALID")
    if _canonical(facts) != _canonical(_expected_facts(reason, timestamp, delivered, sequence)):
        raise BootstrapRefused("BOOTSTRAP_FACT_MISMATCH")
    return delivered


async def _connect(env: Mapping[str, str]):
    if (
        env.get("POSTGRES_HOST") != "postgres"
        or env.get("POSTGRES_PORT") != "5432"
        or env.get("POSTGRES_CONNECTION_STRING")
        or not all(env.get(key) for key in ("POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD"))
    ):
        raise BootstrapRefused("CONTROL_POSTGRES_CONFIG_INVALID")
    import asyncpg

    return await asyncpg.connect(
        host="postgres",
        port=5432,
        database=env["POSTGRES_DB"],
        user=env["POSTGRES_USER"],
        password=env["POSTGRES_PASSWORD"],
        timeout=10,
        command_timeout=30,
    )


async def bootstrap(
    mode: str, *, connection=None, environ: Mapping[str, str] | None = None
) -> dict:
    if mode not in MODES:
        raise BootstrapRefused("MODE_INVALID")
    env = os.environ if environ is None else environ
    binding = _binding(env)
    reason = f"demo-bootstrap-v1:{binding}"
    owned = connection is None
    if owned:
        connection = await _connect(env)
    try:
        verify = mode == "verify"
        async with connection.transaction(
            readonly=verify, isolation="repeatable_read" if verify else "read_committed"
        ):
            if not verify:
                await _seed(connection, reason)
            delivered = await _verify(connection, reason)
    finally:
        if owned:
            await connection.close()
    return {
        "ok": True,
        "mode": mode,
        "account_id": ACCOUNT_ID,
        "command_id": COMMAND_ID,
        "binding_sha256": binding,
        "new_risk_blocked": True,
        "status": "QUEUED",
        "outbox_delivered": delivered,
    }


def main() -> int:
    args = sys.argv[1:]
    mode = args[1] if len(args) == 2 and args[0] == "--mode" and args[1] in MODES else None
    try:
        if mode is None:
            raise BootstrapRefused("MODE_INVALID")
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            result = asyncio.run(bootstrap(mode))
    except BootstrapRefused as exc:
        result = {"ok": False, "mode": mode, "code": str(exc)}
    except (Exception, KeyboardInterrupt):
        result = {"ok": False, "mode": mode, "code": "BOOTSTRAP_FAILED"}
    print(_canonical(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

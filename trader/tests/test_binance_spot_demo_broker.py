from __future__ import annotations

import asyncio
from typing import Any, cast
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlparse

import pytest

from trader.adapters.broker.binance_spot_demo_broker import (
    BinanceSpotDemoBroker,
    BinanceSpotDemoBrokerConfig,
)
from trader.adapters.broker.spot_execution_adapter import BinanceSpotExchangePort
from trader.tests.test_trading_service import bootstrap, command, make_service
from trader.trading.models import ExchangeOutcome, NotReady


class _FakeResponse:
    def __init__(self, status: int, data: Any, content_type: str = "application/json"):
        self.status = status
        self._data = data
        self.headers = {"Content-Type": content_type}

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False

    async def json(self) -> Any:
        return self._data

    async def text(self) -> str:
        return str(self._data)


class _FakeSession:
    def __init__(self, responses: list[_FakeResponse]):
        self._responses = responses
        self.calls: list[dict[str, Any]] = []

    def request(
        self, method: str, url: str, headers: dict[str, str] | None = None, proxy: str | None = None
    ):
        self.calls.append({"method": method, "url": url, "headers": headers, "proxy": proxy})
        if not self._responses:
            raise AssertionError("No queued fake response for request")
        return self._responses.pop(0)


def _build_broker() -> BinanceSpotDemoBroker:
    config = BinanceSpotDemoBrokerConfig.for_demo(api_key="test_key", secret_key="test_secret")
    return BinanceSpotDemoBroker(config)


@pytest.mark.asyncio
async def test_refresh_time_offset_uses_server_time(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = _build_broker()

    async def _fake_server_time() -> int:
        return 100_000

    monkeypatch.setattr(broker, "get_server_time", _fake_server_time)
    monkeypatch.setattr(
        "trader.adapters.broker.binance_spot_demo_broker.time.time",
        lambda: 99.0,
    )

    offset = await broker._refresh_time_offset()

    assert offset == 1_000
    assert broker._time_offset_ms == 1_000
    assert broker._time_offset_synced is True


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_block_later_time_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broker = _build_broker()
    server_time_started = asyncio.Event()
    release_server_time = asyncio.Event()
    requests = 0

    async def _fake_server_time() -> int:
        nonlocal requests
        requests += 1
        server_time_started.set()
        await release_server_time.wait()
        return 100_000

    monkeypatch.setattr(broker, "get_server_time", _fake_server_time)
    monkeypatch.setattr(
        "trader.adapters.broker.binance_spot_demo_broker.time.time",
        lambda: 99.0,
    )
    first = asyncio.create_task(broker._refresh_time_offset())
    await server_time_started.wait()
    second = asyncio.create_task(broker._refresh_time_offset())
    await asyncio.sleep(0)
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    assert requests == 1
    release_server_time.set()

    assert await asyncio.wait_for(first, timeout=1) == 1_000
    broker._time_offset_synced = False
    assert await asyncio.wait_for(broker._refresh_time_offset(), timeout=1) == 1_000
    assert broker._time_offset_synced is True


@pytest.mark.asyncio
async def test_failed_time_sync_can_be_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = _build_broker()
    attempts = 0

    async def _fake_server_time() -> int:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("temporary failure")
        return 100_000

    monkeypatch.setattr(broker, "get_server_time", _fake_server_time)
    monkeypatch.setattr(
        "trader.adapters.broker.binance_spot_demo_broker.time.time",
        lambda: 99.0,
    )
    with pytest.raises(RuntimeError, match="temporary failure"):
        await broker._refresh_time_offset()

    assert await broker._refresh_time_offset() == 1_000
    assert attempts == 2


@pytest.mark.asyncio
async def test_signed_request_uses_time_offset(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = _build_broker()
    broker._time_offset_synced = True
    broker._time_offset_ms = -1_000
    fake_session = _FakeSession([_FakeResponse(200, {"ok": True})])
    broker._session = cast(Any, fake_session)

    monkeypatch.setattr(
        "trader.adapters.broker.binance_spot_demo_broker.time.time",
        lambda: 100.0,
    )

    data = await broker._request("GET", "/v3/account", signed=True)
    assert data == {"ok": True}

    call = fake_session.calls[0]
    query = parse_qs(urlparse(call["url"]).query)
    expected_ts = str(99_000 - broker._timestamp_safety_margin_ms)
    assert query["timestamp"] == [expected_ts]
    assert query["recvWindow"] == [str(broker._config.recv_window)]
    assert "signature" in query


@pytest.mark.asyncio
async def test_signed_request_resyncs_on_1021_and_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    broker = _build_broker()
    broker._time_offset_synced = True
    broker._time_offset_ms = 0
    fake_session = _FakeSession(
        [
            _FakeResponse(
                400,
                {
                    "code": -1021,
                    "msg": "Timestamp for this request was 1000ms ahead of the server's time.",
                },
            ),
            _FakeResponse(200, {"ok": True}),
        ]
    )
    broker._session = cast(Any, fake_session)

    async def _fake_refresh_time_offset() -> int:
        broker._time_offset_ms = -1_200
        broker._time_offset_synced = True
        return broker._time_offset_ms

    monkeypatch.setattr(broker, "_refresh_time_offset", _fake_refresh_time_offset)
    monkeypatch.setattr(
        "trader.adapters.broker.binance_spot_demo_broker.time.time",
        lambda: 100.0,
    )

    data = await broker._request("GET", "/v3/account", signed=True)
    assert data == {"ok": True}
    assert len(fake_session.calls) == 2

    first_query = parse_qs(urlparse(fake_session.calls[0]["url"]).query)
    second_query = parse_qs(urlparse(fake_session.calls[1]["url"]).query)
    expected_first = str(100_000 - broker._timestamp_safety_margin_ms)
    expected_second = str(98_800 - broker._timestamp_safety_margin_ms)
    assert first_query["timestamp"] == [expected_first]
    assert second_query["timestamp"] == [expected_second]


class _LostReply(_FakeResponse):
    async def json(self) -> Any:
        raise TimeoutError("lost response after send")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        _LostReply(200, {}),
        _FakeResponse(502, "upstream unavailable", "text/html"),
        _FakeResponse(503, {"code": -1000}),
        _FakeResponse(408, {}),
        _FakeResponse(400, {"code": -1006}),
        _FakeResponse(400, {"code": -1007}),
    ],
)
async def test_ambiguous_order_write_keeps_hold_without_resending(monkeypatch, reply):
    broker = _build_broker()
    broker._connected = True
    broker._time_offset_synced = True
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    rules = _FakeResponse(200, {"symbols": [{"symbol": "BTCUSDT", "status": "TRADING"}]})
    rejected = _FakeResponse(400, {"code": -2010, "msg": "Duplicate order sent."})
    session = _FakeSession([rules, reply, rejected])
    broker._session = cast(Any, session)
    service = make_service(exchange=BinanceSpotExchangePort(broker))
    await bootstrap(service)
    result = await service.place(command())
    assert [request["method"] for request in session.calls] == ["GET", "POST"]
    assert result.status == "UNKNOWN"
    assert result.cl_ord_id in (await service.store.read("acct")).holds
    assert not (await service.risk_view("acct")).ready
    assert await service.place(command()) == result
    with pytest.raises(NotReady, match="UNKNOWN_COMMAND_PENDING"):
        await service.place(command(command_id="second"))
    assert len(session.calls) == 2


@pytest.mark.asyncio
async def test_lost_cancel_is_unknown_but_reads_still_retry(monkeypatch):
    broker = _build_broker()
    broker._connected = True
    broker._time_offset_synced = True
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    session = _FakeSession([_LostReply(200, {}), _LostReply(200, {}), _FakeResponse(200, [])])
    broker._session = cast(Any, session)
    result = await BinanceSpotExchangePort(broker).cancel_order(
        "acct", "order", "cancel", "BTCUSDT"
    )
    assert result.outcome == ExchangeOutcome.UNKNOWN
    assert await broker.get_open_orders() == []
    assert [request["method"] for request in session.calls] == ["DELETE", "GET", "GET"]


@pytest.mark.asyncio
async def test_exchange_halt_rejection_fails_order_and_releases_hold_without_retry():
    broker = _build_broker()
    broker._connected = True
    broker._time_offset_synced = True
    rules = _FakeResponse(200, {"symbols": [{"symbol": "BTCUSDT", "status": "TRADING"}]})
    halted = _FakeResponse(400, {"code": -2010, "msg": "Market is closed."})
    session = _FakeSession([rules, halted])
    broker._session = cast(Any, session)
    service = make_service(exchange=BinanceSpotExchangePort(broker))
    await bootstrap(service)
    result = await service.place(command())
    assert result.status == "FAILED"
    assert result.order_status == "REJECTED"
    assert "Market is closed." in result.error
    assert not (await service.store.read("acct")).holds
    assert [request["method"] for request in session.calls] == ["GET", "POST"]

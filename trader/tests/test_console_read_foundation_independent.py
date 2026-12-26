"""独立测试员 round 1→4：真实只读基础阶段反例（trader 侧）。

期望值来源：docs/INTERFACE_CONTRACTS.md 13.21、docs/PROJECT_ARCHITECTURE.md 8.7、
docs/QUANT_CONSOLE_REDESIGN_RFC.md（2026-11-22 修订）与
artifacts/quant-console/20261122/phase-read-foundation/parent-review-round1.md
（round 4 追加 READ-05-1 租约门 / READ-02-2 环境来源 / READ-04-2 配置标识反例）。
期望不取自被测实现；round-3 的通过不作为 round 4 证据。

本文件只读访问 MemoryTradingStore 注入的账户聚合，不访问网络、不访问真实账户。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from trader.api.auth import AuthSettings, MemorySessionStore
from trader.api.routes import console_foundation as console_foundation_routes
from trader.api.trading_app import create_trading_app
from trader.trading.runtime import TradingRuntime
from trader.trading.store import MemoryTradingStore

ACCOUNT = "acct-independent"
FRESH_MS = 1_700_000_000_000  # 2023-11-14T22:13:20Z，手算换算
STALE_MS = 1_000  # 1970-01-01T00:00:01Z，相对任何 2026 年时钟必然过期


def _seed_runtime(store: MemoryTradingStore, runtime: dict) -> None:
    async def _write() -> None:
        async with store.transaction(ACCOUNT) as state:
            state.control["runtime"] = runtime

    asyncio.run(_write())


def _client(
    store: MemoryTradingStore, monkeypatch, *, lease_reader=None, **app_kwargs
) -> TestClient:
    monkeypatch.setenv("QTS_ACCOUNT_ID", ACCOUNT)
    app = create_trading_app(trading_service=SimpleNamespace(store=store), **app_kwargs)
    if lease_reader is not None:
        # 只读租约读取器注入点：路由端经 app.state.console_lease_reader 查询当前租约，
        # 不续约、不取得所有权（parent-review READ-05-1）。
        app.state.console_lease_reader = lease_reader
    return TestClient(app)


def _full_runtime(**extra) -> dict:
    runtime = {
        "owner": "exec-owner-1",
        "token": 7,
        "ready": True,
        "at_ms": FRESH_MS,
        "observed_at_ms": FRESH_MS,
        "reasons": [],
        "config": {
            "strategy_config_sha256": "a" * 64,
            "risk_policy_sha256": "b" * 64,
        },
        "strategy": {
            "deployment_id": "dep-independent-1",
            "strategy_id": "trader.strategies.fire_test",
            "book_id": "book:trader.strategies.fire_test",
            "version": "1",
            "symbols": ["BTCUSDT"],
            "warmup_events": 0,
            "warmup_state": "WARM",
            "warmup_reason": "",
            "warmup_remaining": 0,
            "strategy_ready": True,
        },
    }
    runtime.update(extra)
    return runtime


def test_runtime_facts_without_execution_report_unknown(monkeypatch) -> None:
    """13.21：Execution 未发布时全部运行事实保持未知，不推断 Demo 或 READY。"""
    # 该用例的期望以"无可信执行环境证据"为前提；宿主可能设置 BINANCE_ENV，
    # 必须显式清理，避免环境泄漏把期望值变成偶然结果。
    monkeypatch.delenv("BINANCE_ENV", raising=False)
    client = _client(MemoryTradingStore(), monkeypatch)
    response = client.get("/v1/console/runtime-facts")
    assert response.status_code == 200
    body = response.json()
    assert body["deployment_role"] == "UNKNOWN"
    assert body["execution_environment"] == "UNKNOWN"
    assert body["account_id"] == ACCOUNT
    assert body["execution"]["published"] is False
    assert body["execution"]["owner"] is None
    assert body["execution"]["lease_token"] is None
    assert body["execution"]["observed_at"] is None
    assert body["checked_at"] is None
    assert body["execution"]["config"]["strategy_config_sha256"] is None
    assert body["execution"]["config"]["risk_policy_sha256"] is None
    assert body["execution"]["strategy"] is None
    assert body["control_admission"]["policy_source"] == "CONTROL_LOCAL_CONFIG"


def test_runtime_facts_expose_lease_guarded_identity_and_digests(monkeypatch) -> None:
    """13.21：owner/token/观测时间/策略身份/安全摘要由 Execution 发布并逐字段透出。"""
    store = MemoryTradingStore()
    _seed_runtime(store, _full_runtime())
    client = _client(store, monkeypatch)
    body = client.get("/v1/console/runtime-facts").json()
    execution = body["execution"]
    assert execution["published"] is True
    assert execution["owner"] == "exec-owner-1"
    assert execution["lease_token"] == "7"
    # 手算换算 1_700_000_000_000 ms -> 2023-11-14T22:13:20Z（UTC，Z 后缀）
    assert execution["observed_at"] == "2023-11-14T22:13:20Z"
    assert body["checked_at"] == "2023-11-14T22:13:20Z"
    assert execution["config"]["strategy_config_sha256"] == "a" * 64
    assert execution["config"]["risk_policy_sha256"] == "b" * 64
    assert execution["strategy"]["deployment_id"] == "dep-independent-1"
    assert execution["strategy"]["strategy_id"] == "trader.strategies.fire_test"
    assert execution["strategy"]["book_id"] == "book:trader.strategies.fire_test"
    assert execution["strategy"]["symbols"] == ["BTCUSDT"]
    assert execution["strategy"]["strategy_ready"] is True


def test_release_identity_and_environment_mapping(monkeypatch) -> None:
    """13.21：release 为非秘密发布身份；BINANCE_ENV=demo 时执行环境为 DEMO。"""
    store = MemoryTradingStore()
    _seed_runtime(
        store,
        _full_runtime(
            execution_environment="demo",
            deployment_role="preview",
            at_ms=_now_ms(),
            observed_at_ms=_now_ms(),
        ),
    )
    monkeypatch.setenv("QTS_RELEASE_ID", "rel-independent")
    monkeypatch.setenv("QTS_RELEASE_COMMIT", "ABCDEF0123")
    monkeypatch.delenv("QTS_RELEASE_IMAGE", raising=False)
    monkeypatch.setenv("BINANCE_ENV", "live")
    client = _client(
        store,
        monkeypatch,
        lease_reader=_static_lease_reader({"valid": True, "owner": "exec-owner-1", "token": "7"}),
    )
    body = client.get("/v1/console/runtime-facts").json()
    assert body["release"]["release_id"] == "rel-independent"
    assert body["release"]["commit"] == "abcdef0123"  # 服务端统一小写化
    assert body["release"]["image_digest"] == ""
    assert body["execution_environment"] == "DEMO"
    assert body["deployment_role"] == "PREVIEW"


def test_unknown_environment_string_is_not_inferred_as_demo(monkeypatch) -> None:
    """RFC §2：缺少可信证据显示未知；未知枚举不映射成功。"""
    store = MemoryTradingStore()
    _seed_runtime(store, _full_runtime())
    monkeypatch.setenv("BINANCE_ENV", "paper")
    client = _client(store, monkeypatch)
    body = client.get("/v1/console/runtime-facts").json()
    assert body["execution_environment"] == "UNKNOWN"


def test_legacy_execution_without_config_fields_stays_unknown(monkeypatch) -> None:
    """13.21：旧 Execution 缺摘要/策略字段时保持 null，不用占位默认值填充。"""
    store = MemoryTradingStore()
    _seed_runtime(
        store,
        {
            "owner": "legacy-owner",
            "token": 3,
            "observed_at_ms": FRESH_MS,
        },
    )
    client = _client(store, monkeypatch)
    body = client.get("/v1/console/runtime-facts").json()
    execution = body["execution"]
    assert execution["published"] is True
    assert execution["owner"] == "legacy-owner"
    assert execution["config"]["strategy_config_sha256"] is None
    assert execution["config"]["risk_policy_sha256"] is None
    assert execution["strategy"] is None


def test_runtime_facts_do_not_leak_secrets_or_env_values(monkeypatch) -> None:
    """13.21：原始环境、凭据、完整配置值与任意 key 不进入响应。"""
    store = MemoryTradingStore()
    _seed_runtime(
        store,
        _full_runtime(
            api_key="sk-independent-secret-value-1",
            QTS_BINANCE_API_SECRET="super-independent-secret-2",
            binance_secret="hunter2-independent-secret-3",
            full_strategy_config={"nested_secret": "do-not-show-4"},
        ),
    )
    monkeypatch.delenv("BINANCE_ENV", raising=False)
    client = _client(store, monkeypatch)
    response = client.get("/v1/console/runtime-facts")
    assert response.status_code == 200
    text = response.text
    for secret in (
        "sk-independent-secret-value-1",
        "super-independent-secret-2",
        "hunter2-independent-secret-3",
        "do-not-show-4",
    ):
        assert secret not in text
    assert "api_key" not in text
    assert "QTS_" not in text
    assert "nested_secret" not in text


def test_runtime_facts_requires_authentication_when_enabled(monkeypatch) -> None:
    """13.21：认证只读投影——认证开启时无会话 401，持有效会话才可读。"""
    store = MemoryTradingStore()
    _seed_runtime(store, _full_runtime())
    sessions = MemorySessionStore()
    client = _client(
        store,
        monkeypatch,
        sessions=sessions,
        auth_settings=AuthSettings(require_auth=True),
    )
    unauthenticated = client.get("/v1/console/runtime-facts")
    assert unauthenticated.status_code == 401
    assert unauthenticated.json()["detail"] == "Authentication required"

    asyncio.run(sessions.create("token-independent-1", "owner", time.time() + 600))
    client.cookies.set("qts_session", "token-independent-1")
    authenticated = client.get("/v1/console/runtime-facts")
    assert authenticated.status_code == 200
    assert authenticated.json()["execution"]["owner"] == "exec-owner-1"


def test_runtime_facts_503_when_runtime_or_storage_unavailable(monkeypatch) -> None:
    """READ-03：运行时缺失/存储不可用必须 503，不得假空/假成功。"""
    monkeypatch.setenv("QTS_ACCOUNT_ID", ACCOUNT)
    client = TestClient(create_trading_app(trading_service=None))
    missing = client.get("/v1/console/runtime-facts")
    assert missing.status_code == 503
    assert missing.json()["detail"] == "Trading runtime unavailable"

    class _BrokenStore:
        async def read(self, account_id):
            raise RuntimeError("storage down")

    broken = TestClient(create_trading_app(trading_service=SimpleNamespace(store=_BrokenStore())))
    unavailable = broken.get("/v1/console/runtime-facts")
    assert unavailable.status_code == 503
    assert unavailable.json()["detail"] == "STORAGE_UNAVAILABLE"


# ---------------------------------------------------------------------------
# 以下三个为预期失败反例（tester-design-round1.md READ-05-1 / READ-04-1 / READ-02-1）。
# 执行结果失败即为缺陷复现，不算测试作者错误，也不算环境阻塞。
# ---------------------------------------------------------------------------


def test_stale_observation_is_not_marked_current(monkeypatch) -> None:
    """READ-05-1：13.21 与 RFC 反例 2——过期或租约身份不可确认的观察不能标为当前有效。

    期望：owner/token/observed_at 齐备但 observed_at 为 1970 年（必然过期）时，
    响应不得把该观察标为当前有效（status != "current"）。
    """
    store = MemoryTradingStore()
    _seed_runtime(store, _full_runtime(at_ms=STALE_MS, observed_at_ms=STALE_MS))
    client = _client(store, monkeypatch)
    body = client.get("/v1/console/runtime-facts").json()
    assert body["execution"]["published"] is True
    assert body["execution"]["observed_at"] == "1970-01-01T00:00:01Z"
    assert body["status"] != "current", (
        "13.21: 过期观察不能标为当前有效；投影仅凭字段存在性即返回 current"
    )


def test_control_admission_is_not_sourced_from_execution_runtime(monkeypatch) -> None:
    """READ-04-1：13.21——control_admission 标记为 CONTROL_LOCAL_CONFIG，
    其内容不得来自 Execution 发布的 runtime 字典（来源必须分开）。

    期望：runtime 字典中的 control_policy_sha256 不应被当作 Control 本地摘要输出；
    无真实 Control 本地来源时应为 null。
    """
    store = MemoryTradingStore()
    _seed_runtime(store, _full_runtime(control_policy_sha256="d" * 64))
    client = _client(store, monkeypatch)
    body = client.get("/v1/console/runtime-facts").json()
    assert body["control_admission"]["policy_source"] == "CONTROL_LOCAL_CONFIG"
    assert body["control_admission"]["policy_sha256"] is None, (
        "13.21: control_admission 不得从 Execution 发布的 runtime 字典取值冒充 Control 本地配置"
    )


def test_unconfigured_account_scope_is_not_fabricated(monkeypatch) -> None:
    """READ-02-1：account_id 语义是 Control 配置的账户作用域；未配置时应未知（null），
    不得用占位默认值（binance_spot）冒充事实。
    """
    monkeypatch.delenv("QTS_ACCOUNT_ID", raising=False)
    app = FastAPI()
    app.include_router(console_foundation_routes.router)
    app.state.trading_service = SimpleNamespace(store=MemoryTradingStore())
    client = TestClient(app)
    response = client.get("/v1/console/runtime-facts")
    assert response.status_code == 200
    assert response.json()["account_id"] is None, "未配置账户作用域时不得返回占位默认 binance_spot"


# ---------------------------------------------------------------------------
# round 4：parent-review-round1 契约反例
# （READ-05-1 租约门 / READ-02-2 环境与角色来源 / READ-04-2 配置标识）
# 期望取自 parent-review-round1.md 的验收标准，不取自被测实现的回答。
# ---------------------------------------------------------------------------


def _now_ms() -> int:
    return int(time.time() * 1000)


def _static_lease_reader(lease: dict | None):
    calls: list[str] = []

    async def _read(scope: str) -> dict:
        calls.append(scope)
        if lease is None:
            raise RuntimeError("lease reader unavailable")
        return lease

    _read.calls = calls  # type: ignore[attr-defined]
    return _read


def _read_published_runtime(store: MemoryTradingStore) -> dict:
    async def _read() -> dict:
        async with store.transaction(ACCOUNT) as state:
            return dict(state.control.get("runtime") or {})

    return asyncio.run(_read())


class _PluginWithCache:
    """模拟真实插件：内部缓存随行情变动，但不参与配置身份。"""

    def __init__(self) -> None:
        self.version = "1"
        self.internal_cache: list[str] = []


def _identity_runtime(store: MemoryTradingStore, *, clock_ms: int, identity: dict | None):
    runtime = TradingRuntime(
        store=store,
        exchange=SimpleNamespace(),
        account_id=ACCOUNT,
        snapshot_provider=_async_none_snapshot,
        clock=lambda: clock_ms,
    )
    runtime.lease_token = asyncio.run(store.acquire_lease(runtime.lease_scope, runtime.owner))
    assert runtime.lease_token is not None
    plugin = _PluginWithCache()
    runtime.strategy_runner = SimpleNamespace(
        plugin=plugin,
        deployment_id="dep-independent-2",
        strategy_id="trader.strategies.independent",
        book_id="book:independent",
        instruments={"BTCUSDT"},
        warmup_events=0,
        warmup_state=None,
        warmup_reason="",
        warmup_remaining=None,
        strategy_ready=None,
    )
    if identity is not None:
        runtime.strategy_config_identity = identity
    return runtime


async def _async_none_snapshot(_account_id: str):
    return None


def test_fresh_observation_with_valid_matching_lease_is_current(monkeypatch) -> None:
    """READ-05-1：租约 valid 且 owner/token 与发布观察匹配时，新鲜观察才可为 current。"""
    store = MemoryTradingStore()
    now = _now_ms()
    _seed_runtime(store, _full_runtime(at_ms=now, observed_at_ms=now))
    reader = _static_lease_reader({"valid": True, "owner": "exec-owner-1", "token": "7"})
    client = _client(store, monkeypatch, lease_reader=reader)
    body = client.get("/v1/console/runtime-facts").json()
    assert body["status"] == "current", "有效租约 + 匹配身份 + 新鲜观察应可标为当前有效"
    assert reader.calls == [f"trading:{ACCOUNT}"], "租约读取必须按账户作用域进行"


def test_lease_owner_mismatch_is_not_current(monkeypatch) -> None:
    """READ-05-1：租约 owner 与发布观察不一致（租约切换）→ 不得为 current。"""
    store = MemoryTradingStore()
    now = _now_ms()
    _seed_runtime(store, _full_runtime(at_ms=now, observed_at_ms=now))
    reader = _static_lease_reader({"valid": True, "owner": "exec-owner-2", "token": "7"})
    client = _client(store, monkeypatch, lease_reader=reader)
    body = client.get("/v1/console/runtime-facts").json()
    assert body["status"] != "current", "租约 owner 切换后旧观察不能标为当前有效"


def test_lease_token_mismatch_is_not_current(monkeypatch) -> None:
    """READ-05-1：租约 token 与发布观察不一致 → 不得为 current。"""
    store = MemoryTradingStore()
    now = _now_ms()
    _seed_runtime(store, _full_runtime(at_ms=now, observed_at_ms=now))
    reader = _static_lease_reader({"valid": True, "owner": "exec-owner-1", "token": "999"})
    client = _client(store, monkeypatch, lease_reader=reader)
    body = client.get("/v1/console/runtime-facts").json()
    assert body["status"] != "current"


def test_lease_not_valid_is_not_current(monkeypatch) -> None:
    """READ-05-1：租约存在但校验未通过（valid=false）→ 不得为 current。"""
    store = MemoryTradingStore()
    now = _now_ms()
    _seed_runtime(store, _full_runtime(at_ms=now, observed_at_ms=now))
    reader = _static_lease_reader({"valid": False, "owner": "exec-owner-1", "token": "7"})
    client = _client(store, monkeypatch, lease_reader=reader)
    body = client.get("/v1/console/runtime-facts").json()
    assert body["status"] != "current"


def test_missing_lease_reader_is_not_current(monkeypatch) -> None:
    """READ-05-1：租约无法检查（无读取器）→ 不得为 current。"""
    store = MemoryTradingStore()
    now = _now_ms()
    _seed_runtime(store, _full_runtime(at_ms=now, observed_at_ms=now))
    client = _client(store, monkeypatch)
    body = client.get("/v1/console/runtime-facts").json()
    assert body["status"] != "current", "租约不可检查时不得声称当前有效"


def test_future_observation_is_not_current_even_with_valid_lease(monkeypatch) -> None:
    """READ-05-1：观测时间在未来（age<0）即使租约有效也不得为 current。"""
    store = MemoryTradingStore()
    future = _now_ms() + 60_000
    _seed_runtime(store, _full_runtime(at_ms=future, observed_at_ms=future))
    reader = _static_lease_reader({"valid": True, "owner": "exec-owner-1", "token": "7"})
    client = _client(store, monkeypatch, lease_reader=reader)
    body = client.get("/v1/console/runtime-facts").json()
    assert body["status"] == "stale", "未来观测时间（age<0）必须按过期处理，不得为 current"


def test_lease_reader_failure_is_503_and_not_current_claim(monkeypatch) -> None:
    """READ-05-1：租约读取器抛错 → 不得以 current 兜底，必须显式失败。"""
    store = MemoryTradingStore()
    now = _now_ms()
    _seed_runtime(store, _full_runtime(at_ms=now, observed_at_ms=now))
    client = _client(store, monkeypatch, lease_reader=_static_lease_reader(None))
    response = client.get("/v1/console/runtime-facts")
    assert response.status_code == 503, "租约读取失败必须显式 503，不得静默降级为可用的 current"
    assert response.json()["detail"] == "STORAGE_UNAVAILABLE"


def test_execution_environment_is_execution_published_not_control_release(
    monkeypatch,
) -> None:
    """READ-02-2：执行环境/部署角色仅来自 Execution 发布运行时，Control 的
    BINANCE_ENV=demo 与 release.environment 不得暗示 DEMO/PREVIEW。"""
    store = MemoryTradingStore()
    _seed_runtime(
        store,
        _full_runtime(
            execution_environment="live",
            deployment_role="PRODUCTION",
            at_ms=_now_ms(),
            observed_at_ms=_now_ms(),
        ),
    )
    monkeypatch.setenv("BINANCE_ENV", "demo")
    client = _client(
        store,
        monkeypatch,
        lease_reader=_static_lease_reader({"valid": True, "owner": "exec-owner-1", "token": "7"}),
    )
    body = client.get("/v1/console/runtime-facts").json()
    assert body["execution_environment"] == "LIVE", (
        "执行环境必须取 Execution 发布值，不得被 Control 端 BINANCE_ENV 覆写"
    )
    assert body["deployment_role"] == "PRODUCTION", (
        "部署角色必须取 Execution 发布值，不得硬编码 PREVIEW 或由 Control 推断"
    )
    assert body["release"]["environment"] == "demo", (
        "Control 侧环境只能单独出现在 release，不得并入执行环境"
    )


def test_unrecognised_deployment_role_and_environment_stay_unknown(monkeypatch) -> None:
    """READ-02-2：不可识别的角色/环境保持 UNKNOWN，不得默认 PREVIEW/DEMO。"""
    store = MemoryTradingStore()
    _seed_runtime(
        store,
        _full_runtime(execution_environment="paper", deployment_role="staging"),
    )
    monkeypatch.delenv("BINANCE_ENV", raising=False)
    client = _client(store, monkeypatch)
    body = client.get("/v1/console/runtime-facts").json()
    assert body["deployment_role"] == "UNKNOWN"
    assert body["execution_environment"] == "UNKNOWN"


def test_strategy_config_digest_tracks_captured_identity(monkeypatch) -> None:
    """READ-04-2：摘要来自装配边界捕获的规范化配置身份，可由测试员手算复现，
    与 plugin.__dict__ 内部状态无关。"""
    store = MemoryTradingStore()
    clock_ms = FRESH_MS
    identity = {
        "module_path": "trader.strategies.independent",
        "config": {"fast_period": 12, "signal": "ema"},
        "code_hash": "c0de" * 16,
    }
    expected = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    runtime = _identity_runtime(store, clock_ms=clock_ms, identity=identity)
    asyncio.run(runtime._publish_runtime_state())
    published = _read_published_runtime(store)
    assert published["config"]["strategy_config_sha256"] == expected, (
        "策略配置摘要必须等于规范化装配配置的 sha256（而非空对象或 plugin 内部状态）"
    )
    assert published["config"]["risk_policy_sha256"], "风险策略摘要必须随发布存在"


def test_strategy_config_digest_stable_across_plugin_cache_mutations(
    monkeypatch,
) -> None:
    """READ-04-2：同一装配配置在插件内部缓存/行情变动后摘要保持稳定。"""
    store = MemoryTradingStore()
    identity = {
        "module_path": "trader.strategies.independent",
        "config": {"fast_period": 12, "signal": "ema"},
        "code_hash": "c0de" * 16,
    }
    runtime = _identity_runtime(store, clock_ms=FRESH_MS, identity=identity)
    asyncio.run(runtime._publish_runtime_state())
    first = _read_published_runtime(store)["config"]["strategy_config_sha256"]

    plugin = runtime.strategy_runner.plugin
    plugin.internal_cache.extend(["tick-1", "tick-2"])  # 模拟行情变动写入内部缓存
    plugin.version = "mutated"  # plugin.__dict__ 变化不得影响身份
    runtime.clock = lambda: FRESH_MS + 5_000
    asyncio.run(runtime._publish_runtime_state())
    second = _read_published_runtime(store)
    assert second["config"]["strategy_config_sha256"] == first, (
        "同一配置身份的摘要必须稳定；插件内部状态变化不得改变摘要"
    )
    assert second["observed_at_ms"] > FRESH_MS, "观测时间应随发布推进，证明两次发布确实发生"


def test_strategy_config_digest_differs_for_different_params(monkeypatch) -> None:
    """READ-04-2：不同参数的装配配置必须产生不同摘要（父级探针旧缺陷：
    slots 插件两个不同配置得到相同摘要 44136fa3…）。"""
    identity_a = {
        "module_path": "trader.strategies.independent",
        "config": {"fast_period": 12},
        "code_hash": "c0de" * 16,
    }
    identity_b = {
        "module_path": "trader.strategies.independent",
        "config": {"fast_period": 13},
        "code_hash": "c0de" * 16,
    }
    store_a = MemoryTradingStore()
    runtime_a = _identity_runtime(store_a, clock_ms=FRESH_MS, identity=identity_a)
    asyncio.run(runtime_a._publish_runtime_state())
    store_b = MemoryTradingStore()
    runtime_b = _identity_runtime(store_b, clock_ms=FRESH_MS, identity=identity_b)
    asyncio.run(runtime_b._publish_runtime_state())
    digest_a = _read_published_runtime(store_a)["config"]["strategy_config_sha256"]
    digest_b = _read_published_runtime(store_b)["config"]["strategy_config_sha256"]
    assert digest_a and digest_b, "两个可证明的配置身份都必须产生非空摘要"
    assert digest_a != digest_b, "不同参数必须产生不同摘要，不得共享占位哈希"


def test_unprovable_strategy_config_identity_stays_unknown(monkeypatch) -> None:
    """READ-04-2：装配未提供配置身份 → 摘要为 None（未知），不得以空对象哈希充数。"""
    store = MemoryTradingStore()
    runtime = _identity_runtime(store, clock_ms=FRESH_MS, identity=None)
    asyncio.run(runtime._publish_runtime_state())
    published = _read_published_runtime(store)
    # 注意：这里读的是 store 原始 runtime_state（无 DTO 的 published 字段），
    # 以 owner 存在证明发布确实完成。
    assert published.get("owner") == "trading-runtime", "发布应完成并写入运行状态"
    assert published["config"]["strategy_config_sha256"] is None, (
        "不可证明的配置身份必须保持未知；空 dict 的 sha256（44136fa3…）是父级指出的缺陷形态"
    )


def test_nan_identity_yields_unknown_digest_without_breaking_publish(
    monkeypatch,
) -> None:
    """READ-04-2：不支持序列化的数值（NaN）进入身份 → 发布不得抛错，摘要落为未知。"""
    store = MemoryTradingStore()
    identity = {"module_path": "m", "config": {"bad": float("nan")}}
    runtime = _identity_runtime(store, clock_ms=FRESH_MS, identity=identity)
    asyncio.run(runtime._publish_runtime_state())
    published = _read_published_runtime(store)
    assert published.get("owner") == "trading-runtime", "发布应完成并写入运行状态"
    assert published["config"]["strategy_config_sha256"] is None


def test_circular_identity_must_not_break_runtime_publish(monkeypatch) -> None:
    """READ-04-2（预期失败反例）：循环引用对象进入配置身份 → 观察代码不得抛出
    未捕获异常破坏交易 runtime，摘要应落为未知。当前 _json_value 先递归触发
    RecursionError，不在 (TypeError, ValueError, ArithmeticError) 捕获集内。"""
    store = MemoryTradingStore()
    circular: dict = {"fast_period": 12}
    circular["self"] = circular
    identity = {"module_path": "m", "config": circular}
    runtime = _identity_runtime(store, clock_ms=FRESH_MS, identity=identity)
    asyncio.run(runtime._publish_runtime_state())
    published = _read_published_runtime(store)
    assert published.get("owner") == "trading-runtime", "观察异常不得破坏交易 runtime 的状态发布"
    assert published["config"]["strategy_config_sha256"] is None, "无法序列化的身份应落为未知摘要"


# ---------------------------------------------------------------------------
# round 5：parent-review-round2 限定修复的独立复验。
# 期望来自 13.21 / 8.7 / parent-review-round2.md，不取自被测实现。
# ---------------------------------------------------------------------------


def _read_state(store: MemoryTradingStore):
    async def _read():
        return await store.read(ACCOUNT)

    return asyncio.run(_read())


def _stop_runtime(
    store: MemoryTradingStore,
    *,
    owner: str,
    token: int | None,
    clock_ms: int = FRESH_MS,
) -> TradingRuntime:
    runtime = TradingRuntime(
        store=store,
        exchange=SimpleNamespace(),
        account_id=ACCOUNT,
        snapshot_provider=_async_none_snapshot,
        clock=lambda: clock_ms,
        owner=owner,
    )
    runtime.lease_token = token
    return runtime


def test_old_instance_without_lease_stop_preserves_new_owner_observation() -> None:
    """READ-05-2：无租约旧实例 stop 不得清空新 owner 已发布 runtime。"""
    store = MemoryTradingStore()
    scope = f"trading:{ACCOUNT}"
    new_token = asyncio.run(store.acquire_lease(scope, "new-owner", 30))
    assert new_token is not None
    new_runtime = _stop_runtime(store, owner="new-owner", token=new_token)
    asyncio.run(new_runtime._publish_runtime_state())
    before = _read_state(store)
    before_runtime = dict(before.control["runtime"])

    old_runtime = _stop_runtime(store, owner="old-owner", token=None)
    asyncio.run(old_runtime.stop())

    after = _read_state(store)
    assert after.version == before.version, "stop 不应产生额外状态写事务"
    assert after.control == before.control, "stop 不得改动控制面任何字段"
    assert after.control["runtime"] == before_runtime, "新 owner 发布的观察必须逐字段保留"
    assert asyncio.run(store.renew_lease(scope, "new-owner", new_token)) is True, (
        "旧实例 stop 不得释放或削弱新 owner 的有效租约"
    )


def test_released_old_owner_stop_after_new_owner_publish_preserves_observation() -> None:
    """READ-05-2：旧 owner 已 release，晚于新 owner 发布后再 stop 也不得删除新观察。"""
    store = MemoryTradingStore()
    scope = f"trading:{ACCOUNT}"
    old_token = asyncio.run(store.acquire_lease(scope, "old-owner", 30))
    assert old_token is not None
    old_runtime = _stop_runtime(store, owner="old-owner", token=old_token)
    asyncio.run(old_runtime._publish_runtime_state())
    asyncio.run(store.release_lease(scope, "old-owner", old_token))

    new_token = asyncio.run(store.acquire_lease(scope, "new-owner", 30))
    assert new_token is not None
    new_runtime = _stop_runtime(
        store, owner="new-owner", token=new_token, clock_ms=FRESH_MS + 1_000
    )
    asyncio.run(new_runtime._publish_runtime_state())
    before = _read_state(store)
    before_runtime = dict(before.control["runtime"])

    # 旧实例仍持有过期的 lease_token；stop 的 release 因 owner/token 不匹配不得影响新 owner。
    asyncio.run(old_runtime.stop())

    after = _read_state(store)
    assert after.version == before.version
    assert after.control == before.control
    assert after.control["runtime"] == before_runtime
    assert after.control["runtime"]["owner"] == "new-owner"
    assert after.control["runtime"]["token"] == new_token
    assert after.control["runtime"]["observed_at_ms"] == FRESH_MS + 1_000
    assert asyncio.run(store.renew_lease(scope, "new-owner", new_token)) is True
    assert asyncio.run(store.renew_lease(scope, "old-owner", old_token)) is False


def test_expired_old_owner_stop_after_new_owner_publish_preserves_observation() -> None:
    """READ-05-2：租约过期后新 owner 接管并发布；旧实例 stop 不得删除新观察。"""
    store = MemoryTradingStore()
    scope = f"trading:{ACCOUNT}"
    old_token = asyncio.run(store.acquire_lease(scope, "old-owner", 30))
    assert old_token is not None
    old_runtime = _stop_runtime(store, owner="old-owner", token=old_token)
    asyncio.run(old_runtime._publish_runtime_state())
    store.expire_lease(scope)

    new_token = asyncio.run(store.acquire_lease(scope, "new-owner", 30))
    assert new_token is not None
    new_runtime = _stop_runtime(
        store, owner="new-owner", token=new_token, clock_ms=FRESH_MS + 2_000
    )
    asyncio.run(new_runtime._publish_runtime_state())
    before = _read_state(store)

    asyncio.run(old_runtime.stop())

    after = _read_state(store)
    assert after.version == before.version
    assert after.control == before.control
    assert after.control["runtime"]["owner"] == "new-owner"
    assert after.control["runtime"]["token"] == new_token
    assert asyncio.run(store.renew_lease(scope, "new-owner", new_token)) is True


def test_invalid_lease_identity_keeps_top_level_environment_and_role_unknown(
    monkeypatch,
) -> None:
    """READ-02-2：租约缺失/owner/token/valid 任一失效时，顶层环境与角色必须 UNKNOWN。

    runtime 中保留 LIVE/PRODUCTION 声明，用于证明这些旧声明不能被提升为当前事实；
    响应中也不得出现未标记的 LIVE/PRODUCTION 历史值。
    """
    monkeypatch.delenv("BINANCE_ENV", raising=False)
    cases = [
        ("missing-reader", None),
        ("owner-mismatch", {"valid": True, "owner": "exec-owner-2", "token": "7"}),
        ("token-mismatch", {"valid": True, "owner": "exec-owner-1", "token": "999"}),
        ("not-valid", {"valid": False, "owner": "exec-owner-1", "token": "7"}),
    ]
    for case_name, lease in cases:
        store = MemoryTradingStore()
        now = _now_ms()
        _seed_runtime(
            store,
            _full_runtime(
                execution_environment="live",
                deployment_role="PRODUCTION",
                at_ms=now,
                observed_at_ms=now,
            ),
        )
        reader = None if lease is None else _static_lease_reader(lease)
        client = _client(store, monkeypatch, lease_reader=reader)
        body = client.get("/v1/console/runtime-facts").json()
        assert body["status"] != "current", f"{case_name}: 失效身份不得标为 current"
        assert body["execution_environment"] == "UNKNOWN", f"{case_name}: 顶层执行环境必须 UNKNOWN"
        assert body["deployment_role"] == "UNKNOWN", f"{case_name}: 顶层部署用途必须 UNKNOWN"
        text = json.dumps(body, sort_keys=True)
        assert '"LIVE"' not in text, f"{case_name}: 未验证的 LIVE 不得作为当前事实出现"
        assert '"PRODUCTION"' not in text, f"{case_name}: 未验证的 PRODUCTION 不得作为当前事实出现"


def test_expired_observation_keeps_top_level_environment_and_role_unknown(
    monkeypatch,
) -> None:
    """READ-02-2 round5：租约有效但观测已过期时，历史 LIVE/PRODUCTION 不得提升到顶层。

    期望来自 parent-review-round2：过期观察与租约失效一样不能确认执行身份；
    Control 配置或 loaded.running 历史状态也不能覆盖这个判定。
    """
    store = MemoryTradingStore()
    stale = _now_ms() - 60_000
    _seed_runtime(
        store,
        _full_runtime(
            execution_environment="live",
            deployment_role="PRODUCTION",
            at_ms=stale,
            observed_at_ms=stale,
        ),
    )
    client = _client(
        store,
        monkeypatch,
        lease_reader=_static_lease_reader({"valid": True, "owner": "exec-owner-1", "token": "7"}),
    )
    body = client.get("/v1/console/runtime-facts").json()
    assert body["status"] == "stale", "租约匹配但观测过期必须显式 stale"
    assert body["execution"]["published"] is True, "历史观察本身仍可作为历史事实保留"
    assert body["execution_environment"] == "UNKNOWN", "过期观察不得确认 LIVE 执行环境"
    assert body["deployment_role"] == "UNKNOWN", "过期观察不得确认 PRODUCTION 部署用途"
    text = json.dumps(body, sort_keys=True)
    assert '"LIVE"' not in text, "未确认的 LIVE 声明不得作为当前事实出现在响应"
    assert '"PRODUCTION"' not in text, "未确认的 PRODUCTION 声明不得作为当前事实出现在响应"

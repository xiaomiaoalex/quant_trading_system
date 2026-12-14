# 开发记录

> 本文件记录每次开发/修复/验证的过程性信息，用于补足 `PLAN.md` 与
> `PROJECT_STATUS.md` 之间的空白。

## 维护规则

- 每次代码或架构性文档变更后，都追加一条记录。
- 记录重点是“为什么改、改了什么、怎么验证、还剩什么风险”。
- 只追加，不重写历史；如果后续推翻前一条判断，在新记录中说明。
- 简短任务可以记录 3-5 行；复杂任务应包含完整模板。

## 记录模板

```markdown
### YYYY-MM-DD HH:mm - 任务标题

- 背景:
- 决策:
- 改动:
- 验证:
- 风险/遗留:
- 关联文档:
```

## 最近记录

### 2026-05-28 14:34 - 时间窗口配置热更新接入 active RiskEngine

- 背景: 用户确认 `/v1/risk/time-window/config` 不应再只更新 `trader.api.routes.risk` 的 `_time_window_policy` 单例，而是要热更新真实下单链路里的 active `RiskEngine`。
- 决策: 将时间窗口配置的运行时状态收敛到 `CryptoRiskRuntimeManager`；runtime components 保存 active `RiskEngine`，route 只做 DTO/domain 转换，不再保存策略单例。
- 改动:
  - `trader/services/crypto_risk_snapshot.py`: 新增 `build_crypto_pre_trade_risk_engine()`，保留 `build_crypto_pre_trade_risk_check()` 兼容旧调用。
  - `trader/api/crypto_risk_runtime.py`: `CryptoRiskRuntimeConfig` 增加 manager 级 `time_window_config`；`CryptoRiskRuntimeComponents` 保存 active `RiskEngine`；新增 `time_window_config()` 与 `update_time_window_config()`，budget 热更新重建 engine 时保留时间窗口配置。
  - `trader/api/routes/risk.py`: GET/PUT/evaluate 时间窗口接口改为读写 runtime manager，删除 route-local `_time_window_policy`。
  - `trader/core/application/risk_engine.py`: `update_time_window_config()` 同步 `RiskConfig.time_window_config`，新增 `get_time_window_config()`。
  - `trader/tests/test_crypto_risk_runtime_manager.py`、`trader/tests/test_crypto_risk_runtime_api.py`、`trader/tests/test_api_endpoints.py`: 覆盖 active engine 热更新、API 写入 manager 源状态和旧时间窗口 API 行为。
- 验证:
  - `python -m pytest -q trader/tests/test_crypto_risk_runtime_manager.py::test_runtime_manager_hot_updates_active_risk_engine_time_window trader/tests/test_crypto_risk_runtime_api.py::test_put_time_window_config_updates_runtime_manager_source_of_truth --tb=short` -> 2 passed
  - `python -m pytest -q trader/tests/test_api_endpoints.py::TestTimeWindowConfigEndpoints trader/tests/test_crypto_risk_runtime_manager.py trader/tests/test_crypto_risk_runtime_api.py trader/tests/test_crypto_risk_runtime_config.py --tb=short` -> 40 passed
  - `python -m pytest -q trader/tests/test_api_endpoints.py::TestTimeWindowConfigEndpoints trader/tests/test_crypto_risk_runtime_manager.py trader/tests/test_crypto_risk_runtime_api.py trader/tests/test_crypto_risk_runtime_config.py trader/tests/test_time_window_policy.py trader/tests/test_risk_engine_layers.py --tb=short` -> 74 passed
  - `git diff --check` -> passed
- 风险/遗留:
  - runtime disabled 时 manager 仍可保存 pending/default 时间窗口配置；runtime enabled 但未 wired 或缺少 active `RiskEngine` 时 PUT 返回冲突，避免假装热更新成功。
- 关联文档: `PROJECT_STATUS.md`、`docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-28 14:42 - BinanceFuturesRiskDataSource 签名时间戳同步

- 背景: 用户通过 POST `/v1/risk/crypto/probe` 触发探针失败，根因是 `BinanceFuturesRiskDataSource` 签名请求直接用本机时间 `time.time() * 1000`，没有像现货 `RESTAlignmentCoordinator` 那样做 server time offset sync。本机时间漂移导致 timestamp 偏差 > recv_window，Binance 返回 -1021，系统按 fail-closed 拒单。
- 决策: 参照 `RESTAlignmentCoordinator` 的时间同步模式：启动时调用 `/v3/time` 获取 serverTime → 计算 `_timestamp_offset_ms = server_ms - local_ms` → 签名时用 `local_ts + offset`；遇到 -1021 自动重同步并扩大 recvWindow。
- 改动:
  - `trader/adapters/binance/crypto_risk_source.py`: 新增 `_sync_server_time_offset()`、`_get_signed_timestamp()`、`_current_recv_window_ms`；`_signed_params()` 改 async 并使用偏移时间戳；`_request()` 首次签名请求前自动同步，遇到 -1021 重同步并倍增 recvWindow。
  - `BinanceFuturesRiskDataSourceConfig` 新增 `initial_recv_window_ms` 字段保存基准窗口值。
  - `trader/tests/test_binance_crypto_risk_source.py`: `_FakeSession` 增加 `get()` 方法支持时间同步请求；更新现有测试增加 time sync mock response；新增 `test_signed_request_retries_and_resyncs_on_negative_1021` 覆盖 -1021 场景。
- 验证:
  - `python -m pytest -q trader/tests/test_binance_crypto_risk_source.py --tb=short` -> 3 passed
  - P0 回归 `python -m pytest -q trader/tests/test_binance_connector.py trader/tests/test_binance_private_stream.py trader/tests/test_binance_degraded_cascade.py trader/tests/test_deterministic_layer.py trader/tests/test_hard_properties.py --tb=short` -> 98 passed
- 风险/遗留:
  - 如果 `/v3/time` 不可用（网络问题或返回非 200），`_sync_server_time_offset()` 会静默失败并使用本机时间，这是 fallback 但仍比之前好；后续可考虑在 start() 时强制同步一次。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`（如涉及签名参数约定变更）

### 2026-05-28 13:54 - 默认禁开仓窗口改为北京时间 22:00-08:00

- 背景: 用户在北京时间 13:37 看到 `PRE_TRADE_RISK_REJECT: TRADING_HOURS: 当前时段 RESTRICTED 禁止新开仓`。排查发现默认 `TimeWindowConfig` 按 UTC `22:00-08:00` 禁开仓，和业务期望“北京时间 22:00-08:00”不一致。
- 决策: 保持 Core 层时间窗口以 UTC 评估，不引入时区依赖；把默认业务窗口转换成 UTC 存储：`PRIME 00:00-08:00 UTC`、`OFF_PEAK 08:00-14:00 UTC`、`RESTRICTED 14:00-00:00 UTC`。
- 改动:
  - `trader/core/domain/rules/time_window_policy.py`: 更新默认时间窗口和注释，明确北京业务时间与 UTC 内部时间映射。
  - `trader/tests/test_time_window_policy.py`: 更新默认窗口断言，新增北京时间 13:37/22:00/08:00 边界测试。
  - `trader/tests/test_api_endpoints.py`: 增加默认 API 配置的 `RESTRICTED start_hour=14/end_hour=0` 断言。
- 验证:
  - `python -m pytest -q trader/tests/test_time_window_policy.py trader/tests/test_api_endpoints.py::TestTimeWindowConfigEndpoints --tb=short` -> 37 passed
  - `python -m pytest -q trader/tests/test_risk_engine_layers.py trader/tests/test_crypto_risk_runtime_manager.py --tb=short` -> 12 passed
  - `git diff --check` -> passed
- 风险/遗留:
  - 已运行的后端需要 reload/restart 后，lifespan 装配的 active `RiskEngine` 才会使用新默认值。
  - `/v1/risk/time-window/config` 当前只更新 risk route 自己的 `TimeWindowPolicy` 单例，不会自动传播到已经注入 OMS 的 active `RiskEngine`；真正运行时热更新需要后续接入 runtime manager 或 OMS handler setter。
- 关联文档: `PROJECT_STATUS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-21 11:35 - Stage 5 CapitalAllocator 审查返工

- 背景: Stage 5 code review 指出 allocator/management/runner 单元测试缺失、`current_notional` 与 runtime exposure 双轨污染、`total_exposure_budget` 语义不清和全局单锁扩展性问题。
- 决策: 保留 `StrategyRunner -> CapitalAllocator -> OMS` 接入点，但把 OMS 前状态改成 in-flight reservation；只有 OMS callback 成功后才提交 committed exposure 和 storage `current_notional`。同时补齐 allocator 纯单测和 facade 测试。
- 改动:
  - `trader/services/strategy_runner.py`: 将 `_allocation_exposures` 拆成 `_allocation_reservations` 与 `_allocation_committed_exposures`；按 symbol 分片锁；OMS 成功 commit，OMS falsy/exception release；`CLIPPED` 使用普通 `signal.quantity = final_qty`。
  - `trader/tests/test_capital_allocator.py`: 新增 allocator 决策分支单测，覆盖 confidence/min size/NaN/Inf/current_state/net/total/same-direction/opposing offset/config validation。
  - `trader/tests/test_allocation_management.py`: 新增 profile 读写、notional 更新/释放、missing profile 和 trace append 测试。
  - `trader/tests/test_capital_allocator_oms_integration.py`: 增加 OMS pending 不提前提交 notional、OMS falsy release、已有 committed notional 不被失败订单扣减等测试。
  - `trader/tests/test_crypto_risk_runtime_manager.py`: 固定 audit 测试的 TimeWindow 为 PRIME，避免真实当前时间处于 RESTRICTED 时先触发 `TRADING_HOURS`。
- 验证:
  - `python -m pytest -q trader/tests/test_capital_allocator.py trader/tests/test_allocation_management.py --tb=short` -> 22 passed
  - `python -m pytest -q trader/tests/test_capital_allocator_oms_integration.py --tb=short` -> 7 passed
  - `python -m pytest -q trader/tests/test_strategy_runner.py trader/tests/test_strategy_runner_risk_mode_gate.py trader/tests/test_api_strategy_runner_endpoints.py trader/tests/test_capital_allocator.py trader/tests/test_allocation_management.py trader/tests/test_capital_allocator_oms_integration.py --tb=short` -> 80 passed
  - `python -m py_compile trader/services/strategy_runner.py trader/services/allocation_management.py trader/services/capital_allocator.py trader/tests/test_capital_allocator.py trader/tests/test_allocation_management.py trader/tests/test_capital_allocator_oms_integration.py` -> passed
  - `python -m black --check trader/services/strategy_runner.py trader/services/allocation_management.py trader/services/capital_allocator.py trader/tests/test_capital_allocator.py trader/tests/test_allocation_management.py trader/tests/test_capital_allocator_oms_integration.py --line-length 100` -> passed
  - `python -m isort --check-only trader/services/strategy_runner.py trader/services/allocation_management.py trader/services/capital_allocator.py trader/tests/test_capital_allocator.py trader/tests/test_allocation_management.py trader/tests/test_capital_allocator_oms_integration.py --profile black` -> passed
  - `python -m pytest -q trader/tests/test_binance_connector.py trader/tests/test_binance_private_stream.py trader/tests/test_binance_degraded_cascade.py trader/tests/test_deterministic_layer.py trader/tests/test_hard_properties.py --tb=short` -> passed
  - `python -m pytest -q trader/tests/test_promote_paper_workflow.py trader/tests/test_strategy_candidate_workflow.py --tb=short` -> 30 passed
  - `python -m pytest -q trader/tests/test_crypto_risk_runtime_manager.py::test_runtime_pre_trade_rejection_writes_market_audit_event --tb=short` -> passed
  - `python -m pytest -q trader/tests/ --tb=short` -> passed
- 风险/遗留:
  - committed symbol-side exposure 仍是当前 `StrategyRunner` 进程内 projection；重启恢复后需要 Stage 6 NAV/持仓持久化或 execution/order projection 重建。
  - allocation trace 记录的是分配决策，不等同于 OMS 最终接受；如需完整链路审计，后续可追加 OMS result trace。
- 关联文档: `PROJECT_STATUS.md`、`docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-20 20:16 - Stage 5 CapitalAllocator OMS 前置接入

- 背景: `CapitalAllocator` 与 allocation profile/trace 已存在，但策略信号仍直接进入 OMS，缺少跨策略敞口聚合、profile 热配置和 CLIPPED/REJECTED 审计闭环。
- 决策: 不改 Core OMS 状态机，把 allocation gate 放在 `StrategyRunner.tick()` 的 RiskMode/resource gate 之后、OMS callback 之前；未配置 profile 时保持旧行为兼容。
- 改动:
  - `trader/services/strategy_runner.py`: 注入 `CapitalAllocator` / `AllocationManagementService`，新增 profile 热读取、allocation decision、CLIPPED 数量裁剪、REJECTED 阻断、trace 写入和运行时 exposure 预留/回滚。
  - `trader/services/allocation_management.py`: 新增 `get_profile()`、`add_runtime_notional()`、`append_trace_data()`，支撑 runner 主链路读取配置和写审计。
  - `trader/tests/test_capital_allocator_oms_integration.py`: 新增 Stage 5 集成测试，覆盖 max_notional 裁剪、disabled profile 拒绝、多策略同向 net exposure 拒绝、profile 热更新和并发 OMS 前预留。
- 验证:
  - `python -m py_compile trader/services/strategy_runner.py trader/services/allocation_management.py trader/tests/test_capital_allocator_oms_integration.py` -> passed
  - `python -m pytest -q trader/tests/test_capital_allocator_oms_integration.py --tb=short` -> 5 passed
  - `python -m pytest -q trader/tests/test_strategy_runner.py trader/tests/test_strategy_runner_risk_mode_gate.py trader/tests/test_api_strategy_runner_endpoints.py trader/tests/test_capital_allocator_oms_integration.py --tb=short` -> 56 passed
  - `python -m pytest -q trader/tests/test_binance_connector.py trader/tests/test_binance_private_stream.py trader/tests/test_binance_degraded_cascade.py trader/tests/test_deterministic_layer.py trader/tests/test_hard_properties.py --tb=short` -> passed
  - `python -m pytest -q trader/tests/test_promote_paper_workflow.py trader/tests/test_strategy_candidate_workflow.py --tb=short` -> 30 passed
  - `python -m pytest -q trader/tests/ --tb=short` -> passed
  - `python -m black --check trader/services/strategy_runner.py trader/services/allocation_management.py trader/tests/test_capital_allocator_oms_integration.py --line-length 100` -> passed
  - `python -m isort --check-only trader/services/strategy_runner.py trader/services/allocation_management.py trader/tests/test_capital_allocator_oms_integration.py --profile black` -> passed
  - `git diff --check` -> passed
- 风险/遗留:
  - runtime exposure 当前为进程内账本，OMS 失败会回滚，但进程重启后的真实持仓/敞口重建还需要 Stage 6 NAV/持仓持久化或后续 PG runtime state 支持。
  - allocation trace 当前仍走控制面存储；若要跨进程审计，应补 PG 持久化仓储。
  - 全量测试仍有仓库既有 warnings：Pydantic v2 `class Config` 弃用、QuantStats 零收益样本统计警告、onchain AsyncMock 未 await warning。
- 关联文档: `PROJECT_STATUS.md`、`docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-20 20:00 - Strategy Lab 风控回测集成修复与红测覆盖

- 背景: 用户 Review 发现 7 个关键问题（3 Critical + 2 High + 1 Medium + 1 Process），涉及 debug 前后端契约不一致、risk_adjusted 未注入 RiskEngine、event_replay 使用 pass-all Mock、前端 risk_mode 未提交、debug 失败打入终态、风控报告字段缺失、文档未同步。
- 决策: 按问题优先级逐个修复，每修复一个补对应红测，最后同步文档闭环。
- 改动:
  - `trader/api/models/schemas.py`: 新增 `StrategyCandidateDebugResponse`（含 `candidate` 嵌套），`BacktestDatasetSpec` 新增 `risk_mode` 字段
  - `trader/api/routes/strategy_candidates.py`: `/debug` 返回 `StrategyCandidateDebugResponse`；失败时保持 `DRAFT` 并写入 `debug_errors`；backtest 创建时透传 `dataset.risk_mode`
  - `trader/services/deployment.py`: `risk_adjusted`/`event_replay` 创建真实 `RiskEngine` + `FakeBroker`；修复 `RiskConfig` 参数名（`max_positions`/`max_order_rate`）；`event_replay` 通过 `runner.tick()` 获取 Signal 对象；完善 `_vectorbt_result_to_simulation` 和 `_event_replay_result_to_simulation` 报告字段
  - `Frontend/src/pages/Backtests.tsx`: 按 `StrategyCandidateDebugResponse` 处理 debug 响应（`result.ok` + `result.candidate`）；提交 `dataset.risk_mode`
  - 新增红测: `test_candidate_debug_contract.py`（debug 契约 + 失败保持 DRAFT）、`test_candidate_backtest_risk_mode.py`（risk_mode 透传 + 不自动晋级）、`test_risk_adjusted_produces_risk_decisions.py`（risk_adjusted/event_replay 必须产生风控决策字段）
- 验证:
  - `python -m pytest -q trader/tests/test_strategy_candidate_workflow.py trader/tests/test_vectorbt_risk_adapter.py trader/tests/test_backtest_risk_integration.py trader/tests/test_backtest_risk_replay.py trader/tests/test_candidate_debug_contract.py trader/tests/test_candidate_backtest_risk_mode.py trader/tests/test_risk_adjusted_produces_risk_decisions.py --tb=short` -> 70 passed
  - `npm run typecheck`（Frontend）-> passed
- 风险/遗留:
  - `event_replay` 当前使用 `FakeBroker`，虽风控规则与实盘一致但成交为模拟；生产级应接入真实 broker snapshot
  - `real_feature_store` + `event_replay` 的端到端集成测试尚未覆盖
  - 前端 `risk_mode` 下拉 UI 已存在但用户体验可进一步优化（如根据 data_mode 自动推荐 risk_mode）
- 关联文档: `PROJECT_STATUS.md`、`docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`

### 2026-05-20 06:55 - Binance OHLCV 持续 Ingestion Worker

- 背景: FeatureStore 已支持 OHLCV 手动导入和 `real_feature_store` 回测读取，但真实研究级流程还缺持续从 Binance REST 拉取 OHLCV、按版本写入 FeatureStore 的 worker。
- 决策: 按五层边界拆分为 Adapter source + Service worker + Control API；Adapter 层隔离 Binance 原始 kline 数组，Service 层只处理内部 bar、分页、断点续拉和 FeatureStore 幂等写入。
- 改动:
  - `trader/adapters/binance/ohlcv_source.py`: 新增 `BinanceOHLCVRestSource`，调用 `/v3/klines` 并转换为内部 `BinanceOHLCVBar`。
  - `trader/services/ohlcv_ingestion.py`: 新增 `BinanceOHLCVIngestionWorker`，支持 sync once、start/stop/status、分页和 latest+interval 续拉。
  - `trader/api/routes/data_catalog.py`: 新增 `/v1/data/ohlcv/sync-binance`、`/worker/start`、`/worker/stop`、`/worker/status` 和 env autostart helper。
  - `trader/api/models/schemas.py`: 新增 Binance OHLCV ingestion request/result/status DTO。
  - `trader/api/main.py`: 在 lifespan 中按 `BINANCE_OHLCV_INGESTION_ENABLED` 可选启动 worker，并在 shutdown 关闭。
  - `Frontend/src/pages/Data.tsx`、`Frontend/src/api/research.ts`、`Frontend/src/types/research.ts`: Data 页面新增 worker 控制和状态展示。
  - `trader/tests/test_api_binance_ohlcv_ingestion.py`、`trader/tests/test_binance_ohlcv_ingestion_worker.py`: 新增无网络 fake worker/source 测试。
- 验证:
  - `python -m pytest -q trader/tests/test_api_binance_ohlcv_ingestion.py trader/tests/test_binance_ohlcv_ingestion_worker.py trader/tests/test_api_data_ohlcv_feature_store.py trader/tests/test_api_backtest_vectorbt_engine.py trader/tests/test_feature_store_range.py --tb=short` → 28 passed
  - `npm run typecheck`（Frontend）→ passed
  - `python -m py_compile trader/adapters/binance/ohlcv_source.py trader/services/ohlcv_ingestion.py trader/api/models/schemas.py trader/api/routes/data_catalog.py trader/api/main.py trader/tests/test_api_binance_ohlcv_ingestion.py trader/tests/test_binance_ohlcv_ingestion_worker.py` → passed
  - scoped `black --check` / `isort --check-only` / `git diff --check` → passed
  - 本地 API smoke：`POST /v1/data/ohlcv/sync-binance` with `feature_version=smoke_binance_ohlcv_20260520` → imported 1 bar，coverage 可查询
- 风险/遗留: Worker 已能持续写 FeatureStore，但尚未把 OHLCV freshness 接入 Promote gate / Portfolio Autopilot；expected_points 仍按导入覆盖展示，后续应按 interval 与目标窗口计算质量阈值。
- 关联文档: `PROJECT_STATUS.md`、`docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-20 06:27 - FeatureStore OHLCV 导入与 Data 页面覆盖展示

- 背景: `engine=vectorbt + data_mode=real_feature_store` 已能从 FeatureStore 读取 OHLCV，但仓库还缺少把 OHLCV 写入 FeatureStore 的前端入口与覆盖查询；Data 页面仍无法告诉用户某个 `feature_version` 是否真的有数据。
- 决策: 在 Control Plane 增加最小可审计的 OHLCV import/coverage API，写入仍复用 FeatureStore 的幂等与冲突保护；前端 Data 页面只展示真实 coverage 聚合，不静态伪造 FeatureStore 可用性。
- 改动:
  - `trader/api/routes/data_catalog.py`: 新增 `/v1/data/ohlcv/import`、`/v1/data/ohlcv/coverage`，并让 `/v1/data/catalog` 动态返回 `feature_store_ohlcv` 覆盖。
  - `trader/api/models/schemas.py`: 新增 `OHLCVBarInput`、`OHLCVImportRequest`、`OHLCVImportResponse`，扩展 `DataSourceStatus` 覆盖字段。
  - `trader/adapters/persistence/feature_store.py`: 新增 `list_feature_coverage()`，支持 memory 与 PostgreSQL 聚合。
  - `Frontend/src/pages/Data.tsx`、`Frontend/src/api/research.ts`、`Frontend/src/types/research.ts`: Data 页面支持导入 OHLCV JSON，并展示 FeatureStore coverage 表。
  - `trader/tests/test_api_data_ohlcv_feature_store.py`: 覆盖导入成功、幂等重复、非法 K 线拒绝和 catalog 动态更新。
  - 同步接口契约、架构、计划、状态和经验文档。
- 验证:
  - `python -m pytest -q trader/tests/test_api_data_ohlcv_feature_store.py trader/tests/test_api_backtest_vectorbt_engine.py trader/tests/test_feature_store_range.py --tb=short` → 23 passed
  - `npm run typecheck`（Frontend）→ passed
  - `python -m py_compile trader/api/models/schemas.py trader/api/routes/data_catalog.py trader/adapters/persistence/feature_store.py trader/services/backtesting/feature_store_data_provider.py trader/services/deployment.py trader/tests/test_api_data_ohlcv_feature_store.py trader/tests/test_api_backtest_vectorbt_engine.py` → passed
  - scoped `black --check` / `isort --check-only` / `git diff --check` → passed
- 风险/遗留: 当前是手动/API 导入和覆盖聚合；持续自动拉取 Binance OHLCV、按 interval 计算目标 expected_points、以及把 data_quality 门禁和 OOS/成本压力测试合并到 Promote gate 仍需后续实现。
- 关联文档: `PROJECT_STATUS.md`、`docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-19 23:21 - VectorBT 真实 FeatureStore 数据接入

- 背景: 上一轮已打通 `engine=vectorbt` 主链路，但 `data_mode=real_feature_store` 仍返回“未接 provider”的 fail-closed 错误；真实研究级回测需要从 FeatureStore 按 `feature_version` 读取 OHLCV，并输出数据质量证据。
- 决策: 新增 `FeatureStoreOHLCVDataProvider` 实现 `DataProviderPort`，让 VectorBT 继续只依赖 provider port；支持 `ohlcv` 单列 dict 和 `open/high/low/close/volume` 五列对齐两种存储形态。
- 改动:
  - `trader/services/backtesting/feature_store_data_provider.py`: 新增 FeatureStore OHLCV provider、质量摘要、缺数据 fail-closed。
  - `trader/services/deployment.py`: `engine=vectorbt + real_feature_store` 注入 FeatureStore provider，报告 metrics 写入 `data_quality_summary`。
  - `trader/tests/test_api_backtest_vectorbt_engine.py`: 新增真实 FeatureStore 回测成功和缺数据失败测试。
  - `Frontend/src/components/backtests/BacktestDetailPanel.tsx`: 新增 Data Quality 展示卡片。
  - 同步接口契约、架构、计划、状态和经验文档。
- 验证:
  - `python -m pytest -q trader/tests/test_api_backtest_vectorbt_engine.py trader/tests/test_backtesting_vectorbt_adapter.py trader/tests/test_feature_store_range.py --tb=short` → 24 passed
  - `npm run typecheck`（Frontend）→ passed
  - `python -m py_compile trader/services/backtesting/feature_store_data_provider.py trader/services/deployment.py trader/tests/test_api_backtest_vectorbt_engine.py` → passed
  - scoped `black --check` / `isort --check-only` / `git diff --check` → passed
- 风险/遗留: 当前接的是读取侧；持续写入 OHLCV 的生产 ingestion、Data 页面版本覆盖展示和门禁 OOS/成本压力测试仍需后续补齐。
- 关联文档: `PROJECT_STATUS.md`、`docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-19 23:00 - VectorBT 回测接入与前端打通

- 背景: 仓库已有 `VectorBTAdapter`，但 `/v1/backtests` 主入口和前端 Backtests 页面仍只能走旧 `StrategyRunner` 模拟路径；真实 `vectorbt` API 还存在 `init_capital`、`final_capital()`、`pf.win_rate()` 等不兼容调用。
- 决策: 保留 `strategy_runner` 作为默认兼容路径，新增 `engine=vectorbt` 分支；第一步只打通 `dev_smoke` 无网络烟测，`real_feature_store` 在未注入真实 provider 前 fail-closed。
- 改动:
  - `BacktestRequest` / `BacktestRun` / `BacktestReport` 新增 `engine` 字段，值域为 `strategy_runner|vectorbt`。
  - `BacktestService` 新增 `StrategyRunner -> VectorBT` 桥接和 deterministic OHLCV provider，VectorBT 报告写入统一 artifact/metrics。
  - `VectorBTAdapter` 修复为真实 VectorBT API：`init_cash`、`final_value()`、`pf.trades.win_rate()`、权益曲线和 `records_readable` 交易提取。
  - 前端 Backtests/Strategy Lab 新增 Engine/Data Mode 选择并提交 `engine`，列表和报告详情展示回测引擎。
- 验证:
  - `python -m pytest -q trader/tests/test_api_backtest_vectorbt_engine.py trader/tests/test_backtesting_vectorbt_adapter.py --tb=short` → 6 passed
  - `npm run typecheck`（Frontend）→ passed
  - `python -m py_compile trader/api/models/schemas.py trader/api/routes/backtests.py trader/services/deployment.py trader/services/backtesting/vectorbt_adapter.py` → passed
  - `git diff --check` → passed
  - 本地运行后端/前端后，`POST /v1/backtests` with `engine=vectorbt` → `COMPLETED`，report/metrics 均标记 `vectorbt`
- 风险/遗留: VectorBT 当前主 API 只接通 `dev_smoke` provider；研究级 `real_feature_store` 还需要注入真实 FeatureStore/DataProviderPort，并补数据质量门禁后才能用于 Promote 准入。
- 关联文档: `PROJECT_STATUS.md`、`docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-19 05:00 - 阶段6 组合风险增强验收修正

- 背景: 阶段6交付新增组合风险增强服务，但验收发现 scoped mypy 失败；契约中 stress shock 语义不清；实现未区分多空方向，且同 symbol 多条 position 会被覆盖。
- 决策: 保持 Core 纯计算与 deterministic stress risk；`symbol_shocks` 明确为价格乘数；stress loss 使用方向敏感 PnL；集中度按 symbol 聚合。
- 改动:
  - `trader/core/domain/services/portfolio_risk_enhancement.py`: 修复 `sum(..., Decimal("0"))` 类型问题；新增 `_risk_price()` 非正价格保护；stress result 增加 `pnl`；同 symbol notional 聚合。
  - `trader/tests/test_portfolio_risk_enhancement_service.py`: 增加 short downturn 盈利、重复 symbol 聚合、非正价格不产生负敞口测试。
  - `docs/INTERFACE_CONTRACTS.md`: 修正 price multiplier / direction-aware loss / fail-closed 约束。
- 验证:
  - `python -m pytest -q trader/tests/test_portfolio_risk_enhancement.py trader/tests/test_portfolio_risk_enhancement_service.py --tb=short` → 46 passed
  - `python -m mypy trader/core/domain/services/portfolio_risk_enhancement.py --ignore-missing-imports --follow-imports=skip` → Success
  - `python -m py_compile trader/core/domain/services/portfolio_risk_enhancement.py` → passed
- 风险/遗留: 尚未把组合风险输出接入 RiskSizingEngine / OMS pre-trade；volatility 和 correlation matrix 仍需后续生产数据接线。
- 关联文档: `PROJECT_STATUS.md`、`docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/EXPERIENCE_SUMMARY.md`、`docs/PLAN.md`

### 2026-05-19 04:00 - 阶段5 盘中与交易后风控验收修正

- 背景: 阶段5交付声明新增盘中 monitor，但实际只新增了 controller 直调测试；同时 `risk_mode_controller.py` 用 `except Exception: pass` 吞掉审计异常，违反 Fail-Closed 可观测约束。
- 决策: 新增 Core 层 `IntradayRiskMonitor` 作为真实生产入口；RiskMode 目标由 monitor 明确选择，审计异常只影响审计写入，不影响模式升级，并必须记录 warning。
- 改动:
  - `trader/core/domain/services/intraday_risk_monitor.py`: 新增 mark price、open order、WS silence、margin ratio、drawdown、liquidation buffer 检查方法。
  - `trader/core/domain/services/risk_mode_controller.py`: 新增 `escalate_to()`，审计回调异常改为 `logger.warning(...)`。
  - `trader/tests/test_intraday_risk_monitors.py`: 新增真实 monitor 入口测试，保留 controller 幂等和审计测试。
  - 同步更新阶段5契约、架构、状态、经验和计划文档。
- 验证:
  - `python -m pytest -q trader/tests/test_intraday_risk_monitors.py trader/tests/test_margin_risk_calculator.py trader/tests/test_risk_mode_controller.py --tb=short` → 80 passed
  - `python -m mypy trader/core/domain/services/intraday_risk_monitor.py trader/core/domain/services/risk_mode_controller.py --ignore-missing-imports --follow-imports=skip` → Success
  - `risk_mode_controller.py` / `intraday_risk_monitor.py` 无 `except: pass`
- 风险/遗留: monitor 调度尚未接入真实 WS/private stream/MonitorService；当前完成的是 Core 决策入口和 RiskMode 升级闭环。
- 关联文档: `PROJECT_STATUS.md`、`docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/EXPERIENCE_SUMMARY.md`、`docs/PLAN.md`

### 2026-05-19 03:00 - 阶段4 保证金与强平模型升级验收修正

- 背景: 阶段4交付将 `MarginRiskCalculator` 扩展到强平价、费用缓冲和 bracket 语义，但验收发现强平价测试在测试文件内复制了本地 `calculate_liquidation_price()`，没有真正覆盖生产实现；生产公式还存在把 `maint_amount` 直接加到价格上的维度问题。
- 决策: 测试必须调用生产 `MarginRiskCalculator.calculate_liquidation_price()`；强平价按保证金等式求解，费用缓冲计入有效维持保证金，保持 Core 无 IO、确定性、可回放。
- 改动:
  - `trader/core/domain/services/margin_risk_calculator.py`: 修正 long/short 强平价公式，使用 `entry_notional`、`effective_initial_margin`、`maint_margin_ratio`、`maint_amount` 和 fee buffer 解算；`calculate_risk_adjusted_margin()` 将费用计入 adjusted maintenance。
  - `trader/tests/test_margin_risk_calculator.py`: 移除影子 `LiquidationPriceResult` 和影子 `calculate_liquidation_price()`；费用缓冲测试改为断言生产函数输出。
  - `trader/core/domain/models/crypto_risk.py`: 补充 `Optional` 导入，修复阶段4相关 DTO 类型追踪。
  - `docs/INTERFACE_CONTRACTS.md`: 修正阶段4强平价公式与测试约束。
- 验证:
  - `python -m pytest -q trader/tests/test_margin_risk_calculator.py trader/tests/test_risk_sizing_engine.py trader/tests/test_oms_pretrade_risk_gate.py --tb=short` → 50 passed
  - `python -m mypy trader/core/domain/services/margin_risk_calculator.py --ignore-missing-imports --follow-imports=skip` → Success
  - 未加 `--follow-imports=skip` 的 mypy 会追入历史类型债，当前仍有非阶段4遗留错误。
- 风险/遗留: MarginRiskCalculator 仍未接入 RiskSizingEngine constraint；费用配置仍需 runtime/交易所费率接线。
- 关联文档: `PROJECT_STATUS.md`、`docs/INTERFACE_CONTRACTS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-19 02:00 - 阶段3.6 Funding/OI 静默异常修复

- 背景: 阶段3最终验收发现 `BinanceFundingOIMetricsSource` 的历史窗口读取异常分支仍存在静默吞异常风险；虽然返回空窗口会触发 fail-closed/window_insufficient，但定位真实数据源故障时缺少日志证据。
- 决策: Funding/OI live 数据链路允许在 adapter/source 异常时返回缺失值进入 fail-closed，但异常必须记录 warning，禁止 `except Exception: pass`。
- 改动:
  - `trader/services/crypto_risk_snapshot.py`: `_get_current_funding()`、`_get_current_oi()`、`_get_latest_funding_ts()`、`_get_latest_oi_ts()` 捕获异常时记录 warning 后返回缺失值。
  - `trader/services/crypto_risk_snapshot.py`: `_get_funding_history()`、`_get_oi_history()` 捕获异常时记录 warning 后返回空历史窗口。
  - `PROJECT_STATUS.md`: 更新阶段3状态、测试口径和历史窗口说明，移除“实时值模拟”的旧描述。
- 验证:
  - `python -m pytest -q trader/tests/test_funding_oi_live_wiring.py trader/tests/test_funding_oi_window_calculator.py trader/tests/test_funding_oi_metrics_provider.py trader/tests/test_crypto_risk_p0.py --tb=short`
  - `python -m pytest -q trader/tests/test_risk_mode_oms_integration.py trader/tests/test_strategy_runner_risk_mode_gate.py trader/tests/test_risk_mode_controller.py --tb=short`
  - scoped mypy: `crypto_risk_snapshot.py`、`crypto_risk_runtime.py`、`funding_oi_metrics_provider.py`、`funding_oi_window_calculator.py`、`crypto_pre_trade_risk_plugin.py`、`funding_oi_stream.py`
- 风险/遗留: 当前异常日志进入服务日志；后续若需要运维面板展示，可把具体 source_error 汇入 audit details。
- 关联文档: `PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-19 01:00 - 阶段3.3 Funding/OI Live Wiring 返工修复

- 背景: 阶段3.2实现后仍有4个问题：
  1. `BinanceFundingOIMetricsSource._fetch_current_funding()` 使用 `hasattr(broker, "get_funding_rate")`，但 `BinanceFuturesRiskDataSource` 没有此方法，导致 live funding永远为 None
  2. `_fetch_current_oi()` 直接 `return None`，OI永远缺失
  3. `update_budget()` 重建 provider 时丢失 `funding_oi_metrics` wiring
  4. 没有新增测试覆盖关键 wiring
- 决策: 实现真正的 Binance Current Funding/OI 数据源，复用已有的 `CurrentFundingOIPort` 接口
- 改动:
  - `trader/adapters/binance/funding_oi_stream.py`: 新增 `BinanceCurrentFundingOISource` 实现 `CurrentFundingOIPort`
  - `trader/services/crypto_risk_snapshot.py`: 重构 `BinanceFundingOIMetricsSource` 使用 `BinanceCurrentFundingOISource`
  - `trader/api/crypto_risk_runtime.py`: 更新 wiring + `update_budget()` 保留 `funding_oi_metrics`
  - `trader/tests/test_funding_oi_live_wiring.py`: 新增 11 个 wiring 测试
- 验证:
  - 60 passed (Funding/OI calculator + metrics provider + live wiring + crypto P0)
  - 50 passed (RiskMode)
  - mypy → Success
- 风险/遗留:
  - OI 历史窗口暂使用实时值模拟，后续可增强使用 FeatureStore
  - `BinanceCurrentFundingOISource` 依赖 Binance REST API，需网络可达
- 关联文档: `PROJECT_STATUS.md`

### 2026-05-18 23:00 - 阶段3.1+3.2 Funding/OI 生产数据接线

- 背景: 阶段3.1审线发现核心断点：`DataSourceCryptoRiskSnapshotProvider` 没有构建 `funding_oi_metrics`，live runtime 永远返回空字典，导致 Funding/OI 风控实际上永远是"数据缺失拒绝"而非"基于实时市场状态拒绝"。
- 决策: 阶段3.2 最小闭环：注入 `FundingOIMetricsPort` → `BinanceFundingOIMetricsSource` → snapshot
- 改动:
  - `trader/services/crypto_risk_snapshot.py`: 新增 `FundingOIMetricsPort` Protocol、`BinanceFundingOIMetricsSource`
  - `trader/api/crypto_risk_runtime.py`: wiring `BinanceFundingOIMetricsSource` 到 snapshot provider
  - fail-closed: metrics 计算失败时抛出 `CryptoRiskSnapshotUnavailable`
- 验证:
  - 49 passed (Funding/OI + crypto P0)
  - 50 passed (RiskMode)
  - mypy → Success
- 风险/遗留:
  - `BinanceFundingOIMetricsSource` 只拉取 funding rate，OI 历史窗口使用实时值模拟
  - 后续可增强：使用 Binance funding history API 或 FeatureStore
- 关联文档: `PROJECT_STATUS.md`

### 2026-05-18 22:00 - 阶段2.1 第四轮返工（系统强平入口修正）

- 背景: 第三轮发现两个问题：1) LIQUIDATE_AND_DISCONNECT 的系统强平入口可以绕过开仓限制（只检查 is_system_liquidation=True，未检查信号类型）；2) 测试数量口径仍不准确。
- 决策: 将系统强平入口从布尔标签升级为真正的 reduce-only 约束。
- 改动:
  - `trader/services/oms_callback.py`: LIQUIDATE_AND_DISCONNECT 放行条件改为 `is_system_liquidation=True AND (is_close_signal() OR reduce_only=True)`
  - `trader/tests/test_risk_mode_oms_integration.py`: 新增 `test_oms_liquidate_and_disconnect_blocks_open_even_with_system_liquidation_flag`
  - `PROJECT_STATUS.md`: 清理重复 header，修正测试数量为 27+23=50
- 验证:
  - 50 passed ✅ (20 OMS集成 + 7 StrategyRunner + 23 Controller)
  - mypy → Success ✅
- 关联文档: `PROJECT_STATUS.md`

### 2026-05-18 21:00 - 阶段2.1 RiskMode/KillSwitch 统一控制 OMS（含返工）

- 背景: 阶段2原实现存在4个阻断点：1) PROJECT_STATUS.md 被截断；2) NO_NEW_POSITIONS 逻辑错误（只设置 blocked_reason 但不阻止开仓）；3) 测试主要 mock OMS callback 而非 StrategyRunner tick 路径；4) 测试数量口径不准确。
- 决策: 补阶段2.1返工：恢复历史文档、修复 RiskMode gate 逻辑、添加真实的 StrategyRunner tick 路径测试。
- 改动:
  - `PROJECT_STATUS.md`: 恢复历史内容（使用 git checkout），在顶部追加阶段2.1记录
  - `trader/services/strategy_runner.py`: 修复 RiskMode gate 逻辑；CLOSE_ONLY 只阻止开仓信号，允许减仓信号；CANCEL_ALL_AND_HALT/LIQUIDATE_AND_DISCONNECT 阻止所有策略信号
  - `trader/tests/test_strategy_runner_risk_mode_gate.py`: 新增7个测试，真实测试 StrategyRunner.tick() 路径中的 RiskMode gate 行为
- 验证:
  - 50 passed ✅ (20+7+23) - 注：第三轮修正后口径
  - mypy strategy_runner.py → Success ✅
- 风险/遗留:
  - 测试数量：OMS集成 20个 + StrategyRunner 7个 + Controller 23个 = 50个总计
  - 下一步：阶段3 Funding/OI 生产数据接线
- 关联文档: `PROJECT_STATUS.md`
  - 下一步：阶段3 Funding/OI 生产数据接线
- 关联文档: `PROJECT_STATUS.md`

### 2026-05-18 20:30 - 阶段2 RiskMode/KillSwitch 统一控制 OMS

- 背景: RiskMode/KillSwitch 需要成为实盘执行链路的一等控制源。StrategyRunner 做 early gate，OMS 做 final gate。
- 决策: 在 StrategyRunner.tick() 中增加 RiskMode 检查回调，CLOSE_ONLY 及以上模式阻止所有信号。
- 改动:
  - `trader/services/strategy_runner.py`: 新增 `set_risk_mode_callback()` 方法和 `_risk_mode_callback` 属性
  - RiskMode early gate 检查逻辑：CLOSE_ONLY 及以上阻止所有信号
  - `trader/tests/test_risk_mode_oms_integration.py`: 新增 9个测试
- 验证:
  - 36 passed ✅
  - mypy scoped 7 files → Success ✅
- 风险/遗留:
  - KillSwitch 和 RiskMode 语义必须保持一致
  - 下一步：阶段3 Funding/OI 生产数据接线
- 关联文档: `PROJECT_STATUS.md`、`docs/INTERFACE_CONTRACTS.md` 8.8节

### 2026-05-18 20:10 - P0 风控链路 mypy scoped 收敛

- 背景: 全仓 `mypy trader/` 存在大量历史类型债，不适合作为阶段1/2风控闭环的即时门禁；但 OMS、RiskEngine、RiskSizing、RiskMode 等 P0 风控链路需要先收敛，避免关键下单路径继续新增类型不确定性。
- 决策: 采用 scoped mypy 门禁，范围限定 `oms_callback.py`、`risk_engine.py`、`risk_decision.py`、`risk_sizing_engine.py`、`risk_mode.py`、`risk_mode_controller.py`，并使用 `--follow-imports=skip` 隔离非本阶段依赖噪声。
- 改动: `OMSCallbackHandler._reserved_balance()` 为 `sum()` 增加 `Decimal("0")` 初始值；新增 `FillCallback` 类型别名，允许同步或异步 fill callback；主下单和 WS fill 路径均只在回调返回 awaitable 时 await/调度任务。
- 验证: scoped mypy 6 个 P0 文件 Success；OMS+RiskSizing 回归 26 passed；Crypto Risk P0 + RiskMode 回归 35 passed。
- 风险/遗留: 全仓 mypy 仍有既存技术债，需要后续单独开全仓类型收敛专项；本次不清理 P10 未提交文件和历史 tests/fakes 类型问题。
- 关联文档: `PROJECT_STATUS.md`

### 2026-05-18 19:30 - 阶段1.1 实盘 RiskSizing 裁剪接入 OMS（含返工）

- 背景: 阶段1功能主线通过（broker 下单前应用 final_qty），但有3个阻断点：1) 审计测试断言不成立（只检查 order_submit_ok，没验证字段）；2) final_qty 解析无保护；3) 缺少文档闭环记录。
- 决策: 补阶段1.1返工：CLIP 订单写入审计字段、解析保护、storage 读取验证。
- 改动:
  - `trader/services/oms_callback.py`:
    - `_apply_risk_sizing_clip()`: `Decimal(str(final_qty_str))` 包 try-except，解析失败时 `_record_rejection()` + `RiskRejectedError`
    - `signal.metadata["risk_sizing_decision"] = sizing_dict` 保存裁剪上下文
    - `execute_signal()`: CLIP 成功订单写入 `risk_sizing_decision`、`risk_requested_qty`、`risk_normalized_qty`、`risk_final_qty`、`risk_limiting_factor`、`risk_trace_id`
  - `trader/tests/test_oms_pretrade_risk_gate.py`:
    - `test_oms_pretrade_risk_clip_audits_requested_and_final_qty`: 改为读取 storage 验证字段存在且值正确
- 验证:
  - 5个新测试全部通过 ✅
  - OMS + RiskSizing: 26 passed ✅
  - Crypto Risk P0: 12 passed ✅
- 风险/遗留:
  - mypy 全仓有既存类型债（不要求阶段1清完）
  - 下一步：阶段2 RiskMode/KillSwitch 控制 OMS
- 关联文档: `PROJECT_STATUS.md`、`docs/INTERFACE_CONTRACTS.md`

- 背景: 用户发现阶段0契约存在4个歧义：1) `RiskSizingDecision.calculate()` 写错应为 `RiskSizingEngine.calculate()`；2) 缺少三条链路架构图；3) RiskMode 动作矩阵用单一 blocks_all_orders 混淆三种命令；4) 缺少文档闭环记录。
- 决策: 先修正4个问题再进入阶段1。统一计算入口为 `RiskSizingEngine.calculate()`；新增三条链路图；区分 place_order/cancel_order/reduce_only liquidation 命令；追加文档记录。
- 改动:
  - `docs/INTERFACE_CONTRACTS.md`：
    - 8.7.5节：将 `RiskSizingDecision.calculate()` 修正为 `RiskSizingEngine.calculate(signal, snapshot, trace_id)`
    - 8.8.3节：RiskMode 动作矩阵改为区分三种命令（place_order/cancel_order/reduce_only liquidation）
    - 新增 8.5.2节：Funding/OI Runtime Contract（数据源、freshness、fail-closed 行为矩阵）
  - `docs/PROJECT_ARCHITECTURE.md`：
    - 新增 5.1节：三条风控闭环链路（RiskSizing裁剪、RiskMode/KillSwitch控制、Funding/OI数据）
  - `PROJECT_STATUS.md`：追加阶段0完成记录
- 验证:
  - `python -m pytest -q trader/tests/test_oms_pretrade_risk_gate.py trader/tests/test_risk_sizing_engine.py --tb=short` → 21 passed ✅
  - `python -m pytest -q trader/tests/test_binance_connector.py trader/tests/test_binance_private_stream.py trader/tests/test_binance_degraded_cascade.py trader/tests/test_deterministic_layer.py trader/tests/test_hard_properties.py --tb=short` → 108 passed ✅
  - `python -m mypy trader/core/domain/models/risk_decision.py trader/core/domain/models/risk_mode.py trader/core/domain/services/risk_sizing_engine.py --ignore-missing-imports` → Success ✅
- 风险/遗留:
  - 契约已锁定，后续阶段开发必须基于这三份契约
  - 阶段1目标：CLIP 决策下 broker 实际收到 final_qty，不是原始 requested_qty
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`PROJECT_STATUS.md`

### 2026-05-18 17:30 - P10 任务包 6 返工：VectorBT 真路径 + 格式修复

- 背景: 主审不通过。P1: `TestVectorBTReplayConsistency` 没有走 VectorBT 路径，仅用 `BacktestRiskIntegration` 间接验证。P1: black/isort 格式检查实际失败，5 个文件需要 reformat。
- 决策: 重写 `TestVectorBTReplayConsistency`，真正实例化 `VectorBTAdapterWithRisk`，调用 `_build_risk_adjusted_input_plan()`，比较 plan 的 approved_orders/clipped_orders/rejected_orders 与 replay 决策分类。运行 black/isort 修复格式。
- 改动:
  - 重写 `TestVectorBTReplayConsistency`（3 个测试）：
    - `test_order_classification_matches_vectorbt_plan`：真正调用 `VectorBTAdapterWithRisk._build_risk_adjusted_input_plan()`，比较 replay 的 approved/clipped/rejected 分类与 VectorBT risk plan 的 approved_orders/clipped_orders/rejected_orders
    - `test_effective_quantity_matches_vectorbt_plan`：验证 approved 和 clipped 订单的 effective_quantity 跨路径一致
    - `test_rejection_reason_counts_match_vectorbt_plan`：验证 rejection_reason 计数跨路径一致
  - 运行 `black --line-length 100` 修复 6 个文件格式
  - 运行 `isort --profile black` 修复 6 个文件 import 排序
- 验证:
  - 163 passed, 2 warnings
  - `python -m black --check --line-length 100 ...` → passed ✅
  - `python -m isort --check-only --profile black ...` → passed ✅
  - `py_compile` → passed ✅
  - `git diff --check` → passed ✅
- 风险/遗留:
  - 一致性测试使用 mock RiskEngine，未覆盖真实 CryptoPreTradeRiskPlugin 的完整链路
  - VectorBT 一致性测试现在真正走 `_build_risk_adjusted_input_plan()` 路径，审计闭环
- 关联文档: `docs/INTERFACE_CONTRACTS.md` P10 契约、`PROJECT_STATUS.md`

### 2026-05-18 16:00 - P10 任务包 6：一致性与回归

- 背景: P10 回测风险重放引擎需要证明 replay 路径与现有风控调用路径一致。任务包 5 修复了 duration 重叠和 after-risk 指标归零问题，任务包 6 需要验证一致性。
- 决策: 通过同一 signal + 同一 RiskCheckResult 序列，分别走 replay 和 BacktestRiskIntegration 两条路径，断言分类、effective_quantity、rejection_reason 完全一致。
- 改动:
  - 新增 `TestReplayRiskEngineConsistency`（7 个测试）：
    - `test_approved_signal_matches_direct_check`：approved 信号 replay 分类一致
    - `test_rejected_signal_matches_direct_check`：rejected 信号 replay 分类一致
    - `test_clipped_signal_matches_direct_check`：clipped 信号 replay 分类一致
    - `test_mixed_signals_match_direct_check`：混合信号 replay 分类一致
    - `test_replay_and_integration_classify_identically`：replay 与 BacktestRiskIntegration 分类完全一致
    - `test_effective_quantity_matches_integration`：effective_quantity 跨路径一致
    - `test_rejection_reason_matches_integration`：rejection_reason 跨路径一致
  - 新增 `TestVectorBTReplayConsistency`（1 个测试）：
    - `test_order_classification_matches_vectorbt`：VectorBT risk-adjusted 与 replay 订单分类一致
  - 新增 `_make_signal_with_dt` 辅助函数：BacktestRiskIntegration 需要 datetime 类型 timestamp，而 _make_signal 使用 int
- 验证:
  - 139 passed, 2 warnings
  - black/isort/py_compile/git diff check → passed（后经主审验证 black/isort 实际失败，返工修复）
- 风险/遗留:
  - 一致性测试使用 mock RiskEngine，未覆盖真实 CryptoPreTradeRiskPlugin 的完整链路
  - VectorBT 一致性测试通过 BacktestRiskIntegration 间接验证，未直接调用 VectorBTAdapterWithRisk（返工已修复）
- 关联文档: `docs/INTERFACE_CONTRACTS.md` P10 契约、`PROJECT_STATUS.md`

### 2026-05-15 14:00 - P9.5 回测市场端口准备 + 架构修正

- 背景: P9.5 实现回测用市场端口（TradingCalendarPort / MarketCostModelPort / MarketRuleSnapshotProviderPort），不接入真实行情/券商/交易接口。审计发现阻断问题：1) 文档闭环缺失；2) 重复定义 OrderSide/AssetClass；3) A 股字段污染通用 snapshot；4) limit_up/limit_down 语义错误。
- 决策: 复用 core 层已有枚举；A 股专属字段放入 metadata["china_stock"]；字段命名修正为 limit_up_rate/limit_down_rate；更新 INTERFACE_CONTRACTS.md 8.12 节。
- 改动:
  - 新增 `trader/services/backtesting/trading_calendar_port.py`：`TradingCalendarPort`、`FakeTradingCalendar`、`ChinaStockCalendar`
  - 新增 `trader/services/backtesting/market_cost_model_port.py`：`MarketCostModelPort`、`NoOpCostModel`、`ChinaStockCostModel`
  - 新增 `trader/services/backtesting/market_rule_snapshot_provider_port.py`：`MarketRuleSnapshotProviderPort`、`FakeMarketRuleSnapshotProvider`、`ChinaStockSnapshotProvider`、`MarketRuleSnapshot`、`ChinaStockMetadata`
  - 新增 `trader/tests/test_market_ports.py`：24 个测试
  - 更新 `docs/INTERFACE_CONTRACTS.md`：新增 8.12 节 P9.5 契约
  - 更新 `docs/PLAN.md`、`PROJECT_STATUS.md`
- 验证:
  - `python -m pytest trader/tests/test_market_ports.py -v --tb=short` → 24 passed
  - black/isort/mypy → passed
- 风险/遗留:
  - P9 全部子阶段完成，可以提交
  - A 股字段通过 metadata 隔离，避免跨市场抽象污染
- 关联文档: `docs/INTERFACE_CONTRACTS.md` 8.12 节、`docs/PLAN.md`、`PROJECT_STATUS.md`

### 2026-05-14 14:45 - QuantConnect Lean legacy 运行时代码清理

- 背景: 回测架构已收敛为 Qlib research / VectorBT fast backtest / future EventDrivenRiskReplay，`strategy_adapter.py` 与 `result_converter.py` 仍作为 Lean legacy runtime 文件留在 `trader/services/backtesting/`，容易误导后续开发继续接入旧路线。
- 决策: 删除 Lean 运行时代码，保留 ADR/比较文档中的历史选型背景；不删除历史文档记录，不改变 VectorBT active implementation。
- 改动:
  - 删除 `trader/services/backtesting/strategy_adapter.py`
  - 删除 `trader/services/backtesting/result_converter.py`
  - 清理 `trader/tests/test_backtesting_adapters.py` 中依赖上述模块的旧 Lean 测试，保留 execution simulator、slippage、SL/TP 与 next-bar 关键测试
  - 更新 `trader/services/backtesting/__init__.py`、`trader/services/backtesting/ports.py`、`docs/backtesting_architecture.md`、`docs/PROJECT_ARCHITECTURE.md` 和 `docs/adr/ADR-002-backtesting-research-architecture-convergence.md`
- 验证:
  - `rg "result_converter|strategy_adapter" trader` → 无 active 代码引用
  - `python -m pytest trader/tests/test_backtesting_adapters.py trader/tests/test_backtesting_vectorbt_adapter.py trader/tests/test_vectorbt_risk_adapter.py trader/tests/test_backtest_risk_integration.py -q --tb=short` → passed
  - black/isort/py_compile/git diff check → passed
- 风险/遗留:
  - 历史文档中仍保留 QuantConnect Lean 选型记录，均作为 superseded/historical reference
  - 后续新增回测能力应走 VectorBT 或 EventDrivenRiskReplay，不得重新引入 Lean runtime 适配层

### 2026-05-14 14:30 - P9.0+P9.1 市场无关规则框架

- 背景: P9 需要构建"市场无关规则接口 + 市场专用规则插件"架构，使 A 股规则和 Crypto 规则可以被插件化而不互相污染。
- 决策: Core 层只定义 `MarketRuleIntent`/`MarketRuleCheckResult`/`MarketRulePlugin` 契约和 `MarketRuleEngine` 调度引擎；A 股规则放入 `ChinaStockMarketRulePlugin`，Crypto 规则放入 `CryptoMarketRulePlugin`；`OrderSide`/`OrderType` 直接复用 `trader.core.domain.models.order` 中的枚举。
- 改动:
  - 新增 `trader/core/domain/models/market_rules.py`：`MarketRuleIntent`、`MarketRuleViolation`、`MarketRuleCheckResult`、`MarketRulePlugin`、导出 `OrderSide`/`OrderType`
  - 新增 `trader/core/domain/services/market_rule_engine.py`：`MarketRuleEngine`、`MarketRuleEngineConfig`；插件调度、结果聚合、fail-closed 包装
  - 新增 `trader/tests/test_market_rule_engine.py`：11 个测试覆盖无插件 fail-closed、supports() 异常 fail-closed、check() 异常 fail-closed、一个 reject 阻止整体、多插件 normalized_qty 取最小值、OrderSide 兼容性
  - 更新 `trader/core/domain/models/__init__.py` 和 `trader/core/domain/services/__init__.py`：导出新类型
- 审计修复（P9.1 阻断问题）:
  - [P1] supports() 异常被吞掉 → 改为直接返回 `MarketRuleCheckResult.fail_closed()`，不再 skip
  - [P1] 新增 `OrderSide` 与既有 `order.OrderSide` 冲突 → 直接引用 `trader.core.domain.models.order` 中的枚举
  - [P1] `fail_closed_on_error` 对 supports() 不生效 → 重命名为 `fail_closed_on_check_error`，文档说明 supports 异常永远 fail-closed
  - [P2] reject 聚合丢失插件 details → 保留 `plugin_details` 到 reject details
  - [P2] docstring 写 Raises 但实际返回 → 修正为"返回 fail_closed 结果，不 raise"
  - [P1] black/isort 格式门禁失败 → 运行 black/isort 格式化
- 验证:
  - `python -m pytest trader/tests/test_market_rule_engine.py -v --tb=short` → 11 passed
  - `python -m pytest trader/tests/test_architecture.py trader/tests/test_backtesting_vectorbt_adapter.py -v --tb=short` → 24 passed
  - black/isort/py_compile/git diff check → passed
- 风险/遗留:
  - P9.1 框架已建立，尚未连接实际 plugin（P9.2/P9.3 实现）
  - PLAN.md 已更新 P9.0/P9.1 状态标记为"已完成（含审计修复）"
- 关联文档: `docs/INTERFACE_CONTRACTS.md` 8.11 节、`docs/PROJECT_ARCHITECTURE.md` P9 市场规则插件架构、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-14 17:00 - P9.3 Crypto 市场规则插件

- 背景: P9.3 需要实现 Crypto 专属规则插件，包装现有 ExchangeRuleGuard 的 tick/step/minNotional/maxQty 语义。
- 决策: `CryptoMarketRulePlugin` 通过 metadata 读取交易所规则字段；不读取 A 股字段；缺失必填字段时 fail-closed。
- 改动:
  - 新增 `trader/core/domain/services/crypto_market_rule_plugin.py`：`CryptoMarketRulePlugin`、`CryptoMarketRulePluginConfig`；实现 price_tick/qty_step 归一化、min_qty/max_qty/min_notional/max_notional 检查
  - 新增 `trader/tests/test_crypto_market_rule_plugin.py`：33 个测试覆盖所有 Crypto 规则、不读取 A 股字段、缺失市场状态 fail-closed
  - 更新 `trader/core/domain/services/__init__.py`：导出新类型
  - 更新 `docs/INTERFACE_CONTRACTS.md` 8.11.5：补录 violation code 表格
- 验证:
  - `python -m pytest trader/tests/test_market_rule_engine.py trader/tests/test_china_stock_market_rule_plugin.py trader/tests/test_crypto_market_rule_plugin.py -v --tb=short` → 88 passed（33 crypto + 44 china + 11 engine）
  - black/isort/py_compile → passed
- 风险/遗留:
  - P9.3 完成，等待审计
- 关联文档: `docs/INTERFACE_CONTRACTS.md` 8.11.5 节、`docs/PLAN.md`、`PROJECT_STATUS.md`

### 2026-05-14 17:30 - P9.4 EventDrivenRiskReplay v1

- 背景: P9.4 需要实现 service 层 signal/bar 回放编排，调用 RiskEngine.check_pre_trade() 进行风控检查。
- 决策: `EventDrivenRiskReplay` 是 service 层编排，不属于 Core；按时间顺序回放 signals，调用风控检查，根据结果决定 APPROVED/CLIPPED/REJECTED。
- 改动:
  - 新增 `trader/services/backtesting/event_driven_risk_replay.py`：`EventDrivenRiskReplay`、`EventDrivenRiskReplayConfig`、相关 DTOs；实现信号回放、风控决策、权益曲线计算、最大回撤计算
  - 新增 `trader/tests/test_event_driven_risk_replay.py`：11 个测试覆盖 APPROVED/CLIPPED/REJECTED、异常处理、权益曲线、最大回撤
- 验证:
  - `python -m pytest trader/tests/test_market_rule_engine.py trader/tests/test_china_stock_market_rule_plugin.py trader/tests/test_crypto_market_rule_plugin.py trader/tests/test_event_driven_risk_replay.py -q --tb=short` → 99 passed（11 event + 33 crypto + 44 china + 11 engine）
  - black/isort/py_compile → passed
- 风险/遗留:
  - P9.4 完成，等待审计
- 关联文档: `docs/INTERFACE_CONTRACTS.md` 8.11.6 节、`docs/PLAN.md`、`PROJECT_STATUS.md`

### 2026-05-14 16:30 - P9.2 二次审计修复（is_suspended / 非法 bool / INTERFACE_CONTRACTS）

- 背景: P9.2 一次审计后复核，发现 `is_suspended` 缺失仍默认放行、非法 bool 值按 default 处理、INTERFACE_CONTRACTS.md 未同步新语义。
- 决策: 新增 `_parse_required_bool()` 专用于必填布尔字段，缺失/非法均返回 violation；`INTERFACE_CONTRACTS.md` 8.11.4 补录 violation code 表格和布尔解析规则。
- 改动:
  - `china_stock_market_rule_plugin.py`：新增 `_parse_required_bool()`、`_check_suspension()` 改用必填字段语义；approve details 改为真实 lot_size；lot size 违规时返回 normalized_qty
  - `INTERFACE_CONTRACTS.md` 8.11.4：新增"缺失行为"列、配置项、布尔解析规则、violation code 表格
- 二次审计修复:
  - [P1] `is_suspended` 缺失默认 `False` → `_parse_required_bool(require=True)` 返回 `MARKET_STATE_MISSING`
  - [P1] 非法 bool 值按 default 处理 → `_parse_required_bool()` 返回 `INVALID_BOOL` violation
  - [P1] `INTERFACE_CONTRACTS.md` 未同步新语义 → 补录 violation code 表格和布尔解析规则
  - [P2] approve details `lot_size` 是 normalized_qty → 改为真实 lot_size
  - [P2] lot size 违规未返回 normalized_qty → 返回 normalized_qty 供后续复用
- 验证:
  - `python -m pytest trader/tests/test_market_rule_engine.py trader/tests/test_china_stock_market_rule_plugin.py -v --tb=short` → 51 passed（+5 新测试）
  - black/isort/py_compile → passed
  - 新增 `TestRequiredBoolFields`（4 测试）、`TestNormalizedQtyInViolation`（1 测试）
- 风险/遗留:
  - P9.2 全部阻断问题已修复
- 关联文档: `docs/INTERFACE_CONTRACTS.md` 8.11.4 节、`docs/EXPERIENCE_SUMMARY.md` 34.5

### 2026-05-14 16:00 - P9.2 A 股市场规则插件（含一次审计修复）

- 背景: P9.2 需要实现 A 股专属规则插件，实现 T+1、100 股、涨跌停、停牌、不可做空、交易阶段检查。
- 决策: `ChinaStockMarketRulePlugin` 通过 metadata 读取 A 股市场状态；`require_market_state=True` 默认要求完整市场数据，缺失返回 `MARKET_STATE_MISSING`；`_parse_bool()` 显式解析布尔值避免字符串 "False" 被当作 True；`_validate_side()` 对未知 side 返回 violation 而不是默认 BUY。
- 改动:
  - 新增 `trader/core/domain/services/china_stock_market_rule_plugin.py`：`ChinaStockTradingPhase`（str,Enum）、`ChinaStockMarketRulePlugin`、`ChinaStockMarketRulePluginConfig`；实现 lot_size、T+1、涨跌停、停牌、不可做空、交易阶段检查
  - 新增 `trader/tests/test_china_stock_market_rule_plugin.py`：35 个测试覆盖所有 A 股规则和 fail-closed 边界
  - 更新 `trader/core/domain/services/__init__.py`：导出新类型
- 审计修复（P9.2 阻断问题）:
  - [P1] `allow_short="False"` 字符串被当作 True → `_parse_bool()` 显式解析 "true"/"false"/"1"/"0"/"yes"/"no"/"on"/"off"
  - [P1] 未知 side 默认 BUY → `_validate_side()` 返回 `INVALID_SIDE` violation
  - [P1] 市场状态缺失默认放行 → `require_market_state=True` 返回 `MARKET_STATE_MISSING` violation
  - [P1] 格式门禁失败 → 运行 black/isort
  - [P2] `ChinaStockTradingPhase` 不是 Enum → 改为 `class ChinaStockTradingPhase(str, Enum)`
- 验证:
  - `python -m pytest trader/tests/test_market_rule_engine.py trader/tests/test_china_stock_market_rule_plugin.py -v --tb=short` → 46 passed
  - black/isort/py_compile/git diff check → passed
- 风险/遗留:
  - P9.2 完成，等待审计
- 关联文档: `docs/INTERFACE_CONTRACTS.md` 8.11.4 节、`PROJECT_STATUS.md`、`docs/PLAN.md`

### 2026-05-14 14:30 - P9.0+P9.1 市场无关规则框架

- 背景: 仓库同时存在 QuantConnect Lean 历史选型、VectorBT 当前实现、Qlib 研究主线和 P7 风控回测路径，后续 AI 容易把研究框架、快速回测框架和生产级回放框架混成一个“主引擎”。
- 决策: 采用三层叙事：Qlib Research Layer、VectorBT Fast Backtest Layer、Future EventDrivenRiskReplay；ADR-001 标记为 superseded，新增 ADR-002 作为当前决策。
- 改动: 更新 `docs/PROJECT_ARCHITECTURE.md`、`docs/backtesting_architecture.md`、`docs/backtesting_framework_comparison.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`，并修正 `trader/services/backtesting` docstring；未改运行时逻辑。
- 验证: 通过搜索定位并消除当前入口中的 `Lean primary`、`VectorBT alternative`、`LeanBacktestEngine()` 等误导性表述；运行 `git diff --check` 与 P7 回测风险相关轻量回归。
- 风险/遗留: QuantConnect Lean legacy 文件当时仍保留；后续已由 2026-05-14 14:45 cleanup 任务删除 `result_converter.py` / `strategy_adapter.py` 并审计引用关系。
- 关联文档: `docs/adr/ADR-002-backtesting-research-architecture-convergence.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/backtesting_architecture.md`

### 2026-05-13 - P8 Demo 生产化联调与 Fail-Closed 演练

- 背景: P8 要求验证真实运行坏情况下不会放行订单，并且每个失败场景都有可审计证据；现有 demo fail-closed 脚本只覆盖 HTTP 负向 probe，缺少 runtime pre-trade 层的确定性演练。
- 决策: 新增本地确定性脚本 `scripts/rehearse_crypto_risk_runtime.py`，用真实 `CryptoPreTradeRiskPlugin` / `RiskEngine.check_pre_trade()` 和审计 wrapper 演练失败路径；脚本不访问网络、不连接交易所、不下单。
- 改动:
  - 新增 `scripts/rehearse_crypto_risk_runtime.py`：覆盖 mark price 缺失、leverage bracket 缺失、open orders 激增、Funding/OI 数据过期、Binance source 超时、连续重复信号、close-only 开仓信号、PG audit 不可用
  - 扩展 `CryptoPreTradeRiskPlugin`：消费 Funding/OI budget 阈值，启用阈值时缺失/过期/窗口不足/超阈值返回 `CRYPTO_FUNDING_OI_RISK`
  - 扩展 `RejectionReason`：新增 `RISK_MODE_CLOSE_ONLY`，KillSwitch 推荐级别为 L1
  - 新增 `trader/tests/test_crypto_risk_runtime_rehearsal.py`；扩展 `trader/tests/test_crypto_risk_p0.py` 覆盖 Funding/OI 拒绝
  - 更新 `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/CRYPTO_RISK_DEMO_RUNBOOK.md`
- 验证:
  - `python scripts/rehearse_crypto_risk_runtime.py --json` → `ok=true`
  - `python -m pytest trader/tests/test_crypto_risk_runtime_rehearsal.py trader/tests/test_crypto_risk_p0.py -q --tb=short` → 17 passed
  - `python -m pytest trader/tests/test_crypto_risk_runtime_rehearsal.py trader/tests/test_crypto_risk_fail_closed_rehearsal.py trader/tests/test_crypto_risk_p0.py trader/tests/test_risk_mode_controller.py trader/tests/test_crypto_risk_runtime_api.py -q --tb=short` → 58 passed
  - black/isort/py_compile/git diff check → passed
- 风险/遗留:
  - 本段是确定性本地演练，不替代启动 demo 后端后的 HTTP probe 和人工联调
  - PG audit 不可用场景刻意允许 audit append 失败，但要求风控结果仍拒绝
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/CRYPTO_RISK_DEMO_RUNBOOK.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-14 - P8 审计修复：订单方向与 PG audit 证据

- 背景: P8 审计指出两个问题：回测入队层把所有非 BUY/LONG 信号静默映射为 SELL；PG audit 不可用场景硬编码 `audit_append_failed=true`，不能证明真的尝试过 append。
- 决策: 回测入队层使用显式 signal type -> order side 映射，未知/无效信号 fail-closed 跳过；PG audit fake repository 记录 append 尝试次数和失败次数。
- 改动:
  - `RiskAwareOrderProcessor` 对 `SignalType.NONE` 等无效类型记录 `INVALID_SIGNAL_TYPE`，不入队、不计入 approved/clipped
  - `scripts/rehearse_crypto_risk_runtime.py` 增加 `audit_append_attempts` / `audit_append_failures` 证据
  - P8 演练 RiskEngine 使用本地全天允许 `TimeWindowConfig`，避免当前时间窗口影响目标故障场景
  - 测试补充无效信号不入队、`CLOSE_SHORT` 映射 BUY、PG audit append 尝试/失败计数
- 验证:
  - `python -m pytest trader/tests/test_risk_aware_order_processor.py trader/tests/test_crypto_risk_runtime_rehearsal.py trader/tests/test_crypto_risk_fail_closed_rehearsal.py trader/tests/test_crypto_risk_p0.py trader/tests/test_risk_mode_controller.py trader/tests/test_crypto_risk_runtime_api.py -q --tb=short` → 73 passed
  - `python scripts/rehearse_crypto_risk_runtime.py --json` → `ok=true`
  - black/isort/py_compile → passed
- 风险/遗留:
  - 本段仍是本地确定性演练，不替代 demo 后端启动后的 HTTP probe
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/CRYPTO_RISK_DEMO_RUNBOOK.md`、`PROJECT_STATUS.md`

### 2026-05-13 - P7 回测接入真实风控模块

- 背景: P7 要求回测订单经过与实盘一致的 `RiskEngine.check_pre_trade(signal)`，并生成风控前/后表现；前几轮实现存在绕过 RiskEngine、只记录报告不改变成交路径、VectorBT 输入硬编码等问题。
- 决策: 保留 `BacktestRiskIntegration` 作为唯一回测风控入口；新增 `RiskAwareOrderProcessor` 覆盖事件式执行器入队路径；新增 `VectorBTAdapterWithRisk` 覆盖向量化回测路径，风控结果必须落到 entries/exits/size 序列。
- 改动:
  - 新增 `trader/services/backtesting/backtest_risk_integration.py`：定义 `BacktestRiskEnginePort`、`BacktestRiskIntegration`、`BacktestRiskReport`、`BacktestSignalResult`
  - 新增 `trader/services/backtesting/risk_aware_order_processor.py`：APPROVED/CLIPPED 入 `NextBarOpenExecutor` 队列，REJECTED 跳过；CLIPPED 缺失正数 `max_allowed_qty` 时 fail-closed
  - 新增 `trader/services/backtesting/vectorbt_risk_adapter.py`：生成 raw plan 与 risk-adjusted plan，CLIPPED 写入裁剪后 size，REJECTED 写入 size=0
  - 扩展 `trader/services/backtesting/ports.py`：`BacktestResult` 增加风控订单明细、拒绝原因统计、风控前/后最大回撤与风控后权益曲线字段
  - 更新 `trader/services/backtesting/__init__.py`：导出 P7 新类型
  - 新增/更新 `trader/tests/test_backtest_risk_integration.py`、`trader/tests/test_risk_aware_order_processor.py`、`trader/tests/test_vectorbt_risk_adapter.py`
- 验证:
  - `python -m pytest trader/tests/test_vectorbt_risk_adapter.py trader/tests/test_risk_aware_order_processor.py trader/tests/test_backtest_risk_integration.py trader/tests/test_risk_mode_controller.py trader/tests/test_risk_sizing_engine.py trader/tests/test_crypto_risk_p0.py -q --tb=short` → 86 passed
  - black/isort/py_compile/git diff check → passed
  - `python -m mypy ...` 仍失败于仓库既有全局类型债；P7 新增 `vectorbt` 缺桩已局部 ignore
- 风险/遗留:
  - P7 完成本段验收；尚未做 P8 Demo 环境 fail-closed 演练
  - 全仓 mypy 当前不是干净基线，后续若要把类型检查作为 CI 门禁，需要先单独收敛既有类型债
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-06-23 - 订单内部命名收口

- 背景: Core、OMS 与订单事件混用 `client_order_id/quantity` 和 `cl_ord_id/qty`，掩盖了幂等键边界。
- 改动: Core、Service 与 Broker DTO 统一为 `cl_ord_id/qty/filled_qty`；Binance 原始字段仅在 Adapter 转换；新事件使用 schema v2，Replay 兼容 schema v1。
- 验证: 订单命名目标回归、P0 回归、Black 和目标 mypy 均通过。
- 遗留: PostgreSQL 历史投影的 legacy 字段通过独立 schema migration 演进，不重写历史 Event Log。

### 2026-05-12 - P6 Risk Mode 状态机

- 背景: P5 只能控制单笔订单，无法控制账户运行模式。需要一个状态机来管理整体风险模式，支持单调升级和人工干预。
- 决策: 新增独立的 `RiskMode` 枚举和 `RiskModeController` 服务，保持 Core 层无 IO 特性，支持审计回调。
- 改动:
  - 新增 `trader/core/domain/models/risk_mode.py`：包含 `RiskMode` 枚举（NORMAL/NO_NEW_POSITIONS/CLOSE_ONLY/CANCEL_ALL_AND_HALT/LIQUIDATE_AND_DISCONNECT）、`RiskModeState`、`RiskModeTransition`、`RiskModeAuditEvent`、`create_risk_mode_event()`
  - 新增 `trader/core/domain/services/risk_mode_controller.py`：包含 `RiskModeController`、`RiskModeControllerConfig`
  - 新增 `trader/tests/test_risk_mode_controller.py`：23 个测试用例覆盖状态枚举、单调升级、人工干预、审计回调
  - 更新 `trader/core/domain/models/__init__.py` 和 `trader/core/domain/services/__init__.py`：导出新类型
- 验证:
  - `python -m pytest trader/tests/test_risk_mode_controller.py` → 23 passed
  - `python -m pytest trader/tests/test_risk_sizing_engine.py trader/tests/test_crypto_risk_p0.py` → 27 passed
  - `python -m pytest trader/tests/test_crypto_risk_runtime_api.py trader/tests/test_crypto_risk_runtime_manager.py` → 22 passed
  - black/isort/py_compile/mypy → passed
- 风险/遗留:
  - 本段是 P6 状态机基础，尚未集成到 `CryptoPreTradeRiskPlugin`
  - 下一步可继续 P7 回测接入真实风控模块，或 P8 Demo 生产化联调
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`PROJECT_STATUS.md`

### 2026-05-12 - P5 Risk Sizing Decision，支持裁剪而不只是拒绝

- 背景: P4.4-P4.7 的风控只能返回"通过"或"拒绝"，无法告诉 OMS"最多能下多少"；后续OMS需要知道最大安全下单量来自动裁剪。
- 决策: 新增 `RiskSizingDecision` DTO 和 `RiskSizingEngine` Core domain service；第一阶段只计算不自动裁剪，plugin 仍返回 reject/pass，但 details 中附带 `max_allowed_qty`。
- 改动:
  - 新增 `trader/core/domain/models/risk_decision.py`：包含 `RiskSizingDecisionType`（approve/clip/reject/close_only）、`ConstraintResult`、`RiskSizingDecision`
  - 新增 `trader/core/domain/services/risk_sizing_engine.py`：纯计算无 IO，计算每个约束的最大允许数量（symbol_cap、total_cap、cluster_cap、margin_limit、exchange_rule），取最小值
  - 扩展 `trader/core/application/plugins/crypto_pre_trade_risk_plugin.py`：集成 `RiskSizingEngine`，所有 `_reject()` 调用附带 `risk_sizing_decision` 到 details
  - 更新 `docs/INTERFACE_CONTRACTS.md`：新增 8.7 节 Risk Sizing Decision 契约
  - 更新 `trader/core/domain/models/__init__.py` 和 `trader/core/domain/services/__init__.py`：导出新类型
- 验证:
  - `python -m pytest trader/tests/test_risk_sizing_engine.py` → 16 passed
  - `python -m pytest trader/tests/test_crypto_risk_p0.py` → 9 passed
  - `python -m pytest trader/tests/test_crypto_risk_runtime_api.py trader/tests/test_crypto_risk_runtime_manager.py trader/tests/test_oms_pretrade_risk_gate.py trader/tests/test_market_risk_audit_repository.py` → 29 passed
- 风险/遗留:
  - 本段是 P5 第一阶段，尚未实现 OMS 自动裁剪
  - 下一步可继续 P6 Risk Mode 状态机，或 P7 回测接入真实风控模块
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`PROJECT_STATUS.md`

### 2026-05-15 15:00 - AI编程能力体系升级：Skills + Session-Learning + 规则分层

- 背景: 学习TRAE团队AI编程方法论后，诊断项目现有AI规则体系存在差距：缺少Skills业务封装、Session-Learning积累机制、规则分层。
- 决策: 采用TRAE四层架构改进AI编程能力：1) Skills渐进式披露架构；2) Session-Learning自动经验沉淀；3) 规则分层（L0/L1/L2/L3）；4) Spec RFC流程。
- 改动:
  - 新增 `skills/_meta/index.yaml`、`skills/backtesting/SPEC.md`、`skills/risk_management/SPEC.md`、`skills/binance_adapter/SPEC.md`、`skills/oms_core/SPEC.md`、`skills/spec_rfc/SPEC.md`
  - 新增 `scripts/session_learn.py`：Session-Learning脚本
  - 新增 `rules/L0_COLLABORATION.md`、`rules/L1_TECH_STACK.md`、`rules/L2_BUSINESS.md`、`rules/L3_WORKFLOW.md`、`rules/README.md`
  - 更新 `AGENTS.md`、`CLAUDE.md`、`.traerules`：添加Skills加载规则
- 修复: `scripts/session_learn.py extract --auto --skill ...` 显式传递 skill，避免自动提取路径引用未定义参数。
- 验证: `python -m py_compile scripts/session_learn.py`、`python scripts/session_learn.py list`、`python -m pytest trader/tests/test_session_learn.py -q --tb=short` 通过；目录结构正确，规则分层清晰。
- 风险/遗留: Skills内容需随项目发展持续补充；Session-Learning需人工触发或CI hook；当前 YAML 校验依赖未安装 `PyYAML`，本次只做结构与回归验证。
- 关联文档: `skills/_meta/index.yaml`、`skills/spec_rfc/SPEC.md`、`rules/README.md`

### 2026-05-11 - P4.7 Funding/OI 运维页面配置暴露

- 背景: P4.6 已完成 Funding/OI 历史窗口派生基础（Core 计算 + Service Provider），但运维侧无法配置和查看这些阈值。
- 决策: 扩展后端 API Schema 和前端 CryptoRiskOps 页面，支持 Funding/OI 预算字段的 PATCH 热更新和 GET 查看。
- 改动: 后端扩展 `CryptoRiskBudgetSchema`/`CryptoRiskBudgetUpdateRequest` 添加 7 个 Funding/OI 字段；扩展 `crypto_risk_budget_to_dict()` 输出新字段；扩展 `merge_crypto_risk_budget()` 接收并解析新字段；扩展 `patch_crypto_risk_budget()` 传入新字段；新增 `_parse_positive_int()`/`_validate_min_periods_against_final_window()` 校验函数；前端扩展 `CryptoRiskBudget` 类型和 `CryptoRiskBudgetSchema` Zod 契约；前端 `CryptoRiskOps` 页面新增 Funding/OI 预算编辑区域；新增后端测试。
- 第一轮审计修复: 修复 `crypto_risk_budget_to_dict()` 输出 7 个新字段；修复 `merge_crypto_risk_budget()` 接收 7 个参数并校验；修复 `patch_crypto_risk_budget()` 传入新字段；前端 discard `tsconfig.tsbuildinfo`。
- 第二轮审计修复: 修复 window/min_periods 校验逻辑（先解析最终 window 再校验 min_periods）；运行 `black --line-length 100` 格式化；环境变量从"运行时配置"移回"待 P4.8 接入"；新增测试 `test_patch_window_without_min_periods_rejects_if_exceeds_current`。
- 第三轮审计修复: `_validate_min_periods_against_final_window()` 增加 `> 0` 校验；新增 `test_patch_funding_min_periods_zero_rejected` 和 `test_patch_oi_min_periods_negative_rejected`。
- 验证: 新增后端测试 5 passed；相关回归测试 23 passed；`npm run typecheck` passed；`npx vite build` passed（227 modules, 486KB）；`black --check` passed。
- 风险/遗留: 后端风控逻辑（`CryptoPreTradeRiskPlugin` 中的 Funding/OI 阈值检查）待 P4.8 接入；Funding Window/Min 和 OI Window/Min 仅展示不可编辑。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-08 - P4.6 Funding/OI 历史窗口派生

- 背景: P4.4/P4.5 的 Funding/OI 风险系数只能外部注入，无法基于历史窗口计算 Z-Score 和变化率。
- 决策: 在 Core 层新增纯计算服务 `FundingOIWindowCalculator` 计算 Z-Score 和 OI 变化率；在 Service 层新增 `FundingOIMetricsProvider` 从 FeatureStore 读取历史数据；扩展 `CryptoRiskBudget` 和 `CryptoRiskSnapshot` 添加 Funding/OI 指标支持。
- 改动: 新增 `trader/core/domain/services/funding_oi_window_calculator.py`（Core 纯计算）；新增 `trader/services/funding_oi_metrics_provider.py`（Service 层 Provider）；扩展 `trader/core/domain/models/crypto_risk.py` 添加 `CryptoFundingOIRiskMetrics` DTO 和 `CryptoRiskBudget`/`CryptoRiskSnapshot` 新字段；更新 `docs/INTERFACE_CONTRACTS.md`（8.5.1 节独立标志）；更新 `docs/PROJECT_ARCHITECTURE.md`（Funding/OI 数据流）。
- 审计修复: 独立标志（`funding_data_stale`/`oi_data_stale`/`funding_window_insufficient`/`oi_window_insufficient`/`funding_current_missing`/`oi_current_missing`）；百分比变化率公式 `(current - mean) / mean * 100`；当前值缺失返回 `None` 不转 `0.0`；环境变量标为"待 P4.8 接入"。
- 验证: Core 计算测试 25 passed；Service Provider 测试 11 passed；相关回归测试 21 passed；所有测试遵循 fail-closed 语义，窗口不足和数据过期正确处理。
- 风险/遗留: 本段是 Funding/OI 历史窗口派生基础；下一步应将 Funding/OI 指标检查接入 `CryptoPreTradeRiskPlugin`。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-07 09:15 - P4.5 拒绝原因聚合统计 API

- 背景: P4.3 已支持按 event/trace/signal 过滤查询单个审计事件，但运维侧无法快速概览“哪种拒绝原因最频繁、哪个 symbol 被拒绝最多”。
- 决策: 新增 `GET /v1/risk/crypto/audit/summary` 端点，API 层内存聚合，不改 repository；聚合在内存做，PG SQL 聚合留作高基数优化项。
- 改动: `schemas.py` 新增 `CryptoRiskAuditSummaryItem` 和 `CryptoRiskAuditSummaryResponse`；`risk.py` 新增端点（含 Literal 导入），支持 `group_by`（reason/symbol/strategy/risk_level）、`since_ts_ms`、`limit`（默认50）、`event_type`（默认 `crypto_risk.pre_trade_rejected`）；strategy 分组含 `strategy_id → strategy_name → unknown` fallback；所有字段含 None/空字符串 → `unknown` 归一化；新增 12 个测试用例（含 strategy fallback 和 None→unknown 行为覆盖）；接口契约已更新。
- 验证: 12 个红测先失败于 404（端点不存在），实现后全部通过；P4.5 专项 12 passed；相关回归 30 passed；格式门禁 `black --check` ✅、`isort --check-only` ✅。
- 风险/遗留: 聚合在 API 层 O(n) 扫描，>5000 条事件时考虑 PG JSONB expression index + SQL `GROUP BY`；前端 CryptoRiskOps Audit Summary 面板尚未接入该 API，下一步可在 P4.6 或 P4.7 接入。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-07 03:30 - P4.3 DecisionTrace 审计查询闭环

- 背景: P4.2 已把 pre-trade rejection 写入 `risk_audit_events`，但 trace 语义还停留在事件字段，前端也只能通过通用 `/v1/events` 粗看 `risk:crypto`。
- 决策: 将 `decision_trace_id` 作为业务决策链路 ID，并同步到 `MarketRiskAuditEvent.trace_id`；新增 crypto 风控专用审计查询 API，前端运维页走 PG-first 审计源。
- 改动: `crypto_pre_trade_risk_audit.py` 优先使用 `Signal.metadata.decision_trace_id`，payload 增加 `decision_trace_id`；`risk.py` 新增 `GET /v1/risk/crypto/audit` 并让 budget/probe 审计 payload 自动携带 `decision_trace_id`；Frontend `CryptoRiskOps` 增加 event/trace/signal 过滤并调用新 API。
- 验证: P4.3 两条红测先失败于 trace 未标准化和接口 404；实现后风控/API/OMS/PG 单测 33 passed，市场抽象/快照/回测回归 16 passed，真实 PG 集成 40 passed，P0 回归 99 passed，Frontend `npm run typecheck` passed；scoped `py_compile`、`isort --check-only`、`black --check`、`git diff --check` passed。
- 风险/遗留: `signal_id` 当前在 API 层过滤 payload；后续如果审计量变大，应考虑 JSONB expression index 或将 signal_id 升为表字段。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-06 17:40 - P4.2 Pre-trade 拒绝证据写入市场风险审计

- 背景: P4.1 已让 budget/probe 审计进入 `risk_audit_events`，但真实 pre-trade 风控拒绝仍缺少 PG-first 长期证据，无法按 signal/trace 回放“为什么没下单”。
- 决策: 不把 IO 塞入 `CryptoPreTradeRiskPlugin`；在 Control/Service 装配层新增 audited pre-trade wrapper，观察 `RiskCheckResult` 并写 `MarketRiskAuditEvent`。
- 改动: 新增 `trader/services/crypto_pre_trade_risk_audit.py`；`CryptoRiskRuntimeManager` 在 runtime wiring、预算热更新和 setup fail-closed check 中使用审计 wrapper；接口契约和架构图补充 `crypto_risk.pre_trade_rejected` 事件语义；真实 PG 审计测试兼容分散 Postgres 环境变量。
- 验证: P4.2 红测先失败于审计事件为空；完成实现后相关风控/API/OMS/PG 单测 32 passed，市场抽象/快照/回测回归 16 passed，真实 PG 集成 40 passed，P0 回归 99 passed；scoped `py_compile`、`isort --check-only`、`black --check` passed。
- 风险/遗留: 当前事件已经记录 signal 与 rejection evidence，但尚未串入统一 DecisionTraceId；前端运维页也还没有专门的 pre-trade rejection 查询视图。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-06 17:28 - P4.1 真实 PG 集成补充验证

- 背景: P4.1 初始验证覆盖了 fake pool、API 和核心回归，但尚未用 Docker Postgres 验证 `risk_audit_events` 的真实 DDL/JSONB/查询路径。
- 决策: 保留 fake pool 单测用于 fallback 与分支覆盖，新增真实 asyncpg 集成用例专门验证市场无关风险审计表。
- 改动: `test_market_risk_audit_repository.py` 增加真实 PG 用例，使用唯一 `trace_id` 写入并清理 `risk_audit_events`，验证 payload、asset/venue 和时间过滤。
- 验证: `POSTGRES_CONNECTION_STRING=postgresql://trader:trader_pwd@127.0.0.1:5432/trading python -m pytest -q trader/tests/test_postgres_storage.py trader/tests/test_risk_idempotency_persistence.py trader/tests/test_market_risk_audit_repository.py --tb=short` → 40 passed。
- 风险/遗留: 真实 PG 测试共享同一数据库，仍应避免与会执行全库 clear 的 PG 用例并行运行；pre-trade rejection evidence 尚未接入 `risk_audit_events`。
- 关联文档: `PROJECT_STATUS.md`、`docs/PLAN.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-06 17:19 - P4.1 市场无关 PG 风险审计仓储

- 背景: P4.0 已把风险契约抽到 `MarketRisk*`，但 crypto budget/probe 审计仍只落控制面内存事件流；继续做运维和 DecisionTrace 前，需要先把平台级风险审计落到市场无关 PG 表。
- 决策: 新增 `risk_audit_events` 作为平台表，`risk:crypto` 仅作为 `stream_key` 过滤视图；repository 采用 PG-first，同时写内存投影保留旧 `/v1/events` 兼容。
- 改动: 新增 `PostgresMarketRiskAuditStorage`、`MarketRiskAuditRepository` 和迁移 `008_risk_audit_events.sql`；`PATCH /v1/risk/crypto/budget` 与 `POST /v1/risk/crypto/probe` 改为写 `MarketRiskAuditEvent`；`GET /v1/risk/crypto/budget/audit` 改为通过 repository 查询；测试隔离补充 market risk audit repository reset。
- 验证: `test_market_risk_audit_repository.py`、`test_crypto_risk_runtime_api.py`、`test_market_risk_contract.py`、`test_crypto_risk_p0.py` 合计 24 passed；相关模块 `py_compile` passed。
- 风险/遗留: 本轮尚未用 Docker Postgres 跑真实集成；pre-trade rejection evidence 还未进入 `risk_audit_events`，DecisionTrace 也尚未串联。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-06 16:45 - P4.0 市场无关风险契约抽象

- 背景: 审计发现核心骨架较通用，但风险 DTO、审计契约和回测实现仍被 Crypto/Binance 命名牵引；继续做 PG 审计前需要先补市场无关风险契约。
- 决策: 采用薄抽象，不删除现有 crypto 风控；新增 `MarketRisk*` DTO，让 crypto specialization 可投影到通用契约，并先解开最明显的 Binance 回测数据源硬编码。
- 改动: 新增 `trader/core/domain/models/market_risk.py`；`CryptoInstrumentSpec`、`CryptoAccountRisk`、`CryptoPositionRisk`、`OpenOrderRisk`、`CryptoRiskBudget`、`CryptoRiskSnapshot` 增加 `to_market_*` 投影；`ExchangeRuleGuard`、`OpenOrderExposureCalculator`、`PortfolioExposureAggregator` 改为结构化输入；`VectorBTAdapter` 支持注入 `DataProviderPort`；接口契约、架构图、计划、状态和经验文档同步更新。
- 验证: `python -m pytest -q trader/tests/test_market_risk_contract.py trader/tests/test_crypto_risk_p0.py trader/tests/test_backtesting_vectorbt_adapter.py --tb=short` → 18 passed。
- 风险/遗留: `MarginRiskCalculator` 仍是 crypto/futures 专用；PG 风控审计尚未落库，下一步应以 `MarketRiskAuditRepository` / `risk_audit_events` 为平台契约。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-06 13:15 - Crypto Risk P3.3c Fail-Closed 负向演练自动化

- 背景: 正常 Binance demo 只读 probe 已通过，但坏 symbol / 缺关键市场数据时仍缺少可重复的负向演练脚本，无法自动证明失败 probe 有审计且没有订单副作用。
- 决策: 新增只读演练脚本，不触发策略、不下单、不撤单；通过 runtime、probe、events、orders 四个只读入口验证 fail-closed 证据链。
- 改动: 新增 `scripts/rehearse_crypto_risk_demo_fail_closed.py` 与 `trader/tests/test_crypto_risk_fail_closed_rehearsal.py`；runbook 增加脚本化 Fail-Closed 演练步骤；同步项目状态与经验总结。
- 验证: 单测 10 passed；真实本地后端演练 PASS，`QTSFAILCLOSEDUSDT` 触发 `ok=false/read_only=true`，failed checks 为 `instrument_specs, leverage_brackets, mark_prices`；匹配 `risk:crypto / crypto_risk.probe_run` 审计事件；`/v1/orders` 前后一致；P0 回归 99 passed；isort/black/py_compile/git diff check passed。
- 风险/遗留: 负向演练仍基于控制面内存事件流；下一步需要 PG 级风控审计持久化，并把 pre-trade rejection 也纳入长期可追溯证据。
- 关联文档: `docs/CRYPTO_RISK_DEMO_RUNBOOK.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`、`docs/PLAN.md`

### 2026-05-06 11:41 - Crypto Risk P3.3b Binance demo 真实只读 Probe 验证

- 背景: P3.3a 已提供 demo preflight 与 runbook；用户确认继续后，需要用本地真实 demo 凭证启动后端并触发 `/v1/risk/crypto/probe`。
- 决策: 先运行 preflight，再启动后端；probe 只走 read-only API，不调用下单、撤单或杠杆调整。发现 `https://demo-api.binance.com/fapi` 返回 404 后，将 USD-M demo source 修正为 `https://demo-fapi.binance.com`，并把该错误组合写入 preflight 阻断。
- 改动: 修复 `scripts/check_crypto_risk_demo_env.py` 直接 CLI 运行时的 repo root import；新增 CLI 回归与 Spot Demo `/fapi` URL 拒绝测试；更新 `.env.example` 与 `docs/CRYPTO_RISK_DEMO_RUNBOOK.md` 的 USD-M demo source。
- 验证: preflight passed；runtime status 显示 `enabled=true/wired=true/fail_closed=false/execution_env=demo`；`POST /v1/risk/crypto/probe` 返回 `ok=true/read_only=true`，account、mark_prices、instrument_specs、leverage_brackets、positions、open_orders、venue_health 均 passed；`risk:crypto / crypto_risk.probe_run` 审计事件已写入；demo 自检测试 6 passed。
- 风险/遗留: 本次仍是只读联通性验证；生产级 PG 风控审计持久化、Funding/OI 风险系数和 fail-closed 负向演练仍需后续推进。
- 关联文档: `docs/CRYPTO_RISK_DEMO_RUNBOOK.md`、`.env.example`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`、`docs/PLAN.md`

### 2026-05-05 22:06 - 安装并固定 isort，补跑 Crypto Risk 运维回归

- 背景: 之前多次 Crypto Risk 任务记录 `isort` 因当前 Python 环境未安装而未执行成功；用户要求安装 `isort` 并跑之前漏跑的检查。
- 决策: 固定 `isort==5.13.2` 到 `pyproject.toml` 和 `trader/requirements-ci.txt`；不做全仓自动格式化，避免把历史导入排序问题混入当前任务。
- 改动: 安装 `isort==5.13.2`；对本次 Crypto Risk 相关 6 个 Python 文件运行 scoped `isort --profile black` 修复导入排序。
- 验证: scoped `isort --check-only --profile black` passed；scoped `black --check` passed；Crypto Risk runtime/API 回归 23 passed；Frontend typecheck passed；Frontend lint passed with 4 pre-existing warnings；Frontend tests 65 passed。
- 风险/遗留: 全仓 `python -m isort --check-only --profile black trader/` 已可运行，但暴露大量历史导入排序遗留；需要单独安排全仓 import sort 收敛任务。
- 关联文档: `PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-04 21:36 - 数字货币独立风控 P3.2c Binance demo 联调入口与前端运维

- 背景: P3.2b 已完成 cluster 预算和审计，但运维仍无法确认已 wired USD-M 风控 source 的只读读取链路，也没有前端入口把 demo 执行环境、source URL、预算和审计放在同一视图。
- 决策: 不新增 Futures 下单能力；只在已 wired runtime 上做 read-only readiness probe，并把 `execution_env` 与 source `mode` 分开，避免把当前 Binance demo 连接误称为 testnet。
- 改动: 后端新增 `execution_env` 状态字段、`POST /v1/risk/crypto/probe` 和 `crypto_risk.probe_run` 审计事件；前端新增 `/crypto-risk` 页面、`cryptoRisk` 类型/API/hooks/Zod 契约、预算输入解析工具与测试；补充前端导航和契约文档。
- 验证: crypto runtime config/manager/API 回归 23 passed；Frontend typecheck passed；Frontend lint passed with 4 pre-existing warnings；Frontend tests 65 passed。
- 风险/遗留: 本次没有自动使用真实 demo 凭证向 Binance 发起外部调用；需要后端以 `CRYPTO_RISK_ENABLED=true` 完成 wiring 后，由运维在 `/crypto-risk` 页或 API 明确触发只读 probe。生产级 PG 风控审计持久化仍待后续。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`、`Frontend/frontend_docs/FRONTEND_PROJECT_TRACKER.md`

### 2026-05-04 20:55 - 数字货币独立风控 P3.2b 组合级 Cluster 风险预算

- 背景: P0/P1/P2/P3.1 已把单币种 cap、账户总 cap、保证金和强平缓冲接入 pre-trade，但多个 alt 仓位共享 BTC/ETH beta 时仍缺少组合级预算约束。
- 决策: 先实现可配置静态 cluster，而不是直接上动态相关性优化器；cluster 预算进入 `CryptoRiskBudget`，由 Core 纯计算聚合，Policy 层在下单前拒绝超限。
- 改动: 新增 `PortfolioExposureAggregator`；`CryptoRiskBudget` 新增 `symbol_clusters` / `cluster_notional_caps`；`CryptoPreTradeRiskPlugin` 将本次拟下单一起纳入 cluster exposure 并返回 `CRYPTO_CLUSTER_EXPOSURE`；运行时环境变量、状态视图和预算热更新 API 同步支持 cluster 字段。
- 验证: P3.2b/受影响 crypto/runtime/API/risk/OMS 回归 67 passed；P0 回归集 99 passed；`py_compile` passed；scoped `black --check` passed；`git diff --check` passed；`isort` 因当前环境未安装未执行成功。
- 风险/遗留: 当前 cluster 映射依赖人工配置，尚未做动态相关性矩阵、BTC beta adjusted exposure、Funding 系数和 testnet/live 真实联调。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-04 19:41 - 数字货币独立风控 P3.2a 预算热更新审计

- 背景: P3.1 已提供 runtime status 与预算热更新 API，但预算变更没有历史审计，事故复盘无法知道阈值从多少被谁改到多少。
- 决策: 复用控制面 event log，不混入 AI audit log；成功热更新写入 `risk:crypto` / `crypto_risk.budget_updated`，并提供专用查询入口。
- 改动: `PATCH /v1/risk/crypto/budget` 成功后写入包含 `previous_budget`、`new_budget`、runtime 前后状态和 `updated_by` 的审计事件；新增 `GET /v1/risk/crypto/budget/audit`；失败更新不写成功审计。
- 验证: P3.2a/受影响 crypto/OMS/risk/API 回归 65 passed；P0 回归集 99 passed；`py_compile` passed；scoped `black --check` passed；`git diff --check` passed；`isort` 因当前环境未安装未执行成功。
- 风险/遗留: 审计事件当前写入控制面 in-memory event log；生产级 PG event log 持久化、前端运维入口和 Binance USD-M testnet/live 联调仍待后续。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-04 19:05 - 数字货币独立风控 P3.1 Runtime API 与预算热更新

- 背景: P2 已把 crypto risk source 接入 lifespan，但 runtime 状态不可查询，风险预算只能通过环境变量静态配置，运维侧无法热更新。
- 决策: 新增 `CryptoRiskRuntimeManager` 作为 lifespan 与 Risk API 共用的单一状态源；热更新只替换 `CryptoRiskBudget`、snapshot provider 和 pre-trade check，不重建 Binance source 或暴露凭证。
- 改动: 新增 runtime manager/status helper；`GET /v1/risk/crypto/runtime` 暴露 enabled/wired/fail_closed/预算/错误；`PATCH /v1/risk/crypto/budget` 支持 symbol/total/margin/强平缓冲预算热更新；`main.py` 改为通过 manager 启用、fail-closed 和关闭。
- 验证: P3.1/受影响 crypto/OMS/risk/API 回归 passed；P0 回归集 99 passed；`py_compile` passed；scoped `black --check` passed；`git diff --check` passed；`isort` 因当前环境未安装未执行成功。
- 风险/遗留: 尚未做 Binance USD-M testnet/live 真实联调；预算热更新仍是进程内配置，后续需要持久化审计和前端运维入口。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-04 15:21 - 数字货币独立风控 P2 运行时接线

- 背景: P1 已完成 Binance USD-M risk source、snapshot provider 与 OMS pre-trade 注入点，但应用启动链路尚未根据配置创建真实 risk check，也不支持 handler 先创建后的后注入。
- 决策: 把具体 source 装配放在 Control Plane runtime 模块，默认关闭；`CRYPTO_RISK_ENABLED=true` 时由 lifespan 创建 Binance USD-M source/provider/check 并 late-bind 到 OMS，配置或接线失败时注入 fail-closed check。
- 改动: 新增 `trader/api/crypto_risk_runtime.py`；`main.py` 接入 runtime 配置、source 生命周期与 shutdown close；`OMSCallbackHandler` 和策略路由支持 `set_pre_trade_risk_check()` late binding；同步接口契约、架构图、计划和状态文档。
- 验证: P2/受影响 crypto/OMS/risk 回归 53 passed；P0 回归集 99 passed；`py_compile` passed；scoped `black --check` passed；`isort` 因当前环境未安装未执行成功。
- 风险/遗留: 尚未做 Binance USD-M testnet/live 真实联调；风险预算仍是环境变量静态配置，后续进入 P3 做热更新和运维入口。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-04 10:16 - 数字货币独立风控 P1 快照采集与 OMS 接线

- 背景: P0 已完成 crypto 风控纯计算与 `CryptoPreTradeRiskPlugin`，但真实账户/交易所规则/在途订单快照还没有 Adapter/Service 实现，OMS 下单链路也没有独立风控硬闸。
- 决策: 保持 Core 无 IO，把 Binance 原始字段清洗放在 Adapter mapper/source，把快照聚合放在 Service provider，把最终阻断点接到 OMS 的 `pre_trade_risk_check` 注入回调。
- 改动: 新增 `crypto_risk_mapper.py`、`crypto_risk_source.py`、`crypto_risk_snapshot.py`；`OMSCallbackHandler` 支持 pre-trade 风控拒绝/异常 fail-closed；策略路由增加 `set_pre_trade_risk_check()`；同步接口契约和架构图。
- 验证: P1 新增测试 13 passed；受影响 OMS/crypto/risk 回归 28 passed；P0 回归集 99 passed；`py_compile` passed；scoped `black --check` passed。
- 风险/遗留: 生产环境还需要在 lifespan/配置层实例化 Binance USD-M source、风险预算与 risk check，并用真实 testnet/live key 做联调；当前单测不访问网络。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-04 09:40 - 安装并固定 Black 格式化工具

- 背景: 上次 crypto 风控 P0 落地后需要按项目约定运行 `black --line-length 100`，但当前 Python 环境未安装 Black。
- 决策: 将 Black 写入 `pyproject.toml` 和 `trader/requirements-ci.txt`，并选择与仓库固定 Python 3.12.5 实际兼容的版本。
- 改动: 安装 `black==24.4.2`；依赖文件新增同版本 pin；对 crypto 风控相关 Python 文件与 `risk_engine.py` 运行 scoped black，避免格式化无关工作区改动。
- 验证: `python -m black --version` 显示 24.4.2；`black --check` 8 files unchanged；`py_compile` passed；`test_crypto_risk_p0.py` 7 passed；风控核心回归 157 passed。
- 风险/遗留: Black 25.1.0/26.3.1 在 Python 3.12.5 上会因 AST safety check 风险硬阻断；若项目未来升级到 Python 3.12.6+，可再评估升级 Black。
- 关联文档: `PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-03 00:00 - 数字货币独立风控 P0 模块落地

- 背景: 用户要求按“风控系统独立于策略”的原则执行完善计划；现有通用风控框架已经存在，但数字货币合约特有的交易所规则、在途订单风险、mark price、leverage bracket 和保证金风险还没有统一门禁。
- 决策: 先落 P0 生存级纯计算能力，不直接接 Binance IO；Adapter/Service 后续负责构建 `CryptoRiskSnapshot`，Core/Policy 只做确定性审批，策略不能绕过。
- 改动: 更新接口契约与架构图；新增 `crypto_risk.py` DTO；新增 `ExchangeRuleGuard`、`OpenOrderExposureCalculator`、`MarginRiskCalculator`；新增 `CryptoPreTradeRiskPlugin` 接入 `RiskEngine` pre-trade 插件体系；扩展 crypto 风控拒绝原因与 KillSwitch 推荐。
- 验证: `test_crypto_risk_p0.py` 7 passed；风险相关回归 157 passed；新增/修改 Python 文件 `py_compile` passed；P0 回归集 99 passed；`black` 未安装，格式化命令未执行，已做 100 字符长行扫描。
- 风险/遗留: 当前尚未接入真实 Binance futures/account/exchangeInfo/leverage bracket 快照，下一步应实现 `CryptoRiskSnapshotProvider` 并把规则/mark price/open orders/account margin 从 Adapter 边界转换为 Core DTO。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-04-30 16:48 - 修复 Strategy Management 空白页

- 背景: 用户反馈 `http://localhost:5173/strategies` 打开为空白。
- 决策: 修复运行时空值渲染，而不是改动代码展示 API；详情弹窗只有在选中策略时才需要挂载。
- 改动: `Strategies.tsx` 将 `StrategyDetailModal` 包裹在 `detailStrategy && (...)` 中，移除运行时 `null` 被非空断言掩盖的问题。
- 验证: Frontend `npm run typecheck` passed；`/strategies` dev server 路由返回 200。
- 风险/遗留: 诊断时发现 `npm run build` 仍受既有 `tsconfig.node.json` 配置影响失败，后续可单独处理。
- 关联文档: `PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-04-30 16:45 - Strategy Details Info 展示最新策略代码

- 背景: 用户希望在 Strategy Management 页面的 Strategy Details 卡片 Info 项下直接看到策略代码，方便核对运行/管理对象对应的源码。
- 决策: 复用已有 `/v1/strategies/{strategy_id}/code/latest` API，不新增后端接口；在前端 hook 层增加 `useLatestStrategyCode`，由详情弹窗 Info 页签按需加载。
- 改动: `StrategyDetailModal` 新增 Strategy Code 区块，显示最新 code version、checksum、创建时间和代码内容；未保存代码的 entrypoint 策略显示无保存代码提示。
- 验证: Frontend `npm run typecheck` passed。
- 风险/遗留: 当前只展示最新版本；如果需要审查历史版本和变更差异，后续应增加 code version selector 和 diff 视图。
- 关联文档: `PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-04-30 16:37 - Research 页面支持删除 StrategyCandidate

- 背景: Research 页面只有 Create Candidate 和列表，没有删除误建/废弃候选的操作；用户明确指出这一前端缺口。
- 决策: 增加安全删除而不是无条件删除；只删除研究候选实体，不删除策略模板、代码版本、回测报告或 deployment，并保护已进入运行关系的状态。
- 改动: 新增 `DELETE /v1/strategy-candidates/{candidate_id}`、storage 删除方法、service 删除保护和 `strategy_candidate.deleted` 事件；Research 页面增加 Delete 按钮，受保护状态禁用；接口契约补充删除语义。
- 验证: `test_strategy_candidate_workflow.py` 6 passed；相关后端模块 `py_compile` passed；Frontend `npm run typecheck` passed。
- 风险/遗留: 未来切到 PG 持久化时，需要把 hard delete/soft delete 策略定清楚；当前第一版按控制面列表删除并保留审计事件。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-04-30 17:29 - Strategy Details 支持模块 entrypoint 源码视图

- 背景: Strategy Management 的 Strategy Details 已能展示最新 saved code，但内置 `trader.*` module entrypoint 策略没有 saved code version，用户打开后仍只能看到无代码提示。
- 决策: 不改变 `/code/latest` 的版本语义，新增只读 `StrategyCodeView`；优先返回 saved code，缺省时安全读取本仓库 `trader.*` 模块源码。
- 改动: 新增 `StrategyCodeView` DTO 与 `GET /v1/strategies/{strategy_id}/code/view`；限制源码读取在 `trader` 包内 `.py` 文件；Frontend Strategy Details 改用 code view 展示 `saved code` 或 `module entrypoint`。
- 验证: `test_strategy_code_view.py` 2 passed；后端 `py_compile` passed；Frontend `npm run typecheck` passed；`git diff --check` passed。
- 风险/遗留: 当前只显示最新 saved code 或完整模块源码；后续若需要历史审查，应新增版本选择、diff 和权限控制。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-05 22:51 - Crypto Risk P3.3 Binance demo 联调自检与运行手册

- 背景: Crypto Risk 已有 runtime/probe/API/前端运维入口，但真实 demo 联调前缺少本地 preflight，`.env.example` 仍偏 testnet 口径，容易把执行环境和只读 USD-M 风控 source 混淆。
- 决策: 先补“无网络、无凭证打印”的 demo 自检脚本和 runbook，不在本次任务中触发真实 Binance probe 或下单 smoke。
- 改动: 新增 `scripts/check_crypto_risk_demo_env.py` 与 `trader/tests/test_crypto_risk_demo_env_check.py`；新增 `docs/CRYPTO_RISK_DEMO_RUNBOOK.md`；更新 `.env.example`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`、`docs/PLAN.md`。
- 验证: 新增测试先失败于脚本不存在，完成实现后 demo 自检测试 4 passed；Crypto Risk runtime/API 回归 23 passed；P0 回归 99 passed；isort/black check passed；脚本 `py_compile` passed；`git diff --check` passed。
- 风险/遗留: 尚未用真实 demo 凭证运行后端并触发 `/v1/risk/crypto/probe`；PG 级风控审计持久化和 Funding/OI 自动风险系数仍在后续 P3.3b/P4。
- 关联文档: `docs/CRYPTO_RISK_DEMO_RUNBOOK.md`、`.env.example`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`、`docs/PLAN.md`

### 2026-05-05 22:32 - 全仓 Python 格式化收敛与 CI 门禁

- 背景: `isort` 安装固定后，全仓检查暴露历史导入排序和 Black 格式债；用户要求先提交当前代码，再做一次纯格式化提交，并将 `black`/`isort` 加入 CI 门禁。
- 决策: 将依赖/scoped 修复、纯格式化、CI 门禁拆成连续独立提交；纯格式化提交记录到 `.git-blame-ignore-revs`，降低后续 blame 噪音。
- 改动: 新增 `Python Formatting Gate`，在 CI 中执行 `python -m isort --check-only --profile black trader/` 和 `python -m black --check --line-length 100 trader/`；新增 `.git-blame-ignore-revs` 指向格式化提交 `0df5107`；同步项目状态与经验总结。
- 验证: `python -m isort --check-only --profile black trader/` passed；`python -m black --check --line-length 100 trader/` passed；核心域/应用层回归 passed；PG/快照持久化集成测试 passed；Binance/Crypto Risk 回归 74 passed。
- 风险/遗留: CI 会阻断新的格式漂移；仍有既有 Pydantic V2 deprecated config 与 unknown integration mark warnings 待后续清理。
- 关联文档: `.github/workflows/ci-gate.yml`、`.git-blame-ignore-revs`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-04-30 16:17 - 端到端研究与自动组合运行第一版纵向切片

- 背景: 用户目标升级为从 Crypto 多源数据、策略开发、回测、门禁、部署、仓位管理到组合自动启停的流畅工作台；现有仓库已有很多后端能力，但 Strategy Lab 前端契约断裂，生命周期、仓位和自动组合控制未形成统一入口。
- 决策: 先做可验证纵向切片，而不是一次性重写全系统；新增 `StrategyCandidate` 作为研究到运行主实体，`dev_smoke` 回测默认不能作为部署准入，仓位分配和 Portfolio Autopilot 先落控制面 API 与审计事件。
- 改动: 更新接口契约和架构图；新增 strategy candidates、allocations、portfolio autopilot、data catalog 后端路由与服务；扩展 backtest DTO/metrics；修复 Frontend Strategy Lab 的 `deployment_id` 链路；新增 Data、Research、Portfolio Allocation、Portfolio Autopilot 页面入口。
- 验证: `test_strategy_candidate_workflow.py` 4 passed；`test_api_strategy_runner_endpoints.py` 3 passed；新增后端模块 `py_compile` passed；Frontend `npm run typecheck` passed。
- 风险/遗留: 生产级 PG 持久化、真实 FeatureStore 回测读取、自动组合控制器对 live runtime 的安全执行、Allocation/RiskSizer 在 OMS 主下单路径的强制接入仍是后续任务。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-04-29 23:18 - 新增项目架构图文档与维护约束

- 背景: 仓库已有长篇架构说明，但缺少快速查看当前层级边界、主数据流和关键闭环的架构图入口；架构变更时也没有明确要求同步图文。
- 决策: 新增 `docs/PROJECT_ARCHITECTURE.md` 作为当前架构图文真相源，并将架构图同步要求写入 `AGENTS.md`、`CLAUDE.md`、`.traerules`。
- 改动: 增加五层平面架构图、主数据流图、策略下单闭环、对账恢复闭环、文档契约关系和架构变更更新规则；同步三份规则入口和项目状态。
- 验证: 文档规范变更，无代码测试。
- 风险/遗留: 架构图需要在后续架构性改动中持续维护，否则会退化为静态说明。
- 关联文档: `docs/PROJECT_ARCHITECTURE.md`、`AGENTS.md`、`CLAUDE.md`、`.traerules`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-04-29 23:13 - 新增 AI TDD 防幻觉流程约束

- 背景: AI 修改代码时容易先臆造函数、DTO 或接口，再围绕虚构实现补测试；仅要求“有测试”不足以防止这种幻觉。
- 决策: 将 TDD 写入 `AGENTS.md`、`CLAUDE.md`、`.traerules` 的公共工程约束，要求行为变更先写基于真实接口的失败测试，再做最小实现和重构。
- 改动: 新增 Red / Green / Refactor 流程、No Hallucinated API 规则和 Verification 要求；明确不存在的新接口必须先更新 `docs/INTERFACE_CONTRACTS.md`。
- 验证: 文档规范变更，无代码测试。
- 风险/遗留: TDD 约束需要在后续实际编码任务中执行；文档本身不能替代测试执行。
- 关联文档: `AGENTS.md`、`CLAUDE.md`、`.traerules`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-04-29 23:04 - 同步 `.traerules` 与 AI 规则入口

- 背景: `.traerules` 也是 Trae/Kilo 等工具入口的工程规则，但它与 `AGENTS.md`、`CLAUDE.md` 在架构边界、测试规范、文档闭环和技术栈约束上存在口径漂移。
- 决策: 保留 `.traerules` 原有分支/PR/AI 集成规则，同时把公共工程约束收敛到与 `AGENTS.md`、`CLAUDE.md` 一致，并在三份规则入口都加入同步检查要求。
- 改动: 扩展 `.traerules` 的任务处理原则、项目扫描、常用命令、五层架构、测试规范、工程纪律、文档闭环和红线操作；更新 `AGENTS.md`、`CLAUDE.md` 的规则入口同步要求。
- 验证: 文档规范变更，无代码测试。
- 风险/遗留: 三份规则文档仍存在面向不同工具的专属章节；后续只要求公共工程约束一致，不要求逐字相同。
- 关联文档: `.traerules`、`AGENTS.md`、`CLAUDE.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-04-29 22:50 - 新增接口契约与命名规范约束

- 背景: AI 与多人协作修改代码时，函数签名、DTO、事件字段和跨层命名容易漂移，导致同一概念出现多个名称或同名不同义。
- 决策: 新增 `docs/INTERFACE_CONTRACTS.md` 作为接口契约与命名规范单一真相源，并把“先契约、后实现”纳入 `AGENTS.md`、`CLAUDE.md` 与 `.traerules`。
- 改动: 新增标准领域词汇、外部字段映射、跨层接口规则、事件 Schema 规则、接口变更流程和 AI 修改前检查清单；同步更新协作约束和项目状态。
- 验证: 文档规范变更，无代码测试。
- 风险/遗留: 契约文档需要在后续接口改名时持续维护，否则会再次退化为过期说明。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`AGENTS.md`、`CLAUDE.md`、`.traerules`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-04-28 14:44 - 同步 Claude 与 Agents 文档闭环要求

- 背景: `AGENTS.md` 已纳入 `DEVELOPMENT_LOG.md` 和计划文档新鲜度要求，但 `CLAUDE.md` 仍使用旧版 Documentation Updates 规则。
- 决策: 以 `AGENTS.md` 的 Mandatory Workflow 为准，同步更新 `CLAUDE.md`，让不同大模型入口遵守一致的项目文档闭环。
- 改动: 替换 `CLAUDE.md` 的 Documentation Updates 段落，明确 `PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`、`DEVELOPMENT_LOG.md` 与计划文档更新条件。
- 验证: 文档规范变更，无代码测试。
- 风险/遗留: 后续若再次修改协作规范，需要同时检查 `AGENTS.md` 与 `CLAUDE.md`。
- 关联文档: `CLAUDE.md`、`PROJECT_STATUS.md`

### 2026-04-28 14:41 - 测试全局状态污染隔离与全量回归恢复

- 背景: P0 回归和多个目标测试单独运行通过，但全量测试受全局状态、环境变量、logger 与 collection-time mock 污染影响，出现顺序相关失败。
- 决策: 把测试隔离收敛到 pytest autouse fixture，显式重置控制面/服务层单例、敏感环境变量和 `asyncpg` module；同时修复会触发真实 broker 或旧 API 兼容失败的控制面入口。
- 改动: 新增 `trader/tests/conftest.py` 隔离夹具；扩展 strategy routes reset hook 与 live=false broker 短路；补充 strategy event reset；兼容 int/string version；恢复 legacy deployment start/stop；将控制面 backtest 改为确定性 synthetic 路径；调整少量旧测试断言到当前 API 语义。
- 验证: `python -m pytest -q trader/tests/ --tb=short` passed；P0 回归集 passed。
- 风险/遗留: 仍有既有 warnings 待后续清理，包括 Pydantic V2 deprecated config、unknown integration mark 和 onchain AsyncMock await warning。
- 关联文档: `PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-04-28 07:49 - OMS Pre-trade 余额 Gate 完善

- 背景: 策略运行时持续出现交易所 `insufficient balance` 拒单，需要把交易所拒单从常态控制流降级为最后防线。
- 决策: 在 OMS 下单前执行本地余额 gate，账户余额不可获取时 fail-closed，并用短 TTL reservation 降低连续信号超额提交风险。
- 改动: 更新 `trader/services/oms_callback.py`，新增 `trader/tests/test_oms_pretrade_balance.py`，并补齐 E2E fake broker 的账户/行情接口。
- 验证: `test_oms_pretrade_balance.py`、`test_runtime_observability.py`、`test_oms_idempotency.py`、`test_automated_trading_e2e.py` 合计 56 passed。
- 风险/遗留: 当前 reservation 仍是进程内短 TTL 防抖，不替代独立 AccountState/ExecutionBudget 服务。
- 关联文档: `PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-04-28 07:55 - 增加开发记录文档规范

- 背景: `PLAN.md` 适合记录计划，`PROJECT_STATUS.md` 适合记录阶段状态，但缺少按时间追加的开发过程记录。
- 决策: 新增 `DEVELOPMENT_LOG.md` 作为开发流水账，后续开发除更新计划/状态/经验文档外，也追加开发记录。
- 改动: 新增开发记录模板与维护规则。
- 验证: 文档变更，无代码测试。
- 风险/遗留: 需要在协作规范中同步要求，避免后续遗漏。
- 关联文档: `AGENTS.md`、`PROJECT_STATUS.md`

### 2026-05-07 08:37 - 后续 Crypto Risk 计划加入审计停顿要求

- 背景: 用户要求后续每完成一段开发计划必须停下来输出必要信息，便于主审对照代码库变动审计代码，避免 AI 连续推进多个阶段导致漂移。
- 决策: 将停顿要求写入当前计划入口 `docs/PLAN.md`，自 P4.5 起作为硬性执行规则。
- 改动: `docs/PLAN.md` 新增“后续 Crypto Risk 开发停顿与审计交接要求”；`PROJECT_STATUS.md` 增加计划治理记录。
- 验证: 文档计划治理变更，无代码测试。
- 风险/遗留: 后续执行 P4.5-P9 时，必须在每段结束后等待审计通过，不能自行进入下一段。
- 关联文档: `docs/PLAN.md`、`PROJECT_STATUS.md`

### 2026-05-20 - 阶段3：promote-paper 原子编排接口实现

- 背景: 阶段0-2 验收通过（115测试全通过）。阶段3目标是把多步手动 promote 流程变成后端原子编排，前端只留单按钮。
- 决策:
  - 运行态原子语义：code_version/audit 保留，runtime + deployment 必须干净（成功全有，失败全无）
  - 并发保护：asyncio.Lock 按 candidate_id 粒度 + 快速 409，不排队
  - dev_smoke 候选在路由层直接拒绝，不进入 load 流程
  - promote-paper 永远只创建 mode=paper 的 deployment，live 默认禁用
- 改动:
  - `trader/api/models/schemas.py`：新增 `PromotePaperResponse`、`PromotePaperError` DTO
  - `trader/services/strategy_candidate.py`：新增 `promote_to_paper()`、`_load_strategy_runtime()`、`_rollback_promote()`、`_append_promote_event()`
  - `trader/api/routes/strategy_candidates.py`：新增 `POST /v1/strategy-candidates/{candidate_id}/promote-paper` 路由
  - `docs/INTERFACE_CONTRACTS.md`：追加第9节（promote-paper 接口契约、错误码、原子边界、并发保护规范）
  - `trader/tests/test_promote_paper_workflow.py`：12 个新测试（TDD 流程：先 RED 后 GREEN）
  - `artifacts/notes/promote-paper-design-decisions.md`：设计决策备忘
  - `artifacts/todos/pending/implement-promote-paper-endpoint.md`：任务书（已完成）
- 验证: 135 个测试全部通过（含 20 个新测试），仅既有 Pydantic deprecation warnings
- 风险/遗留:
  - `_promote_locks` 是进程内字典，多进程部署时并发保护需升级为分布式锁（Redis SETNX）
  - 前端 Backtests.tsx 单按钮改造（移除旧的 Load/Start 绕过按钮）尚未完成
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`artifacts/notes/promote-paper-design-decisions.md`

### 2026-05-20 - 阶段3：Strategy Lab Promote to Paper 前端收口

- 背景: 后端 `POST /v1/strategy-candidates/{candidate_id}/promote-paper` 已实现运行态原子、回滚和并发保护，但前端 Strategy Lab 仍调用旧 `/promote` 并发送 deployment 请求体，存在绕开后端原子编排语义的风险。
- 决策: Strategy Lab 的候选晋级路径只允许调用 `promote-paper`；前端不再构造 deployment_id/mode/account 请求体，运行态加载与 deployment_id 以后端为准。
- 改动:
  - `Frontend/src/api/research.ts` 新增 `promoteCandidateToPaper(candidateId)`，指向 `/promote-paper` 且无请求体。
  - `Frontend/src/types/research.ts` 新增 `PromotePaperResponse`、`PromotePaperError` 和错误码类型。
  - `Frontend/src/pages/Backtests.tsx` 将 `Promote to Paper` 按钮接入原子接口，成功后用返回的 `deployment_id` 更新本地 candidate。
  - `Frontend/src/api/client.ts` 解析 FastAPI `detail.error_code/detail`，让 promote 失败原因在 UI 中可见。
  - `Frontend/tests/api/research.test.ts` 新增契约测试，防止回退到旧 `/promote`。
- 验证:
  - `npm test -- tests/api/research.test.ts` -> 1 passed
  - `npm run typecheck` -> passed
- 风险/遗留: 当前只完成前端 API 与按钮链路收口；完整浏览器 E2E 仍建议在后续联调中覆盖 `Save Draft -> Debug -> Submit Backtest Gate -> Validate -> Promote to Paper`。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-21 22:07 - Stage 4/5 审查问题修复

- 背景: 代码审查发现四个离散问题：成功但不可部署的候选回测会卡在 `BACKTEST_RUNNING`，前端不会同步后端异步完成状态，allocation 按 symbol 分片锁可穿透组合级预算，`event_replay` equity curve timestamp 使用数组序号。
- 决策: 将“回测执行成功”和“部署准入”分层处理；`BACKTEST_PASSED` 表示回测完成，`VALIDATION_PASSED` 才表示可 promote。allocation reservation 使用 portfolio-wide 锁保护组合级投影。
- 改动:
  - `trader/services/deployment.py`: 成功候选回测统一标记 `BACKTEST_PASSED`；`event_replay` equity curve 使用行情 bar 的 Unix 毫秒时间戳。
  - `Frontend/src/pages/Backtests.tsx`: `BACKTEST_RUNNING` 时轮询候选详情，异步完成后刷新列表并启用下一主操作。
  - `Frontend/src/api/research.ts`: 新增 `getCandidate()` 供 Strategy Lab 轮询。
  - `trader/services/strategy_runner.py`: allocation reservation 锁调整为 portfolio-wide，避免跨 symbol 并发穿透组合预算。
  - 测试补充候选 validation 拒绝、event_replay 时间戳、portfolio-wide lock 与前端 API 轮询契约。
- 验证:
  - `python -m py_compile trader/services/deployment.py trader/services/strategy_runner.py` -> passed
  - `python -m pytest -q trader/tests/test_candidate_backtest_risk_mode.py trader/tests/test_strategy_candidate_workflow.py trader/tests/test_capital_allocator_oms_integration.py --tb=short` -> 24 passed
  - `npm run test -- tests/api/research.test.ts` -> 2 passed
  - `npm run typecheck`（Frontend）-> passed
  - P0 回归集 `test_binance_connector.py test_binance_private_stream.py test_binance_degraded_cascade.py test_deterministic_layer.py test_hard_properties.py` -> 99 passed
  - `git diff --check` -> passed（仅 CRLF/LF 工作区提示）
- 风险/遗留: portfolio-wide lock 牺牲不同 symbol 并行度以保证组合级预算正确；后续若需要扩展吞吐，应引入原子组合账本或数据库 CAS，而不是回退 symbol 分片锁。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`docs/PLAN.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-26 17:44 - Account REST snapshot provider 接线修复

- 背景: 运行日志显示 `AccountBridge REST snapshot failed: 'BinanceConnector' object has no attribute '_fetch_account'`，随后账户状态 stale，crypto pre-trade 风控因 snapshot unavailable 按 fail-closed 拒单。
- 决策: 保持 `BinanceConnector` 的职责为 stream 协调和 REST alignment 健康检查；`AccountStreamBridge` 的 REST snapshot callback 显式绑定到具备 `/v3/account` 读取能力的 OMS broker/account provider。
- 改动:
  - `trader/api/main.py`: 新增 `_fetch_spot_account_balances(account_provider)`，校验 provider 暴露 `_fetch_account()` 且返回 `balances` list；lifespan 中用 `get_oms_broker()` 作为账户快照 provider。
  - `trader/tests/test_api_lifespan_account_snapshot.py`: 新增 lifespan wiring 回归，fake connector 不暴露 `_fetch_account`，fake broker 暴露 `_fetch_account`，验证 snapshot 从 broker 获取。
  - `docs/INTERFACE_CONTRACTS.md`: 明确 `AccountStreamBridge` REST snapshot provider 边界。
  - `docs/PROJECT_ARCHITECTURE.md`: 补充 account snapshot provider → AccountStreamBridge → AccountState/ExecutionBudget 主数据流。
- 验证:
  - `python -m py_compile trader/api/main.py trader/tests/test_api_lifespan_account_snapshot.py` -> passed
  - `python -m black --check trader/api/main.py trader/tests/test_api_lifespan_account_snapshot.py --line-length 100` -> passed
  - `python -m isort --check-only trader/api/main.py trader/tests/test_api_lifespan_account_snapshot.py --profile black` -> passed
  - `python -m pytest -q trader/tests/test_api_lifespan_account_snapshot.py trader/tests/test_account_stream_bridge.py trader/tests/test_binance_spot_demo_broker.py --tb=short` -> 17 passed
  - P0 回归集 `test_binance_connector.py test_binance_private_stream.py test_binance_degraded_cascade.py test_deterministic_layer.py test_hard_properties.py` -> 99 passed
  - `git diff --check` -> passed
- 风险/遗留: Binance demo REST 连通性和本地代理 `127.0.0.1:10808` 不可用仍属于环境问题，需要单独修复网络/代理配置；本次只修复账户快照接线。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-26 21:29 - Binance REST 代理诊断与 RESTAlignment failover 修复

- 背景: 用户要求先诊断 REST 不通，再将 `.env` 主代理改为 `127.0.0.1:7890` 并补齐 RESTAlignment 的代理失败重试。诊断确认 10808 未监听、7890 可用，直连 Binance demo/futures 超时。
- 决策: `.env` 主代理切到当前可用的 7890；RESTAlignment 的 public `/v3/time` 自检和时间同步使用与 broker 一致的请求级 proxy failover 重试，避免单次坏代理连接失败导致启动自检误报。
- 改动:
  - `.env`: `BINANCE_PROXY_URL=http://127.0.0.1:7890`，`BINANCE_BACKUP_PROXY_URL=http://127.0.0.1:10808`。
  - `trader/adapters/binance/rest_alignment.py`: 新增 `_get_public_json_with_failover()`，供 `get_server_time()` 与 `_sync_server_time_offset()` 复用。
  - `trader/tests/test_rest_alignment_extended.py`: 新增两个 failover 回归，覆盖主代理失败后切换备代理并成功返回 server time / 更新 offset。
  - `docs/PROJECT_ARCHITECTURE.md`: 补充 REST Alignment 自检/时间同步必须复用 proxy failover 的架构约束。
- 验证:
  - 诊断脚本：新 `.env` 下 `RESTAlignmentCoordinator.get_server_time()` 经 7890 返回 OK。
  - `python -m pytest -q trader/tests/test_rest_alignment_extended.py trader/tests/test_binance_rest_alignment.py trader/tests/test_binance_proxy_failover.py trader/tests/test_binance_connector.py trader/tests/test_binance_private_stream.py --tb=short` -> 55 passed
  - `python -m pytest -q trader/tests/test_rest_alignment_extended.py trader/tests/test_binance_rest_alignment.py trader/tests/test_binance_proxy_failover.py --tb=short` -> 24 passed
  - P0 回归集 `test_binance_connector.py test_binance_private_stream.py test_binance_degraded_cascade.py test_deterministic_layer.py test_hard_properties.py` -> 99 passed
  - `python -m py_compile trader/adapters/binance/rest_alignment.py trader/tests/test_rest_alignment_extended.py` -> passed
  - `python -m black --check trader/adapters/binance/rest_alignment.py trader/tests/test_rest_alignment_extended.py --line-length 100` -> passed
  - `python -m isort --check-only trader/adapters/binance/rest_alignment.py trader/tests/test_rest_alignment_extended.py --profile black` -> passed
  - `git diff --check` -> passed
- 风险/遗留: 10808 仍不可用，只是降级为 backup；如果 7890 停止监听，系统仍会按 fail-closed/重试路径报告 REST 不可用。
- 关联文档: `docs/PROJECT_ARCHITECTURE.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-27 23:59 - Group E 策略自动暂停/恢复闭环

- 背景: 后端日志暴露 crypto 风控持续 fail-closed 后策略反复发信号被拒，业务侧要求“单个策略在 60 秒内被风控拒绝 >=10 次后自动进入休眠态，前端可见，风控恢复后自动恢复，并支持手动 force-resume”。
- 决策: 复用现有 `StrategyRunner.pause()/resume()`、`StrategyCandidate` 的 `PAUSED_BY_RISK` 状态和 `strategies` SSE 通道。`OMSCallback` 只负责在风控拒绝后上报拒绝事件，自动暂停/恢复由 `StrategyAutoPauseService` 独立执行，避免在 OMS 下单路径混入控制面状态机细节。
- 改动:
  - `trader/services/strategy_auto_pause.py`: 实现逐策略滑动窗口拒绝计数、并发触发去重、候选 deployment 反查、`strategy_candidate.auto_paused/auto_resumed` 事件写入、后台单轮/循环恢复探测和 `force_resume()`。
  - `trader/services/oms_callback.py`: 风控业务拒绝后异步调用 auto-pause service，使用 OMS callback 入参作为 `deployment_id`，使用 `signal.strategy_name/metadata.strategy_id` 作为逻辑 `strategy_id`。
  - `trader/api/routes/strategies.py`: 补齐 auto-pause service 注入、测试态重置、`GET /v1/strategies/auto-paused` 与 `POST /v1/strategies/{deployment_id}/force-resume`。
  - `Frontend/src/pages/Strategies.tsx`: 部署卡片展示 `Paused by Risk` 徽章、拒绝原因、窗口拒绝数、恢复探测进度和手动恢复按钮，并在 SSE 更新时刷新 auto-paused 查询。
  - `Frontend/src/types/strategies.ts`: 扩展 runtime auto_pause 可选字段与 auto-paused API DTO。
  - `trader/tests/test_strategy_auto_pause.py`: 新增阈值触发、并发拒绝、连续探测恢复和 force-resume 单元测试。
- 验证:
  - `python -m pytest -q trader/tests/test_strategy_auto_pause.py --tb=short` -> 5 passed
  - `python -m pytest -q trader/tests/test_oms_pretrade_risk_gate.py --tb=short` -> 9 passed
  - `python -m pytest -q trader/tests/test_strategy_auto_pause.py trader/tests/test_oms_pretrade_risk_gate.py trader/tests/test_crypto_risk_snapshot_provider.py --tb=short` -> 17 passed
  - P0 回归集 `test_binance_connector.py test_binance_private_stream.py test_binance_degraded_cascade.py test_deterministic_layer.py test_hard_properties.py` -> 99 passed
  - `cd Frontend && npx tsc --noEmit` -> passed
  - `git diff --check` -> passed
- 风险/遗留: 自动恢复探测当前复用 OMS 持有的 pre-trade 风控回调并构造最小 BTCUSDT 买入信号；如果后续需要按策略真实交易对探测，应从 deployment runtime config 中读取 primary symbol/quantity。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-05-28 00:34 - PR #108 审查问题修复

- 背景: 最近 PR 审查发现两个离散一致性问题：OMS 成交后持仓上限审计会把字符串 `"0"` 误计为未平仓；自动暂停服务在 `StrategyRunner.resume()` 失败时仍清除暂停记录、迁移候选状态并广播已恢复。
- 决策: 持仓 open/flat 判断必须先用 `Decimal` 规范化，避免 Python 字符串/数字比较语义污染风控审计；自动恢复以 runtime resume 成功为提交点，失败时保持 `PAUSED_BY_RISK` 和 `_paused` 记录，让后台探测继续重试。
- 改动:
  - `trader/services/oms_callback.py`: 新增 `_position_is_open()`，成交回报持仓审计使用 `Decimal(str(qty)) != 0` 计算 `open_count`。
  - `trader/services/strategy_auto_pause.py`: `_auto_resume()` 改为先调用 `runner.resume()`，成功后再清除暂停记录、写恢复事件、迁移候选状态和广播；失败返回 `False` 并保留暂停态。
  - `trader/api/routes/strategies.py`: `force-resume` 在 runtime 恢复失败时返回 `409`，避免 API 调用方收到错误的 resumed 响应。
  - `trader/tests/test_oms_callback_fill_idempotency.py`: 覆盖字符串 `"0"` 持仓不应触发 position limit violation。
  - `trader/tests/test_strategy_auto_pause.py`: 覆盖 runtime resume 失败时暂停态、candidate 状态和 SSE 都保持不变，下一次探测可重试恢复。
- 验证:
  - `python -m pytest -q trader/tests/test_strategy_auto_pause.py::test_auto_resume_failure_keeps_paused_state_for_retry trader/tests/test_oms_callback_fill_idempotency.py::test_fill_position_limit_audit_treats_string_zero_as_flat --tb=short` -> 2 passed
  - `python -m pytest -q trader/tests/test_strategy_auto_pause.py trader/tests/test_oms_callback_fill_idempotency.py trader/tests/test_oms_pretrade_risk_gate.py --tb=short` -> 18 passed
- 风险/遗留: 持仓审计遇到无法解析的数量仍会进入现有 warning 路径并跳过本次审计；后续如需要更严格的风险告警，可单独增加 malformed position 事件。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-10-29 17:40 - 币安公开归档历史数据 → 真实历史回测全链路

- 背景: Data 页面只有手动 JSON 导入与实时 OHLCV worker，研究者无法用真实历史行情重复「准备数据 → 选择策略 → 执行回测 → 查看结果」。
  已有 `real_feature_store` 回测路径只认 `feature_version`，没有「已发布数据集」这一层准入，且 `FeatureStore` 在 PG 不可用时静默回退内存。
- 决策:
  - 归档来源固定为币安公开归档（`data.binance.vision`），只允许 BTCUSDT / ETHUSDT、现货、1m，不接受任意 URL，不随 `BINANCE_ENV` 变化。
  - 数据集是**版本化**的：同一归档 hash 复用同一 `feature_version`；官方修订归档产生新版本，旧版本保留，旧文件不被覆盖。
  - 「已登记数据集」用 `feature_version` 前缀 `binance_spot_1m` 标识：这类回测**必须**显式提供 `dataset_id`，
    否则视为绕过数据集准入门禁；旧的手动导入 / 实时 worker 入口保持不变（高级入口）。
  - 冲突判定只针对用户**显式提交**的字段（Pydantic `model_fields_set`），未提供的旧默认值不算冲突。
  - FeatureStore 新增严格模式：PG 不可用 / 读写失败一律抛错，绝不静默回退内存（研究数据必须真的落库）。
  - 真实历史回测只支持单币对，禁止 `symbols[0]` 静默丢弃其它币对。
- 改动:
  - `trader/core/domain/services/ohlcv_archive.py`: 纯领域服务 —— 时间戳解析（2025-01-01 起微秒，之前毫秒，统一 UTC 毫秒整数）、
    K 线数值 / OHLC 关系 / 分钟对齐校验、同值去重与异值冲突检测、月度覆盖度与缺口统计、`feature_version` 构造。
  - `trader/adapters/market_data/binance_vision.py`: 归档 URL 构造、流式下载到临时文件、SHA-256 计算与官方 CHECKSUM 比对、
    原子提交到 `MARKET_DATA_ROOT` 版本化路径、只读取预期 CSV 成员（不做任意 extractall）。
  - `trader/adapters/persistence/feature_store.py`: 新增 `strict` 模式与 `FeatureStoreStrictError`；新增 `write_features_bulk`
    批量写入（先查冲突再批量插入，同 key 同值幂等、异值抛 `FeatureVersionConflictError`）。
  - `trader/adapters/persistence/history_dataset_store.py`: 任务 / 数据集 PostgreSQL 存储（原子领取、启动恢复、重试、
    发布状态与任务 SUCCEEDED 同事务提交、发布前校验 FeatureStore 真实行数）。
  - `trader/adapters/persistence/postgres/__init__.py` + `migrations/009_history_datasets.sql`: 新表 DDL（与初始化一致）。
  - `trader/services/history_data_ingestion.py`: 任务编排与单并发 worker（阶段推进、错误分类、幂等复用、启动恢复）。
  - `trader/services/backtesting/backtest_dataset_resolution.py` + `history_dataset_resolver.py` + `history_dataset_provider.py`:
    统一准入解析（普通回测与候选回测共用）、范围推导、数据集感知 Provider（读取后复核行数与连续性）。
  - `trader/services/deployment.py`: `resolve_backtest_request()` 异步入口；数据集路径强制 `engine=vectorbt`、`data_mode=real_feature_store`；
    报告新增 `data_provenance` 与 `cost_model`。
  - `trader/api/routes/data_history.py` + `trader/api/routes/backtests.py` + `trader/api/routes/strategy_candidates.py`:
    新接口与共享准入校验接入；`trader/api/models/schemas.py` 新增 `dataset_id` / `interval` 与历史任务 / 数据集模型。
  - `Frontend/src/components/history/HistoryDataPanel.tsx`、`Frontend/src/hooks/useHistoryData.ts`、
    `Frontend/src/utils/historyDataset.ts`、`Frontend/src/pages/Data.tsx`、`Frontend/src/pages/Backtests.tsx`:
    Data 页面历史数据区块（2s 轮询、终态停止、成功刷新数据集缓存、失败重试）与 Backtests 数据集选择器。
  - `scripts/e2e_history_backtest.py`: 真实联网 E2E 验收脚本（隔离数据库 + 真实归档 + 真实回测 + 重启复查）。
- 验证:
  - `python -m pytest -q trader/tests/test_ohlcv_archive_domain.py trader/tests/test_binance_vision_archive.py trader/tests/test_history_data_ingestion.py trader/tests/test_backtest_dataset_resolution.py trader/tests/test_api_data_history.py --tb=short` -> 99 passed
  - `python -m pytest -q trader/tests/test_history_dataset_store_pg.py --tb=short` -> 8 passed（真实 PostgreSQL，隔离库 `qts_history_test`）
  - `python -m pytest trader/tests/ --tb=no -p no:randomly -q --junitxml=...` -> 3034 tests / 32 failures / 1 error，
    失败集合与基线 56a0fa0 完全一致（`client_order_id → cl_ord_id` 命名收口遗留，非本次引入）
  - P0 回归集 -> 全部通过；`isort --check-only` / `black --check` / `check_core_no_io.py` -> 全部通过
  - `python scripts/e2e_history_backtest.py --symbols BTCUSDT,ETHUSDT --month 2026-09` -> PASS
  - `cd Frontend && npm run typecheck` -> passed；`npx vitest run` -> 88 passed；`npm run build` -> passed
- 风险/遗留:
  - 本阶段**不承诺盈利**：真实 E2E 中 EMA 交叉策略在 1m 数据 + 固定费率/滑点下为负收益（BTC -90.88% / ETH -91.28%），
    这是研究通路可复现的基线，不是策略结论。
  - 未覆盖逐笔成交、盘口深度、实时补数与付费数据源。
  - 归档下载与解析目前是单币对单月串行；多月份批量导入尚未提供批量入口。
  - `Frontend/tsconfig.node.json` 移除了与 `composite` 冲突的 `allowImportingTsExtensions`（该选项自 d092cc1 起
    就让 `npm run build` 失败，属既有构建门禁问题，本次为跑通构建做的最小修复）。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`（§12）、`docs/PROJECT_ARCHITECTURE.md`、
  `Frontend/frontend_docs/contract_endpoints.md`、`Frontend/frontend_docs/contract_models.md`、
  `PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`、`docs/PLAN.md`

### 2026-10-29 19:05 - 历史归档通路第 1 轮审核修复（R1–R10）

- 背景: 首次独立只读审核未发现 P0，但提出 1 个 P1 与若干 P2/P3 边界与测试缺口。
  核心问题是「提交路径依赖远端可用性」与「批量写入并发冲突可被静默吞掉」。
- 决策:
  - **提交路径不做任何远程 HTTP**：归档是否存在由 worker 下载阶段判定（`ARCHIVE_NOT_FOUND` → 任务 FAILED），
    POST 正常返回 202。这样 202 不会被远端 HEAD 阻塞（最长 60s），归档被官方修订 / 移除时也不会把
    「已有可用数据集」的重复提交误判成 404。
  - **重复提交复用既有任务行**：已发布数据集优先用其登记时的 `job_id` 关联任务，其次按 `dataset_id` 反查成功任务；
    不再每次新建 SUCCEEDED 行。
  - **批量写入必须可检测并发冲突**：`INSERT ... ON CONFLICT DO NOTHING RETURNING` + 写后回读 `value_hash` 比对，
    绝不采用会覆盖旧值的 `DO UPDATE`；冲突整批回滚（无部分写入），计数真实。
  - **不覆盖已发布版本的证据**：`commit()` 复用既有归档前校验 SHA-256，不同即抛错；CHECKSUM 原子写并可在崩溃窗口恢复。
  - **官方 CHECKSUM 原文保留**：按预期 zip 文件名匹配解析（不取任意第一个 token），原文原样保存，
    本地 `-vN` 文件名与官方名的差异记录在 quality / provenance，不伪造改写。
- 改动:
  - `trader/services/history_data_ingestion.py`: `submit_job` 去掉远程探测 + 复用关联任务；新增 `_find_associated_job`、
    `get_dataset`；数据集 quality 记录 `official_file_name` / `local_archive_name`。
  - `trader/adapters/persistence/history_dataset_store.py`: 新增 `find_succeeded_job_by_dataset`、`find_active_job`。
  - `trader/api/routes/data_history.py`: 数据集详情改用 `get_dataset` 直查；移除提交阶段 404 映射。
  - `trader/adapters/market_data/binance_vision.py`: 移除 `exists()` / `head_status`；
    `parse_checksum` 按文件名匹配；`commit()` 校验 hash、原子写 CHECKSUM、崩溃窗口补写；保留官方原文。
  - `trader/adapters/persistence/feature_store.py`: 重写 `write_features_bulk`（批内归并 + 单事务插入 + 回读校验）。
  - `trader/services/backtesting/history_dataset_provider.py`: 删除无引用的 `utc_datetime`。
  - `trader/services/backtesting/history_dataset_resolver.py`: provenance 增加官方 / 本地归档名。
  - `Frontend/src/utils/historyDataset.ts`: `isDatasetEligible` 补 `gap_count` 与 `row_count/expected_points` 校验。
  - 测试：新增 / 修正适配器（R5/R6/R7）、服务（R1/R4/R8）、API（R1/R2）、PG 并发与回滚（R3）用例。
- 验证:
  - `python -m pytest -q trader/tests/test_ohlcv_archive_domain.py trader/tests/test_binance_vision_archive.py trader/tests/test_history_data_ingestion.py trader/tests/test_backtest_dataset_resolution.py trader/tests/test_api_data_history.py --tb=short` -> 全部通过
  - `python -m pytest -q trader/tests/test_history_dataset_store_pg.py --tb=short` -> 12 passed（真实 PostgreSQL 隔离库）
  - `cd Frontend && npm run typecheck` -> passed；`npx vitest run` -> 90 passed
  - `python -m isort --check-only --profile black trader/`、`python -m black --check --line-length 100 trader/`、
    `python scripts/check_core_no_io.py` -> 全部通过
- 风险/遗留:
  - 本轮不修复既有全量测试中的 32 failures + 1 error（`client_order_id -> cl_ord_id` 命名收口遗留，与基线一致）。
  - 单实例单并发 worker 的约束不变；并发批量写的正确性已在持久化层用事务 + 回读校验兜底。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`（§12）、`Frontend/frontend_docs/contract_endpoints.md`、
  `PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-10-29 - 历史数据修复最终复核与验收

- DeepSeek 对第 1 轮未提交修复完成独立只读复核，R1-R10 全部闭合，无 P0/P1/P2 遗留；N2 经 PG 部分唯一索引实证撤回。保留 N1/P3 未使用 find_active_job 建议。
- 实现者受 Token Plan 429 阻塞后，由主代理完成交付收尾，不替换指定实现模型。
- 主代理独立运行 P0 五文件集和前端 npm run build：均 exit 0；还原构建生成的两个 tsbuildinfo。
- 主代理独立重跑真实 BTC/ETH 2026-09 下载与回测：PASS；隔离库 qts_history_e2e_review_final，两币各 43,200 条、无缺口，均 COMPLETED；新服务实例回读两任务成功和完整行情。
- 详细审核问题、修复、实际验证、数据集/run_id、hash 和限制见 docs/reviews/BINANCE_SPOT_HISTORY_REVIEW.md。
- 全量 Python 既有失败仅按实现者报告保留，未将其标为主代理独立验证通过。
### 2026-06-05 17:38 - PR #110 审查问题修复

- 背景: 最近 PR #110 审查发现 performance benchmark API route module 未挂载到主 FastAPI app，导致 PR 摘要承诺的 `/v1/performance/benchmark/*` 与 `/v1/performance/initial-weights` 端点实际 404；同时 `benchmark/config` 文档允许 per-symbol `period_return`，实现却统一使用全局默认值。
- 决策: 先用 TDD 复现主 app 路由缺失和 per-symbol return 丢失；修复保持现有 `period_return` 默认值兼容，只新增 `period_returns` override 映射，不重做请求体形状。
- 改动:
  - `trader/api/routes/__init__.py`、`trader/api/main.py`: 导入并挂载 `performance.router`。
  - `trader/services/benchmark_projector.py`: `project_from_config()` 与 module-level convenience function 增加 `period_returns`，按 symbol 覆盖全局默认 return。
  - `trader/api/routes/performance.py`: 解析 `constituents[].period_return` 并传递到 projector，非法数值返回 400。
  - `trader/tests/test_benchmark_projector.py`: 新增主 app 路由挂载回归和 per-symbol period return 保真回归。
  - `docs/INTERFACE_CONTRACTS.md`: 新增 Performance Benchmark Projector API/DTO/幂等键契约。
  - `docs/PROJECT_ARCHITECTURE.md`: 新增 Performance Benchmark Projector 数据流与边界约束。
- 验证:
  - 红测复现: `python -m pytest -q trader/tests/test_benchmark_projector.py::test_performance_router_is_mounted_on_main_app trader/tests/test_benchmark_projector.py::test_benchmark_projector_preserves_symbol_period_returns --tb=short` -> 2 failed（修复前）
  - 修复后同命令 -> 2 passed
  - `python -m pytest -q trader/tests/test_benchmark_projector.py --tb=short` -> 9 passed
- 风险/遗留: 新端点仍主要由 service/projector 测试覆盖，建议后续增加 `TestClient` 级 API 契约测试和 PostgreSQL 集成测试，覆盖真实请求体、PG unique/upsert 与 Brinson 读取链路。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/PROJECT_ARCHITECTURE.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-06-06 21:21 - mypy 技术债阶段性集中清理

- 背景: 用户创建目标要求集中修复仓库 mypy 技术债。初始 `mypy trader/` 基线为 486 errors / 114 files，噪音与真实类型债混杂。
- 决策: 先消除第三方 stub 噪音，再按错误簇清理 PG-first 仓储 Optional storage、Projector 注解、Core deterministic layer None 收窄和回测 data pipeline 容器推断；不通过 `ignore_errors` 屏蔽仓库内部错误。
- 改动:
  - `pyproject.toml`: 新增 `[tool.mypy]`，禁用第三方 `import-not-found/import-untyped` 错误码，并保留常见外部库 overrides。
  - 多个 PG-first repository: 新增 `_postgres_or_raise()` / `_storage_or_raise()`，将 `_ensure_postgres()` 后的隐含非空连接状态显式化。
  - `trader/adapters/persistence/postgres/*`: `acquire()` 增加未连接防御，event store 返回 ID 增加非空校验，projector 补齐 `Enum/json/TYPE_CHECKING` 与事件类型列表修正。
  - `trader/core/application/deterministic_layer.py`: 对 exchange timestamp 和 pending payload 做显式类型收窄，保持 CAS 单调规则不变。
  - `trader/services/backtesting/data_pipeline.py`: 补齐空容器类型、`asyncio.gather` exception 收窄和 mock price 数值收窄。
- 验证:
  - `mypy trader/`：486 errors -> 312 errors（仍失败）。
  - `mypy` 已修改核心/仓储/回测 13 个源码文件（`--follow-imports=skip`）-> passed。
  - `python -m pytest -q trader/tests/test_deterministic_layer.py --tb=short` -> 39 passed。
  - `python -m pytest -q trader/tests/test_deterministic_layer.py trader/tests/test_postgres_storage.py trader/tests/test_postgres_projectors.py --tb=short` -> 超时；未按仓库说明启动 Docker/Postgres，不能视为通过。
- 风险/遗留: 全量 mypy 仍有 312 errors，剩余集中在 tests、performance attribution、Binance stream/session narrowing、API route DTO narrowing、strategy runner 和 fake broker；PG 集成测试需在 Docker Postgres 可用后重跑。
- 关联文档: `PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-06-07 - mypy 技术债集中清理归零

- 背景: 延续上一阶段 486 errors -> 312 errors 的 mypy 清理目标，继续处理仓库内部真实类型债，目标是让 `mypy trader/` 全量通过，同时避免用仓库级 `ignore_errors` 掩盖问题。
- 决策: 保留 `pyproject.toml` 对第三方 `import-not-found/import-untyped` 的隔离；仓库内部错误按错误簇修复。对 Optional storage/session 使用局部 helper 或显式 guard 收窄；测试 fake 和 monkeypatch 边界使用局部 `cast(Any, ...)` 或精确 `# type: ignore[method-assign]`，不扩大到模块级忽略。
- 改动:
  - `pyproject.toml`: 固化 Python 3.12 mypy 配置和外部库 overrides，将第三方 stub 噪音与内部类型错误分离。
  - Persistence/PG-first 仓储: 补齐 `_postgres_or_raise()`、`_storage_or_raise()`、pool acquire 非空校验、SQL 参数/返回值类型和 Decimal/时间戳收窄。
  - `trader/adapters/persistence/execution_repository.py`: 增加 `list_executions_for_projection(after_ts_ms, after_execution_id, limit)`，`PerformanceExecutionProjector` 通过显式游标契约读取 execution facts。
  - Binance/IO adapters: 对 aiohttp session、websocket、REST alignment、funding/OI、public/private stream 和 announcement/onchain stream 做显式非空 guard。
  - Core/Services/API: 修正 deterministic payload、event deserialize、reconciliation kill-switch 调用、performance accounting Decimal 聚合、route DTO/TypeAlias、strategy runtime optional connector 和 validation gate reason 类型。
  - Tests/fakes: 修正 fake clock/http/ws/strategy 类型，补齐 Decimal 字面量、非空断言、局部 cast 和 method assignment ignore，保持测试行为不变。
- 验证:
  - `mypy trader/` -> `Success: no issues found in 389 source files`
  - `python -m black --check --line-length 100 trader/` -> passed
  - `python -m isort --check-only --profile black trader/` -> passed
  - P0 回归集 `test_binance_connector.py test_binance_private_stream.py test_binance_degraded_cascade.py test_deterministic_layer.py test_hard_properties.py` -> passed
  - Strategy/chat、Binance、Persistence/reconciler、Backtesting、Portfolio risk、Signals/committee、API/feature store 等目标子集 -> passed
  - `python -m pytest -q trader/tests --tb=short` -> 124 秒超时，无失败明细，未标记为通过
  - Portfolio proposal PostgreSQL 测试因未配置 PostgreSQL skip；memory store 测试通过
- 风险/遗留: 全量 pytest 仍需在更长超时时间或 CI 环境中重跑；PostgreSQL 集成路径需启动 Docker/Postgres 后单独验证。当前 mypy 已清零，但后续新增测试 fake/monkeypatch 仍应优先局部收窄，避免重新积累类型债。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-10-31 - 真实历史行情落库 + 测试隔离修复（.env.postgres 撤出跟踪）

- 背景:
  1. `trading` 库里没有任何 OHLCV 历史行情，Binance Vision 归档管线虽然合入，但从未在本地真实库里跑通「归档 → 数据集 → 真实回测」全链路。
  2. `.env.postgres` 被版本控制跟踪，`conftest.py` 检测到该文件就 `load_dotenv`，导致本地 PostgreSQL 可用时单元测试静默连真实库：`trader/tests/test_execution_projection_cursor.py` 读到真实 `trading.executions` 的遗留 859 行 UUID 记录，而不是测试自己写入的 `exec-1/exec-2`。
- 决策:
  - 数据范围遵循归档管线的既有契约（现货 `1m`、按月、仅 BTCUSDT/ETHUSDT），选择 BTCUSDT `1m` 2024-01~2024-06（6 个月 / 6 个数据集）。原计划的「1h + 跨 6 个月单一区间」在现有契约下不可表达，不做管线扩周期。
  - 摄取走 Control Plane 真实路径（`POST /v1/data/history/jobs` + `HistoryJobWorker`），不写脚本绕过服务层。
  - 测试隔离用三层组合：`.env.postgres` 撤出跟踪 + conftest 不再隐式加载 + 用例显式 `allow_postgres=False`；不删任何真实 PG 路径覆盖。
- 改动:
  - `.gitignore`: 修复两条失效模式（`.env.* <-- ...` / `!.env.example <-- ...` 带行尾注释，实际从未匹配）；改为 `.env.*` + `!.env.example` + `!.env.postgres.example`，并显式忽略 `.env.postgres`。
  - `.env.postgres`: `git rm --cached`（保留本地文件），模板 `.env.postgres.example` 继续入库。
  - `conftest.py` / `trader/tests/conftest.py`: 删除 `.env.postgres` 的隐式加载，只 `load_dotenv()`；补充隔离约定注释。
  - `trader/adapters/persistence/execution_repository.py`: 新增 `allow_postgres: bool = True` 关键字参数（向后兼容）与只读属性 `allow_postgres` / `postgres_active`；`allow_postgres=False` 时 `_ensure_postgres()` 直接返回 `False`，不探测、不构造 `PostgreSQLStorage`。
  - `trader/tests/test_execution_projection_cursor.py`: 两个用例改为显式内存仓库；新增 `test_projection_cursor_never_touches_postgres_when_pinned_to_memory`（把 PG 探测伪造成可用 + 把 `PostgreSQLStorage` 换成「构造即失败」的桩）。
  - `docs/INTERFACE_CONTRACTS.md`: 新增 11.4（`ExecutionRepository` 存储后端选择）与第 13 节（测试隔离与本地 Postgres）。
- 数据摄取结果（真实输出）:
  - 6 个任务全部 `SUCCEEDED / PUBLISHED`，`feature_values` 共 262,080 行：
    2024-01 44,640 / 2024-02 41,760 / 2024-03 44,640 / 2024-04 43,200 / 2024-05 44,640 / 2024-06 43,200。
  - 每个数据集 `row_count == expected_points`、`gap_count = 0`、`persistence_ok = t`、`backtest_eligible = t`；
    `archive_sha256 == official_sha256`（与币安官方 `.CHECKSUM` 一致）。
- 真实回测结果（同一数据集 `hds_ce20e8094b1f4de4` = BTCUSDT 1m 2024-01，44,640 根）:
  - `risk_mode=raw_only`（vectorbt）: total_return −92.65%，annualized_return −100%，sharpe −68.643，max_drawdown 92.69%，833 笔，win_rate 9%，profit_factor 0.1408，final_equity 7,350.72；
    权益曲线 44,640 点，时间戳覆盖 2024-01-01 00:00 → 2024-01-31 23:59。
  - `risk_mode=risk_adjusted`（vectorbt）: total_return −72.999%，sharpe −52.5744，max_drawdown 73.1166%，833 笔；
    该路径 `annualized_return` / `volatility` / `var_95` 在 `vectorbt_risk_adapter.py` 中硬编码为 0.0。
  - `risk_mode=event_replay`: COMPLETED，1667 / 246 笔订单，权益曲线非空；该转换路径存在既有缺陷（见风险）。
  - 数据证据：`data_quality_summary` 报 `total_points = expected_points = 44640`、`coverage_percent = 100`、`gap_count = 0`、`integrity_verified = True`，
    `feature_version = binance_spot_1m_BTCUSDT_2024-01_40b78258091a`。
- 验证:
  - `python -m pytest trader/tests/test_execution_projection_cursor.py -q` -> 2 passed（无 PG 环境变量）
  - `POSTGRES_CONNECTION_STRING=postgresql://trader:trader_pwd@127.0.0.1:5432/trading python -m pytest trader/tests/test_execution_projection_cursor.py -q` -> 2 passed（本地 PG 可用时同样通过）
  - 5 个历史测试文件 + projection cursor：`test_binance_vision_archive.py test_ohlcv_archive_domain.py test_history_data_ingestion.py test_backtest_dataset_resolution.py test_api_data_history.py test_execution_projection_cursor.py` -> 110 passed（0 failed）
  - `mypy trader/` -> 40 errors（与合并基线持平，未新增）
  - `black --check --line-length 100 trader/` / `isort --check-only --profile black trader/` -> passed
- 风险/遗留:
  - 归档管线仅支持现货 `1m`、按月、BTCUSDT/ETHUSDT；跨月单一回测区间与 `1h` 需要扩展 `ARCHIVE_SUPPORTED_INTERVAL` 与数据集合并逻辑，本次未做。
  - `_event_replay_result_to_simulation` 存在既有缺陷：`max_drawdown_pct = max_drawdown(货币) × 100`（单位错误）、权益曲线时间戳按 bar 下标而非订单时间对齐、`sharpe/volatility/var_95` 恒为 0、`trades` 恒为空、`win_rate` 实为订单通过率。本次仅记录，未修复（超出范围）。
  - `VectorBTAdapterWithRisk` 将 `annualized_return/volatility/var_95` 硬编码为 0.0，需要后续补齐。
  - 为跑通默认 vectorbt 引擎，在 **worktree 本地 `.venv`** 安装了 `vectorbt 0.28.5` 并把 `plotly` 固定到 5.24.1（vectorbt 0.28.5 不兼容 plotly 7.x 的 `scattermapbox` 移除）、`pandas` 3.0.1 → 2.3.3。主仓 venv 与全局环境未改动。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`

### 2026-10-31 - 复核补轮：归档路径迁出临时 worktree + 存储口径澄清

- 背景: 上一轮把数据集摄取进本地库后，`history_datasets.archive_path` 记录的是 Paseo worktree 内的
  `...\worktrees\0hgwfib0\history-data-and-test-isolation\data\market\...`。worktree 一旦被 archive/清理，
  这条证据路径就失效，数据集的 provenance 与「可复核性」不成立。
- 事实澄清（上一轮表述需要更精确）:
  - **K 线本体在 PG**：`feature_values`（`feature_name='ohlcv'`）共 262,080 行，分属 6 个 `feature_version`；
    回测取数走 `HistoryDatasetOHLCVDataProvider → FeatureStoreOHLCVDataProvider → FeatureStore.read_feature_range`，
    读的就是这张表。因此「行情只在磁盘 zip 里」并不成立。
  - **元数据在 PG**：`history_datasets` 6 条 + `history_ingest_jobs` 6 条（SUCCEEDED）。
  - **原始归档在磁盘**：zip/CHECKSUM 是导入的来源证据，`archive_path` 只用于 provenance，**不参与回测取数**。
  - 准确口径：PG 存「K 线行 + 数据集/任务元数据」，磁盘存「原始归档证据」，三层缺一不可、职责不同。
- 改动:
  - 把 6 个 `.zip` 与 6 个 `.zip.CHECKSUM` 复制到稳定路径
    `D:\Code of Python\quant_trading_system\data\market\binance\spot\raw\klines\BTCUSDT\1m\`
    （已被 `.gitignore` 的 `data/market/` 覆盖，未入库）。
  - 逐文件校验：复制前后 SHA-256 全部一致；更新后每条 `history_datasets.archive_path` 指向稳定路径，
    其文件 SHA-256 与 DB 的 `archive_sha256` 逐条比对全部 OK。
  - `UPDATE history_datasets SET archive_path = replace(...)`：只匹配 worktree 前缀，`UPDATE 6`；
    复核 `strpos(archive_path, '.paseo\worktrees') > 0` 的记录数为 0。
  - 注意：PostgreSQL `LIKE` 默认把 `\` 当转义符，`LIKE 'C:\Users\...'` 会匹配失败（首次执行 `UPDATE 0`），
    改用 `strpos(...) = 1` 做前缀判断。
- 验证:
  - worktree 的 `data/market` 整目录改名为 `data/market.disabled` 后重跑
    `POST /v1/backtests`（`dataset_id=hds_ce20e8094b1f4de4`，`risk_mode=risk_adjusted`）→ COMPLETED：
    total_return −72.999%，sharpe −52.5744，max_drawdown 73.1166%，833 笔，
    `data_provenance.archive_path` = `D:\Code of Python\quant_trading_system\data\market\...\BTCUSDT-1m-2024-01-v1.zip`。
    与 worktree 在位时逐项一致；随后恢复目录。
- 风险/遗留:
  - `.env.postgres` 虽已 `git rm --cached`，内容仍存在于 git 历史中；其中的本地开发口令建议轮换（本次不改写历史）。
  - 归档契约仍只支持现货 `1m` + 按月 + BTCUSDT/ETHUSDT。
- 关联文档: `PROJECT_STATUS.md`、`docs/EXPERIENCE_SUMMARY.md`
### 2026-10-31 - 24h 观察窗口中断复核：成交重放假冲突修复与观察门禁

- 背景: 复核 10-30 22:17 启动的第二次 24h 沙箱观察窗口。实际只跑到 10-31 13:48（15.5h），
  账户进入永久 `BLOCKED` 后观察进程与 runtime 一起停止；`active_reconnect` marker 从未写入。
- 根因（已用真实服务代码复现）:
  1. 成交未入账时以 `dict(execution.content, applied=False)` 落库，把本地入账标记写进了成交内容；
     再次投递同一笔成交时 `_canonical(existing) != _canonical(execution.content)` 因多一个
     `applied` 键而误判 `EXECUTION_KEY_CONFLICT`，且该理由属于持久差异，账户无法自愈。
  2. 私有流可能先于本地订单聚合送达成交；这类成交只被记为未入账，后续对账遇到已存在记录直接
     `continue`，订单被领养后也不会补记，形成永久 `UNBOOKED_EXECUTIONS`。
  3. 10-31 14:12 在 runtime 持租约运行时执行了开发库 `--drop` 重建：账户订单/账本被清空，
     runtime 把 24h 内的历史成交当作新事实重放，恰好触发上面的误判。
- 改动:
  - `trader/trading/service.py`: 成交身份比较剔除 `applied`（`_execution_identity`）；
    `record_execution` 与对账快照都支持订单已知后补记未入账成交（含超出交易所回看窗口的本地记录）；
    `UNKNOWN_EXECUTION` 改为按实际未入账成交重建；只由本地标记造成的历史假冲突在下次对账时清除；
    已被期初余额吸收的补记成交追加冲抵分录，避免重复计数；
    真正内容不同的同 `exec_id` 成交、超量成交仍阻断，`EXECUTION_QUANTITY_CONFLICT` 不再被对账丢弃。
  - `scripts/summarize_observation.py`: 重启证据接受 `runtime_restart` 或 `runtime_restart_start` +
    `runtime_restart_end` 成对记录；只有 start 不算完成。
  - `scripts/bootstrap_dev_schema.py`: `--drop` 前检查未过期 runtime 租约，存在即拒绝执行。
  - 文档: `docs/INTERFACE_CONTRACTS.md` 成交重放约定、`docs/UNIFIED_TRADING_RUNBOOK.md`
    观察窗口与重启/重建注意事项、`docs/UNIFIED_TRADING_ACCEPTANCE.md` 更正 24h 窗口实际状态。
- 验证:
  - 新增 `trader/tests/test_execution_recovery.py` 9 项：先红后绿，覆盖快照领养后补记、重复投递、幂等、
    期初余额不重复计数、补记返回值、真实内容冲突、超量冲突、多笔中仍有未知成交时保持阻断、历史假冲突清除。
  - 新增 `trader/tests/test_bootstrap_dev_schema.py` 3 项；`test_observation_summary.py` 新增 2 项。
  - 交易相关回归 17 个文件 + P0 五件套全部通过；`black --check` / `isort --check-only` 对 `trader/` 通过。
  - `mypy trader/` 仍为既有基线错误（75 errors / 15 files），本次新增文件无新增错误。
  - 用 `--min-hours 24` 重跑既有窗口：`WINDOW_SHORTER_THAN_MIN`、`NOT_READY_AT_END`、
    `MISSING_MARKER:active_reconnect`；重启 marker 现已按成对记录识别。
- 风险/遗留:
  - 修复不等于验收：必须停掉 runtime、确认账户恢复后重新开始满 24h 窗口，并在重连当下写入
    `active_reconnect` marker；`artifacts/` 不入库，观察证据需另行归档。
  - 重启前的历史假冲突会在下次对账自动清除；`EXECUTION_KEY_CONFLICT` 的真实内容冲突仍需人工
    `POST /v1/trading/resolve/{code}`。
- 关联文档: `docs/INTERFACE_CONTRACTS.md`、`docs/UNIFIED_TRADING_RUNBOOK.md`、
  `docs/UNIFIED_TRADING_ACCEPTANCE.md`
### 2026-11-01 - 私有流周期对齐耗时优化（只读并发，不改契约）

- 背景: 24h 窗口重跑时就绪率只有约 37%。`_reconcile_loop` 每个周期调用
  `PrivateTradingSession.align()`，对齐包含两次完整快照与两遍完整覆盖回填；所有
  symbol 串行抓取，单次对齐约 25s，而快照 60s 即过期，可用性被结构性压缩。
- 决策: 只做只读 HTTP 调用的并发化，不改 `pause_alignment`、两遍回填、无证明不就绪等契约语义。
- 改动:
  - `BinanceSpotSnapshotProvider.build`: 账户/挂单、最终一致性复核、按 symbol 的
    订单与成交抓取、symbol 资产元数据均改为并发；装配仍按 symbol 排序。
  - `BinanceSpotCoverageProver`: 两遍回填内部按 symbol 并发，symbol 内订单与成交并发；
    结果仍排序后比较，保持两遍一致性判定不变。
- 验证:
  - 新增并发行为红测：`test_backfill_fetches_symbols_concurrently`、
    `test_snapshot_fetches_symbols_concurrently`（先红后绿，用 inflight 计数断言）。
  - 相关 9 个测试文件 + P0 五件套通过；`black` / `isort` 对 `trader/` 通过。
  - 本地实测两次快照 12.8s → 5.9s（首个快照含 exchangeInfo 缓存预热）。
  - `mypy` 对该两个 adapter 仍为既有 1 处基线错误，未新增。
- 风险/遗留: 就绪率理论上限仍受 60s 快照过期约束；若窗口仍不达标，再单独讨论
  过期阈值或后台证明方案，不在本次夹带。
- 关联文档: `docs/UNIFIED_TRADING_ACCEPTANCE.md`（24h 窗口仍未关闭）
### 2026-11-01 - 观察窗口的订单在途/外部订单阻断修正

- 背景: 第 7~9 次窗口重跑中，每次下单后仍会出现一次 `UNKNOWN_ORDER`。抓取真实证据后确认两个独立来源：
  1. 私有流在本地订单事务提交前送达本系统命名空间的订单观测；
  2. 共享 demo 账户上的外部订单（实测 `Mz6l1bM0SVLuatn07FsAAG`，状态 `CANCELLED`）实时上报。
- 改动:
  - `TradingService` 增加 `order_prefix`（默认 `qts-`）：`observe()` 对本前缀的未知订单不再写持久阻断，
    由 REST 证据领养后恢复；外部订单的 `CANCELLED/EXPIRED/REJECTED` 终态不构成实时风险，不写阻断；
    `OPEN/PARTIALLY_FILLED/FILLED` 外部订单与外部成交仍分别经 `UNKNOWN_ORDER`/`UNKNOWN_EXECUTION` 阻断。
  - `UNKNOWN_ORDER` 证据补充 `status` 与 `observed_at_ms`，便于区分实时风险与历史回放。
  - `BinanceSpotSnapshotProvider`: 领养证据同时来自 `get_open_orders()`（历史接口可能尚未返回刚下的挂单）
    与订单历史，并按 `cl_ord_id` 去重；本系统在途挂单因此可被领养。
  - `scripts/testnet_e2e.py`: 下单后轮询命令回执等待 `CONFIRMED`，并在开始时等待就绪采样。
- 验证:
  - 新增先红后绿测试：在途本系统订单不阻断、外部终态订单不阻断、外部未终态订单仍阻断、
    未知订单证据含状态/时间、开放挂单在历史缺失时仍可领养。
  - 交易相关 12 个测试文件 + P0 五件套通过；`black` / `isort` 对 `trader/` 通过。
  - 第 10 次窗口早期门禁（`--min-hours 0.1`）首次 `blockers=[]`：无未解决差异、无未知命令、
    无账务异常；观察进程改为 25h 时长以保证采样跨度越过 24h。
- 风险/遗留: 24h 最终门禁尚未到期；共享 demo 账户上的外部活动仍可能带来真实阻断
  （外部成交按设计阻断），需要在窗口结束时以 24h 门禁复核。
### 2026-11-02 - 24h 观察窗口通过 + 代理故障转移隔离

- 窗口结果: `artifacts/observation_window10.jsonl`（2026-11-01 02:01 → 11-02 03:11，25.18h，1510 个采样）
  通过 `summarize_observation.py --min-hours 24` 门禁：`ok=true`、`blockers=[]`、`parse_errors=0`、
  `unresolved_counts={}`、未知命令/未补齐成交/账务异常均为 0、最大采样间隔 60.6s、`final_ready=true`，
  `active_reconnect` 与 `runtime_restart_start/end` 标记齐全。
- 发现的问题: 窗口内有 3 段外部中断（03:26~03:43、10:52~11:04、14:04~14:11，最长 18 分钟），
  `RECONCILIATION_UNAVAILABLE` + `PRIVATE_STREAM_COVERAGE_UNPROVEN` 使账户 fail-closed 并自动恢复。
  日志显示中断期间 REST 侧 303 次连接被拒到 `127.0.0.1:10808`（`.env` 配置的备用代理，进程未运行），
  另有 250 次直连 `demo-api.binance.com:443`（本网络直连必然失败）；主代理 7890 进程全程健康。
- 根因: 故障转移控制器只按 30s 冷却切换，冷却结束后必然重新选中同一个连不上的备用代理；
  且任何请求异常（含目标侧失败）都记为该代理失败。
- 改动:
  - `trader/adapters/binance/proxy_failover.py`: 新增 `hard` 失败语义与隔离期
    （`BINANCE_PROXY_QUARANTINE_SECONDS`，默认 300s）。代理本身不可达时再次失败即进入隔离，
    `select_proxy` 跳过隔离中的代理；全部代理都被隔离时仍返回代理，绝不静默改为直连。
    `get_state` 暴露隔离状态。
  - 新增 `is_proxy_failure(exc, proxy)`：区分“代理不可达”（`ClientProxyConnectionError`、
      本地代理连接被拒）与“目标不可达”（目标侧 `ClientConnectorError`），后者不再连累健康代理。
  - `binance_spot_demo_broker.py` 与 `private_stream.py` 按该分类上报硬失败。
  - `.env.example`: 补充备用代理与隔离期配置说明。
- 验证:
  - 新增先红后绿测试：备用代理反复拒绝连接后被隔离且不再被选中；全部隔离时仍返回代理；
    软失败不隔离；代理级与目标级失败分类。
  - Binance 适配相关 11 个测试文件 + P0 五件套通过；`black` / `isort` 对 `trader/` 通过；
    `mypy` 对改动模块无错误。
- 风险/遗留: 就绪率约 0.62，周期性完整对齐按契约仍会短暂收回就绪；外部中断时长取决于本地代理稳定性。
  `.env` 中的 `BINANCE_BACKUP_PROXY_URL=127.0.0.1:10808` 当前无进程监听，建议运维侧停用该备用项。

### 2026-11-02 - 领养订单重建资金预约（Codex review P1）

- 发现的问题: PR #121 上的 Codex 自动审查指出，`_adopt_venue_order` 只重建订单聚合、不重建 `state.holds`。
  `available_balance` 只扣本地 hold，而快照余额是交易所总量（含 locked），于是被挂单占住的资金在本地回到可用；
  `SpotRiskEngine._check_exposure` 也跳过无 hold 的开放买单，敞口限额同时漏算。REST 返回本系统命名空间内、
  本地已丢失的开放订单时触发，可导致超买。
- 根因: 当初为避免重复冻结而没有建 hold，但余额口径本就是总量，本地 hold 是唯一占用凭证；另 `adoptable()`
  取 `average_price` 作参考价，未成交订单该值为 0，即使建 hold 也会算成 0。
- 改动:
  - `trader/trading/service.py`: 新增 `_restore_order_holds`，在快照应用后为每个缺 hold 的活动订单按剩余量重建：
    买单 quote `remaining × price × (1 + fee_rate)`，卖单 base `remaining`；每笔真实成交仍由 `release_hold` 递减。
    重建后调用 `book_ledger.mirror_account_holds` 同步 `UNALLOCATED`，使 account 层与分账本层报告同一占用。
    参考价不可用时写 `ORDER_HOLD_UNRECONSTRUCTED` 阻断新增风险（不 fail-open），订单终态或剩余归零后自动消除。
  - `trader/core/application/ports/__init__.py`: `BrokerOrder` 新增 `limit_price`（默认 0，向后兼容），
    区分交易所限价与成交均价。
  - `binance_spot_demo_broker.py` 解析响应 `price`；`spot_execution_adapter.py` 优先用限价、
    无可靠限价时回退成交均价；`testing/fake_broker.py` 同步。
  - 契约补 `docs/INTERFACE_CONTRACTS.md` 三条（预约重建口径、参考价来源、阻断与消除条件）。
- 验证: 先禁用修复运行，4 个新增测试按预期失败；恢复后 `test_venue_order_adoption.py` 13 项通过。
  已重放到 `feat/foundation-refactor`（Phase 6 完成态 `b4f37a1`）：分账本、服务与阶段 2 安全测试
  79 项通过，P0 五件套加适配器 8 个文件 138 项通过。未运行 Postgres 集成测试（本机无 PG 实例）。
- 风险/遗留: adopt 订单没有 book 归属，Phase 2 的 `BOOK_ATTRIBUTION_UNKNOWN` 会先整户阻断，
  直到运维显式归属；两层保护叠加，本修复保证归属完成后预约仍然存在。

## 2026-11-04 阶段 6：单栈收敛与持续沙箱（进行中）

- 删除旧 HTTP 进程与旧执行栈：`trader/api/main.py`、旧 OMS/ExecutionBudget/OrderService、
  `strategy_runner`/`oms_callback`/`account_state`/`account_stream_bridge`、旧 monitor/
  reconciler/killswitch/broker/event/portfolio 服务，以及依赖旧 Runner 的 backtest/
  candidate/deployment 写路径。所有删除前均复制到
  `artifacts/foundation/phase6/deletion-backup/`；Git 基线 `c6fe450` 仍是权威恢复点。
- `create_trading_app()` 成为唯一 HTTP 装配：认证、统一交易命令/查询、研究、历史、
  data catalog、performance 读取、portfolio research、audit、chat、risk 配置/审计都在
  Control 进程；新增 `trader/api/routes/control_views.py` 用统一账户聚合提供原只读/
  安全视图。旧策略生命周期写入口返回 410 `LEGACY_STRATEGY_LIFECYCLE_RETIRED`，
  reconciler 手动触发返回 503 `RECONCILIATION_IS_EXECUTION_OWNED`，replay 返回 410。
- `/v1/trading/metrics` 增加 execution/ledger/event 计数与身份摘要、按命令发送结果、
  重复发送命令列表、私有 WS 覆盖证明摘要与当前策略/预热状态；观察脚本改为密码文件 +
  逐样本 JSONL（墙钟/单调时间、健康 reasons、unresolved、覆盖、转换 marker）。
- 新增 `scripts/sandbox_supervisor.py`：任务自有 Compose 项目、动态空闲端口、持续
  off-host 备份+恢复 DR 证据、执行前首次 DR 门禁、资金显式划拨、窗口判定与
  `window_aborted` 语义。
- 修复 Demo 真实账户中的 `EXPIRED_IN_MATCH` 终态映射：恢复回填不再因未知终态崩溃。
- 验证（工程师侧）：全量 `trader/tests` 3286 passed / 57 skipped（未带 PG DSN 时仅
  phase3/4/5 PG 用例按设计要求 DSN）；带 DSN 的 CI PostgreSQL 清单 106 passed、0 skipped；
  P0 99 passed；前端 typecheck/tests(156)/build 通过。
- 待完成：独立测试员与全新只读审核；随后在冻结源码上运行真实 >=24h Demo 沙箱窗口。

## 2026-11-16 Release 扫描门禁修复（Release 43727736396）

- 诊断:
  - Release 43727736396 的 Trivy 步骤 exit 1，PR 未上传 SARIF，实际 findings 在日志里不可见。
  - 用同版 Trivy 0.70.0 复现父代理构建的 `qts-runtime:preview-b638de29c034`：52 个 finding
    （debian 5 + python-pkg 47），0 个 secret finding，不是工具故障。
  - HIGH：`apt`/`libapt-pkg7.0` 3.0.3→3.0.4（CVE-2026-109518）、`zlib1g`→deb13u1
    （CVE-2026-85091、CVE-2026-76844）、`aiohttp` 3.11.16→3.14.5（CVE-2025-69223、
    CVE-2026-111064、CVE-2026-111066、CVE-2026-123817、CVE-2026-69244）。
  - MEDIUM（同样可修复、同样会触发门禁）：`pip` 25.0.1（CVE-2025-8869、CVE-2026-13346、
    CVE-2026-3219、CVE-2026-6357、CVE-2026-8643）与 `aiohttp` 中危项。
  - 门禁语义澄清：trivy-action v0.36.0 在 SARIF 模式下丢弃 severity 输入
    （其 entrypoint.sh 中 `unset TRIVY_SEVERITY`），实际门禁对所有可修复严重度生效，
    比文档写的 CRITICAL,HIGH 更严。本次不削弱该行为（保持更严），而是把可修复项全部修掉。
- 改动:
  - `Dockerfile`：基础镜像 `python:3.12-slim` 换到 2026-11-16 digest
    `sha256:5e2bdb1b…`（apt 3.0.4）；新增 `zlib1g` 定向升级（`--only-upgrade`，基础镜像
    快照 2026-11-04 早于 trixie-security 的 deb13u1）；构建期 pip 固定 26.3，安装完成后
    卸载 pip，运行时镜像不再携带包管理器（pip 26.x 自带 `pip/_vendor/bom.cdx.json`，
    Trivy 会把其中的 setuptools 70.3.0 当作已安装包并报 CVE-2025-47273 HIGH）。
  - 依赖锁：`aiohttp` 3.11.16→3.14.5（runtime / CI / Windows CI 三份 uv 哈希锁 +
    requirements + pyproject 同步）；其余依赖的版本与哈希逐项比对无变化。
  - `.github/workflows/release-build.yml`：门禁步骤加 `id: scan-gate`；失败时用
    `scripts/summarize_trivy_sarif.py` 打印 SARIF 明细；新增 `always()` 上传 SARIF+SBOM 的
    `release-scan-evidence` artifact；门禁参数（severity / exit-code / ignore-unfixed）未变，
    未引入任何 ignore 文件。
  - 新增 `scripts/summarize_trivy_sarif.py` 与 `trader/tests/test_cicd_scan_gate_diagnostics.py`
    （已登记进 `ci/test_manifest.json` offline 组）。
- 验证:
  - 同版 Trivy 0.70.0 复扫修复后镜像：两种严重度口径均为 0 finding、0 secret，
    门禁等价退出码 0（`trivy-final-all.json` / `trivy-final-ch.json`）。
  - 镜像内版本核对：apt 3.0.4、zlib1g deb13u1、aiohttp 3.14.5、pip 已移除、python 3.12.16。
  - 隔离 venv 按 Windows CI 哈希锁安装 aiohttp 3.14.5：P0 99 项、定向 161 项
    （aiohttp 适配与既有 CI 断言）全绿；black / isort 通过；release-build.yml YAML 可解析。
  - 原始证据：`artifacts/branch-preview-20261112/engineer-scan-20261115/`。
- 风险/遗留:
  - `zlib1g` 定向升级依赖当前 trixie-security 仓库内容（基础镜像快照早于该安全更新）；
    构建后扫描仍是最终把关。
  - 运行时镜像不再含 pip：任何依赖变更都必须重建镜像。
  - Trivy 仍为 0.70.0（action 默认），官方已有 0.76.2；本次不做工具升级（避免连带语义
    变化），建议单独评审后再升。
  - 未执行：GitHub Actions 端到端验证（需父代理推送后由 CI 跑 Release）、offline 组全量
    本地运行、Postgres 组。

## 2026-11-16 Release 扫描门禁修复：父代理核验发现的两个阻断

- 阻断 1（诊断步骤在真正失败时被跳过）:
  - 原条件 `if: steps.scan-gate.outcome == 'failure'` 缺少显式状态函数。GitHub Actions 对
    未写状态函数的 step 级 `if` 注入隐含 `success()`，门禁失败后 job 状态为 failure，
    该步骤会被跳过——恰好在最需要打印明细时失效。
  - 改为 `if: failure() && steps.scan-gate.outcome == 'failure'`（官方文档
    “failure() with conditions”）。
  - 测试改为建模 Actions 状态函数语义（`always()/failure()/success()/cancelled()` 与隐含
    `success()`），不再把某一条字面表达式当成契约；同时保留“门禁通过时不打印”的反向断言。
- 阻断 2（摘要脚本对损坏报告不 fail-closed）:
  - 原实现对 `{}`、`{"runs": null}`、`{"runs":[{}]}` 打印 “No findings” 并 exit 0；对
    `{"runs":[{"results":"invalid"}]}` 抛 AttributeError 并 exit 1（冒充 finding）。
  - 现在校验最小 Trivy SARIF 结构（顶层对象、`runs` 数组、每个 run 的 `results` 数组、
    记录为对象；可选字段类型错误也报错），任何读取/解码/结构错误一律 exit 2 且不打印
    traceback；`{"runs":[{"results":[]}]}` 仍是 exit 0。
- 未执行: GitHub Actions 端到端验证（仍需父代理提交后由 CI 跑）；摘要脚本的
  `--fail-on` 默认值仍为 HIGH，与门禁实际口径的差异属于非阻断观察项，不在此轮修改。

## 2026-11-22 真实只读管理工作台基础实现（进行中）

- 新增六域导航与只读页面：运行总览、策略、交易与资产、数据管理、研究与回测、风险控制；
  旧可工作路由保留到后续迁移阶段，退休策略生命周期按钮和深链接暗调用已移除。
- 新增认证只读端点 `GET /v1/console/runtime-facts`，只读取 Execution 已发布的租约保护状态；
  Execution 发布策略/风险安全摘要但不回传原始配置、环境或凭据。
- 基础验证：后端相关 API/runtime 与 worker assembly 通过；前端 typecheck、定向 Vitest、
  全量 Vitest 与 build 通过；Ruff check/format 通过。前端 `test:coverage` 因本地缺少
  `@vitest/coverage-v8` 未能运行，不作为通过证据。
- 因未修改订单 CAS、成交去重、租约续期或账本持久化行为，本阶段未新增隔离 PostgreSQL 行为测试；
  已运行根指令 P0 回归。

## 2026-11-23 父级核验后的限定修复

- 运行事实契约改为“有效租约独立校验”：Control 只读 lease reader 比对 owner/token，不使用
  renew 作为查询；未来观察、超时观察、租约缺失/失效/切换均为 unknown/stale。
- 部署用途和执行环境只从 Execution 已发布事实读取；Control 的 release/BINANCE_ENV 不再
  冒充执行环境，缺证据为 UNKNOWN。
- 策略配置摘要改在 worker 装配边界捕获规范化配置与源码身份，不再哈希 plugin 可变对象；
  无法证明时保持 unknown。
- 资产页分离本地账本、外部冻结、交易所余额观察与未解释差异；新增 Zod 边界校验和刷新失败提示。
- 按现有 lockfile 恢复已声明的 `@vitest/coverage-v8`，未改 package/lockfile/门槛；最终
  typecheck、lint、coverage 与 build 证据写入阶段 artifacts。
- 根开发日志继续作为唯一历史文件；先前误建的 `docs/DEVELOPMENT_LOG.md` 已并入此处并删除。


## 2026-11-29 数据—研究闭环：身份与采集边界起步

- 历史导入 `POST /v1/data/history/jobs` 不再信任 payload 的 `requested_by`；审计身份统一取
  `SessionMiddleware` 写入的 `request.state.actor`，旧字段仅为兼容并忽略。未认证 401、
  CSRF 失败 403 在 route 之前短路，不调用提交服务，因此没有任务/数据集副作用。
- 采集表单明确只提交 Binance Vision / Spot / 1m，并在本地按 UTC 拒绝当前月和未来月；
  不开放后端不支持的市场、周期或币对。前端不再发送伪造身份字段。
- 契约文档同步说明 actor 来源、401/403 无副作用与旧字段兼容语义；测试清单未新增文件，
  `verify_test_manifest` 通过。
- Research Data 页面支持 `dataset_id` / `run_id` 深链接恢复、目录选择、任务到研究版本的
  真实 ID 跳转；Research Backtests 页面从 `dataset_id` 恢复选择，报告增加冻结输入区块。
  一级 `数据管理` / `研究与回测` 入口接入同一目录、选择与深链接状态；运行详情 404/网络错误
  显示为错误态而非“未选择”，运行失败可显式重试且冻结输入不变。
- 当前仅完成第一批 TDD 红绿；完整数据—研究旅程、独立测试与 fresh reviewer 尚未开始。
- 当前验证：Ruff check/format 3 个受影响 Python 文件通过；前端 typecheck 与 lint（0 errors /
  7 既有 warnings）通过；58 个定向前端测试、18 个历史 API 测试通过。


## 2026-11-29 数据—研究闭环：独立测试 F1/F2 修复

- 测试员先冻结 DATA-01..DATA-10 反例，再独立复算候选 19 文件 digest；首轮结论 FAIL：
  DATA-RESEARCH-F1（`/research` 运行详情错误被显示为“未选择”）与 DATA-RESEARCH-F2
  （双击“下载”产生重复写意图）。其他要求通过；隔离 PG 因无新持久化行为标注为不适用。
- F1 修复：`ConsoleResearch` 与 `/research/backtests` 一样区分未选择/加载中/详情失败/缓存过期；
  404、网络与契约错误不再回落成空选择。
- F2 修复：`HistoryDataPanel` 以稳定意图键（月份+币对集合）+短时间窗口和显式提交锁阻止
  快速重复点击，在 mutation 状态渲染前也只产生一组写意图。
- 修复后候选清单 `candidate-manifest-round2.json`，最终 digest 以最终冻结清单为准（artifacts/quant-console/20261128/phase-data-research/candidate-manifest-*.json）；已交同一测试员
  做限定复验，保留原 finding_id 和 attempt 历史。



## 2026-11-29 数据—研究闭环：fresh reviewer 首轮修复

- fresh reviewer 首轮 NOT PASS：R-01 历史数据集发布状态未独立展示；R-02 列表截断未标注；
  R-03 ConsoleResearch 运行错误分型缺永久回归测试；R-04 证据叙述与最终字节不一致；
  R-05 round2 报告缺作者/执行者/分析者；R-06 接口契约表漏 research_dataset_id。
- 已补任务/数据集列表上限标注、数据集 status 列、ConsoleResearch 404/网络/无选择永久测试；
  契约表补齐 `research_dataset_id`；round2 报告修正文件变化数并补归因；开发日志不再写会
  自指失效的具体 digest，改为指向最终冻结清单。所有 finding 保留 attempt 1 待复验。


## 2026-11-29 父级最终复核 round1 退回

- 父级 NOT_ACCEPTED，稳定 finding DATA-PARENT-01..04：最终源清单漏掉 useHistoryData.ts 且混入
  artifacts 证据；数据版本双状态可能提交错误版本；未知写结果被误报失败并可解锁重复写；最终
  全量 coverage/build、ledger 终态与 reviewer 报告落盘未闭合。
- 父级发现不计作一次独立修复复验；保留既有 finding 与 attempt。新父项从 attempt 1 开始。
- 已生成父轮基线完整源清单 parent-round1-baseline-source-manifest.json（20 文件），并创建
  独立测试员先复现 P2/P3 与证据缺口，工程师随后按 v3 单写者限定修复。


## 2026-11-29 父级 round1 退回后的限定修复

- 完成 DATA-PARENT-02：目录选择、表单下拉与 URL query 统一为单一选择来源；下拉选择立即回写
  Router，刷新恢复一致，提交请求 dataset_ids 与用户选择一致。
- 完成 DATA-PARENT-03：写操作 hook 返回 confirmed/failed/unknown 三类结果；网络响应丢失显示
  “结果未知（未确认）”与查询恢复入口，不自动重复写；覆盖 history create/retry 和 research
  submit/retry，双币对部分成功分别展示已确认/未知。
- 独立测试员父轮反例 7/7 已转正；最终全量 coverage 31 文件/229 测试通过，build 通过。
- 源清单与证据清单分离：final-source-manifest.json 仅含 22 个真实源/文档差异，
  final-evidence-manifest.json 单列 20 份证据（handoff 为避免自指不纳入 evidence digest）；排除 tsbuildinfo、父状态与 artifacts 源码混入。
- reviewer 二轮完整报告与短复验已落盘；ledger 保留所有 attempt 并更新 R-01..R-06 真实终态。

## 2026-11-29 父级 round1 测试员复验后再修

- 测试员限定复验确认 P2/P3 与 coverage/build 通过，但发现 P1/P4 证据未闭合，以及 history retry
  的 WriteOutcome 未被消费。已修 handleRetry，unknown 时显示查询恢复并 refetch；临时反例转为
  `parentRound1HistoryRetry.independent.test.tsx` 永久回归。
- 最终源清单纳入 3 个 parentRound1 永久反例，证据清单单列复验报告与最终 coverage/build 日志；
  phase-final-handoff 与 ledger 已按最终字节重做并收口。

## 2026-11-30 父级 round2 限定修复

- DATA-PARENT-03 attempt 2：HTTP_504 明确归为结果未知，不因 HTTP 前缀误判为确定失败；
  四个写入口（history create/retry、research create/retry）一致处理。
- 双币对批次保留每项 confirmed/unknown/failed 事实：后续 ETH 明确拒绝不再清空 BTC 的已确认或
  未知提示，且不引导整批重复提交。父级 6 个反例已转为永久测试。
- DATA-PARENT-04 attempt 2：不再在审核后追加受审源段落；本轮先完成所有源码/开发日志，再冻结
  源清单，测试与 fresh reviewer 绑定同一源摘要；证据增量另列，不改写旧报告摘要。

## 2026-11-30 父级 round3 根因修复

- DATA-PARENT-03 attempt 3：写入错误分类改为默认 unknown 的共用纯分类器；只有契约已核验且
  在写副作用前返回的 HTTP_400/401/403/404/409/422 判 failed。HTTP_500/502/503/504、429、
  网络错误、非 APIError、格式异常和未知码均保留 unknown。
- history/research 四个写入 hook 共用同一分类器；父级 16 例与白名单/未知码契约矩阵已转永久测试。
- 本轮先定稿源码与开发日志，再冻结源清单；测试员与 fresh reviewer 均绑定同一源摘要。

## 2026-12-01 风险—命令闭环阶段实现

- 后端新增 `GET /v1/commands` 账户隔离列表与增强详情投影：只读取既有 durable `commands`、
  `control.requests` 与 `events`；时间/原因/actor/父子关联来自持久事实，缺失时间为 null，
  不新增表或事件总线。列表 `limit 1..200`、`offset`、`has_more`，已知时间倒序、同时间按
  command_id 升序；`CANCEL_ALL` 投影 children 的逐子状态。
- `POST /v1/trading/control` 增加持久 `reason` 输入（BLOCK/RESUME）；RESOLVE 仍只接受真实
  code 与结构化 evidence。认证、CSRF、租约、策略准入不变。
- 前端风险页新增命令工作台：BLOCK/RESUME/CANCEL_ALL/RECONNECT 确认框写清实际效果，
  stable command_id、防双击、无自动写重试；未知响应保留原 ID 并禁止新意图，查询同一命令。
  命令受理状态与订单/风险效果分列，CANCEL_ALL 逐子显示 partial/unknown；RESOLVE 只列风险事实
  中真实可人工解除的 code，BALANCE_MISMATCH 提交精确差异证据，不提供任意 JSON 解锁。
- 命令详情写入 URL `?command_id=`，刷新/重登可从账户列表恢复；404、网络错误、DTO 错误与
  无数据分别显示。Execution facts 不可用时仍可使用 Control health 的 account 发起 BLOCK/撤单。
- 查看/契约/架构文档同步：`GET /v1/commands`、投影字段、原因/时间/父子语义，以及
  “命令状态不等于效果事实”的前端边界。
- 验证：前端 typecheck、lint（0 errors/7 existing warnings）、coverage 35 files/278 tests、
  build 均通过；后端风险/命令/共享交易相关 173 tests、P0 99 tests、Ruff check/format 通过。
  无新增持久化行为，隔离 PG 标 N/A；真实浏览器/服务器预览/Demo/Live 与真实账户操作未执行。


## 2026-12-06 预览换版双实例残留根因与防复发门禁

- 背景：用户在 `my-server` 上发现 `qts-branch-preview`（11-12，commit 8f1d76ab）与
  `qts-preview-b638de2`（11-15，commit b638de29）两套 QTS preview 同时 healthy 运行
  两周，要求查清为什么部署新实例时旧实例没被删除并防止复发。
- 根因（证据来自服务器部署目录与脚本）：两次部署是彼此独立的一次性任务，各自用
  独立 Compose project、目录、端口（18080/18085 与 18081/18086）和独立数据卷；
  11-15 的 `server_preview.py` 在 prepare 时记录 `existing-before.json`，在 verify 时
  断言 `existing_changes` 为空，即把"既有容器完全不变"作为验收条件，结构上不可能
  停止旧实例。`deploy/compose.preview.yml` 与 `BRANCH_PREVIEW_RUNBOOK.md` 只规定
  单一预览 project 的启动/停止，没有"换版前先退休旧实例"的步骤。11-14 的
  `qts-preview-2f5a3d5` 因 build reset 未生效被 `BLOCKED_BEFORE_START`，未启动，
  与本次残留无关。
- 决策：同一主机同一时刻只允许一个 running 的预览 project；换版前先 `stop` 旧实例
  （保留卷，禁止 `down -v`），再运行 fail-closed 独占门禁，门禁失败不得 `up`。
- 改动：
  - 新增 `scripts/preview_supersede.py`：识别 `qts-preview*`/`qts-branch-preview*`
    Compose project，报告 `STALE_PREVIEW_PROJECT` 与 `PREVIEW_PROJECT_UNKNOWN`；
    Hermes/server-egress 等非预览 project 与无标签 sidecar 不在范围内。
  - 新增 `trader/tests/test_cicd_preview_supersede.py`（12 项，含 docker ps 的
    "Up 3 weeks (healthy)" 状态文本回归），登记到 `ci/test_manifest.json` 的 offline 组。
  - `docs/BRANCH_PREVIEW_RUNBOOK.md` 新增 6.1 节与相关文件表条目。
- 验证：
  - TDD 红灯：`ModuleNotFoundError: scripts.preview_supersede` 先失败，再实现至绿。
  - `python -m pytest -q trader/tests/test_cicd_preview_supersede.py` -> 12 passed。
  - `python -m pytest -q trader/tests/test_cicd_preview_env.py trader/tests/test_cicd_preview_stack_gate.py trader/tests/test_cicd_preview_supersede.py` -> 31 passed。
  - 对服务器实时容器清单求值 -> `['STALE_PREVIEW_PROJECT:qts-branch-preview', 'STALE_PREVIEW_PROJECT:qts-preview-b638de2']`，门禁正确复现事故。
- 风险/遗留：本次只交付门禁与文档，未停止服务器上任何已有容器（停旧实例属于对外变更，
  需用户明确授权）。后续每次预览换版必须把门禁输出作为证据留档；现有两套残留仍待处理。
- 关联文档：`docs/BRANCH_PREVIEW_RUNBOOK.md`、`ci/test_manifest.json`

## 2026-12-07 停止残留预览并接入启动前独占门禁

- 背景：用户授权停止服务器上残留的 `qts-branch-preview`，并批准把独占门禁接入部署流程。
- 改动：
  - 在 `my-server` 执行 `docker compose -p qts-branch-preview stop`，6 个容器全部 `Exited`，
    端口 18080 关闭，卷与容器保留（未 `down -v`）；`qts-preview-b638de2` 6 个容器仍 healthy，
    18081 返回 200。
  - `scripts/validate_preview_env.py` 新增 `--check-supersede`：从 env 读取
    `QTS_PREVIEW_COMPOSE_PROJECT`，调用 `scripts.preview_supersede.collect_containers` 检查
    Docker 上是否仍有其它 running 的预览 project，发现即报 `STALE_PREVIEW_PROJECT` 并非零退出；
    Docker 采集失败 fail-closed。
  - 手册 6.1 节把 `--check-supersede` 列为每次启动前必跑的强制前置条件。
- 验证：
  - `python -m pytest -q trader/tests/test_cicd_preview_supersede.py trader/tests/test_cicd_preview_env.py trader/tests/test_cicd_preview_stack_gate.py` -> 33 passed。
  - 停止后对服务器实时容器清单运行门禁 -> `[]`（转绿）。
  - 端到端：用示例 env（目标 `qts-branch-preview`）对停止后的真实容器快照校验 ->
    `['STALE_PREVIEW_PROJECT:qts-preview-b638de2']`，门禁能正确拦截"旧实例未停就启新"。
- 风险/遗留：服务器上的一次性脚本 `/home/alex/qts-preview-b638de2/server_preview.py` 仍是旧副本，
  未同步本地改动；后续新部署应从仓库最新代码生成该脚本或直接使用 `--check-supersede`。
- 关联文档：`docs/BRANCH_PREVIEW_RUNBOOK.md`

## 2026-12-09 风险—命令闭环独立测试 round 1 修复

- 独立测试员（原会话 720afa72，未新建）报告 FAIL，finding：
  RC-01 父子关联用命令名前缀伪造（High）；RC-02 CANCEL_ALL/RECONNECT 的 reason 被静默丢弃
  （Medium）；RC-03 命令详情存储故障返回 500 而列表返回 503（Low）；RC-04 候选清单未覆盖
  工作区全部 tracked/untracked 改动（Medium）；RC-05 摘要算法描述与 Ruff 证据口径不成立
  （Medium）。
- 修复：
  - RC-01：`_command_projection` 只在父命令为 `CONTROL + CANCEL_ALL` 时收集子命令，子命令必须
    `kind=CANCEL` 且 `command_id == "{parent}:{child.cl_ord_id}"`；`parent_command_id` 用同一
    规则反推。任意命令名（含客户端可控的 PLACE id）不再被当成子撤单。
  - RC-02：所有控制动作的 `reason` 都写入 `control.requests[...]["reason"]` 并参与命令幂等
    payload；同一 command_id 携带不同 reason 为冲突，不再静默丢弃。契约文档同步为五类动作。
  - RC-03：`GET /v1/commands/{command_id}` 包 `try/except _handle(...)`，与列表一致返回 503。
  - 前端确认框新增账户、执行可达性（来自 `/health/trading`）和“提交只代表 Control 受理，
    是否生效以风险/订单/对账事实为准”，不把受理当执行效果。
  - RC-04：新增 `workspace-inventory.json`，覆盖当前工作区 33 项改动：18 个候选源、8 个 base
    之后的分支工作流提交文件、5 个并行预览换版任务文件、2 个生成/运维文件；无未分类项。
    源清单 `excluded` 显式列出并行任务与生成物并附原因。
  - RC-05：源/证据清单的 `algorithm` 改为“按清单列出顺序（ASCII 序数排序，Python sorted()）”，
    并新增 `verify_manifests.py` 复算；Ruff 证据拆分为 candidate 与 repo 两份日志。
- 验证（修复后）：
  - 测试员独立后端反例套件 24/24 通过；测试员前端契约用例 8/8 通过；存储故障探针
    详情/列表均 503。
  - 后端定向 5 套件 exit 0；P0 99 项 exit 0；`verify_test_manifest.py` ok，249 文件；
    候选 4 个 Python 文件 Ruff check/format exit 0。
  - 前端 typecheck exit 0；lint 0 errors/7 existing warnings；coverage 35 files/279 tests；
    build exit 0。
  - 仓库级 Ruff（范围限定，不计入候选通过）：`ruff check --select I trader/` 仍因既有
    `trader/tests/test_venue_order_adoption.py:3 I001` exit 1；`ruff format --check trader/ scripts/`
    有 14 个文件待重排（12 个既有脚本 + 2 个并行预览任务文件），候选 18 文件均不在其中。
  - 无新增持久化行为，隔离 PG N/A；真实浏览器、服务器预览、Demo/Live 与真实账户操作未执行。

## 2026-12-09 风险—命令闭环独立测试 round 2 残留修复

- 独立测试员 round 2 总体 PASS（RISK-01..10 候选范围内），新增 2 个 Low：
  RC-06 children 只校验 ID 形状、未校验受理时捕获集；RC-07 证据口径（覆盖率 278/279、
  代跑日志缺退出码、旧 manifest-check 日志未在证据清单）。
- 修复：
  - RC-06：children 与 parent_command_id 追加 `cl_ord_id ∈ control.requests[parent]["active_orders"]`
    捕获集校验；受理后新单或单独 cancel 复制 `{parent}:{cl_ord_id}` 形状不再被当成子命令。
    契约文档同步该规则。
  - RC-07：新增 `EVIDENCE_INDEX.md`，明确最终/修复前日志口径；最终覆盖率为 35 files/279 tests
    （修复前基线 278）；重跑代跑独立套件并追加 `EXIT_CODE=0`；旧 manifest-check 日志标注为
    已废弃、不入证据清单，统一使用 `verify_manifests.py`。
- 验证（最终字节）：
  - 测试员残留用例 `test_round2_residual.py` 2/2 通过；其 24 项独立套件 24/24 通过。
  - 后端定向 5 套件 178 项 exit 0；P0 99 项 exit 0；verify_test_manifest ok，249 文件；
    候选 4 个 Python 文件 Ruff check/format exit 0。
  - 前端 typecheck exit 0；lint 0 errors/7 existing warnings；coverage 35 files/279 tests；
    build exit 0。
  - 仓库级 Ruff 仍为既有/并行任务问题：check 仅 `trader/tests/test_venue_order_adoption.py:3 I001`；
    format 14 个既有脚本或并行预览任务文件待重排，候选 18 文件不在其中。
  - 无新增持久化行为，隔离 PG N/A；真实浏览器、服务器预览、Demo/Live 与真实账户操作未执行。

## 2026-12-09 风险—命令闭环 fresh reviewer round 1 修复（round 3）

- fresh reviewer round 1 总体 FAIL：RV-01（high，阻断）带 `reason` 的控制命令在
  Control/Execution 分离拓扑下，Execution `resume_queued` 未重建 reason/code/evidence，
  幂等哈希冲突，命令永久 `QUEUED` 且中断 drain；RV-02..RV-08 为 low/info。
- 修复：
  - RV-01：`resume_queued` 从持久 `control.requests[command_id].reason` 重建控制命令幂等身份；
    新增 service 级与 HTTP 级 split 拓扑用例（BLOCK→RESUME、带 reason 的 CANCEL_ALL、
    drain 继续处理后续命令）。契约与架构文档同步。
  - RV-02：父 `command_id` 含 `:` 时按完整 `:{cl_ord_id}` 后缀精确匹配，父/子关联保持对称。
  - RV-03：证据清单纳入测试员冻结测试源、`COUNTEREXAMPLE_MATRIX.md` 与 round2b/round2c
    原始日志；逐轮报告类文件按 SHA 单独追溯。
  - RV-04：前端契约用例从冻结文件复制执行，日志记录冻结源 SHA、执行副本 SHA、
    `BYTES_IDENTICAL=yes` 与退出码，执行后删除副本。
  - RV-05：`workspace-inventory.json` 将 `git_status` 拆为 `diff_vs_base_status` 与
    `working_tree_status`，summary 分列 26 个工作树条目、8 个 base 后提交、1 个两者兼有。
    并发出现的 `docs/FOUNDATION_AGENT_WORKFLOW.md` 工作流权限说明未提交修改已单独披露，
    不属于本阶段候选。
  - RV-06：措辞改为“无新增表/迁移；reason 复用既有 `control.requests` JSON 字段，
    旧快照缺键投影为 `null`”；隔离 PG 仍 N/A。
  - RV-07：RESOLVE 增加确认框（账户、执行可达性、证据原样持久化/展示警告），确认前不提交。
  - RV-08：页头按钮改名为“刷新风险事实”，与实际刷新范围一致。
- 验证（最终字节）：
  - 后端 5 文件门禁 90 项 exit 0（上一轮同一套件 86 + 4 个 RV 用例）；P0 99 项 exit 0；
    `verify_test_manifest.py` ok，249 文件；候选 4 个 Python 文件 Ruff check/format exit 0。
  - 前端 typecheck exit 0；lint 0 errors/7 existing warnings；coverage 35 files/279 tests；
    build exit 0；冻结契约用例 16/16 通过（冻结字节与执行副本 SHA 相同）。
  - G7 `assert_guard.py` ok=true，0 删除、71 新增、0 findings。
  - 仓库级 Ruff：check 仅既有 `trader/tests/test_venue_order_adoption.py:3 I001`；
    format 14 个既有脚本或并行预览任务文件待重排，候选 18 文件不在其中。
  - 最终源摘要 `0383f595…9115`（18 文件）；证据摘要 `5cfa442b…0010`（32 文件）；
    `verify_manifests.py` ok=true。
  - 无新增表/迁移，隔离 PG N/A；真实浏览器、服务器预览、Demo/Live 与真实账户操作未执行。

## 2026-12-10 第四阶段：迁移与收尾（本地实现与验证）

- 路由迁移：新增 `Frontend/src/routes/`（规则表、LegacyRedirect、NotFoundPage、barrel）。
  六域权威入口不变；`/monitor→/overview`、`/research/data→/data`、
  `/research/backtests→/research`、`/backtests→/research`、`/reports→/research`、
  `/portfolio-allocation→/strategies`、`/portfolio-autopilot→/strategies`、
  `/replay→/trading`；`/orders`、`/reconcile`、`/crypto-risk`、`/chat`、`/audit`
  保留为域内详情。转向逐条声明 preserveQuery 与 keepHash，未知路径落到六域恢复页。
  迁移表：`Frontend/frontend_docs/ROUTE_MIGRATION.md`。
- 退休写客户端清理：删除策略生命周期（load/start/stop/pause/resume/unload/force-resume）、
  参数写入、replay、未挂载的 backtests/candidates/autopilot、allocation upsert 与旧
  Monitor 告警/等级写客户端；删除对应 hooks、组件、页面与 barrel 导出。
  调用搜索：`artifacts/.../raw/retired-callers-search.txt`（30 个模式无匹配）。
- 六域运维详情：`OpsDetailsPanel` 展示 Control 发布身份/健康/阻断原因、Execution
  owner/lease/观察年龄与新鲜度门禁；交易页链接订单、对账与命令事实；风险页链接加密风险
  详情；研究页链接数据、AI 建议与 AI 审计（标注“非交易审计”）。
- 深链接：`/data` 支持 `dataset_id`/`job_id`（不在最近 100 条时显式说明）；`/research`
  支持 `dataset_id`/`run_id`；`/risk` 支持 `command_id`；`/orders` 支持
  `cl_ord_id`/`account_id`。迁移说明放在 `location.state`，刷新后目标页仍可独立访问。
- 浏览器检查发现并修复：合法 `/health/trading` 503 被拦截器转成通用错误，页面丢失
  reasons。`readTradingHealth` 改用 `validateStatus` 接受 200/503 并按同一 Zod 解析；
  401/网络/错误 DTO 仍拒绝。新增 hook 测试。
- 验证（本地）：前端 typecheck exit 0；lint 0 errors/4 warnings；测试 39 文件/303 tests
  exit 0；coverage 39 文件/303 tests exit 0；build exit 0（构建后已恢复并行
  `Frontend/tsconfig.tsbuildinfo` 原字节）。后端未改；相关套件 76 tests exit 0，P0 99
  tests exit 0，0 skip。真实浏览器桌面/窄屏 iframe/键盘/深链刷新/401/503/错误 DTO/
  过期/未知均有 DOM 证据；截图与物理窄屏窗口因宿主未绘制/未生效如实保留未完成。
- 审核修复（round 1 fail 后）：`research.test.ts` 恢复 `GET /v1/allocations` 调用形状
  行为测试并保留退休方法运行时守护（断言 5→5，全量 70→134，无净下降）；
  `ROUTE_MIGRATION.md` 拆分 `POST /v1/killswitch`（已挂载但映射持久命令）与未挂载写端点；
  `retiredClients` 增加 `@/pages` 运行时导出检查；退休调用搜索扩到 65 个模式并分类残留。
  重新冻结后测试员 round 2 与全量门禁均通过（303 tests）。
- 未执行：服务器预览、Demo/Live、真实账户、真实网络采集、真实 PG 历史导入。
  本地 fixture 为真实 Control app 工厂 + 内存存储 + fake exchange，不是服务器验收。

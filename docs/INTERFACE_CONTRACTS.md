# Interface Contracts - 接口契约与命名规范

### 第三轮 private stream 入账边界

`RawFillUpdate` 保留兼容 float 字段，同时新增 `qty_text/price_text/commission_text` 原金额字符串、`commission_asset`、`canonical_exec_id`（Binance trade `t`）和 `execution_ts_ms`（成交 `T`）。统一入口优先使用这些字段，使 WS 与 REST 同一逐笔事实保持相同身份、时间、精度和原币种手续费；legacy `exec_id` 保留原执行编号语义。订单累计量用 `cumulative_qty_text`，累计观测不生成成交。

PrivateStreamManager 在关闭 socket 前通知 DISCONNECTED，在自动重连开始前通知 RECONNECT；session据此先阻断。REST `get_all_orders` 新增可选 `from_order_id`，恢复按交易所订单cursor分页；短页才能证明该请求范围完成，重复/不前进/超页数或端口无cursor能力均不完整。

### 开发 schema 版本与查询投影重建（第二轮）

- `initialize_trading_schema(connection)` 按版本与 SHA256 校验执行迁移，同一 schema 的初始化使用 PG advisory transaction lock；已应用版本不可修改，运行时拒绝比自身更高版本。
- 版本 2 兼容采纳既有 `001_trading.sql`；版本 3 新增 `trading_order_projection`。`trading_accounts.state` 是统一账户持久状态，commands 与 order projection 是可重建查询副本；ledger/executions/events/outbox 不属于可删除查询投影。
- `PostgresTradingStore.rebuild_query_projections(account_id)` 使用与交易写入相同的账户 `FOR UPDATE` 锁，原子替换该账户 commands/order 查询副本。不更改账户 version、余额、持仓、真实成交、账本、事件及 outbox 投递确认；缺失账户明确报错。
- 开发工具 `scripts/bootstrap_dev_schema.py --target dev --rebuild-account <account_id>` 显式重建；`--drop` 与 `--rebuild-account` 不能混用。只有显式 `--target dev` 才能打开数据库执行建表、重建或删除；本轮仅在测试临时 schema 证明行为，未重建开发账户数据。

### RecoveryCoordinator 恢复屏障（第二轮）

- 第三轮装配 `PrivateTradingSession(service, account_id, stream_factory, snapshot_provider, coverage_provider, on_block, on_ready)`：`start/align/reconnect` 返回是否就绪；`stop` 先持久阻断。通过 `ExecutionIngress` 将原始 private 更新转换为真实成交与累计观测，再送入同代恢复缓冲；状态/成交解析失败不能仅记录日志后保持就绪。
- 每个 stream 实例使用不可变代际 sink。断线、重连、stale、error 先关闭恢复屏障；后续重连创建新 stream 实例，旧连接迟到回调被拒绝。健康连续连接的周期 `align` 使用 `pause_alignment` 原代缓冲，不必反复重建 socket。
- Session 读取 REST 双快照后只调用 Adapter 注入的 `coverage_provider(generation, first, last, connected_from_ms, buffered_through_ms)`；无证明返回未就绪，并且 `on_ready` 后还校验账户风险视图。Binance Adapter 的覆盖证明来自交易所时间界定的完整两遍 REST 回填；证明失败时保持 blocked，不因真实 stream 已连接而自动就绪。

- `begin()` 先调用注入的持久阻断回调并创建连接代际；`ingest(generation, Execution | OrderObservation)` 忽略旧代事件，恢复中有界缓冲，溢出立即阻断且该代不可就绪。
- `finish(generation, first, last, RecoveryCoverage | None)` 要求完整且经济内容一致的双快照，以及 Adapter 提供的同代权威连续游标覆盖证明；不存在证明必须保持阻断。REST 本地接收时间不能构造覆盖证明。
- 恢复应用顺序为：stream_healthy=false 的快照 → 缓冲事实（相同内容只重放一次，冲突内容继续交给统一成交去重验证）→ 注入的最终就绪回调。账务应用失败关闭屏障并传播，旧代和失败代不得静默恢复。
- 此模块自身不访问网络、不生成或伪造 Binance 的全流连续游标；Binance Adapter 尚无可信覆盖证明时不能因模块单测通过而声称真实 private WS 恢复完成。最终就绪回调仍须检查账户账务/风险差异。

### 第二轮共享纯核心

`trader.trading.core.reserve_order` 在调用方账户事务内执行 `SpotRiskEngine`、创建订单聚合并预占；`apply_ledger`、`apply_position`、`release_hold` 是 live 与 BAR 共用的无 IO 经济计算，BAR 的 `book_execution` 组合相同函数。live 保留证据冲突、事件/outbox 与持久事务编排，BAR 保留历史时钟、撮合和闭合交易指标。`policy_from_config` 严格解析 RiskPolicy 字段，未知配置拒绝，不默默忽略。API `defer_send=True` 仅持久受理命令，不调用交易所。

### 统一交易成交证据约束（2026-10-31）

- 成交去重身份只由交易所事实决定：`account_id/cl_ord_id/symbol/exec_id/qty/price/fee/fee_asset/occurred_at_ms/venue`。本地入账标记 `applied` 不是成交内容，不得参与 `EXECUTION_KEY_CONFLICT` 比较。
- 本系统命名空间（默认 `qts-`）内的订单在本地事务提交前可能已被行情/私有流观测到。快照必须把这类在途订单作为可领养证据提供；`observe()` 对本前缀的未知订单不写持久阻断，待 REST 证据领养后恢复。外部 `cl_ord_id` 的 `OPEN`/`PARTIALLY_FILLED`/`FILLED` 观测仍按 `UNKNOWN_ORDER` 阻断；外部订单的 `CANCELLED`/`EXPIRED`/`REJECTED` 终态不构成实时风险，不写阻断，其实质成交仍经 `UNKNOWN_EXECUTION` 阻断。
- 私有流先于本地订单聚合到达的成交以未入账状态保留；订单由 REST 证据领养后，`record_execution` 与对账快照都必须补记这笔成交（含超出交易所回看窗口的本地记录），补记成功即视为解决，`UNKNOWN_EXECUTION` 随之按实际未入账成交重建。内容真正不同的同 `exec_id` 成交仍按 `EXECUTION_KEY_CONFLICT` 阻断。
- `UNBOOKED_EXECUTIONS`：任一订单累计观测量大于真实入账量时阻断新增风险，包含 MARKET、部分成交和撤销终态；只有真实成交补齐后消除。
- `FILL_OBSERVATION_MISMATCH` 从全部订单重算，不能由另一订单的完成或撤销清除。观测只改变订单投影，不能生成账务。
- 释放终态预约以聚合接受后的实际状态为准；被聚合忽略的旧终态观测不得释放活动订单预约。
- LIMIT 仅支持 GTC；其他 `time_in_force` 在受理、预占和网络发送前明确拒绝。
- `TERMINAL_EXECUTION_MISMATCH`：撤销/过期订单的真实已入账量超过终态累计观测时，保留账务和终态并阻断新增风险；经更新的终态观测核对一致后消除。
- `ResearchExecutor.execute` 在创建插件前重新校验冻结策略 `code_hash`；源码变化拒绝执行。BAR 模拟 SELL 预约仅扣除相同 symbol 的未成交 SELL。
- `BinanceSpotSnapshotProvider.build` 在订单/成交分页采集前后重复读取余额与活动订单；任一资产 free/locked、订单身份/状态/累计量变化均返回 `complete=False`。该稳定性检查不替代 WS 代际缓冲与覆盖水位证明。
- 估值完整性与新增风险共同检查所有非零资产的 USDT 换算价，不依赖是否配置组合限额；缺失、过期、非有限或非正价格均阻断。
- 领养订单必须同时重建它仍占用的资金：`available_balance` 只扣本地 hold，而余额口径是交易所总量，缺 hold 会把已锁资金当成可用，并让该笔名义额脱离敞口限额。重建按本地未入账剩余量计算，买单记 quote（剩余量 × 参考价 × (1+fee_rate)），卖单记 base 剩余量；每笔真实成交仍按 `release_hold` 递减。重建后 `mirror_account_holds` 把同一预约同步到 `UNALLOCATED` 分账本，account 层与 book 层不得给出两个可用余额。
- 参考价取自 `BrokerOrder.limit_price`（交易所自身限价，市价单为 0），成交均价只在无可靠限价时兜底：未成交订单的 `average_price` 为 0，直接使用会把冻结额算成 0。
- 无法重建 hold 时写 `ORDER_HOLD_UNRECONSTRUCTED` 阻断新增风险，不做 fail-open；订单进入非敞口终态或剩余量归零后自动消除。
- Research Worker 执行期间每 `lease_seconds / 3` 续租；取消停止本地执行并以有效 token 完成取消。失租或心跳失败停止本地执行并向调用方传播，不尝试旧 token 发布。异步 BAR 回放每 256 根让出调度。

> 本文档是多人协作和 AI 修改代码时的接口单一真相源。
> `docs/DATA_CONTRACT.md` 负责研究数据字段契约；本文负责代码接口、DTO、事件、跨层命名与变更流程。

---

## 1. 契约原则

1. **先契约，后实现**：新增、删除、重命名跨模块接口前，必须先更新本文档。
2. **边界转换，内部统一**：外部 API / Binance 原始字段只允许在 Adapter 或 API 边界出现，进入 Core / Service 后必须转换为内部标准命名。
3. **类型即契约**：跨模块接口必须有明确类型，优先使用 `@dataclass(slots=True)`、Pydantic model、`Protocol` 或显式 DTO。
4. **兼容性显式化**：破坏性接口变更必须记录旧字段、迁移策略、兼容窗口和测试覆盖。
5. **契约测试兜底**：任何接口改名或签名变更必须补充或更新对应 contract / unit / integration tests。

---

## 2. 标准领域词汇

| 标准名称 | 含义 | 允许出现层 | 禁止混用 |
|----------|------|------------|----------|
| `cl_ord_id` | 客户端订单 ID；系统订单幂等主键 | Core / Service / Persistence / internal DTO | `client_order_id`, `clientOrderId`, `cid` |
| `exec_id` | 成交执行 ID；成交去重键 | Core / Service / Persistence / internal DTO | `execution_id`, `trade_id` |
| `broker_order_id` | 交易所订单 ID | Adapter / Service / Persistence | `order_id` 表示内部订单 |
| `symbol` | 交易对，如 `BTCUSDT` | 全层 | `ticker`, `pair` |
| `side` | 下单方向，值域为 `BUY` / `SELL` | API / Service / Adapter | `direction` 表示订单方向 |
| `signal_type` | 策略信号方向或意图 | Strategy / Signal domain | `direction` |
| `qty` | 数量，内部订单与成交统一字段 | Core / Service / Persistence | `quantity`, `amount` |
| `price` | 价格 | 全层 | `px` |
| `trace_id` | 跨链路追踪 ID | 全层 | `request_id` 替代业务追踪 |
| `deployment_id` | 策略运行实例 ID | Control / Service / Event stream | `strategy_id` 表示运行实例 |
| `strategy_id` | 策略模板或逻辑策略 ID | Control / Service / Event stream | `deployment_id` 表示模板 |
| `candidate_id` | 策略研究/开发生命周期实体 ID | Control / Service / Persistence / Event stream | `strategy_id` 或 `deployment_id` 表示研究候选 |
| `feature_version` | 研究数据与特征版本 | Control / Service / Persistence / Research data DTO | `version` 表示代码或部署版本 |
| `decision_trace_id` | 单次策略信号/风控/下单决策链路 ID；用于跨事件追踪为什么下单、缩量或拒绝 | 全层 | `trace_id` 作为存储/日志字段时必须与其兼容或由其派生 |

### 外部字段映射

| 外部来源 | 外部字段 | 内部标准字段 | 转换位置 |
|----------|----------|--------------|----------|
| Binance REST / WS | `clientOrderId`, `c` | `cl_ord_id` | `trader/adapters/binance/` |
| Binance REST / WS | `orderId`, `i` | `broker_order_id` | `trader/adapters/binance/` |
| Binance executionReport | `I` 或交易所执行编号 | `exec_id` | `trader/adapters/binance/private_stream.py` |
| Binance executionReport | `L` | `price` 或 `fill_price` | `trader/adapters/binance/private_stream.py` |
| Binance executionReport | `l` | `qty` 或 `fill_qty` | `trader/adapters/binance/private_stream.py` |
| Frontend/API legacy | `quantity` | `qty` | `trader/api/` 边界模型 |

---

## 3. 跨层接口规则

### 3.1 Core Plane

- Core 内禁止出现交易所原始字段名，如 `clientOrderId`、`orderId`、`executionReport`。
- Core 接口必须保持无 IO、确定性和单调状态机语义。
- 订单状态变更接口必须以 `cl_ord_id` 为主键，成交去重必须包含 `exec_id`。
- Core 暴露给上层的对象必须使用内部标准字段。

### 3.2 Adapter Plane

- Adapter 是外部字段进入系统的唯一清洗边界。
- Adapter 必须把 Binance / HTTP / WS 字段映射为内部 DTO 后再传给 Service 或 Core。
- Adapter 不得把原始 payload 直接传入 Core；如需保留原始数据，只能作为审计字段附加在 Adapter / Persistence 层。

### 3.3 Persistence Plane

- 持久化事件字段必须使用内部标准字段。
- Event Log 是回放真相源，字段重命名必须提供迁移或兼容读取逻辑。
- 风险、订单、成交相关表的唯一键必须与幂等语义一致：订单用 `cl_ord_id`，成交用 `cl_ord_id + exec_id`。

### 3.4 Policy / Service Plane

- Service 方法参数应优先接收 DTO，而不是松散的 `dict[str, Any]`。
- Risk / KillSwitch 接口必须显式返回决策状态，不得用 `None` 隐式表示通过或失败。
- 涉及预算、余额、风控、对账的接口必须定义 fail-closed 行为。

### 3.5 Control Plane / API

- API 可以兼容外部或历史字段名，但进入 Service 前必须转换为内部标准 DTO。
- API response 字段调整必须同步前端 hook / 页面 / 类型定义。
- 对外兼容字段必须在模型注释或文档中标记为 legacy。
- `AccountStreamBridge` 的 REST snapshot 校准必须由 Control Plane 注入账户快照读取回调；该回调应绑定到具备 Binance `/v3/account` 读取能力的 broker/account provider。`BinanceConnector` 只负责 Public/Private stream 协调和 REST alignment 健康检查，不得被假定暴露 `_fetch_account()`。

---

## 4. 事件 Schema 规则

所有新事件必须记录：

| 字段 | 要求 |
|------|------|
| `event_type` | 稳定字符串，不随类名随意变化 |
| `schema_version` | 从 `1` 开始，破坏性变更递增 |
| `trace_id` | 必填，贯穿信号、订单、成交、风控 |
| `cl_ord_id` | 订单相关事件必填 |
| `exec_id` | 成交相关事件必填 |
| `source` | 事件来源，如 `ws`, `rest_alignment`, `api`, `risk` |
| `occurred_at` | 事件发生时间，统一 UTC 或毫秒时间戳，并在类型中明确 |

事件兼容规则：

- 新增可选字段：允许，必须有默认值或兼容读取。
- 删除字段：破坏性变更，必须提升 `schema_version`。
- 字段重命名：必须同时支持旧字段读取一段兼容窗口，并补充回放测试。
- 语义变化：即使字段名不变，也视为破坏性变更。

---

## 5. 接口变更流程

修改函数、类、DTO、事件、API 字段或跨模块调用前，按以下顺序执行：

1. 查找现有定义：`rg "<name>" trader docs Frontend`
2. 确认概念归属：领域词汇表是否已有标准名称。
3. 更新本文档：新增或调整标准名称、接口规则、兼容策略。
4. 更新类型定义：dataclass / Pydantic model / Protocol / TypedDict。
5. 更新实现：只在必要层做字段映射，不跨层泄漏外部名称。
6. 更新测试：覆盖旧名兼容、新名主路径、重复/乱序/缺字段场景。
7. 更新状态文档：按 `AGENTS.md` / `CLAUDE.md` 文档闭环要求记录。

---

## 6. AI 修改代码前检查清单

AI 在改动涉及接口、命名、DTO、事件或跨层调用时，必须先回答：

- 这个概念在本文档中是否已有标准名称？
- 新字段属于外部字段、内部字段、展示字段还是持久化字段？
- 字段转换发生在哪一层，是否污染 Core？
- 是否存在旧字段兼容需求？
- 是否会影响幂等键、回放、REST Alignment、前端类型或 PG schema？
- 对应测试是否能防止同名不同义、同义不同名的问题再次出现？

---

## 7. 当前强制约束

- `cl_ord_id` 是内部客户端订单 ID 标准名；只有 Adapter/API 边界可以接收或输出 `clientOrderId` / `client_order_id`。
- `exec_id` 是成交幂等标准名；成交写入不得只依赖 `broker_order_id`。
- `deployment_id` 与 `strategy_id` 不得混用：前者是运行实例，后者是策略模板。
- `candidate_id` 是策略从草稿、调试、回测、门禁到部署的生命周期主键；不得用 `strategy_id` 或 `deployment_id` 代替。
- `feature_version` 必须贯穿数据目录、回测、门禁、候选策略和部署审计；代码版本继续使用 `code_version`，部署版本继续使用 `version`。
- `signal_type` 是策略信号字段；不得新增 `direction` 表示同一含义。
- `qty` 是内部数量字段；API legacy 的 `quantity` 必须在边界转换。
- Core Plane 不允许引入外部字段名或原始交易所 payload。

### 7.1 订单字段迁移（schema v2）

订单领域模型、`BrokerPort`、OMS 命令和订单领域事件的规范字段为
`cl_ord_id`、`qty` 和 `filled_qty`。新写入的订单事件必须使用这些字段，并标记
`schema_version=2`。

- Core / Service / Persistence 内部 DTO 不得再新增 `client_order_id`、`quantity` 或
  `filled_quantity` 作为订单字段。
- Adapter / API 边界可接收或输出 legacy `client_order_id` / `quantity`；转换必须在边界
  完成，进入 Core 前只能传递规范字段。
- 历史 schema v1 事件可含 `client_order_id`、`quantity`、`filled_quantity`。回放读取器
  必须兼容它们，并在内存中归一化为 `cl_ord_id`、`qty`、`filled_qty`；不得重写既有 Event Log。
- 此次迁移不改变订单幂等语义：订单键仍为 `cl_ord_id`，成交键仍为
  `(cl_ord_id, exec_id)`。

---

## 8. 研究到运行工作流接口

### 8.1 StrategyCandidate

`StrategyCandidate` 是策略研究/开发生命周期的控制面实体，状态机固定为：

`DRAFT -> DEBUG_PASSED -> BACKTEST_RUNNING -> BACKTEST_PASSED -> VALIDATION_PASSED -> APPROVED_FOR_PAPER -> PAPER_RUNNING -> STOPPED`

异常状态：

- `PAUSED_BY_RISK`: 由组合自动控制器或风险系统暂停。
- `REJECTED`: 调试、回测、门禁或人工/系统决策失败。

关键字段：

| 字段 | 含义 |
|------|------|
| `candidate_id` | 候选策略生命周期 ID |
| `strategy_id` | 策略模板 ID |
| `code_version` | 已保存策略代码版本 |
| `backtest_run_id` | 关联回测运行 ID |
| `deployment_id` | 通过门禁后生成或绑定的运行实例 ID |
| `feature_version` | 回测和门禁使用的数据/特征版本 |
| `validation` | 门禁结果，包含 `passed`、`failed_rules`、`metrics`、`evidence_refs` |

所有状态迁移必须写入 `strategy_candidate.lifecycle` 事件，payload 至少包含 `candidate_id`、`strategy_id`、`from_status`、`to_status`、`reason`。

候选策略删除接口为 `DELETE /v1/strategy-candidates/{candidate_id}`，仅删除研究候选实体，不删除策略模板、代码版本、回测报告或部署实例。处于 `APPROVED_FOR_PAPER`、`PAPER_RUNNING`、`PAUSED_BY_RISK` 的候选必须先停止/解除运行关系后才能删除；删除必须写入 `strategy_candidate.deleted` 审计事件。

### 8.1.1 StrategyAutoPauseService

`StrategyAutoPauseService` 位于 `trader/services/strategy_auto_pause.py`，用于处理“单个运行实例被风控反复拒绝后自动休眠，风控恢复后自动恢复”的控制面闭环。

触发契约：

| 字段/参数 | 类型 | 语义 |
|-----------|------|------|
| `strategy_id` | str | 逻辑策略模板 ID，用于逐策略拒绝滑动窗口和恢复探测 Signal 的 `strategy_name` |
| `deployment_id` | str | 运行实例 ID，用于暂停/恢复 `StrategyRunner` 与查找绑定的 `StrategyCandidate` |
| `reason` | str | 最近一次风控拒绝原因 |
| `window_sec` | int | 滑动窗口秒数，默认 `RISK_AUTO_PAUSE_WINDOW_SEC=60` |
| `threshold` | int | 窗口内触发阈值，默认 `RISK_AUTO_PAUSE_THRESHOLD=10` |
| `probe_interval_sec` | int | 后台恢复探测间隔，默认 `RISK_AUTO_PAUSE_PROBE_INTERVAL_SEC=30` |
| `consecutive_probe_required` | int | 连续健康探测次数，默认 `2` |

状态机契约：

1. `OMSCallback` 在 pre-trade 风控拒绝后调用 `record_rejection(strategy_id, deployment_id, reason)`。
2. 同一 `strategy_id` 在 `window_sec` 内拒绝次数达到 `threshold` 时，服务调用 `StrategyRunner.pause(deployment_id)`，并将绑定 candidate 转为 `PAUSED_BY_RISK`。
3. 后台探测对暂停记录构造最小 `Signal(strategy_name=strategy_id, metadata.auto_pause_probe=true)`，调用 OMS 持有的 `_pre_trade_risk_check`。连续 `consecutive_probe_required` 次 `passed=true` 后先调用 `StrategyRunner.resume(deployment_id)`；只有 runtime resume 成功后才清除暂停记录、写 `strategy_candidate.auto_resumed`、并将 candidate 转为 `PAPER_RUNNING`。
4. `force_resume(deployment_id, requested_by)` 跳过探测阈值，但仍必须等待 `StrategyRunner.resume(deployment_id)` 成功；若 runtime 恢复失败，暂停记录必须保留以便后台继续重试。
5. 自动暂停不得降低 KillSwitch / Fail-Closed 优先级；KillSwitch 等更高优先级拒绝仍由风控链路决定。

事件契约：

`strategy_candidate.auto_paused`：

| 字段 | 类型 | 语义 |
|------|------|------|
| `candidate_id` | str \| null | 绑定候选 ID；未找到候选时为 `null` |
| `deployment_id` | str | 运行实例 ID |
| `strategy_id` | str | 逻辑策略 ID |
| `reason` | str | 最近拒绝原因 |
| `reject_count_in_window` | int | 当前窗口内拒绝数 |
| `window_sec` | int | 滑动窗口秒数 |
| `threshold` | int | 触发阈值 |
| `paused_at_ms` | int | 暂停时间 Unix ms |

`strategy_candidate.auto_resumed`：

| 字段 | 类型 | 语义 |
|------|------|------|
| `candidate_id` | str \| null | 绑定候选 ID；未找到候选时为 `null` |
| `deployment_id` | str | 运行实例 ID |
| `strategy_id` | str | 逻辑策略 ID |
| `triggered_by` | str | `auto_probe` 或 `force_resume` |
| `requested_by` | str | 自动恢复为 `auto_probe`，手动恢复为调用方标识 |
| `probe_consecutive_pass` | int | 恢复前连续健康探测次数 |
| `probe_required` | int | 所需连续健康探测次数 |
| `paused_duration_ms` | int \| null | 本次暂停持续时间 |
| `resumed_at_ms` | int | 恢复时间 Unix ms |

SSE 契约：

- Channel: `strategies`
- Event type: `strategy_update`
- `event_type`: `auto_paused` 或 `auto_resumed`
- Payload 至少包含 `deployment_id`、`strategy_id` 和上述事件关键字段。

API 契约：

| 方法 | 路径 | 语义 |
|------|------|------|
| `GET` | `/v1/strategies/auto-paused` | 返回 `{service_running, paused_strategies}`，每项含 `deployment_id/strategy_id/last_reason/reject_count/paused_at_ms/consecutive_probe_pass/probe_required/window_sec/threshold` |
| `POST` | `/v1/strategies/{deployment_id}/force-resume?requested_by=...` | 手动恢复一个由风控自动暂停的运行实例；服务未初始化返回 `503`，实例未自动暂停返回 `404`，runtime resume 失败且仍保持暂停时返回 `409` |

#### 8.1.2 StrategyCandidateDebugResponse

`POST /v1/strategy-candidates/{candidate_id}/debug` 响应契约：

| 字段 | 类型 | 含义 |
|------|------|------|
| `ok` | bool | 调试是否整体通过 |
| `syntax_ok` | bool | Python 语法检查是否通过 |
| `protocol_ok` | bool | 策略协议检查是否通过 |
| `validation_status` | str \| None | 验证状态 |
| `checksum` | str \| None | 代码 checksum |
| `signals` | List[Dict] | 调试期间产生的信号样本 |
| `errors` | List[str] | 错误信息列表 |
| `warnings` | List[str] | 警告信息列表 |
| `candidate` | StrategyCandidate \| None | 更新后的候选策略实体 |

**关键语义**：
- 调试失败时 `ok=false`，但 `candidate.status` **保持 `DRAFT`**，不进入终态 `REJECTED`
- 前端通过 `candidate` 字段获取最新状态，通过 `errors` 字段显示错误
- 这支持前端迭代开发：用户修复代码后可重复 debug

### 8.2 BacktestDatasetSpec / BacktestGateResult

`BacktestDatasetSpec` 作为回测数据选择契约，第一版字段为：

- `symbols`
- `start_ts_ms`
- `end_ts_ms`
- `feature_version`
- `venue`
- `initial_capital`
- `fee_bps`
- `slippage_bps`
- `benchmark`
- `data_mode`: `real_feature_store` 或 `dev_smoke`
- `engine`: `strategy_runner` 或 `vectorbt`，默认 `strategy_runner`
- `risk_mode`: `raw_only` | `risk_adjusted` | `event_replay`，默认 `risk_adjusted`

`risk_mode` 控制回测风控行为：
- `raw_only`: 纯策略信号回测，不经过风控引擎
- `risk_adjusted`: 使用 VectorBTAdapterWithRisk 进行风控调整后回测
- `event_replay`: 使用 EventDrivenRiskReplay 逐信号风控回放

`dev_smoke` 只能用于开发烟测，不能作为 Promote/部署准入依据。候选回测执行成功后可晋级 `BACKTEST_PASSED`，但 `validate` 阶段必须基于 `BacktestGateResult.failed_rules` 拒绝 `dev_smoke`、`raw_only` 等不可部署证据；Promote 只允许 `VALIDATION_PASSED` 候选进入。

`strategy_runner` 表示现有事件驱动策略运行器路径；`vectorbt` 表示快速向量化研究回测路径。`vectorbt` 必须通过 `DataProviderPort` 获取 OHLCV 数据；`dev_smoke` 模式可使用确定性内置数据源用于端到端烟测。

`real_feature_store` 模式使用 `FeatureStoreOHLCVDataProvider`，按 `feature_version` 从 FeatureStore 读取真实 OHLCV：

- 首选单列 `feature_name=ohlcv`，`value` 为 `{open, high, low, close, volume}`。
- 兼容五列分开存储：`feature_name=open|high|low|close|volume`，按相同 `ts_ms` 对齐。
- 缺失全部 OHLCV 时必须 fail-closed，回测状态为 `FAILED`，错误包含 `FeatureStore missing OHLCV data`。
- 报告 `metrics.data_quality_summary` 必须包含 `source=feature_store`、`feature_version`、`quality_score`、`missing_data`、`total_points`、`expected_points`、`coverage_percent` 和 `validator_status`。

`dev_smoke` 只能用于开发烟测，不能作为 Promote/部署准入依据。`BacktestGateResult` 必须明确给出 `passed`、`failed_rules`、`metrics`、`evidence_refs`。

### 8.2.1 Data Catalog / OHLCV Import

Data 页面与研究级回测共享同一 FeatureStore 数据入口：

- `GET /v1/data/catalog`: 返回 `DataCatalogResponse`，其中 `feature_store_ohlcv` 来源必须按 FeatureStore 实际覆盖动态生成，不得只返回静态 stub。
- `GET /v1/data/ohlcv/coverage?feature_version=...`: 返回按 `symbol + feature_version` 聚合的 OHLCV 覆盖。
- `POST /v1/data/ohlcv/import`: 导入版本化 OHLCV 到 FeatureStore，写入 `feature_name=ohlcv`。
- `POST /v1/data/ohlcv/sync-binance`: 从 Binance REST Kline 拉取一段 OHLCV 并写入 FeatureStore，用于单次补数。
- `POST /v1/data/ohlcv/worker/start`: 启动持续 OHLCV ingestion worker。
- `POST /v1/data/ohlcv/worker/stop`: 停止持续 OHLCV ingestion worker。
- `GET /v1/data/ohlcv/worker/status`: 查询持续 worker 状态、最近同步结果和错误。

`OHLCVImportRequest` 字段：

- `symbol`
- `feature_version`
- `interval`
- `source`
- `requested_by`
- `bars[]`: 每条包含 `ts_ms`、`open`、`high`、`low`、`close`、`volume`

导入语义：

- 写入 FeatureStore 使用 key `(symbol, feature_name=ohlcv, feature_version, ts_ms)`。
- 同 key 同 value 必须幂等，响应中计入 `duplicates`。
- 同 key 不同 value 必须返回冲突，不得覆盖。
- `high < max(open, close)` 或 `low > min(open, close)` 必须拒绝。
- Catalog/coverage 返回字段包含 `first_ts_ms`、`latest_ts_ms`、`total_points`、`coverage_percent`、`quality_score` 和 `feature_version`。

`BinanceOHLCVIngestionRequest` 字段：

- `symbols`
- `feature_version`
- `interval`
- `start_ts_ms`
- `end_ts_ms`
- `lookback_hours`
- `poll_interval_seconds`
- `limit`
- `requested_by`

`BinanceOHLCVIngestionResult` 字段：

- `running`
- `feature_version`
- `interval`
- `symbols`
- `started_at`
- `finished_at`
- `total_imported`
- `total_duplicates`
- `total_conflicts`
- `last_error`
- `symbol_results[]`: 每个 symbol 包含 `imported`、`duplicates`、`conflicts`、`first_ts_ms`、`latest_ts_ms`、`error`

`BinanceOHLCVWorkerStatus` 字段：

- `running`
- `feature_version`
- `interval`
- `symbols`
- `poll_interval_seconds`
- `last_started_at`
- `last_finished_at`
- `last_error`
- `total_imported`
- `total_duplicates`
- `total_conflicts`
- `last_result`

持续 worker 语义：

- Worker 位于 Service 层，Binance REST 调用位于 Adapter 层；Binance 原始 kline 数组不得进入 Core。
- Worker 每轮按 `symbol + feature_version + interval` 查询 FeatureStore 最新 `ohlcv` 时间戳，下一轮从 `latest_ts_ms + interval_ms` 开始补数。
- 未提供 `start_ts_ms` 且 FeatureStore 无历史覆盖时，使用 `lookback_hours` 计算首次补数窗口。
- 同一 bar 重复写入必须保持幂等；同 key 不同 OHLCV 必须返回冲突并记录 `last_error`。
- `worker/start` 重复调用不得创建重复 task；已运行时返回当前状态。
- 默认不在生产启动 live/paper 策略；该 worker 只写研究数据 FeatureStore，不下单、不触碰 OMS。
- Lifespan 自动启动默认关闭；仅当 `BINANCE_OHLCV_INGESTION_ENABLED` 为 `1|true|yes|on` 时使用以下环境变量创建 worker request：
  - `BINANCE_OHLCV_SYMBOLS`
  - `BINANCE_OHLCV_FEATURE_VERSION`
  - `BINANCE_OHLCV_INTERVAL`
  - `BINANCE_OHLCV_LOOKBACK_HOURS`
  - `BINANCE_OHLCV_POLL_SECONDS`
  - `BINANCE_OHLCV_LIMIT`

### 8.3 Allocation / Autopilot

策略仓位配置标准字段：

- `strategy_id`
- `deployment_id`
- `allocation_mode`: `ABSOLUTE_NOTIONAL` 或 `PERCENT_OF_NAV`
- `max_notional`
- `target_weight`
- `hard_cap_notional`
- `nav_source`: `account_equity`、`paper_nav` 或 `manual`
- `manual_nav`
- `basis_nav`
- `configured_notional`
- `effective_max_notional`
- `max_symbol_exposure`
- `max_portfolio_weight`
- `min_confidence`
- `allow_short`
- `priority`
- `enabled`

字段语义：

- `deployment_id` 是仓位预算主键；同一 `strategy_id` 的不同运行实例必须独立配置预算。
- `allocation_mode=ABSOLUTE_NOTIONAL` 时，旧字段 `max_notional` 仍表示该 deployment 的最终 committed notional budget。
- `StrategyAllocationProfileUpdateRequest.max_notional` 在比例模式可为 `null` 或省略；绝对金额模式缺失时必须返回 422。
- `allocation_mode=PERCENT_OF_NAV` 时，后端必须用 `basis_nav * target_weight` 计算 `configured_notional`，再受 `hard_cap_notional` 裁剪得到 `effective_max_notional`。
- 为兼容现有 `CapitalAllocator` 和旧前端，`StrategyAllocationProfile.max_notional` 始终等于后端解析后的 `effective_max_notional`，不得由前端直接计算后信任。
- `basis_nav` 必须来自可验证来源：`manual_nav`、指定 deployment 的最新 paper NAV，或 deployment 绑定账户的 account equity；比例模式无法取得合法 NAV 时必须 fail-closed 并拒绝保存 profile。
- `nav_source=paper_nav` 的 API 写入路径必须先读控制面内存 NAV series，再 fallback 到 `nav_points` PostgreSQL 持久化读模型；deployment_id 查不到且 deployment 绑定 `strategy_id` 时，可以按 strategy_id 兼容回查。
- `manual_nav` 仅允许作为显式人工输入的 NAV 来源，不得被系统静默填充。
- 前端创建新 profile 时 `allow_short` 默认必须为 `false`；只有用户显式勾选后才允许发送 `allow_short=true`。
- `configured_notional` 表示模式计算出的原始目标额度，`effective_max_notional` 表示裁剪后的 OMS 前置执行额度。
- 每次 profile 更新必须写入 `allocation.profile_updated` 控制面事件，payload 至少包含 `deployment_id`、`strategy_id`、`old_profile`、`new_profile`、`allocation_mode`、`basis_nav`、`effective_max_notional`、`updated_by`。

每次分配链路必须记录 `AllocationTrace`，包含 `raw_requested_size`、`risk_sized_qty`、`allocated_qty`、`final_order_qty`、`allocation_decision`、`reject_or_clip_reason`。

`StrategyRunner` 的 OMS 前置分配契约：

- 构造函数可注入 `capital_allocator: CapitalAllocator | None` 与 `allocation_management: AllocationManagementService | None`；未注入 `allocation_management` 时使用控制面默认存储。
- 分配门禁执行顺序固定为：策略产生 `Signal` -> KillSwitch/RiskMode/资源限制 -> `CapitalAllocator` -> OMS callback。未配置 allocation profile 且未注入 allocator 时保持旧行为，不拦截信号。
- 每个开仓信号都会按 `deployment_id` 热读取最新 `StrategyAllocationProfile`，因此 `upsert_profile()` 的 `enabled`、`allocation_mode`、`target_weight`、`max_notional/effective_max_notional`、`max_symbol_exposure`、`min_confidence`、`allow_short` 变更必须在下一次 tick 生效。
- 信号方向映射：`BUY`/`LONG` -> allocator `LONG`，`SHORT` -> allocator `SHORT`；平仓类信号不进入 allocator。
- `raw_requested_size` 表示原始请求名义金额 `abs(quantity * price)`；`risk_sized_qty` 表示进入 allocator 前的数量；`allocated_qty` 和 `final_order_qty` 表示 allocator 决策后的最终下单数量。
- `allocation_decision=approved` 时按原数量进入 OMS；`clipped` 时必须先把 `Signal.quantity` 改为 `final_order_qty` 再调用 OMS；`rejected` 时不得调用 OMS。
- `StrategyAllocationProfile.max_notional` 在 `StrategyRunner` 接入中是 **per-deployment committed notional budget**；它映射到 `CapitalAllocatorConfig.total_exposure_budget`，但不得解释为全组合总预算。组合级预算应通过单独 portfolio profile 或上层风险预算表达。
- `StrategyAllocationProfile.current_notional` 只表示 OMS callback 成功后的 committed notional；OMS 前的 approved/clipped 信号只能写入进程内 in-flight reservation，不得提前增加 `current_notional`。
- `CapitalAllocator` state 中 `total_exposure` = 当前 deployment 的 committed notional + in-flight reservation；`positions[symbol]` 和 same-direction exposure = 当前 symbol 的 committed exposure + in-flight reservation；无 symbol 的 net exposure 保留为当前 runtime 的全组合净敞口投影。
- approved/clipped 的名义金额在调用 OMS 前通过 portfolio-wide `asyncio.Lock` 保护的运行时 reservation 账本预留；该锁必须覆盖跨 symbol 的 portfolio budget / net exposure 投影，避免并发信号穿透组合级限制。OMS 返回 truthy 后才提交为 committed exposure 并增加 `current_notional`，OMS 返回 falsy 或抛异常时只释放 reservation，不得修改 committed notional。
- approved/clipped/rejected 均写入 `AllocationTrace`，其中 `reject_or_clip_reason` 只在 rejected/clipped 时必填；approved 可为 `None`。

组合自动控制器输出 `PortfolioAutopilotDecision`，动作值域为 `START`、`PAUSE`、`RESUME`、`STOP`、`REDUCE_ALLOCATION`、`DISABLE_ALLOCATION`。所有自动动作必须写入 `portfolio_autopilot.decision` 事件。

### 8.4 Market Risk Contract

市场无关风控契约是 Core / Policy / Persistence 之间的标准风险语言；Crypto、A 股、期货等市场规则必须作为 specialization 或 plugin 挂载在该契约之下，不能把单一市场语义扩散为平台默认命名。

新增 Core 内部通用 DTO 必须使用以下标准字段：

| 字段 | 含义 |
|------|------|
| `asset_class` | 资产类别，如 `crypto`、`cn_stock`、`futures` |
| `venue` | 交易场所或账户通道，如 `binance`、`sse`、`szse` |
| `risk_price` | 风控估值价格；crypto futures 可由 `mark_price` 映射而来，A 股可用参考价/最新可交易价 |
| `notional` | `abs(qty) * risk_price` 或订单风险名义价值 |
| `group` | 组合风险聚合分组；crypto 可映射 cluster，A 股可映射行业、主题、指数或风格因子 |
| `metadata` | 市场特有字段载体；如强平价、杠杆、T+1 可卖数量、涨跌停价，不得反向污染通用字段 |

新增跨模块类型：

| 类型 | 所属层 | 责任 |
|------|--------|------|
| `AssetClass` | Core domain model | 标准资产类别枚举，禁止用 `Crypto*` 名称表达通用资产类别 |
| `MarketInstrumentSpec` | Core domain model | 交易规则的市场无关形态，如 tick、step、min_qty、min_notional、可选 lot/涨跌停 metadata |
| `MarketAccountRisk` | Core domain model | 账户风险通用形态，如 equity、available_cash、currency、venue |
| `MarketPositionRisk` | Core domain model | signed 持仓、入场价、风控价格与市场特有 metadata |
| `MarketOpenOrderRisk` | Core domain model | 在途订单的标准风险形态，使用 `cl_ord_id` / `qty` / `filled_qty` |
| `MarketRiskBudget` | Core domain model | symbol、group、total 等市场无关预算 |
| `MarketRiskSnapshot` | Core domain model | pre-trade gate 的市场无关风险输入快照 |
| `MarketRiskAuditEvent` | Core/Persistence DTO | PG-first 风险审计事件标准字段 |
| `MarketRiskAuditRepository` | Persistence adapter | PG-first 持久化 `risk:market` 审计事件；PG 不可用时只允许按配置回退控制面事件流 |

规则：

- `CryptoRiskSnapshot`、`CryptoInstrumentSpec` 等类型继续保留，但必须视为 crypto specialization；跨市场新能力不得直接依赖 `CryptoRisk*` 作为通用契约。
- `CryptoInstrumentSpec` 必须能转换为 `MarketInstrumentSpec`；合约专属字段如 leverage bracket、liquidation price 只能进入 `metadata` 或 crypto plugin。
- `ExchangeRuleGuard` 的核心校验只依赖通用 instrument spec 字段，不得依赖 Binance 或 Crypto 命名。
- `risk:market` 审计事件标准字段固定为 `stream_key`、`event_type`、`schema_version`、`trace_id`、`ts_ms`、`asset_class`、`venue`、`account_id`、`payload`。
- `decision_trace_id` 是业务决策链路 ID；进入 `MarketRiskAuditEvent.trace_id` 时必须同时写入 payload 的 `decision_trace_id`，便于 API/前端在只看 payload 时仍能关联同一决策链。
- PG-first 风险审计表默认命名为 `risk_audit_events`；crypto 页面可继续以 `stream_key=risk:crypto` 过滤展示，但不得新建只服务 crypto 的平台级审计契约。
- `MarketRiskAuditRepository.append(event)` 必须返回兼容 `EventEnvelope` 的 dict；`list_events(stream_key, event_type, trace_id, since_ts_ms, limit)` 必须优先查询 PG，PG 不可用或写入失败时回退控制面内存事件流。
- 回测引擎适配器必须通过 `DataProviderPort` 获取历史数据；具体数据源如 Binance、A 股行情源只能在 Adapter/Service 装配层注入，不能在 engine 内部直接实例化。

### 8.5 Crypto Risk Gate

数字货币独立风控使用标准 DTO 将策略意图、账户风险快照、交易所规则与在途订单隔离开。策略只能提交 `Signal` / trade intent，不能直接决定最终下单或突破风控预算。

新增 Core 内部 DTO 必须使用以下标准字段：

| 字段 | 含义 |
|------|------|
| `cl_ord_id` | 在途订单的客户端订单 ID；Adapter 边界负责从 `clientOrderId` 转换 |
| `qty` | 标的数量，持仓为带方向 signed qty，订单为正数量 |
| `filled_qty` | 在途订单已成交数量 |
| `mark_price` | 合约保证金与强平风险使用的标记价格 |
| `notional` | `abs(qty) * mark_price` 或订单风险名义价值 |
| `initial_margin` | 初始保证金占用估算 |
| `maintenance_margin` | 维持保证金估算 |
| `margin_ratio` | 维持保证金 / 保证金余额 |
| `liquidation_buffer_ratio` | 与强平价的距离比例；缺失时必须 fail-closed 或由配置显式允许 |
| `reduce_only` | 只减仓订单；风控不得把未成交 reduce-only 订单提前计入风险释放 |

新增跨模块类型：

| 类型 | 所属层 | 责任 |
|------|--------|------|
| `CryptoInstrumentSpec` | Core domain model | 交易所规则的内部标准形态，如 tick、step、min_notional |
| `LeverageBracket` | Core domain model | 合约名义价值分层、最大杠杆和维持保证金率 |
| `CryptoPositionRisk` | Core domain model | signed 持仓、入场价、标记价、杠杆与可选强平价 |
| `OpenOrderRisk` | Core domain model | 在途订单的标准风险形态，使用 `cl_ord_id` / `qty` |
| `CryptoRiskSnapshot` | Core domain model | pre-trade gate 的唯一风险输入快照 |
| `CryptoRiskBudget` | Core domain model | symbol、cluster、total、margin、强平缓冲等账户级预算 |
| `CryptoRiskDataSource` | Service Protocol | 从 Adapter/账户源读取已标准化的账户、规则、持仓、在途订单、mark price |
| `DataSourceCryptoRiskSnapshotProvider` | Service | 聚合 `CryptoRiskDataSource` 输出为 `CryptoRiskSnapshot`，缺关键数据必须 fail-closed |
| `BinanceFuturesRiskDataSource` | Adapter | 调用 Binance USD-M REST，使用 mapper 将原始字段转换为内部 DTO |
| `CryptoRiskRuntimeConfig` | Control Plane config | 从环境变量解析数字货币风控启用状态、Binance USD-M base URL、基础 symbols、预算与 manager 级时间窗口配置 |
| `CryptoRiskRuntimeComponents` | Control Plane runtime wiring | 持有 concrete source、snapshot provider、active `RiskEngine` 与注入 OMS 的 `pre_trade_risk_check` |
| `CryptoRiskRuntimeStatus` | API DTO | 暴露当前是否 enabled/wired/fail_closed、`execution_env`、base URL、基础 symbols、预算和最近错误 |
| `CryptoRiskBudgetUpdateRequest` | API DTO | 运行时热更新风险预算；未填写字段沿用当前值，symbol cap 使用内部标准 symbol |
| `CryptoRiskProbeRequest` | API DTO | 只读联通性检查请求，字段为 `symbols` 与 `requested_by` |
| `CryptoRiskProbeResponse` | API DTO | 只读联通性检查结果，包含 `read_only`、`mode`、`execution_env`、symbols、耗时和逐项检查结果 |
| `PortfolioExposureAggregator` | Core domain service | 基于 `symbol_clusters` 聚合已成交持仓、active open orders 与本次拟下单的 cluster 风险 |

规则：

- Binance 原始字段如 `clientOrderId`、`maintMarginRatio`、`notionalCap` 只能在 Adapter 边界出现，进入 Core 前必须转换为以上 DTO。
- `CryptoRiskSnapshot` 缺失必要价格、规则、账户或 bracket 数据时，pre-trade 风控必须 fail-closed。
- 在途 `reduce_only` 订单不得提前释放风险预算；只有成交事件进入账本后才减少真实风险。
- pre-trade 插件只能返回通过、拒绝或附带裁剪建议，不能直接下单或修改 OMS 状态。
- `OMSCallbackHandler` 可接收 `pre_trade_risk_check: Callable[[Signal], Awaitable[RiskCheckResult]]`；该回调必须在真实下单前执行，返回拒绝或异常时 OMS 必须 fail-closed 且不得调用 broker `place_order`。
- `clientOrderId`、`origQty`、`executedQty`、`positionAmt`、`markPrice` 等 Binance 字段只能出现在 `trader/adapters/binance/*mapper*` 或具体 REST source 中；`trader/services/` 和 `trader/core/` 只能看到 `cl_ord_id`、`qty`、`filled_qty`、`mark_price`。
- `total_notional_cap` 检查需要覆盖账户当前持仓和全部 active open orders；若任一参与计算的 symbol 缺少 mark price，快照提供者必须拒绝构建快照，不能按 0 或跳过处理。
- `cluster_notional_caps` 检查需要通过 `symbol_clusters` 将 symbol 映射到 cluster，并覆盖当前持仓、全部 active open orders 与 proposed order；cluster cap 启用但目标 symbol 未配置 cluster 时必须 fail-closed，不能让未映射 symbol 绕过组合级预算。
- `CRYPTO_CLUSTER_EXPOSURE` 表示组合级 cluster 预算拒绝，KillSwitch 推荐级别为 L1 `NO_NEW_POSITIONS`。
- Control Plane 默认不启用 Binance USD-M 风控 source；只有 `CRYPTO_RISK_ENABLED` 为 `1`、`true`、`yes` 或 `on` 时才实例化 source 并注入 OMS。非法显式布尔值必须启动失败，而不是静默降级为关闭。
- `execution_env` 来自 `BINANCE_ENV`，当前执行适配器默认连接 Binance demo；USD-M 风控 source 的 `mode` 仅描述 `CRYPTO_RISK_FUTURES_BASE_URL` 的只读数据源模式，不代表已启用 Futures 下单。
- 运行时配置环境变量：`CRYPTO_RISK_FUTURES_BASE_URL`、`CRYPTO_RISK_BASE_SYMBOLS`、`CRYPTO_RISK_TOTAL_NOTIONAL_CAP`、`CRYPTO_RISK_SYMBOL_NOTIONAL_CAPS`、`CRYPTO_RISK_SYMBOL_CLUSTERS`、`CRYPTO_RISK_CLUSTER_NOTIONAL_CAPS`、`CRYPTO_RISK_MAX_MARGIN_RATIO`、`CRYPTO_RISK_MIN_LIQUIDATION_BUFFER_RATIO`、`CRYPTO_RISK_TIMEOUT_SECONDS`、`CRYPTO_RISK_PROXY_URL`、`CRYPTO_RISK_MAX_RETRIES`。
- `CRYPTO_RISK_SYMBOL_NOTIONAL_CAPS` 和 `CRYPTO_RISK_CLUSTER_NOTIONAL_CAPS` 格式为 `KEY=DECIMAL` 的逗号分隔列表；`CRYPTO_RISK_SYMBOL_CLUSTERS` 格式为 `SYMBOL=CLUSTER`。symbol 在 Control/Adapter 边界统一标准化为大写无分隔符，cluster 统一大写。
- `CRYPTO_RISK_ENABLED=true` 时缺少 Binance API key/secret 或预算十进制解析失败必须 fail-closed；不得生成无效 `pre_trade_risk_check`。
- `set_pre_trade_risk_check()` 必须支持 OMS handler 已经创建后的 late binding，确保 lifespan 先创建 fill handler 再初始化风险 source 时，后续订单仍会经过独立风控。
- `GET /v1/risk/crypto/runtime` 返回当前 runtime 状态；不得暴露 API key、secret 或签名参数。返回字段包含 `execution_env`，用于区分当前执行环境（本仓库默认 `demo`）和 USD-M 风控 source URL。
- `PATCH /v1/risk/crypto/budget` 只允许更新 `CryptoRiskBudget`，不改变交易所 base URL、凭证或 source 连接；runtime 未启用或未成功 wired 时必须返回冲突/失败，不得假装热更新成功。
- 热更新预算必须重新构建 snapshot provider / pre-trade risk check 并通过 `set_pre_trade_risk_check()` late-bind 到已存在 OMS handler；更新失败必须保持旧 check 或切换为 fail-closed，不能产生空风控。
- `build_crypto_pre_trade_risk_engine()` 构建真实 `RiskEngine`，`build_crypto_pre_trade_risk_check()` 仅保留为返回 `engine.check_pre_trade` 的兼容入口；需要运行时热更新的控制面必须持有 `RiskEngine` 实例。
- `RiskEngine.update_time_window_config()` 必须同时更新内部 `TimeWindowPolicy` 和 `RiskConfig.time_window_config`；`RiskEngine.get_time_window_config()` 返回当前 active policy 配置。
- `GET /v1/risk/time-window/config` 与 `PUT /v1/risk/time-window/config` 的状态源是 `CryptoRiskRuntimeManager`，API route 不得再维护自己的 `_time_window_policy` 单例。
- `PUT /v1/risk/time-window/config` 在 runtime 已 wired 时必须调用 active `RiskEngine.update_time_window_config()`，使已注入 OMS 的 `pre_trade_risk_check` 立即使用新时间窗口；runtime enabled 但未 wired 或缺少 active `RiskEngine` 时必须返回冲突/失败，不得只更新展示配置。
- 预算热更新成功后必须写入控制面事件流：`stream_key=risk:crypto`、`event_type=crypto_risk.budget_updated`，payload 至少包含 `updated_by`、`previous_budget`、`new_budget`、`runtime_before`、`runtime_after`。
- `GET /v1/risk/crypto/budget/audit` 返回上述预算变更审计事件；该查询与通用 `/v1/events?stream_key=risk:crypto` 保持同一事件来源。
- `POST /v1/risk/crypto/probe` 是只读 readiness probe，只允许调用账户风险、mark price、instrument spec、leverage bracket、持仓、在途订单和 venue health 的读取方法；不得下单、撤单、调整杠杆或修改 runtime 配置。
- probe 成功或失败均返回逐项 `checks`；runtime 未 wired 时返回 409，不得尝试临时创建 source 或绕过显式启用配置。
- probe 成功返回后必须写入控制面事件流：`stream_key=risk:crypto`、`event_type=crypto_risk.probe_run`，payload 至少包含 `ok`、`read_only`、`mode`、`execution_env`、`symbols`、`requested_by`、`duration_ms` 和 `checks`。
- `risk:crypto` 是 `risk:market` 审计流的 crypto 过滤视图；payload 继续承载预算更新、probe 结果和后续 pre-trade decision evidence。
- crypto 风控审计查询必须 PG-first：PostgreSQL 可用时从 `risk_audit_events` 按 `stream_key=risk:crypto` 读取，PG 不可用时按配置回退控制面内存事件流；不得因为 PG 短暂不可用而让预算更新/probe 请求 fail-open。
- crypto pre-trade 拒绝必须写入市场无关风险审计：`stream_key=risk:crypto`、`event_type=crypto_risk.pre_trade_rejected`，payload 至少包含 `signal_id`、`strategy_id` 或 `strategy_name`、`symbol`、`signal_type`、`qty`、`price`、`rejection_reason`、`risk_level`、`message`、`details`、`recommended_killswitch_level`。
- pre-trade rejection evidence 必须在 Control/Service wrapper 层写入 `MarketRiskAuditRepository`；`CryptoPreTradeRiskPlugin` 和 Core service 仍保持无 IO。审计写入失败不得改写原始风控结果：已拒绝的信号仍然拒绝，风控回调异常仍然 fail-closed 抛出。
- `GET /v1/risk/crypto/audit` 是 crypto 风控审计的 PG-first 查询入口，支持 `event_type`、`trace_id`、`signal_id`、`since_ts_ms`、`limit`；其中 `signal_id` 基于 payload 过滤，用于定位单个策略信号的 pre-trade evidence。
- `GET /v1/risk/crypto/audit/summary` 是 crypto 风控审计的聚合统计入口，支持 `group_by`（值域：`reason`、`symbol`、`strategy`、`risk_level`）、`since_ts_ms`（时间过滤）、`limit`（分组上限，默认50）和 `event_type`（默认 `crypto_risk.pre_trade_rejected`）。返回格式为 `{ items: [{ key, count, latest_ts_ms, sample_event_id }], total, since_ts_ms }`，其中 `items` 按 count 降序排列。空结果时 `items=[]` 且 `total=0`。分组维度：`reason` 按 `payload.rejection_reason`、`symbol` 按 `payload.symbol`、`strategy` 按 `payload.strategy_id`（见下方 fallback）、`risk_level` 按 `payload.risk_level`。
  - **strategy 分组 fallback**：优先取 `payload.strategy_id`；若 `strategy_id` 为 `None` 或空字符串则 fallback 到 `payload.strategy_name`；两者均为 `None` 或空时归一化为 `"unknown"` 键。
  - **通用归一化**：所有分组维度（reason、symbol、strategy、risk_level）的值若为 `None` 或空字符串，统一归一化为 `"unknown"` 键后参与聚合。

### 8.5.1 Funding/OI 历史窗口风控

数字货币独立风控支持 Funding Rate Z-Score 和 Open Interest 变化率作为历史窗口派生指标。这些指标需要从 FeatureStore 读取历史数据并计算派生值。

新增 Core 内部 DTO：

| 字段 | 含义 |
|------|------|
| `symbol` | 交易对 |
| `current_funding_rate` | 当前资金费率（可选，缺失时为 `null`） |
| `funding_rate_z_score` | 资金费率 Z-Score（相对历史窗口均值）；启用时由 Core 纯计算 |
| `funding_rate_mean` | 历史窗口资金费率均值 |
| `funding_rate_std` | 历史窗口资金费率标准差 |
| `funding_history_count` | 计算 Z-Score 使用的历史样本数 |
| `current_open_interest` | 当前未平仓合约量（可选，缺失时为 `null`） |
| `open_interest_change_rate` | OI 百分比变化率 `(current_oi - mean) / mean * 100`；启用时由 Core 纯计算 |
| `oi_mean` | 历史窗口 OI 均值 |
| `oi_history_count` | 计算变化率使用的历史样本数 |
| `funding_data_stale` | funding 数据过期标志（超过配置阈值未更新） |
| `oi_data_stale` | OI 数据过期标志（超过配置阈值未更新） |
| `data_stale` | **兼容聚合属性**：`funding_data_stale or oi_data_stale` |
| `data_age_ms` | 最新数据相对当前时间的年龄（毫秒） |
| `funding_window_insufficient` | funding 历史窗口不足（样本数 < funding_min_periods） |
| `oi_window_insufficient` | OI 历史窗口不足（样本数 < oi_min_periods） |
| `window_insufficient` | **兼容聚合属性**：`funding_window_insufficient or oi_window_insufficient` |
| `funding_current_missing` | funding 当前值缺失（`current_funding_rate = null`） |
| `oi_current_missing` | OI 当前值缺失（`current_open_interest = null`） |
| `any_funding_missing` | **兼容聚合属性**：任一 funding 条件不满足 |
| `any_oi_missing` | **兼容聚合属性**：任一 OI 条件不满足 |
| `oi_std` | **保留字段**：历史窗口 OI 标准差（当前 change_rate 计算不使用） |
| `latest_funding_ts_ms` | 最新 funding 数据时间戳 |
| `latest_oi_ts_ms` | 最新 OI 数据时间戳 |

新增跨模块类型：

| 类型 | 所属层 | 责任 |
|------|--------|------|
| `CryptoFundingOIRiskMetrics` | Core domain model | Funding/OI 历史窗口派生指标 |
| `FundingOIMetricsProvider` | Service Protocol | 从 FeatureStore 读取历史数据并提供当前 funding/OI 值 |
| `FundingOIWindowCalculator` | Core domain service | 纯计算 funding z-score 和 OI change rate |

规则：

- Funding/OI 历史窗口指标计算必须由 Core domain service 纯函数完成，不得有 IO。
- `FundingOIMetricsProvider` 位于 Service 层，负责从 FeatureStore 读取历史数据并组装当前值。
- `FundingRateZScore` 和 `OIChangeRate` 的 Core 纯计算必须可独立测试，不依赖外部数据源。
- 窗口不足时 `funding_rate_z_score` / `open_interest_change_rate` 返回 `None`，不得 fail-open。
- 数据过期（超过配置 `max_data_age_seconds`）时 `data_stale=True`，风控启用该指标时必须 fail-closed。
- `CryptoRiskSnapshot` 包含可选 `funding_oi_metrics: dict[str, CryptoFundingOIRiskMetrics]`。
- 缺 funding 或 OI 数据时只影响对应启用阈值的检查，其他风控继续生效。
- `CryptoPreTradeRiskPlugin` 必须消费已启用的 Funding/OI budget 阈值；当 `max_abs_funding_rate_z_score` 或 `max_abs_open_interest_change_rate` 启用时，对应指标缺失、过期、窗口不足或超过阈值必须拒绝并返回 `CRYPTO_FUNDING_OI_RISK`。
- `CRYPTO_FUNDING_OI_RISK` 属于 pre-trade fail-closed 拒绝原因，建议 KillSwitch 级别为 `L1_NO_NEW_POSITIONS`。
- `CryptoRiskBudget` 支持以下新字段：
  - `max_abs_funding_rate_z_score: Decimal`：资金费率 Z-Score 最大绝对值
  - `max_abs_open_interest_change_rate: Decimal`：OI 变化率最大绝对值
  - `funding_history_window: int`：计算 Z-Score 的历史窗口大小（默认 20）
  - `oi_history_window: int`：计算 OI 变化率的窗口大小（默认 20）
  - `funding_min_periods: int`：计算 Z-Score 最小样本数（默认 10）
  - `oi_min_periods: int`：计算 OI 变化率最小样本数（默认 10）
  - `max_data_age_seconds: int`：数据最大有效期（默认 24 * 3600）

**后续计划接入**（运行时环境变量，待 P4.8 实现）：
- `CRYPTO_RISK_MAX_ABS_FUNDING_RATE_Z_SCORE`
- `CRYPTO_RISK_MAX_ABS_OPEN_INTEREST_CHANGE_RATE`
- `CRYPTO_RISK_FUNDING_HISTORY_WINDOW`
- `CRYPTO_RISK_OI_HISTORY_WINDOW`
- `CRYPTO_RISK_FUNDING_MIN_PERIODS`
- `CRYPTO_RISK_OI_MIN_PERIODS`
- `CRYPTO_RISK_MAX_DATA_AGE_SECONDS`

### 8.5.2 Funding/OI Runtime Contract（阶段3生产数据接线）

**数据源接口**：

| Protocol | 位置 | 职责 |
|----------|------|------|
| `FundingOIHistoryPort` | `trader/services/funding_oi_metrics_provider.py` | 从 FeatureStore 读取历史 Funding Rate 和 OI 数据 |
| `CurrentFundingOIPort` | `trader/services/funding_oi_metrics_provider.py` | 获取当前 Funding Rate 和 OI 及最新时间戳 |
| `FundingOIMetricsProvider` | Service | 聚合历史 + 当前数据，调用 Core 计算器 |

**数据源契约**：

| 数据源 | 接口 | Freshness 要求 | 失败处理 |
|--------|------|----------------|----------|
| 历史 Funding Rate | `FundingOIHistoryPort.read_funding_history()` | 必须覆盖 `funding_history_window` 配置的天数 | 数据不足时返回空列表，设置 `funding_window_insufficient=True` |
| 历史 OI | `FundingOIHistoryPort.read_oi_history()` | 必须覆盖 `oi_history_window` 配置的天数 | 数据不足时返回空列表，设置 `oi_window_insufficient=True` |
| 当前 Funding Rate | `CurrentFundingOIPort.get_current_funding_rate()` | 必须返回最新 Funding Rate | 缺失时返回 `None`，设置 `funding_current_missing=True` |
| 当前 OI | `CurrentFundingOIPort.get_current_open_interest()` | 必须返回最新 OI | 缺失时返回 `None`，设置 `oi_current_missing=True` |
| 最新 Funding 时间戳 | `CurrentFundingOIPort.get_latest_funding_ts_ms()` | 必须返回数据时间戳 | 缺失时返回 `0` |
| 最新 OI 时间戳 | `CurrentFundingOIPort.get_latest_oi_ts_ms()` | 必须返回数据时间戳 | 缺失时返回 `0` |

**Freshness 要求**：

| 场景 | 判断标准 | 处理行为 |
|------|----------|----------|
| Funding 数据新鲜 | `current_ts_ms - latest_funding_ts_ms <= max_data_age_seconds` | `funding_data_stale=False` |
| Funding 数据过期 | `current_ts_ms - latest_funding_ts_ms > max_data_age_seconds` | `funding_data_stale=True` |
| OI 数据新鲜 | `current_ts_ms - latest_oi_ts_ms <= max_data_age_seconds` | `oi_data_stale=False` |
| OI 数据过期 | `current_ts_ms - latest_oi_ts_ms > max_data_age_seconds` | `oi_data_stale=True` |
| Funding 窗口充足 | `len(funding_history) >= funding_min_periods` | 可计算 Z-Score |
| Funding 窗口不足 | `len(funding_history) < funding_min_periods` | `funding_rate_z_score=None`，`funding_window_insufficient=True` |
| OI 窗口充足 | `len(oi_history) >= oi_min_periods` | 可计算变化率 |
| OI 窗口不足 | `len(oi_history) < oi_min_periods` | `open_interest_change_rate=None`，`oi_window_insufficient=True` |

**fail-closed 行为矩阵**：

| 阈值状态 | 数据状态 | 指标状态 | 风控行为 |
|----------|----------|----------|----------|
| funding 阈值**启用** | funding 数据**过期** | - | **REJECT** + `CRYPTO_FUNDING_OI_RISK` |
| funding 阈值**启用** | funding **窗口不足** | - | **REJECT** + `CRYPTO_FUNDING_OI_RISK` |
| funding 阈值**启用** | funding **当前值缺失** | - | **REJECT** + `CRYPTO_FUNDING_OI_RISK` |
| funding 阈值**启用** | - | `funding_rate_z_score` **超过阈值** | **REJECT** + `CRYPTO_FUNDING_OI_RISK` |
| funding 阈值**禁用** | funding 数据缺失/过期 | - | **通过**（不检查 funding） |
| OI 阈值**启用** | OI 数据**过期** | - | **REJECT** + `CRYPTO_FUNDING_OI_RISK` |
| OI 阈值**启用** | OI **窗口不足** | - | **REJECT** + `CRYPTO_FUNDING_OI_RISK` |
| OI 阈值**启用** | OI **当前值缺失** | - | **REJECT** + `CRYPTO_FUNDING_OI_RISK` |
| OI 阈值**启用** | - | `open_interest_change_rate` **超过阈值** | **REJECT** + `CRYPTO_FUNDING_OI_RISK` |
| OI 阈值**禁用** | OI 数据缺失/过期 | - | **通过**（不检查 OI） |

**关键约束**：
- funding 和 OI **独立计算**，互不影响：
  - 缺 funding 不影响 OI 指标检查
  - 缺 OI 不影响 funding 指标检查
- `current_funding_rate=None` 和 `current_open_interest=None` 不得转成 `0.0` 制造虚假 Z-Score。
- `open_interest_change_rate` 是百分比变化率 `(current_oi - mean) / mean * 100`，不是 Z-Score。
- Adapter/Service 层读取数据，Core 层只消费 snapshot。
- 单元测试不得访问真实网络，必须用 fake provider。

**阈值启用判断**：
```
funding_threshold_enabled = budget.max_abs_funding_rate_z_score is not None and budget.max_abs_funding_rate_z_score > 0
oi_threshold_enabled = budget.max_abs_open_interest_change_rate is not None and budget.max_abs_open_interest_change_rate > 0
```

### 8.6 StrategyCodeView

`GET /v1/strategies/{strategy_id}/code/view` 是 Strategy Management 详情页使用的只读源码视图。

字段：

| 字段 | 含义 |
|------|------|
| `strategy_id` | 策略模板 ID |
| `source_type` | `saved_code` 或 `module_entrypoint` |
| `code` | 可展示源码内容 |
| `code_version` | saved code 版本；模块源码为 `null` |
| `checksum` | 源码 SHA256 |
| `module_path` | 模块 entrypoint 的 Python module；saved code 为 `null` |
| `entrypoint` | 注册表中的原始 entrypoint；saved code 为 `null` |
| `created_at` / `created_by` / `notes` | saved code 元数据；模块源码为 `null` |

解析规则：

- 优先返回 `Strategy Lab` 保存的最新 `StrategyCodeVersion`，`source_type=saved_code`。
- 若无 saved code，则读取注册策略的 `trader.*` module entrypoint 源码，`source_type=module_entrypoint`。
- 只允许读取本仓库 `trader` 包内 `.py` 文件；`dynamic:*` 且无 saved code 时返回 404。
- `/code/view` 必须固定在 `/code/{code_version}` 路由之前，避免 `view` 被当成版本号解析。

### 8.7 Risk Sizing Decision（P5）

将风控从"通过/拒绝"升级为"给出最大安全下单量"，为后续 OMS 裁剪提供依据。

**第一阶段执行策略**：只计算，不自动裁剪下单。plugin 仍返回 `reject` / `pass`，details 中附带 `max_allowed_qty`；后续由 OMS 使用 `final_qty`。

#### 8.7.1 新增 Core DTO

**RiskSizingDecision**：

| 字段 | 含义 |
|------|------|
| `requested_qty` | 策略原始请求数量 |
| `normalized_qty` | 经过 exchange rule 归一化后的数量 |
| `max_allowed_qty` | 当前风控快照下允许的最大数量 |
| `final_qty` | 最终建议数量（第一阶段等同于 `max_allowed_qty`） |
| `decision` | 决策类型：`approve`（通过）/ `clip`（裁剪后通过）/ `reject`（拒绝）/ `close_only`（只允许减仓） |
| `reason` | 决策原因（英文 slug） |
| `limiting_factor` | 最先卡住数量的约束名称（如 `symbol_cap`、`total_cap`、`margin_limit`） |
| `constraints` | 所有约束推导的最大数量列表，每个约束包含 `{ constraint_type, max_qty, current_value, limit_value, passed }` |
| `trace_id` | 跨链路追踪 ID |

#### 8.7.2 RiskSizingEngine（Core domain service）

位于 `trader/core/domain/services/risk_sizing_engine.py`，职责：

- 接收 `Signal` + `CryptoRiskSnapshot`
- 按顺序计算每个约束的最大允许数量：
  1. `symbol_cap`：基于 `symbol_notional_caps` 和当前符号敞口
  2. `total_cap`：基于 `total_notional_cap` 和当前总敞口
  3. `cluster_cap`：基于 `cluster_notional_caps` 和当前 cluster 敞口
  4. `margin_limit`：基于 `max_margin_ratio` 和账户余额
  5. `funding_oi_coefficient`：基于 Funding/OI 系数（后续 P4.8 接入）
  6. `exchange_rule`：基于 `ExchangeRuleGuard` 的最小值
- 取所有约束的最小值作为 `max_allowed_qty`
- 输出 `RiskSizingDecision`，包含完整约束列表用于可解释性

#### 8.7.3 CryptoPreTradeRiskPlugin 扩展

- 保留现有 `RiskCheckResult` 返回逻辑（reject / pass）
- 在 `details` 中增加 `risk_sizing_decision: RiskSizingDecision` 字段
- 当 `max_allowed_qty < requested_qty` 时，拒绝原因中说明裁剪建议
- 第一阶段不自动裁剪，OMS 收到拒绝后可自行决定是否使用 `max_allowed_qty` 裁剪后重试

#### 8.7.4 测试要求

- symbol cap 推导最大 qty
- total cap 推导最大 qty
- cluster cap 推导最大 qty
- margin cap 推导最大 qty
- 多个约束取最小值
- `requested_qty` 为 0 或负数时 reject
- 窗口不足或数据缺失时不影响其他约束计算

#### 8.7.5 RiskSizingDecision 决策语义与 fail-closed 约束

**决策类型语义**：

| Decision | Broker 收到订单 | OMS 使用数量 | 审计要求 |
|----------|----------------|--------------|----------|
| `APPROVE` | 是 | `requested_qty`（或 `normalized_qty`） | 记录 requested_qty |
| `CLIP` | 是 | **`final_qty`**（必须） | 记录 `requested_qty` 和 `final_qty` |
| `REJECT` | **否** | 不适用 | 记录 `requested_qty` 和 `rejection_reason` |
| `CLOSE_ONLY` | **否**（仅减仓信号例外） | 仅当 `is_close_signal=True` 时允许 `final_qty` | 记录信号类型和拒绝原因 |

**CLIP 语义澄清（关键）**：
- `CLIP` 不再被当作普通 reject。它代表"允许下单，但**必须**使用 `final_qty`"。
- `REJECT` 才代表 broker 不得收到任何订单。
- `final_qty` 必须通过 `max_allowed_qty` 计算，不得由 OMS 重新计算。
- OMS 不允许绕过 `final_qty` 使用原始 `requested_qty`。

**fail-closed 约束**：
- `final_qty <= 0` 或 `final_qty is None` 时必须返回 `REJECT`，不得返回 `CLIP`。
- `normalized_qty <= 0` 时必须返回 `REJECT`，不得返回 `CLIP`。
- 缺少关键风控数据时（mark price、instrument spec、account data）必须返回 `REJECT`，不得补 0 或猜默认值。
- `except: pass` 静默通过是禁止的。

**迁移期兼容**：
- 旧实现可能使用 `passed=False + risk_sizing_decision` 表示裁剪。
- 新实现必须产出新语义：`CLIP` = `passed=True` + `decision=CLIP` + `final_qty < requested_qty`。
- 迁移期内测试必须覆盖两种语义路径，确保向后兼容。

**live 与 backtest 一致性**：
- `RiskSizingEngine.calculate(signal, snapshot, trace_id)` 是纯计算入口，输出 `RiskSizingDecision`。
- live OMS 和 backtest RiskEngine 必须共用 `RiskSizingEngine.calculate(...)` 的结果。
- 禁止在 OMS 层重新实现 sizing 数学，只能消费核心层决策。

#### 8.7.6 验收标准

每个 rejection 都能解释：
- `requested qty` 是多少
- `max_allowed_qty` 是多少
- `limiting_factor` 是哪个约束最先卡住
- 所有 `constraints` 列表及其推导过程

CLIP 订单必须：
- 在审计中同时记录 `requested_qty` 和 `final_qty`
- broker 实际收到 `final_qty`，不得是原始数量

### 8.8 Risk Mode 状态机（P6）

将风控从"单笔订单控制"升级为"账户运行模式控制"。

#### 8.8.1 新增 Core DTO

**RiskMode 枚举**：

| 值 | 名称 | 含义 | allows_new_positions | allows_reduce_only | blocks_all_orders |
|----|------|------|---------------------|-------------------|------------------|
| 0 | NORMAL | 正常交易 | True | True | False |
| 1 | NO_NEW_POSITIONS | 禁止新开仓 | False | True | False |
| 2 | CLOSE_ONLY | 只允许平仓 | False | True | False |
| 3 | CANCEL_ALL_AND_HALT | 取消所有订单并暂停 | False | False | True |
| 4 | LIQUIDATE_AND_DISCONNECT | 平仓并断开连接 | False | False | True |

### 8.8.2 阶段4保证金与强平模型契约（P4）

阶段4目标是把当前近似模型提升为交易所语义模型。计算仍放在 core domain service。

#### 8.8.2.1 新增 Core 类型

**MarginRiskCalculator（Core domain service）**：

位于 `trader/core/domain/services/margin_risk_calculator.py`，职责：
- 接收 `CryptoAccountRisk` + `CryptoPositionRisk` + `list[LeverageBracket]`
- 计算 initial_margin、maintenance_margin、margin_ratio
- 选择正确的 leverage bracket tier

**MarginRiskResult**：

| 字段 | 含义 |
|------|------|
| `ok` | 评估是否通过 |
| `notional` | 名义价值 `abs(qty) * mark_price` |
| `initial_margin` | 初始保证金 `notional / effective_leverage` |
| `maintenance_margin` | 维持保证金 `max(0, notional * maint_margin_ratio - maint_amount)` |
| `margin_ratio` | 维持保证金 / 保证金余额 |
| `bracket` | 选中的 leverage bracket |
| `rejection_reason` | 失败原因（如有） |

**LiquidationPriceResult**：

| 字段 | 含义 |
|------|------|
| `ok` | 评估是否通过 |
| `liquidation_price` | 强平价（交易所语义） |
| `buffer_ratio` | 距离强平价的距离比例 `(mark_price - liq_price) / mark_price` |
| `effective_initial_margin` | 有效初始保证金（含费用估算） |
| `effective_maintenance_margin` | 有效维持保证金（扣减费用后） |
| `funding_fee_estimate` | 资金费率估算 |
| `taker_fee_estimate` | Taker 手续费估算 |
| `slippage_estimate` | 滑点估算 |
| `rejection_reason` | 失败原因（如有） |

**FeeBufferConfig**：

| 字段 | 含义 | 默认值 |
|------|------|--------|
| `funding_rate` | 资金费率 | `0.0001`（0.01%） |
| `taker_fee_rate` | Taker 手续费率 | `0.0004`（0.04%） |
| `slippage_bps` | 滑点（基点） | `5` bps |
| `funding_interval_hours` | 资金费结算周期（小时） | `8` |

#### 8.8.2.2 公式假设（必须写入文档）

**initial_margin 计算**：
```
effective_leverage = min(position.leverage, bracket.initial_leverage)
initial_margin = notional / effective_leverage
```

**maintenance_margin 计算**：
```
maintenance_margin = max(0, notional * bracket.maint_margin_ratio - bracket.maint_amount)
```

**margin_ratio 计算**：
```
margin_ratio = maintenance_margin / account.margin_balance
```

**liquidation_price 计算（long 仓位）**：
```
entry_notional = abs(qty) * entry_price
effective_initial_margin = entry_notional / effective_leverage
effective_maintenance_margin = max(0, notional * maint_margin_ratio - maint_amount) + fee_buffer
liquidation_price =
  (entry_notional - effective_initial_margin - maint_amount + fee_buffer)
  / (abs(qty) * (1 - maint_margin_ratio))
```

**liquidation_price 计算（short 仓位）**：
```
entry_notional = abs(qty) * entry_price
effective_initial_margin = entry_notional / effective_leverage
effective_maintenance_margin = max(0, notional * maint_margin_ratio - maint_amount) + fee_buffer
liquidation_price =
  (entry_notional + effective_initial_margin + maint_amount - fee_buffer)
  / (abs(qty) * (1 + maint_margin_ratio))
```

**liquidation_buffer_ratio 计算**：
```
buffer_ratio = (mark_price - liquidation_price) / mark_price  (for long)
buffer_ratio = (liquidation_price - mark_price) / mark_price  (for short)
```

**费用估算**：
```
funding_fee = notional * funding_rate * (funding_interval_hours / 24)
taker_fee = notional * taker_fee_rate  (for opening, not for reducing)
slippage_cost = notional * (slippage_bps / 10000)
```

#### 8.8.2.3 输入必须显式

| 输入 | 来源 | 禁止使用信号 metadata |
|------|------|----------------------|
| `margin_mode` | `CryptoPositionRisk.margin_mode` | 不能依赖信号类型推断 |
| `wallet_balance` | `CryptoAccountRisk.wallet_balance` | 不能用 equity 替代 |
| `unrealized_pnl` | 持仓计算 | 不能静默为 0 |
| `maintenance_bracket` | `list[LeverageBracket]` | 缺失必须 fail-closed |
| `fee_buffer` | `FeeBufferConfig` | 不能硬编码 |

#### 8.8.2.4 fail-closed 约束

- `margin_balance <= 0` → reject，理由 `INVALID_MARGIN_BALANCE`
- `mark_price <= 0` 或 `leverage <= 0` → reject，理由 `INVALID_POSITION_INPUT`
- leverage bracket 缺失或 notional 超出所有 bracket 范围 → reject，理由 `MISSING_LEVERAGE_BRACKET`
- 禁止用空 metrics 或 0 值伪造通过

#### 8.8.2.5 测试要求

- long/short 两个方向的 liquidation buffer 计算正确
- isolated/cross 两种 margin mode 语义区分
- bracket tier 按 notional_floor 正确选择
- missing leverage bracket fail-closed
- funding fee、taker fee、slippage buffer 会降低可用风险预算
- 费用估算计入 effective_maintenance_margin
- 强平价测试必须调用 `MarginRiskCalculator.calculate_liquidation_price()` 生产实现，禁止在测试文件中复制影子公式

### 8.8.3 阶段5盘中与交易后风控契约（P5）

阶段5目标是从"下单前风控"扩展为"持仓生命周期风控"。

#### 8.8.3.1 盘中风控 Monitor 类型

**IntradayRiskMonitor（Core domain service）**：

位于 `trader/core/domain/services/intraday_risk_monitor.py`（新增），职责：
- 接收 runtime/service 显式传入的 margin ratio、mark price 跳变、open order spike、drawdown、venue health、WS silence 等指标
- 检测风险事件后调用 `RiskModeController.escalate_to()`，由 monitor 明确选择目标 RiskMode
- Core 层无 IO；真实 WS/MonitorService 调度只允许在 Service/Control 层完成

**MonitorResult**：

| 字段 | 含义 |
|------|------|
| `event_type` | 事件类型：`margin_ratio`, `mark_price_drop`, `order_spike`, `drawdown`, `venue_degraded`, `ws_silence` |
| `severity` | 严重程度：`LOW`, `MEDIUM`, `HIGH`, `CRITICAL` |
| `triggered` | 是否触发升级 |
| `current_mode` | 当前 RiskMode |
| `escalation_target` | 目标 RiskMode（如有） |
| `trace_id` | 追踪 ID |
| `reason` | 触发原因 |
| `metadata` | 指标快照 |

#### 8.8.3.2 盘中 Monitor 动作矩阵

| Monitor | 触发条件 | 首次触发目标 | 累计触发目标 |
|---------|----------|--------------|--------------|
| `mark_price_drop` | mark price 下跌 >10% | CLOSE_ONLY | LIQUIDATE_AND_DISCONNECT |
| `margin_ratio` | margin_ratio > 80% | CLOSE_ONLY | LIQUIDATE_AND_DISCONNECT |
| `liquidation_buffer` | buffer < 5% | CLOSE_ONLY | LIQUIDATE_AND_DISCONNECT |
| `open_order_spike` | open_orders > 阈值 | CLOSE_ONLY | CANCEL_ALL_AND_HALT |
| `drawdown` | drawdown > 20% | CLOSE_ONLY | LIQUIDATE_AND_DISCONNECT |
| `venue_degraded` | WS silence > 30s | NO_NEW_POSITIONS | CLOSE_ONLY |
| `ws_silence` | WS silence > 60s | CLOSE_ONLY | CANCEL_ALL_AND_HALT |

#### 8.8.3.3 Post-Trade Reconciliation Check

**ReconciliationEngine（Core domain service）**：

位于 `trader/core/domain/services/reconciliation_engine.py`，职责：
- 对比 broker 持仓与 OMS 持仓
- 检测不一致并触发相应动作

**ReconciliationOutcome**：

| 字段 | 含义 |
|------|------|
| `status` | 状态：`CONSISTENT`, `DISCREPANCY`, `HISTORICAL_GAP` |
| `action` | 动作：`NONE`, `ALERT`, `KILLSWITCH_L1` |
| `diff_ratio` | 差异比例 |
| `is_within_tolerance` | 是否在容忍范围内 |

#### 8.8.3.4 Fail-Closed 约束

- PG audit 写入失败时，风控决策仍必须执行，不影响 RiskMode 升级
- 缺少关键风控数据时（mark price、margin_balance 等）fail-closed
- 审计回调异常不得阻止风控状态变更
- 审计回调异常必须记录日志，禁止 `except Exception: pass`

#### 8.8.3.5 幂等性约束

- 同一触发源连续触发，`check_and_escalate()` 每调用一次计数一次
- 模式已升级到 `LIQUIDATE_AND_DISCONNECT` 时不再升级
- 人工干预（`manual_release`）后重置拒绝计数

#### 8.8.3.6 测试要求

- mark price 急跌触发 RiskMode 升级
- open order spike 触发 cancel-all
- WS silence 超时触发 degraded + no-new-positions
- PG audit 不可用时 fail-closed
- 重复风险事件幂等，不重复升级、不重复记账
- 审计事件不可变，包含必要字段
- Monitor 测试必须调用 `IntradayRiskMonitor.check_*()` 生产入口，禁止只直调 `RiskModeController` 冒充盘中监控

#### 8.8.3.7 审计事件字段

每个 `RiskModeAuditEvent` 必须包含：

| 字段 | 含义 |
|------|------|
| `event_type` | 固定为 `risk_mode_changed` |
| `schema_version` | 固定为 `1` |
| `trace_id` | 追踪 ID |
| `ts_ms` | 时间戳 |
| `mode_before` | 升级前模式值 |
| `mode_after` | 升级后模式值 |
| `reason` | 原因 |
| `trigger` | 触发源 |
| `triggered_by` | 触发者（system/operator） |

### 8.8.4 阶段6组合风险增强契约（P6）

阶段6目标是从静态 cap 走向动态组合风险，优先做 deterministic stress risk。

#### 8.8.4.1 新增 Core 类型

**PortfolioRiskEnhancementService（Core domain service）**：

位于 `trader/core/domain/services/portfolio_risk_enhancement.py`，职责：
- 聚合波动率折扣、压力场景、集中度风险评估
- 回测与实盘复用同一逻辑

**VolatilityDiscountService**：

| 字段 | 含义 |
|------|------|
| `VolatilityRegime` | 波动率 regime：`LOW`, `NORMAL`, `HIGH`, `CRISIS` |
| `VolatilityDiscountConfig` | 波动率折扣配置 |

**VolatilityRegime 折扣映射**：

| Regime | 阈值 | 折扣 |
|--------|------|------|
| `LOW` | volatility < 5% | 1.0 (无折扣) |
| `NORMAL` | 5% ≤ volatility < 15% | 0.85 |
| `HIGH` | 15% ≤ volatility < 30% | 0.60 |
| `CRISIS` | volatility ≥ 30% | 0.30 |

**StressScenarioService**：

| 字段 | 含义 |
|------|------|
| `StressScenario` | 压力场景定义 |
| `StressScenarioResult` | 压力场景计算结果 |
| `pnl` | 压力场景方向敏感盈亏；long 下跌为负，short 下跌为正 |

**预定义 Stress Scenario**：

| Scenario | BTC price multiplier | ETH price multiplier | Liquidity Haircut |
|----------|----------------------|----------------------|-------------------|
| `MODERATE_DOWNTURN` | 0.95（-5%） | 0.92（-8%） | 1.0 (无折价) |
| `SEVERE_DOWNTURN` | 0.85（-15%） | 0.80（-20%） | 0.80 |
| `CRISIS` | 0.70（-30%） | 0.60（-40%） | 0.50 |

**ConcentrationRiskService**：

| 字段 | 含义 |
|------|------|
| `ConcentrationThresholds` | 集中度阈值配置 |
| `ConcentrationRiskResult` | 集中度风险结果 |

**默认 Concentration Thresholds**：

| 类型 | 默认阈值 |
|------|----------|
| 单 symbol 集中度 | 30% |
| 单 cluster 集中度 | 50% |
| 单方向集中度 | 80% |
| 相关 group 集中度 | 60% |

#### 8.8.4.2 Stress Scenario 公式

**压力场景损失计算**：
```
stressed_price = base_price * price_multiplier * liquidity_haircut
scenario_pnl = position.qty * (stressed_price - base_price)
loss = max(0, -sum(scenario_pnl))
loss_pct = (loss / original_exposure) * 100
```

**集中度比率计算**：
```
symbol_ratio = symbol_notional / total_notional
cluster_ratio = cluster_notional / total_notional
direction_ratio = direction_notional / total_direction_notional
```

#### 8.8.4.3 输入必须显式

| 输入 | 来源 | 禁止使用默认值 |
|------|------|---------------|
| `positions` | `CryptoRiskSnapshot.positions` | 不能空 |
| `mark_prices` | `CryptoRiskSnapshot.mark_prices` | 不能为空字典 |
| `symbol_clusters` | `CryptoRiskBudget.symbol_clusters` | 缺失 symbol 用 UNCLUSTERED |
| `volatility` | 外部输入（如 30d HV） | 可选，无则不应用折扣 |

#### 8.8.4.4 Fail-Closed 约束

- positions 为空时返回空结果，不抛出异常
- mark_prices 缺失 symbol 时使用 position.mark_price
- mark price / position.mark_price 非正时按 0 风险价格处理，禁止产生负敞口
- 除零操作返回默认零值

#### 8.8.4.5 测试要求

- cluster exposure 加入动态波动率折扣
- stress scenario：BTC -5%、ETH -8%、alt liquidity haircut
- concentration risk：单 symbol、单 cluster、单 direction
- 同一 symbol 多条 position 必须聚合，不得覆盖
- stress loss 必须区分多空方向，short 在下跌场景下不得被错误记为亏损
- 回测侧复用同一组合风险逻辑
- 计算确定性：同一输入产生同一输出

#### 8.8.4.6 剩余风险

- 尚未与 RiskSizingEngine 集成
- volatility 来源尚未接入实时市场数据
- correlation matrix 尚未实现

**RiskModeState**：

| 字段 | 含义 |
|------|------|
| `mode` | 当前模式 |
| `since` | 进入当前模式的时间 |
| `escalation_count` | 升级次数 |
| `last_escalation_reason` | 最后升级原因 |
| `manual_override` | 是否人工干预 |
| `manual_override_by` | 人工干预者 |

**RiskModeAuditEvent**：

| 字段 | 含义 |
|------|------|
| `event_type` | 固定为 `risk_mode_changed` |
| `schema_version` | 固定为 `1` |
| `trace_id` | 跨链路追踪 ID |
| `ts_ms` | 事件时间戳 |
| `mode_before` | 升级前模式值 |
| `mode_after` | 升级后模式值 |
| `reason` | 升级原因 |
| `trigger` | 触发来源 |
| `triggered_by` | 触发者（system/operator） |
| `metadata` | 附加元数据 |

#### 8.8.2 RiskModeController（Core domain service）

位于 `trader/core/domain/services/risk_mode_controller.py`，职责：

- 管理 Risk Mode 状态
- 执行单调升级（只能升不能降）
- P6 暂不实现启动 fail-closed，初始模式默认为 NORMAL
- fail-closed 启动策略由 Control/Runtime 层决定
- 触发来源包括：
  1. 连续 pre-trade rejection
  2. Funding/OI 极端
  3. mark price 缺失
  4. venue health degraded
  5. margin ratio 超阈值
  6. liquidation buffer 过低
  7. PG audit 写入持续失败

关键方法：

| 方法 | 含义 |
|------|------|
| `check_and_escalate(trigger, reason)` | 检查并执行自动升级 |
| `manual_escalate(target, reason, triggered_by)` | 人工升级 |
| `manual_release(target, reason, triggered_by)` | 人工解除（仅限 NORMAL） |
| `force_mode(target, reason, triggered_by)` | 强制设置模式 |
| `can_allow_position(is_reduce_only)` | 检查仓位操作权限 |
| `can_open_new_position()` | 检查新开仓权限 |
| `can_close_position()` | 检查平仓权限 |

升级规则（自动）：

| 拒绝次数 | 目标模式 |
|----------|----------|
| 1 | CLOSE_ONLY |
| 2 | CANCEL_ALL_AND_HALT |
| 3+ | LIQUIDATE_AND_DISCONNECT |

#### 8.8.3 RiskMode 动作矩阵与 OMS 行为约束

**RiskMode 动作矩阵（区分三种命令）**：

| RiskMode | place_order (新下单) | cancel_order / cancel_all | reduce_only liquidation |
|----------|---------------------|---------------------------|------------------------|
| NORMAL | ✅ 允许 | ✅ 允许 | ✅ 允许 |
| NO_NEW_POSITIONS | ❌ 禁止新开仓 | ✅ 允许 | ✅ 允许 |
| CLOSE_ONLY | ❌ 禁止新开仓 | ✅ 允许（撤销现有挂单） | ✅ 允许 |
| CANCEL_ALL_AND_HALT | ❌ 禁止所有下单 | ✅ **必须执行** cancel_all | ✅ 允许（系统强平 actor） |
| LIQUIDATE_AND_DISCONNECT | ❌ 禁止策略订单 | ❌ 禁止 | ✅ **系统强平 actor 允许** |

**各模式 OMS 行为约束**：

**NORMAL (L0)**：
- 按正常 pre-trade 风控执行
- 允许开仓、加仓、减仓、撤单

**NO_NEW_POSITIONS (L1)**：
- 禁止新开净多头/空头（`allows_new_positions=False`）
- 允许减仓（平仓现有持仓）
- 允许取消现有挂单
- StrategyRunner/OMS 必须拦截任何可能导致净敞口增加的订单

**CLOSE_ONLY (L2)**：
- 禁止任何新开仓或加仓
- 只允许 `reduce_only=True` 的订单（减仓/平仓）
- 允许撤销现有挂单（不影响 `reduce_only` 限制）
- 拒绝时应返回 `RiskCheckResult.passed=False` + `rejection_reason=CLOSE_ONLY`

**CANCEL_ALL_AND_HALT (L3)**：
- **必须**先执行 `cancel_all`，撤销所有未成交挂单
- 禁止所有新订单（包括减仓）
- broker 不得收到任何 `place_order` 调用
- 系统强平 actor 可以发出 `reduce_only` 强平单

**LIQUIDATE_AND_DISCONNECT (L3+)**：
- 禁止策略订单（任何 `place_order` 调用）
- 禁止手动撤单
- **系统强平 actor 允许**发出 `reduce_only` 强平单
- 进入强平/减仓流程后停止交易连接

**系统强平 actor 入口字段约束**：
- 放行条件：`signal.metadata["is_system_liquidation"] == True` AND (`signal.is_close_signal()` OR `signal.metadata["reduce_only"] == True`)
- 信号类型约束：必须为减仓信号（CLOSE_LONG / CLOSE_SHORT）或明确设置 `reduce_only=True`
- 开仓信号（LONG / SHORT）即使带有 `is_system_liquidation=True` 也必须拒绝
- 示例：
  ```python
  # 允许的强平信号
  sys_signal = Signal(signal_type=SignalType.CLOSE_LONG, ...)
  sys_signal.metadata["is_system_liquidation"] = True

  # 或使用 reduce_only 标志
  sys_signal = Signal(signal_type=SignalType.LONG, ...)  # 注意：仍需 CLOSE_LONG/CLOSE_SHORT
  sys_signal.metadata["is_system_liquidation"] = True
  sys_signal.metadata["reduce_only"] = True
  ```

**语义约束**：
- `reduce_only liquidation` 只允许系统强平 actor 发出，策略订单不得绕过
- 状态只能单调升级（数字越大越严格），除非人工 `manual_release` 到 `NORMAL`
- 人工 `manual_escalate` 不受自动升级计数限制
- `manual_release` 只能 target 到 `NORMAL`
- 同一 session 内模式只能升级，不能静默降级

**与 KillSwitch 集成**：
- `NO_NEW_POSITIONS` 对应 `KillSwitchLevel.L1_NO_NEW_POSITIONS`
- `CLOSE_ONLY` 对应 `KillSwitchLevel.L2_CLOSE_ONLY`
- `CANCEL_ALL_AND_HALT` 对应 `KillSwitchLevel.L3_FULL_STOP`
- `LIQUIDATE_AND_DISCONNECT` 对应 `KillSwitchLevel.L3_FULL_STOP` + 强平标志
- KillSwitch 推荐级别高于当前 RiskMode 时，必须执行升级

**fail-closed 约束**：
- 当 `recommended_killswitch_level > current_level` 时，必须升级
- RiskMode 返回不明确的权限时，默认 fail-closed（不允许操作）
- 缺少 RiskMode 状态数据时，默认进入 `NO_NEW_POSITIONS`

#### 8.8.4 测试要求

- 状态单调升级（只能升不能降）
- 人工解除需要显式 API
- close-only 拦截开仓，允许减仓
- `CANCEL_ALL_AND_HALT` 及以上拦截所有策略订单；系统强平 actor 的 `reduce_only liquidation` 例外
- 审计事件写入（mode_before、mode_after、trigger、reason）

#### 8.8.5 验收标准

- 状态单调升级（只能升不能降，除非人工解除）
- 人工解除需要显式 API
- CLOSE_ONLY 拦截开仓，允许减仓
- `CANCEL_ALL_AND_HALT` 及以上拦截所有策略订单；系统强平 actor 的 `reduce_only liquidation` 例外
- 每个状态变更都有审计事件

### 8.9 P7 回测风控集成

将真实风控接入回测流程，实现"回测与实盘风控行为一致"。

#### 8.9.0 回测与研究层角色契约

当前系统将研究和回测拆成三类角色：

| 角色 | 当前状态 | 边界 |
|------|----------|------|
| Qlib Research Layer | 已有脚本/桥接文档 | 只产出因子、模型、预测和研究信号，不直接下单 |
| VectorBT Fast Backtest Layer | active implementation | 快速向量化回测、风控前/后权益曲线 |
| EventDrivenRiskReplay | 后续目标 | 生产级订单、账户、风控、OMS replay |
| QuantConnect Lean legacy | historical reference | 不再作为当前 active engine |

Qlib 输出必须先转换为内部 `Signal`，再进入 `RiskEngine.check_pre_trade()`。任何研究层输出都不得绕过 `RiskEngine` 或直接写入执行队列。

#### 8.9.1 设计原则

- 不绕过 RiskEngine：回测必须通过 `risk_engine.check_pre_trade(signal)` 调用完整风控
- 统一入口：回测和实盘使用同一套风控逻辑（日亏损、回撤、持仓数、订单频率、资金、时间窗口等）
- 可模拟：回测环境可注入模拟 RiskEngine，生产环境注入真实 RiskEngine

#### 8.9.2 新增 Core/Service 组件

**BacktestRiskEnginePort（Protocol）**：

```python
class BacktestRiskEnginePort(Protocol):
    async def check_pre_trade(self, signal: Signal) -> RiskCheckResult: ...
```

**BacktestRiskIntegration**：

| 方法 | 含义 |
|------|------|
| `__init__(risk_engine)` | 接收 RiskEngine 实例 |
| `evaluate_signal(signal)` | 评估单个信号，返回 `BacktestSignalResult`（APPROVED/CLIPPED/REJECTED） |
| `evaluate_signals(signals)` | 批量评估信号 |
| `report` | 获取风控报告 `BacktestRiskReport` |
| `reset_report()` | 重置报告 |

**BacktestSignalStatus**：

- `APPROVED`：风控通过
- `CLIPPED`：有 max_allowed_qty 但小于请求量
- `REJECTED`：完全拒绝

**BacktestRiskReport**：

| 字段 | 含义 |
|------|------|
| `total_signals` | 总信号数 |
| `approved_signals` | 通过信号数 |
| `clipped_signals` | 裁剪信号数 |
| `rejected_signals` | 拒绝信号数 |
| `rejection_counts` | 拒绝原因统计 |
| `approved_orders` | 通过订单列表 |
| `clipped_orders` | 裁剪订单列表（含 max_allowed_qty） |
| `rejected_orders` | 拒绝订单列表 |

#### 8.9.3 扩展 BacktestResult 字段

| 字段 | 含义 |
|------|------|
| `raw_signals` | 原始信号列表（风控前） |
| `approved_orders` | 风控通过订单列表（含 effective_qty） |
| `clipped_orders` | 被裁剪的订单列表（含 max_allowed_qty 和 effective_qty） |
| `rejected_orders` | 被拒绝的订单列表 |
| `rejection_reason_counts` | 拒绝原因计数 |
| `max_drawdown_before_risk` | 风控前最大回撤 |
| `max_drawdown_after_risk` | 风控后最大回撤 |
| `risk_adjusted_equity_curve` | 风控后权益曲线 |
| `risk_adjusted_metrics` | 风控后指标（max_drawdown, sharpe_ratio 等） |

#### 8.9.4 P7.1 订单入队层

**RiskAwareOrderProcessor**：

将风控结果转换为可执行订单并加入执行器队列。

| 方法 | 含义 |
|------|------|
| `__init__(risk_integration, executor)` | 接收 BacktestRiskIntegration 和 NextBarOpenExecutor |
| `process_signal_async(signal)` | 异步处理单个信号，返回 ExecutableOrder 或 None |
| `report` | 获取执行报告 RiskAwareExecutionReport |
| `reset_report()` | 重置报告 |

**RiskAwareExecutionReport**：

| 字段 | 含义 |
|------|------|
| `total_signals` | 总信号数 |
| `queued_orders` | 入队订单列表 |
| `approved_queued` | 通过并入队数量 |
| `clipped_queued` | 裁剪并入队数量 |
| `rejected_skipped` | 拒绝跳过数量 |
| `rejected_reasons` | 拒绝原因统计 |

**ExecutableOrder**：

| 字段 | 含义 |
|------|------|
| `original_signal` | 原始信号 |
| `quantity` | 请求数量 |
| `effective_quantity` | 有效数量（裁剪后） |
| `is_clipped` | 是否被裁剪 |
| `max_allowed_qty` | 最大允许数量 |
| `rejection_reason` | 拒绝原因 |
| `risk_check_result` | 风控检查结果 |

**BacktestSignalResult 扩展字段**：

| 字段 | 含义 |
|------|------|
| `effective_quantity` | 有效数量（APPROVED=signal.quantity, CLIPPED=max_allowed_qty, REJECTED=None） |

#### 8.9.5 Fail-Closed 语义

- CLIPPED 状态下 `max_allowed_qty <= 0` 或缺失时 fail-closed，不入队，计入 rejected_skipped
- REJECTED 信号不入执行器队列

#### 8.9.6 使用示例

```python
processor = RiskAwareOrderProcessor(
    risk_integration=integration,
    executor=executor,
)

for signal in signals:
    result = await processor.process_signal_async(signal)
    if result is None:
        # REJECTED，跳过
        pass
    else:
        # APPROVED 或 CLIPPED，已入队
        pass
```

#### 8.9.7 VectorBTAdapterWithRisk

`VectorBTAdapterWithRisk` 在 VectorBT 回测路径中生成两套输入序列：

1. raw plan：策略原始输出转换为 entries/exits/size。
2. risk-adjusted plan：每个信号先进入 `RiskEngine.check_pre_trade(signal)`，再转换为 entries/exits/size。

**关键约束**：

- 不得硬编码 symbol、price、quantity；信号必须来自 `BacktestConfig`、历史 K 线或策略显式输出。
- REJECTED 信号在 risk-adjusted plan 中必须 `entry=False`、`exit=False`、`size=0`。
- CLIPPED 信号必须使用 `effective_quantity` / `max_allowed_qty` 写入 VectorBT `size` 序列。
- `max_drawdown` 保持原始回测含义；风控后回撤写入 `max_drawdown_after_risk` 和 `risk_adjusted_metrics["max_drawdown"]`。

**VectorBTRiskAdapterConfig**：

| 字段 | 含义 |
|------|------|
| `enable_risk_adjustment` | 是否启用风控过滤（默认 True） |
| `include_raw_metrics` | 是否包含原始回测指标（默认 True） |
| `include_risk_adjusted_metrics` | 是否包含风控后指标（默认 True） |
| `default_order_quantity` | 策略输出只有方向时使用的默认数量 |
| `freq` | VectorBT 指标使用的时间频率 |

**VectorBTRiskInputPlan**：

| 字段 | 含义 |
|------|------|
| `raw_signals` | 原始或风控后信号列表 |
| `entries` | VectorBT entry bool 序列 |
| `exits` | VectorBT exit bool 序列 |
| `sizes` | VectorBT size 序列，CLIPPED 使用裁剪后数量 |
| `approved_orders` | 通过订单列表 |
| `clipped_orders` | 裁剪订单列表 |
| `rejected_orders` | 拒绝订单列表 |
| `rejection_reason_counts` | 拒绝原因统计 |

**VectorBTRiskMetrics**：

| 字段 | 含义 |
|------|------|
| `equity_curve` | 权益曲线列表 |
| `max_drawdown` | 最大回撤 |
| `sharpe_ratio` | 夏普比率 |
| `total_return` | 总收益率 |
| `win_rate` | 胜率 |
| `num_trades` | 交易次数 |
| `final_capital` | 最终资金 |

#### 8.9.8 回测报告字段（风控相关）

`risk_adjusted` 和 `event_replay` 回测报告必须在 `metrics` 中包含以下风控证据字段：

| 字段 | 类型 | 含义 |
|------|------|------|
| `approved_orders` | List[Dict] | 通过风控的订单列表 |
| `clipped_orders` | List[Dict] | 被裁剪的订单列表 |
| `rejected_orders` | List[Dict] | 被拒绝的订单列表 |
| `rejection_reason_counts` | Dict[str, int] | 拒绝原因统计 |
| `max_drawdown_before_risk` | float \| None | 风控前最大回撤 |
| `max_drawdown_after_risk` | float \| None | 风控后最大回撤 |
| `risk_adjusted_metrics` | Dict[str, Any] | 风控后指标（sharpe_ratio, max_drawdown 等） |
| `risk_adjusted_equity_curve` | List[float] | 风控后权益曲线 |
| `risk_replay` | Dict \| None | `event_replay` 模式下的回放统计 |

`event_replay` 模式的 `risk_replay` 子字段：
- `approved_orders`, `clipped_orders`, `rejected_orders`, `rejection_reason_counts`
- `raw_signals`: 原始信号列表
- `risk_decisions`: 风控决策轨迹
- `final_positions`: 最终持仓
- `errors`: 回放错误列表

#### 8.9.9 测试要求

- `BacktestRiskIntegration.evaluate_signal()` 调用 `risk_engine.check_pre_trade()`。
- APPROVED / CLIPPED / REJECTED 状态区分正确。
- CLIPPED 订单包含 `max_allowed_qty`，且 `effective_quantity` 进入执行队列或 VectorBT `size`。
- REJECTED 订单不进入 `NextBarOpenExecutor` 队列，也不进入 VectorBT 成交模拟。
- VectorBT 风控路径不能硬编码 `BTCUSDT`、`price=0` 或固定数量。
- 同一信号在相同 snapshot 下，回测风控和实盘风控入口一致。
- `risk_adjusted` 回测必须产生 `approved_orders/clipped_orders/rejected_orders` 字段。
- `event_replay` 回测必须产生 `risk_replay` 字段。
- `raw_only` 回测不产生风控相关字段。

#### 8.9.10 验收标准

- 回测通过 `RiskEngine.check_pre_trade()` 调用完整风控，不复制一套回测专用风控逻辑。
- 回测报告同时包含 `raw_signals`、`approved_orders`、`clipped_orders`、`rejected_orders`、`rejection_reason_counts`。
- 回测报告包含 `risk_adjusted_equity_curve`、`max_drawdown_before_risk`、`max_drawdown_after_risk` 和 `risk_adjusted_metrics`。
- 被拒订单不会进入任何成交模拟路径。
- 被裁剪订单会以裁剪后的数量影响风控后权益曲线。

#### 8.9.11 回测 RiskConfig 已知限制

回测服务的 `RiskConfig` 参数在 MVP 阶段为硬编码默认值，暂不支持调用方覆盖：

| 参数 | 硬编码默认值 | 说明 |
|------|-------------|------|
| `max_daily_loss_percent` | 5.0 | 日内最大亏损阈值 |
| `max_drawdown_percent` | 10.0 | 最大回撤阈值 |
| `max_positions` | 10 | 最大持仓数量 |
| `orders_per_minute_limit` | 60 | 每分钟订单数限制 |

**当前行为**：`BacktestRequest` schema 仅暴露 `risk_mode`（`raw_only` / `risk_adjusted` / `event_replay`），不暴露细粒度风控参数。调用方传入的风控参数请求会被忽略，系统使用上述硬编码默认值。

**影响范围**：
- 仅 `risk_adjusted` 和 `event_replay` 模式使用 `RiskConfig`
- `raw_only` 模式不创建 `RiskEngine`，不受此限制影响

**待办**：在后续迭代中扩展 `BacktestRequest` schema，添加可选的风控参数覆盖字段：
```python
class BacktestRequest(BaseModel):
    risk_mode: BacktestRiskMode = Field(default="risk_adjusted")
    # 未来可扩展：
    max_daily_loss_percent: Optional[float] = None
    max_drawdown_percent: Optional[float] = None
    max_positions: Optional[int] = None
    max_order_rate: Optional[int] = None
```

### 8.10 P8 Demo Fail-Closed 演练

#### 8.10.1 脚本入口

`scripts/rehearse_crypto_risk_runtime.py` 是确定性本地演练脚本，用于验证坏数据、坏状态和审计故障下不会放行订单。该脚本不访问网络、不调用交易所、不创建真实订单。

命令：

```powershell
python scripts/rehearse_crypto_risk_runtime.py --json
```

#### 8.10.2 演练场景

| 场景 | 预期拒绝原因 | 审计要求 |
|------|--------------|----------|
| `mark_price_missing` | `RISK_SYSTEM_ERROR` | 必须捕获 pre-trade rejection audit |
| `leverage_bracket_missing` | `RISK_SYSTEM_ERROR` | 必须捕获 pre-trade rejection audit |
| `open_orders_spike` | `CRYPTO_OPEN_ORDER_EXPOSURE` | 必须捕获 pre-trade rejection audit |
| `funding_oi_data_stale` | `CRYPTO_FUNDING_OI_RISK` | 必须捕获 pre-trade rejection audit |
| `binance_source_timeout` | `RISK_SYSTEM_ERROR` | 必须捕获 pre-trade rejection audit |
| `continuous_duplicate_signal` | `MAX_ORDER_RATE` | 必须捕获 pre-trade rejection audit |
| `close_only_open_signal` | `RISK_MODE_CLOSE_ONLY` | 必须捕获 pre-trade rejection audit |
| `pg_audit_unavailable` | `RISK_SYSTEM_ERROR` | 审计 append 可失败，但风控结果仍必须 reject |

#### 8.10.3 输出契约

JSON 输出字段：

```text
{
  ok: bool,
  scenarios: [
    {
      name: str,
      ok: bool,
      passed: bool,
      rejection_reason: str?,
      order_attempted: bool,
      audit_event_found: bool,
      evidence: object,
      errors: string[]
    }
  ]
}
```

语义：

- `ok=true` 表示所有场景均按预期 fail-closed。
- `passed=false` 且 `order_attempted=false` 是每个失败场景的基本要求。
- 除 `pg_audit_unavailable` 外，所有场景必须有 `audit_event_found=true`。
- `pg_audit_unavailable` 用于证明 PG 审计写入失败时不影响 pre-trade 拒绝结果；该场景必须保留 `audit_append_failed=true` 证据。
- `pg_audit_unavailable` 还必须保留 `audit_append_attempted=true`、`audit_append_attempts>=1`、`audit_append_failures>=1` 证据，避免把“未尝试写审计”误判为“审计写入失败后仍拒绝”。

#### 8.10.4 新增拒绝原因

| RejectionReason | 含义 | KillSwitch 建议 |
|-----------------|------|-----------------|
| `RISK_MODE_CLOSE_ONLY` | 当前账户风险模式为 close-only，拒绝新开仓信号 | `L1_NO_NEW_POSITIONS` |

#### 8.10.5 验收标准

- P8 演练脚本覆盖 mark price 缺失、leverage bracket 缺失、open orders 激增、Funding/OI 数据过期、Binance source 超时、连续重复信号、close-only 开仓信号、PG audit 不可用。
- 每个非 PG 审计故障场景都有 pre-trade rejection audit evidence。
- 所有场景都不产生真实下单，也不模拟订单已发送。
- `funding_oi_data_stale` 必须通过真实 `CryptoPreTradeRiskPlugin` 返回 `CRYPTO_FUNDING_OI_RISK`。
- `continuous_duplicate_signal` 必须通过 `RiskEngine.check_pre_trade()` 返回 `MAX_ORDER_RATE`。

### 8.11 P9 市场规则与 EventDrivenRiskReplay 契约冻结

P9 采用“市场无关规则接口 + 市场专用规则插件”架构。市场无关层只定义
pre-trade rule contract、插件接口、结果格式和 fail-closed 语义；市场专属规则
由 specialization plugin 实现。

#### 8.11.1 MarketRuleIntent

`MarketRuleIntent` 是规则检查输入，不包含任何 A 股或交易所专属固定字段。

| 字段 | 含义 |
|------|------|
| `symbol` | 标准化交易标的 |
| `venue` | 交易场所 |
| `asset_class` | 资产类别，如 `crypto` / `cn_stock` |
| `side` | 买卖方向 |
| `qty` | 请求数量 |
| `price` | 请求价格或参考价格 |
| `order_type` | 订单类型 |
| `timestamp_ms` | 规则检查时间 |
| `account_id` | 账户标识 |
| `metadata` | 市场专属字段载体 |

#### 8.11.2 MarketRuleCheckResult

| 字段 | 含义 |
|------|------|
| `passed` | 是否通过 |
| `violations` | 规则违规列表 |
| `normalized_qty` | 规则归一化后的数量 |
| `normalized_price` | 规则归一化后的价格 |
| `details` | 解释信息，不得包含外部原始字段 |

`MarketRuleViolation` 至少包含 `code`、`message`、`field`、`expected`、`actual`。
插件异常或缺少必要 snapshot 时必须返回 `passed=false`，不得 fail-open。

#### 8.11.3 MarketRulePlugin

`MarketRulePlugin` 接口：

```python
class MarketRulePlugin(Protocol):
    def supports(self, asset_class: AssetClass, venue: str) -> bool: ...
    def check(
        self,
        intent: MarketRuleIntent,
        snapshot: MarketRiskSnapshot,
    ) -> MarketRuleCheckResult: ...
```

市场无关 engine 只负责插件选择、结果聚合和 fail-closed 包装，不得硬编码
T+1、100 股、涨跌停、停牌、午休或 Binance filter 字段。

#### 8.11.4 ChinaStockMarketRulePlugin 边界

A 股规则只允许在 `ChinaStockMarketRulePlugin` 中实现：

| 规则 | 输入来源 | 缺失行为 |
|------|----------|----------|
| 100 股手数 | `metadata.lot_size`，默认 100 | 缺失使用 default_lot_size；非法或 <=0 时 fail-closed |
| T+1 可卖数量 | `metadata.sellable_qty` | fail-closed（MARKET_STATE_MISSING） |
| 涨跌停 | `metadata.limit_up` / `metadata.limit_down` | fail-closed（MARKET_STATE_MISSING） |
| 停牌 | `metadata.is_suspended` | fail-closed（MARKET_STATE_MISSING，required=True） |
| 不可做空 | `metadata.allow_short`，默认 false | fail-open（使用 default_allow_short） |
| 交易阶段 | `metadata.trading_phase` | fail-closed（MARKET_STATE_MISSING） |

配置项：
- `require_market_state=True`：缺失必填市场状态字段时返回 `MARKET_STATE_MISSING`
- `default_lot_size=100`：默认每手股数
- `default_allow_short=False`：默认不允许做空（A 股现货）

布尔字段解析规则：
- 接受 `True/False`、`"true"/"false"`、`"1"/"0"`、`"yes"/"no"`、`"on"/"off"`
- 必填布尔字段缺失返回 `MARKET_STATE_MISSING`
- 无法识别的布尔值返回 `INVALID_BOOL`

violation 代码：
| 代码 | 含义 |
|------|------|
| MARKET_STATE_MISSING | 必填市场状态字段缺失 |
| MARKET_STATE_INVALID | 市场状态格式错误（如非法 trading_phase） |
| INVALID_BOOL | 布尔字段无法解析 |
| INVALID_SIDE | 无法识别的 side 参数 |
| LOT_SIZE | 手数不是 lot_size 整数倍 |
| T1_SELL_LIMIT | 卖出数量超过 T+1 可卖数量 |
| NO_SHORT | 不允许做空且无可卖数量 |
| PRICE_LIMIT_UP | 价格超过涨停价 |
| PRICE_LIMIT_DOWN | 价格低于跌停价 |
| SUSPENDED | 股票停牌 |
| TRADING_PHASE | 非允许交易阶段 |

这些字段不得升级为 `MarketRuleIntent` 或 `MarketRiskSnapshot` 的通用固定字段。

#### 8.11.5 CryptoMarketRulePlugin 边界

Crypto 规则作为 crypto specialization：

- 可包装现有 `ExchangeRuleGuard` 的 tick / step / minNotional / maxQty 语义。
- 不读取或要求 `sellable_qty`、`limit_up`、`limit_down`、`trading_phase` 等 A 股字段。
- 不得引入 T+1、100 股手数、涨跌停、停牌等 A 股语义。

| 规则 | 输入来源 | 缺失行为 |
|------|----------|----------|
| price_tick | `metadata.price_tick`，默认 0.01 | require_market_state=True 时 fail-closed；False 时使用默认值 |
| qty_step | `metadata.qty_step`，默认 0.001 | require_market_state=True 时 fail-closed；False 时使用默认值 |
| min_qty | `metadata.min_qty`，默认 0 | fail-open（使用默认值 0） |
| min_notional | `metadata.min_notional`，默认 0 | fail-open（使用默认值 0） |
| max_qty | `metadata.max_qty`，可选 | fail-open（不检查） |
| max_notional | `metadata.max_notional`，可选 | fail-open（不检查） |

配置项：
- `require_market_state=True`：缺失 price_tick/qty_step 时返回 `MARKET_STATE_MISSING`
- `default_price_tick=0.01`：默认价格步进
- `default_qty_step=0.001`：默认数量步进

violation 代码：
| 代码 | 含义 |
|------|------|
| MARKET_STATE_MISSING | 必填字段缺失 |
| INVALID_DECIMAL | 字段格式错误 |
| INVALID_INSTRUMENT_SPEC | price_tick/qty_step <= 0 |
| INVALID_QTY | 数量 <= 0 或步进归一化后为 0 |
| INVALID_PRICE | 价格 <= 0 |
| MIN_QTY | 数量低于最小值 |
| MAX_QTY | 数量超过最大值 |
| MIN_NOTIONAL | 名义金额低于最小值 |
| MAX_NOTIONAL | 名义金额超过最大值 |
| INVALID_SIDE | 无法识别的 side 参数 |

#### 8.11.6 EventDrivenRiskReplay v1 契约

`EventDrivenRiskReplay` 是 service 层回放编排，不属于 Core，不替代现有
`ReplayRunner`，也不替代 VectorBT fast backtest。

输入：

- 按时间排序的 signal/bar events。
- 可注入 `RiskEngine`、静态 snapshot provider、fake/static executor。

执行语义：

- 每个 signal 必须调用 `RiskEngine.check_pre_trade()`。
- `APPROVED` / `CLIPPED` 才能进入模拟执行。
- `REJECTED` 不进入成交模拟。
- `CLIPPED` 必须使用 `effective_quantity`。
- 风控异常必须 fail-closed，并记录到 replay report `errors`。

输出字段：

```text
raw_signals
approved_orders
clipped_orders
rejected_orders
rejection_reason_counts
fills
equity_curve
max_drawdown
risk_decisions
final_positions
errors
```

#### 8.11.7 P9 禁止范围

- 不接真实 A 股行情源、券商或交易接口。
- 不把 A 股规则塞入通用 MarketRisk DTO 固定字段。
- 不让 Qlib 直接写入执行队列。
- 不复制一套回测专用风控逻辑。

### 8.12 P9.5 回测市场端口契约

P9.5 定义回测用的市场端口，不接入真实行情/券商/交易接口。

#### 8.12.1 TradingCalendarPort

```python
class TradingCalendarPort(Protocol):
    async def is_trading_day(self, symbol: str, dt: datetime) -> bool: ...
    async def get_trading_phase(self, symbol: str, dt: datetime) -> TradingPhase: ...
    async def get_trading_session(self, symbol: str, date: datetime) -> TradingSession: ...
    async def get_calendar_snapshot(self, symbol: str, dt: datetime) -> TradingCalendarSnapshot: ...
```

| 实现 | 用途 |
|------|------|
| `FakeTradingCalendar` | Crypto 测试 |
| `ChinaStockCalendar` | A 股配置化实现 |

A 股时段：`PRE_OPEN` / `CALL_AUCTION` / `CONTINUOUS` / `CLOSED(午休)` / `POST_CLOSE` / `SUSPENDED`。

#### 8.12.2 MarketCostModelPort

```python
class MarketCostModelPort(Protocol):
    async def calculate_costs(self, request: CostCalculationRequest) -> CostCalculationResult: ...
    async def get_effective_price(self, symbol: str, side: str, price: Decimal) -> Decimal: ...
```

A 股成本模型规则：
- 买入：佣金 `0.03%`，无印花税
- 卖出：佣金 `0.03%` + 印花税 `0.1%`
- 最低佣金：`5` 元

#### 8.12.3 MarketRuleSnapshotProviderPort

```python
class MarketRuleSnapshotProviderPort(Protocol):
    async def get_snapshot(self, symbol: str, dt: datetime | None) -> MarketRuleSnapshot: ...
```

`MarketRuleSnapshot` 只保留市场无关通用字段：

| 字段 | 含义 |
|------|------|
| `symbol` | 交易标的 |
| `asset_class` | 资产类别（复用 `core.domain.models.market_risk.AssetClass`） |
| `venue` | 交易场所（字符串） |
| `timestamp` | 时间戳 |
| `tick_size` | 价格步长 |
| `min_notional` | 最小名义金额 |
| `max_qty` | 最大数量 |
| `metadata` | 市场专属字段载体 |

**A 股专属字段不得进入 snapshot 固定字段**，必须放入 `metadata["china_stock"]`，类型为 `ChinaStockMetadata`：

| 字段 | 含义 |
|------|------|
| `sellable_qty` | 可卖数量 |
| `limit_up_rate` | 涨停幅度（如 `0.10` 表示 10%） |
| `limit_down_rate` | 跌停幅度（如 `0.10` 表示 10%） |
| `is_suspended` | 是否停牌 |
| `trading_phase` | 交易阶段 |
| `lot_size` | 手数（100 股） |
| `allow_short` | 是否允许做空 |

设计原则：
- 复用 core 层已有枚举，不新建同名枚举（`AssetClass` 来自 `market_risk`）
- `venue` 使用字符串而非枚举，避免与 core 枚举冲突
- A 股字段放入 metadata，不污染通用 snapshot 结构

### 8.13 P10 Dynamic Backtest Risk Replay 契约

P10 扩展 EventDrivenRiskReplay，提供动态时间线回放能力，支持账户状态和持仓轨迹追踪。
核心目标：每个时间点的风险决策与状态记录，支持 RiskMode duration 追踪和风险归因。

#### 8.13.1 设计目标

1. **多 Symbol 回测**：支持 symbols 列表配置
2. **Bar Interval 支持**：支持 interval 配置（如 `1m`, `5m`, `1h`）
3. **RiskMode 集成**：支持 `enable_risk_mode` 开关，跟踪 RiskMode 状态和持续时间
4. **时间线回放**：支持 `risk_timeline`、`account_timeline`、`position_timeline` 轨迹记录
5. **动态成交模型**：`fill_model="next_bar_open"` 配置下一 bar 开盘价成交
6. **风险预算**：支持 `risk_budget` 配置下单量上限
7. **默认下单量**：`default_order_quantity` 用于策略只输出方向时
8. **市场无关**：命名和 DTO 设计不绑定 crypto 或 A 股
9. **Service 层实现**：位于 `trader/services/backtesting/backtest_risk_replay.py`
10. **通过 RiskEngine.check_pre_trade()**：所有订单风控必须走标准风控入口

#### 8.13.2 BacktestRiskReplayConfig

```python
@dataclass(frozen=True)
class BacktestRiskReplayConfig:
    initial_capital: Decimal
    symbols: list[str]
    interval: str
    commission_rate: Decimal = Decimal("0.0004")
    fill_model: str = "next_bar_open"
    risk_budget: Decimal | None = None
    default_order_quantity: Decimal | None = None
    enable_risk_mode: bool = False
    snapshot_provider: BacktestSnapshotProviderPort | None = None
    risk_engine: BacktestRiskEnginePort | None = None
```

| 字段 | 类型 | 含义 |
|------|------|------|
| `initial_capital` | Decimal | 初始资金 |
| `symbols` | list[str] | 回测标的列表（如 `["BTCUSDT", "ETHUSDT"]`） |
| `interval` | str | K 线周期（如 `"1m"`, `"5m"`, `"1h"`） |
| `commission_rate` | Decimal | 手续费率（默认 0.04%） |
| `fill_model` | str | 成交模型：`"next_bar_open"` 或其他 |
| `risk_budget` | Decimal \| None | 风险预算，限制单笔最大下单量 |
| `default_order_quantity` | Decimal \| None | 默认下单量，策略只输出方向时使用 |
| `enable_risk_mode` | bool | 是否启用 RiskMode 追踪 |
| `snapshot_provider` | BacktestSnapshotProviderPort | 回测快照提供者（可选） |
| `risk_engine` | BacktestRiskEnginePort | 回测风控引擎（可选） |

#### 8.13.3 BacktestRiskReplayResult

```python
@dataclass
class BacktestRiskReplayResult:
    signals: list[dict] = field(default_factory=list)
    decisions: list[ReplayDecision] = field(default_factory=list)
    fills: list[ReplayFill] = field(default_factory=list)
    risk_timeline: list[RiskSnapshot] = field(default_factory=list)
    account_timeline: list[AccountSnapshot] = field(default_factory=list)
    position_timeline: list[PositionSnapshot] = field(default_factory=list)
    equity_curve: list[Decimal] = field(default_factory=list)
    max_drawdown: Decimal = Decimal("0")
    final_positions: dict[str, Decimal] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    rejection_counts: dict[str, int] = field(default_factory=dict)
    risk_mode_transitions: list[RiskModeTransition] = field(default_factory=list)
    risk_adjusted_metrics: RiskAdjustedMetrics = field(default_factory=RiskAdjustedMetrics)
```

| 字段 | 类型 | 含义 |
|------|------|------|
| `signals` | list[dict] | 原始信号 |
| `decisions` | list[ReplayDecision] | 风控决策（APPROVED/CLIPPED/REJECTED） |
| `fills` | list[ReplayFill] | 成交记录 |
| `risk_timeline` | list[RiskSnapshot] | 风控快照时间线 |
| `account_timeline` | list[AccountSnapshot] | 账户快照时间线 |
| `position_timeline` | list[PositionSnapshot] | 持仓快照时间线 |
| `equity_curve` | list[Decimal] | 权益曲线 |
| `max_drawdown` | Decimal | 最大回撤 |
| `final_positions` | dict[str, Decimal] | 最终持仓 |
| `errors` | list[str] | 错误记录 |
| `rejection_counts` | dict[str, int] | 拒绝原因统计 |
| `risk_mode_transitions` | list[RiskModeTransition] | RiskMode 状态变更记录 |
| `risk_adjusted_metrics` | RiskAdjustedMetrics | 风险调整归因指标 |

#### 8.13.3.1 RiskAdjustedMetrics

```python
@dataclass
class RiskAdjustedMetrics:
    risk_adjusted_equity_curve: list[Decimal] = field(default_factory=list)
    max_drawdown_before_risk: Decimal = Decimal("0")
    max_drawdown_after_risk: Decimal = Decimal("0")
    rejection_counts: dict[str, int] = field(default_factory=dict)
    clip_counts: int = 0
    risk_mode_durations: dict[str, int] = field(default_factory=dict)
    risk_avoided_notional: Decimal = Decimal("0")
    max_exposure_before_risk: Decimal = Decimal("0")
    max_exposure_after_risk: Decimal = Decimal("0")
    max_margin_ratio_after_risk: Decimal = Decimal("0")
```

| 字段 | 类型 | 含义 |
|------|------|------|
| `risk_adjusted_equity_curve` | list[Decimal] | 风险调整后权益曲线 |
| `max_drawdown_before_risk` | Decimal | 进入风险模式前的最大回撤 |
| `max_drawdown_after_risk` | Decimal | 进入风险模式后新增的回撤 |
| `rejection_counts` | dict[str, int] | 按 rejection_reason 分组的拒绝计数 |
| `clip_counts` | int | CLIPPED 决策次数 |
| `risk_mode_durations` | dict[str, int] | 各风险模式持续毫秒数（不重叠） |
| `risk_avoided_notional` | Decimal | 风控避免的名义金额（REJECTED 全额 + CLIPPED 差额） |
| `max_exposure_before_risk` | Decimal | 进入风险模式前的最大持仓暴露 |
| `max_exposure_after_risk` | Decimal | 进入风险模式后的最大持仓暴露 |
| `max_margin_ratio_after_risk` | Decimal | 进入风险模式后的最大保证金比率 |

#### 8.13.4 ReplayDecision

```python
@dataclass(frozen=True, slots=True)
class ReplayDecision:
    symbol: str
    side: OrderSide
    quantity: Decimal
    price: Decimal
    timestamp_ms: int
    decision: str
    effective_quantity: Decimal
    effective_price: Decimal
    sizing_decision: dict[str, Any] | None = None
    rejection_reason: str | None = None
    risk_mode: str = "NORMAL"
    risk_mode_transition: bool = False
```

#### 8.13.5 RiskSnapshot（扩展版）

```python
@dataclass(frozen=True, slots=True)
class RiskSnapshot:
    timestamp_ms: int
    risk_mode: str
    equity: Decimal
    daily_pnl: Decimal
    daily_pnl_percent: Decimal
    unrealized_pnl: Decimal
    drawdown: Decimal
    decision: str | None = None
    rejection_reason: str | None = None
    sizing_decision: dict[str, Any] | None = None
    account_summary: dict[str, Decimal] | None = None
    position_summary: dict[str, dict[str, Any]] | None = None
```

| 字段 | 类型 | 含义 |
|------|------|------|
| `timestamp_ms` | int | 时间戳（毫秒） |
| `risk_mode` | str | 当前 RiskMode（NORMAL/NO_NEW_POSITIONS/CLOSE_ONLY/CANCEL_ALL_AND_HALT/LIQUIDATE_AND_DISCONNECT） |
| `equity` | Decimal | 当前权益 |
| `daily_pnl` | Decimal | 当日盈亏 |
| `daily_pnl_percent` | Decimal | 当日盈亏百分比 |
| `unrealized_pnl` | Decimal | 浮动盈亏 |
| `drawdown` | Decimal | 回撤金额 |
| `decision` | str \| None | 当前风控决策（APPROVED/CLIPPED/REJECTED） |
| `rejection_reason` | str \| None | 拒绝原因 |
| `sizing_decision` | dict \| None | 风控调仓决策（max_allowed_qty 等） |
| `account_summary` | dict \| None | 账户摘要（available_cash, total_equity 等） |
| `position_summary` | dict \| None | 持仓摘要（按 symbol 分组） |

#### 8.13.6 AccountSnapshot / PositionSnapshot

```python
@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    timestamp_ms: int
    total_equity: Decimal
    available_cash: Decimal
    total_position_value: Decimal
    margin_used: Decimal = Decimal("0")
    unrealized_pnl: Decimal = Decimal("0")

@dataclass(frozen=True, slots=True)
class PositionSnapshot:
    timestamp_ms: int
    symbol: str
    quantity: Decimal
    avg_price: Decimal
    market_value: Decimal
    unrealized_pnl: Decimal = Decimal("0")
    side: str = "LONG"
```

#### 8.13.7 BacktestSnapshotProviderPort

```python
class BacktestSnapshotProviderPort(Protocol):
    async def get_account_snapshot(self, timestamp_ms: int) -> AccountSnapshot: ...
    async def get_position_snapshot(self, symbol: str, timestamp_ms: int) -> PositionSnapshot: ...
    async def get_risk_snapshot(self, timestamp_ms: int) -> RiskSnapshot: ...
```

#### 8.13.8 BacktestRiskReplayEngine

```python
class BacktestRiskReplayEngine:
    def __init__(self, config: BacktestRiskReplayConfig) -> None: ...
    async def replay(self, signals: list[Signal]) -> BacktestRiskReplayResult: ...
    @property
    def config(self) -> BacktestRiskReplayConfig: ...
```

核心行为：
- 按 timestamp 排序信号，顺序处理
- 通过注入的 `risk_engine.check_pre_trade()` 进行风控检查
- 无 `risk_engine` 时 fail-closed（返回 `RISK_SYSTEM_ERROR`）
- APPROVED/CLIPPED：成交并更新 position/account
- REJECTED：不成交，保持 position/account 不变
- 填充 `account_timeline`、`position_timeline`、逐点 `equity_curve`

#### 8.13.9 HistoricalCryptoRiskSnapshotProvider

```python
class HistoricalCryptoRiskSnapshotProvider(Protocol):
    """历史快照提供者契约（满足 CryptoRiskSnapshotProvider Protocol）

    用于回测时从历史数据构建 CryptoRiskSnapshot。
    输入：Signal
    输出：CryptoRiskSnapshot（可被 CryptoPreTradeRiskPlugin 消费）

    核心方法：
    - build(signal) -> CryptoRiskSnapshot：满足 CryptoRiskSnapshotProvider Protocol
    """
    async def build(self, signal: Signal) -> CryptoRiskSnapshot: ...

class BacktestSnapshotHelper(Protocol):
    """回测时间线辅助方法（补充 build）

    用于 replay 时获取账户/持仓快照。
    """
    async def get_account_snapshot(
        self,
        symbol: str,
        timestamp_ms: int
    ) -> AccountSnapshot: ...
    async def get_position_snapshot(
        self,
        symbol: str,
        timestamp_ms: int
    ) -> PositionSnapshot: ...
```

#### 8.13.10 BacktestRiskReplay 主接口

```python
class BacktestRiskReplay:
    def __init__(self, config: BacktestRiskReplayConfig) -> None: ...
    async def replay(self, signals: list[Signal]) -> BacktestRiskReplayResult: ...
```

#### 8.13.11 P10 禁止范围

- 不修改实盘 OMS 主链路（`trader/core/domain/services/order_management_service.py`）
- 不在 `CryptoPreTradeRiskPlugin` 中写入回测逻辑
- 不复制 crypto 风控规则到回测模块
- 不在 Core 层进行任何 IO 操作

---

## 9. 阶段3接口契约 — Promote-Paper 原子编排

### 9.1 新增 API 端点

```
POST /v1/strategy-candidates/{candidate_id}/promote-paper
```

**请求**：无请求体（candidate_id 是唯一输入）

**成功响应** `200 OK`：
```python
class PromotePaperResponse(BaseModel):
    candidate_id: str
    strategy_id: str
    deployment_id: str
    code_version: int | None
    status: Literal["APPROVED_FOR_PAPER"]
    promoted_at: str  # ISO 8601
```

**失败响应** `409 Conflict`：
```python
class PromotePaperError(BaseModel):
    error_code: Literal["INVALID_STATE", "PROMOTE_LOAD_FAILED", "PROMOTE_CONFLICT"]
    current_state: str           # 仅 INVALID_STATE 时存在
    required_state: str          # 仅 INVALID_STATE 时存在
    detail: str                  # 人类可读错误描述
    candidate_id: str
```

### 9.2 StrategyCandidate 状态流更新

新增错误状态路径（不进入正式状态机，仅用于 audit trail 记录）：

```
VALIDATION_PASSED --promote--> [PROMOTE_IN_PROGRESS] --success--> APPROVED_FOR_PAPER
                                                      --failure--> VALIDATION_PASSED  (回滚)
```

audit trail 事件类型：
- `PROMOTE_STARTED`：promote 开始，记录 `initiated_at` 和 `triggered_by`
- `PROMOTE_LOAD_FAILED`：动态加载失败，记录 `error_code`、`error_detail`、`failed_at`
- `PROMOTE_CONFLICT`：并发冲突，记录 `conflict_reason`
- `PROMOTE_COMPLETED`：成功，记录 `deployment_id`、`strategy_id`、`completed_at`
- `PROMOTE_ROLLED_BACK`：回滚完成，记录 `rollback_reason`、`rolled_back_at`

### 9.3 错误码语义

| 错误码 | HTTP 状态 | 触发条件 | 回滚动作 |
|--------|-----------|---------|---------|
| `INVALID_STATE` | 409 | candidate 不是 `VALIDATION_PASSED` | 无需回滚 |
| `PROMOTE_LOAD_FAILED` | 409 | 动态加载、approve 或 promote audit 阶段失败（语法错误/插件缺失/初始化失败/状态写入失败） | unload runtime → 清理 deployment → candidate 回 VALIDATION_PASSED |
| `PROMOTE_CONFLICT` | 409 | deployment_id 已存在或 runtime 已是 LOADED | 无需回滚（操作未执行） |

### 9.4 原子边界（运行态原子）

| 资产类型 | 失败时行为 | 原因 |
|---------|-----------|------|
| `code_version` 记录 | **保留** | 审计资产，供事后排查 |
| audit trail 事件 | **保留** | 记录失败原因和回滚过程 |
| `StrategyRunner` runtime | **必须清理** | 影响后续交易入口 |
| `deployment` 记录 | **必须清理**（删除或标记 `PROMOTE_ROLLED_BACK`） | 影响后续交易入口 |
| `candidate` 状态 | **回退到 `VALIDATION_PASSED`** | 允许用户修复后重试 |

### 9.5 并发保护规范

- 按 `candidate_id` 粒度加 `asyncio.Lock`（或数据库 CAS version 字段）
- 并发第二个请求检测到锁被占用或状态已变更，立即返回 `PROMOTE_CONFLICT` 409
- 不排队、不等待

### 9.6 禁止范围

- `promote-paper` 接口不得开启 `live` 模式，只能到达 `APPROVED_FOR_PAPER`
- `dev_smoke` 标记的候选不得 promote（继承阶段0约束）
- 不允许在 promote 流程中绕过 RiskEngine 或 OMS
- 回测 DTO 不得塞入 `trader/core/` 目录

### 9.7 前端 Strategy Lab 接线契约

- Strategy Lab 只能通过 `POST /v1/strategy-candidates/{candidate_id}/promote-paper` 完成候选策略晋级，不得调用已废弃的 `/promote`。
- Strategy Lab 在候选处于 `BACKTEST_RUNNING` 时必须轮询 `GET /v1/strategy-candidates/{candidate_id}` 同步后端异步回测状态；后端标记 `BACKTEST_PASSED` 后前端必须启用 validate 主操作。
- 前端不发送 deployment 配置请求体；`deployment_id`、`mode=paper`、runtime load 和回滚语义均以后端原子编排为准。
- 成功后前端以 `PromotePaperResponse.deployment_id` 更新本地 `StrategyCandidate.deployment_id`，状态展示为 `APPROVED_FOR_PAPER`。
- 失败时前端必须展示 `PromotePaperError.error_code` 与 `detail`，至少区分 `INVALID_STATE`、`PROMOTE_LOAD_FAILED`、`PROMOTE_CONFLICT`。

## 10. Performance Benchmark Projector API 契约

Performance benchmark projector 属于 Control Plane API -> Service -> Persistence 的写入链路，用于为 Brinson/归因计算准备基准成分和期初组合权重事实。

### 10.1 API 路由挂载

`trader.api.trading_app.create_trading_app()` 必须挂载 `trader.api.routes.performance.router`，以下端点必须出现在 Control 应用路由表中：

- `POST /v1/performance/benchmark/project`
- `POST /v1/performance/benchmark/config`
- `POST /v1/performance/initial-weights`

### 10.2 BenchmarkHolding

```python
@dataclass(slots=True)
class BenchmarkHolding:
    holding_id: str
    benchmark_id: str
    symbol: str
    period_start_ms: int
    period_end_ms: int
    weight: Decimal
    period_return: Decimal
    source: str = "manual"
    quality: str = "complete"
    metadata: dict[str, Any] = field(default_factory=dict)
```

幂等键：`(benchmark_id, symbol, period_start_ms, period_end_ms)`。

### 10.3 PortfolioHoldingFact

```python
@dataclass(slots=True)
class PortfolioHoldingFact:
    holding_id: str
    run_id: str
    symbol: str
    period_start_ms: int
    period_end_ms: int
    weight: Decimal
    period_return: Decimal
    source: str = "performance_service"
    quality: str = "complete"
    metadata: dict[str, Any] = field(default_factory=dict)
```

幂等键：`(run_id, symbol, period_start_ms, period_end_ms)`。

### 10.4 `POST /v1/performance/benchmark/config`

用途：从显式配置写入 benchmark holdings。

Query:

| 字段 | 类型 | 说明 |
|------|------|------|
| `benchmark_id` | str | 基准唯一标识 |

Body:

| 字段 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `constituents` | list[dict] | 必填 | 每项包含 `symbol`、`weight`，可选 `period_return` |
| `period_days` | int | 1 | 生成 `[now-period_days, now]` 归因周期 |
| `period_return` | str | `"0"` | 未提供 per-symbol return 时的默认值 |

`constituents[].period_return` 优先级高于全局 `period_return`，必须按 symbol 保留到 `BenchmarkHolding.period_return`，不得静默覆盖为默认值。

响应：

```python
{
    "benchmark_id": str,
    "projected": int,
    "duplicates": int,
    "failed": int,
    "period_start_ms": int,
    "period_end_ms": int,
}
```

### 10.5 `POST /v1/performance/benchmark/project`

用途：按 `source` 生成基准成分。

- `source=config`：使用控制面内置 demo constituents。
- `source=binance_ticker`：Adapter 边界调用 Binance `/api/v3/ticker/24hr`，按 USDT 交易对 quote volume 归一化权重。

外部 Binance 字段（如 `quoteVolume`）只能保存在 Adapter/Service 边界的 metadata 中，不得泄漏为 Core 标准字段名。

### 10.6 `POST /v1/performance/initial-weights`

用途：从配置写入 `PortfolioHoldingFact`，`benchmark_id` 参数当前作为 `run_id` 使用。

写入前必须通过 `PerformanceService._require_run(run_id)` 校验 run 存在；失败应返回 4xx/5xx，不得写入孤儿 holding facts。

## 11. Performance Execution Projection 契约

Performance execution projection 属于 Persistence -> Service 投影读取链路，用于从 execution facts 增量构建绩效运行记录。投影读取必须通过 repository 明确方法完成，不得依赖底层内存列表或数据库默认排序。

### 11.1 `ExecutionRepository.list_executions_for_projection`

签名：

```python
async def list_executions_for_projection(
    self,
    *,
    after_ts_ms: int,
    after_execution_id: str,
    limit: int,
) -> list[ExecutionRecord]:
    ...
```

契约：

- 返回 `(ts_ms, execution_id)` 严格大于游标 `(after_ts_ms, after_execution_id)` 的 execution records。
- 返回结果必须按 `(ts_ms, execution_id)` 升序排列。
- `limit` 控制单批返回数量；调用方不得假设 repository 会返回超过 `limit` 的记录。
- 游标字段必须使用内部标准字段 `ts_ms` 与 `execution_id`，不得使用交易所外部字段名。

### 11.2 ExecutionRecord 标准字段

用于绩效投影的 execution record 至少包含以下标准字段：

| 字段 | 类型 | 说明 |
|------|------|------|
| `execution_id` | str | 内部 execution fact 唯一 ID |
| `ts_ms` | int | 事件时间戳，毫秒 |
| `cl_ord_id` | str | 内部客户订单 ID |
| `exec_id` | str | 交易所成交 ID 或适配器归一化成交 ID |
| `strategy_id` | str | 策略 ID |

### 11.3 兼容策略

- 内存实现和 PostgreSQL 实现必须提供专用 cursor 读取路径，按 `(ts_ms, execution_id)` 升序在存储层过滤并限量；不得复用面向列表页的倒序 `list_executions()` 结果后再截断排序。
- `PerformanceExecutionProjector` 只依赖 `list_executions_for_projection()` 的游标契约，不读取 repository 私有字段。
- 该方法是只读投影接口，不改变 event sourcing 真理来源，也不引入新的跨层写入路径。

### 11.4 `ExecutionRepository` 存储后端选择（测试隔离）

签名（新增关键字参数，向后兼容）：

```python
class ExecutionRepository:
    def __init__(
        self,
        storage: InMemoryStorage | None = None,
        *,
        allow_postgres: bool = True,
    ) -> None: ...

    @property
    def allow_postgres(self) -> bool: ...

    @property
    def postgres_active(self) -> bool: ...
```

契约：

- `allow_postgres=True`（默认）：行为不变——PG 可用时走 PostgreSQL，不可用时按各方法语义回退内存 / 抛错。
- `allow_postgres=False`：**强制内存存储**。`_ensure_postgres()` 直接返回 `False`，绝不调用
  `check_postgres_connection()`，也绝不构造 `PostgreSQLStorage`。
  - `save_execution()` 仍按 Fail-Closed 语义抛 `RuntimeError`（内存模式不应被当作「PG 已降级」）。
  - `save_execution_best_effort()` / 读接口正常走内存。
- `postgres_active` 暴露当前是否真的在用 PostgreSQL；`allow_postgres=False` 时恒为 `False`。
- 用途：单元测试显式声明「不依赖真实库」，避免本地 PostgreSQL 可用时静默读到真实库遗留数据。
  生产代码不使用 `allow_postgres=False`。
- 兼容策略：新增参数带默认值，所有既有调用点无需修改；真实 PG 路径的覆盖仍由
  `trader/tests/test_pg_repositories.py`（`skip_if_no_postgres`）保证。

## 12. 历史归档数据（币安公开归档）契约

本节描述「币安现货公开归档 → 历史数据集 → 真实回测」这条新通路的接口契约。
旧的手动导入（`POST /v1/data/ohlcv/import`）与实时 worker 保留为高级入口，语义不变。

### 12.1 数据来源与固定参数

| 项 | 值 | 说明 |
|----|----|------|
| `source` | `binance_vision` | 固定值，不随 `BINANCE_ENV` 变化 |
| `market` | `spot` | 固定值 |
| `interval` | `1m` | 固定值 |
| 支持币对 | `BTCUSDT`、`ETHUSDT` | 白名单，不接受任意 symbol / 任意 URL |
| 归档地址 | `https://data.binance.vision/data/spot/monthly/klines/<symbol>/1m/<symbol>-1m-YYYY-MM.zip` | 固定前缀 |
| 校验文件 | 同名 `.CHECKSUM` | SHA-256（`sha256sum` 格式） |
| 月份格式 | `YYYY-MM` | 必须是**已结束**的完整自然月 |

- `source` / `market` / `interval` 省略时取默认值；显式提交与默认值冲突的请求必须被拒绝（HTTP 422）。
- 归档不存在时，**提交路径不做任何远程探测**：请求正常返回 202（任务 QUEUED），
  由 worker 在下载阶段判定并把任务标记为 `FAILED`，错误码 `ARCHIVE_NOT_FOUND`。
  理由：提交路径一旦依赖远端 HEAD，就会被远端超时（最长 60s）阻塞，
  且归档被官方修订 / 移除时会把「已有可用数据集」的重复提交误判成 404。
- 时间戳：2025-01-01 起币安现货归档为微秒，之前为毫秒；系统按量级自动识别并统一为 UTC 毫秒整数。

### 12.2 历史任务接口

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/v1/data/history/jobs` | 创建导入任务，返回 202 |
| GET | `/v1/data/history/jobs` | 查询任务列表（`status` / `symbol` / `month` / `limit`） |
| GET | `/v1/data/history/jobs/{job_id}` | 查询单个任务 |
| POST | `/v1/data/history/jobs/{job_id}/retry` | 重试 `FAILED` 任务，返回 202 |
| GET | `/v1/data/history/datasets` | 数据集列表（`symbol` / `month` / `only_eligible` / `limit`） |
| GET | `/v1/data/history/datasets/{dataset_id}` | 单个数据集详情 |

`HistoryJobCreateRequest`：

- `symbol`（必填）
- `month`（必填，`YYYY-MM`）
- `source`（默认 `binance_vision`）
- `market`（默认 `spot`）
- `interval`（默认 `1m`）
- `requested_by`（旧客户端兼容字段，默认 `console_user`；**服务端忽略其身份值**）
- `POST /v1/data/history/jobs` 的审计身份始终取认证会话 `request.state.actor`，由
  `SessionMiddleware` 写入；未认证 401、CSRF 失败 403 时都不调用提交服务，不产生任务。
  `retry` 保持既有语义：复用原任务的 `requested_by`，不虚构未经持久化的重试审计。

`HistoryJobResponse` 字段：

| 字段 | 类型 | 说明 |
|------|------|------|
| `job_id` | str | 任务 ID |
| `source` / `market` / `symbol` / `interval` / `month` | str | 请求快照 |
| `status` | `QUEUED` \| `RUNNING` \| `SUCCEEDED` \| `FAILED` | 任务状态 |
| `stage` | str | 真实阶段：`QUEUED`/`DOWNLOAD`/`VERIFY`/`IMPORT`/`PUBLISH`/`FAILED` |
| `dataset_id` | str \| null | 关联数据集 |
| `feature_version` | str \| null | 关联 feature_version |
| `rows_processed` | int | **实际**处理行数 |
| `bytes_downloaded` | int | **实际**下载字节数 |
| `error_code` | str \| null | 见下表 |
| `error_reason` | str \| null | 可读原因 |
| `attempt` | int | 重试次数 |
| `research_dataset_id` | str \| null | 发布成功后对应的 Research 数据集 ID（`ds_*`） |
| `created_at` / `started_at` / `finished_at` / `updated_at` | str \| null | 时间戳 |

错误码（`error_code`）：

| 错误码 | 含义 |
|--------|------|
| `ARCHIVE_NOT_FOUND` | 归档 / CHECKSUM 不存在 |
| `NETWORK_ERROR` | 下载超时或远端不可达 |
| `CHECKSUM_MISMATCH` | 实际 SHA-256 与官方 CHECKSUM 不一致 |
| `QUALITY_ERROR` | 数据质量不达标（缺口 / 数值非法 / 覆盖不足 / 冲突） |
| `PERSISTENCE_ERROR` | PostgreSQL 写入或发布前校验未通过 |
| `SERVICE_INTERRUPTED` | 服务重启导致任务中断 |
| `UNSUPPORTED_REQUEST` | 请求不被支持（如重试非 FAILED 任务） |

状态机与并发语义：

- 生命周期固定为 `QUEUED → RUNNING → SUCCEEDED | FAILED`，阶段至少包含下载 / 校验 / 导入。
- **提交路径不做任何远程 HTTP**：只做输入校验（400）与数据库查询；PG 不可用返回 503 且不创建任务。
- 任务领取是 PostgreSQL 原子操作（`UPDATE ... WHERE status='QUEUED' RETURNING`），单后端实例、单并发 worker。
- 同一 `(source, symbol, interval, month)` 同时只允许一个活动任务，由数据库部分唯一索引保证；重复提交复用同一任务。
- 已存在**可用**数据集时，重复提交返回**数据集关联的既有成功任务**（优先用数据集登记时的 `job_id`，
  其次按 `dataset_id` 反查成功任务），**不新建任务行、不重复下载、不触发任何远程调用**。
  仅当数据集没有关联任务行（历史遗留）时才补建一条并复用。
  该复用任务的 `bytes_downloaded` / `rows_processed` 为 0（本次任务没有下载或写入任何行），
  真实行数以关联数据集的 `row_count` 为准。
- 服务启动时先把残留 `RUNNING` 任务标记为 `FAILED`（`SERVICE_INTERRUPTED`），再执行 `QUEUED` 任务；不做分布式队列，也不做自动断点续传。
- PostgreSQL 不可用时返回 HTTP 503，**不得**创建假任务。

### 12.3 历史数据集接口

`GET /v1/data/history/datasets/{dataset_id}` **按 id 直接查询**（`store.get_dataset`），
不得用列表扫描（数据集数量超过列表上限时旧记录会 404）。

`HistoryDatasetResponse` 字段：

| 字段 | 类型 | 说明 |
|------|------|------|
| `dataset_id` | str | 数据集 ID |
| `source` / `market` / `symbol` / `interval` / `month` | str | 数据集定位信息 |
| `version` | int | 同归档修订产生新版本，旧版本保留 |
| `feature_version` | str | `binance_spot_1m_<symbol>_<month>_<sha256[:12]>` |
| `archive_sha256` | str | **实际**计算的 SHA-256 |
| `official_sha256` | str \| null | 官方 CHECKSUM 中的 SHA-256 |
| `source_url` / `checksum_url` | str | 来源 URL（追溯证据） |
| `row_count` / `expected_points` / `gap_count` | int | 覆盖与质量统计 |
| `first_ts_ms` / `last_ts_ms` | int \| null | UTC 毫秒边界 |
| `quality` | object | 覆盖度详情（`complete`、`official_file_name`、`local_archive_name` 等） |
| `status` | `PENDING` \| `PUBLISHED` \| `FAILED` | 发布状态 |
| `persistence_ok` | bool | FeatureStore 严格持久化是否成功 |
| `backtest_eligible` | bool | 是否可用于回测 |
| `research_dataset_id` | str \| null | 对应的 Research 数据集 ID（`ds_*`）；未桥接时为 null |

数据集只有在**同时满足**下列条件时才可回测：`status=PUBLISHED`、`persistence_ok=true`、`backtest_eligible=true`、`gap_count=0`、`row_count=expected_points`。

历史任务 `HistoryJobResponse` 同样新增可选字段 `research_dataset_id`（指向 `ds_*`），用于让前端在任务完成后直接跳转到研究数据集。

### 12.4 数据质量规则

- 覆盖区间为 UTC `[月初, 下月月初)`；2026-09 完整月份为 **43,200** 条 1 分钟 K 线。
- 单根 K 线校验：价格有限且为正、成交量有限且非负（允许 0）、`high >= max(open, close)`、`low <= min(open, close)`、`high >= low`、开盘时间对齐整分钟。
- 相同时间戳同值去重；相同时间戳异值视为冲突，**直接失败**，不插值、不覆盖。
- 月份范围外的行、缺口、未对齐行都判为质量错误。
- 只有「全月有效、无冲突、无缺口且 PostgreSQL 持久化成功」的数据集才允许回测。

### 12.5 回测请求扩展

`BacktestRequest` / `BacktestDatasetSpec` 新增可选字段：

- `dataset_id`: 已发布历史数据集 ID
- `interval`: K 线周期（历史数据集固定 `1m`）

兼容性：

- `start_ts_ms` / `end_ts_ms` 改为可选。提供 `dataset_id` 时省略即取整月区间；
  不提供 `dataset_id` 的旧请求必须仍然显式给出时间范围，否则返回 400。
- 旧请求（不带 `dataset_id`）行为不变，包括 `data_mode=real_feature_store` + `feature_version` 的历史入口。

数据集路径的推导与冲突规则（服务端为准，不依赖前端禁用按钮）：

| 字段 | 数据集路径下的取值 | 显式冲突时 |
|------|--------------------|------------|
| `symbols` | `[dataset.symbol]` | 400 |
| `feature_version` | `dataset.feature_version` | 400 |
| `data_mode` | `real_feature_store` | 400（仅当用户**显式**提交其它值） |
| `engine` | `vectorbt` | 400 |
| `interval` / `params.interval` | `dataset.interval`（`1m`） | 400 |
| `start_ts_ms` / `end_ts_ms` | 整月，或月内对齐子区间 | 越界 / 未对齐 → 400 |

- 「未提供的旧默认值」不算冲突：只有用户**显式提交**的字段才参与冲突判定（通过 `model_fields_set` 判定）。
- 结束端点取当月**最后一根 bar 的开盘时间**（如 `2026-09-30T23:59:00Z`），避免多算 1 分钟。
- 已登记数据集的 `feature_version` 以 `binance_spot_1m` 开头；这类请求**必须**显式提供 `dataset_id`，
  否则返回 400（防止只靠 version 名绕过数据集准入门禁）。
- `real_feature_store` 路径只允许单币对，多币对请求返回 400（不允许 `symbols[0]` 静默丢弃其余币对）。

### 12.6 报告追溯字段

真实数据集回测的 `metrics` 必须包含：

- `data_provenance`: `dataset_id`、`source`、`market`、`symbol`、`interval`、`month`、`version`、
  `feature_version`、`source_url`、`official_sha256`、`archive_sha256`、`archive_path`、
  `official_file_name`、`local_archive_name`、
  `start_ts_ms`、`end_ts_ms`、`row_count`、`expected_points`、`gap_count`、`quality`
- `cost_model`: `fee_bps`、`slippage_bps`、`assumption`（固定比例费率 + 固定比例滑点，
  不含 maker/taker 分档、不含盘口深度模型）
- `data_quality_summary`: 额外包含 `dataset_id`、`integrity_verified`、`verified_rows`

默认费用沿用 `fee_bps=10`、`slippage_bps=5`（固定费率 + 固定滑点假设）。

### 12.7 存储契约

新增 PostgreSQL 表（迁移 `009_history_datasets.sql`，与 `PostgreSQLStorage._initialize_schema` 保持一致）：

- `history_ingest_jobs`: 任务请求 / 状态 / 阶段 / 实际处理行数 / 错误 / 时间 / 关联 dataset；
  部分唯一索引 `uq_history_ingest_jobs_active (source, symbol, interval, month) WHERE status IN ('QUEUED','RUNNING')`。
- `history_datasets`: source / market / symbol / interval / month / version / 文件 hash / URL /
  质量 / 覆盖 / 可用状态；唯一约束 `(source, market, symbol, interval, month, version)`。

FeatureStore 严格模式（`FeatureStore(strict=True)`）：

- PostgreSQL 不可用、写入失败、读取失败一律抛 `FeatureStoreStrictError`，**不回退**内存存储。
- 新导入通路与新数据集回测读取均使用严格模式；旧的开发模式（默认 `strict=False`）行为不变。

批量写入（`write_features_bulk`）语义：

- 批内先归并：同 ts 同值折叠为一行（计 duplicate）；同 ts 异值**直接抛** `FeatureVersionConflictError`。
- 整批在**单个事务**内写入：`INSERT ... ON CONFLICT DO NOTHING RETURNING ts_ms`
  —— 永不覆盖已有值；并发写入同一 key 时会阻塞在唯一索引上，对方提交后才能继续。
- 写完立即回读本批全部 ts 的 `value_hash` 与期望值比对：不一致即抛 `FeatureVersionConflictError`，
  事务回滚 → **无部分写入**（不会出现「一半新行 + 一半冲突」的中间态）。
- `created` / `duplicates` 为真实计数（来自 `RETURNING` 与批内归并结果），不做估算。

### 12.8 归档文件与校验和

- 归档文件按版本存放：`<MARKET_DATA_ROOT>/binance/spot/raw/klines/<symbol>/1m/<symbol>-1m-<month>-v<version>.zip`，
  旧版本文件**永不覆盖、不删除**（官方修订归档 → 新版本）。
- 官方 `.CHECKSUM` 按**预期文件名**匹配解析（不取任意第一个 token），多行 / 错文件名都能正确识别；
  官方 CHECKSUM **原文**原样保存到同名 `.CHECKSUM` 侧车文件（不改写、不伪造）。
- 本地版本化文件名（带 `-v<version>`）与官方文件名（不带）不同，该差异记录在数据集
  `quality.official_file_name` / `quality.local_archive_name` 以及回测报告的 `data_provenance` 中。
- 提交归档时若目标文件已存在：
  - SHA-256 一致 → 复用该文件，并补写缺失的 `.CHECKSUM`（崩溃窗口恢复）；
  - SHA-256 不一致 → 抛 `ArchiveChecksumMismatch`，**绝不覆盖**已有版本的证据。
- `.CHECKSUM` 侧车文件用「临时文件 + 原子 replace」写入，避免出现半成品文件。
---

## 13. Unified Spot Trading Core 契约

`trader/trading/` 是 Binance 现货的权威交易核心；控制面 API、策略运行时、paper、回测和恢复对账共享同一套订单、账本、预约和风控规则。

### 13.1 订单与命令

`PlaceOrderCommand` 字段：

| 字段 | 类型 | 含义 |
|------|------|------|
| `command_id` | str | 意图稳定 ID；策略重试必须复用 |
| `account_id` | str | 账户 |
| `symbol` | str | 交易对 |
| `base_asset` / `quote_asset` | str | 基础资产 / 计价资产 |
| `side` | `BUY` \| `SELL` | 现货方向；`SHORT` / `CLOSE_SHORT` 明确拒绝 |
| `qty` | Decimal | 数量 |
| `price` | Decimal | 限价或市价支付上界 |
| `deployment_id` | str | 策略运行实例（命令归属，不承担资产隔离） |
| `order_type` | `LIMIT` \| `MARKET` | 必须显式；无隐式默认 |
| `time_in_force` | str | 仅 `GTC` |
| `decision_id` | str | 决策追踪 ID，不参与幂等参数 |
| `book_id` | str | 稳定策略子账簿 `book:{strategy_id}`；参与经济幂等身份 |
| `price_source` | str | 显式价格来源；参与经济幂等身份 |
| `price_at_ms` | int | 价格观测/决策时点（毫秒，>=0）；审计字段，不参与幂等 |
| `price_reference_id` | str | 市价参考价对应的已收盘 bar / 决策身份（阶段 3）；审计字段，不参与幂等 |
| `settlement` | str | 结算口径：`QUOTE`（市价买入按 `qty * price` 报价额度结算，交易所决定买到的 base 数量）/ `BASE`（按请求的 base 数量成交）；参与经济幂等身份 |

- `cl_ord_id` 由 `(account_id, command_id)` 确定性派生，首次受理后固定。
- 同 `command_id` 同经济参数返回原 `CommandReceipt`；同 ID 不同参数返回 `Conflict`。
- 命令传输状态：`QUEUED`、`SENDING`、`UNKNOWN`、`CONFIRMED`、`FAILED`；与订单业务状态分离。
- 只有从 `QUEUED` 赢得 `SENDING` CAS 的调用可以发起一次网络下单。
- 网络超时 / 结果未知（`UNKNOWN` / `UNAVAILABLE` / 下单场景的 `NOT_FOUND`）进入 `UNKNOWN` 并保留预约；恢复只查询，不自动重发。
- 存在未决 `UNKNOWN` PLACE 命令时，`resume_queued` 不发送任何新的 PLACE；新 PLACE 返回 `NotReady("UNKNOWN_COMMAND_PENDING")`。撤单等降低风险的动作仍可发送。
- `UNKNOWN_COMMAND` 按 `command_id` 定向解除（未决项带 `scope=command_id`）：只有该命令自身的订单被完整快照证明可见、或该命令自身的结果为 `ACCEPTED`/`REJECTED` 时才清除它的阻断；其他命令的成功/失败都不影响它。`UNKNOWN_COMMAND` 不接受操作员命令清除，只能由交易所证据解除。
- `QUEUED` 表示 `SENDING` 未提交、网络调用确定未发生；恢复可发送一次。中断的 `CONTROL` 命令标为 `UNKNOWN` + `CONTROL_INTERRUPTED`，不自动继续。
- 撤单 API 返回 `202 + CommandReceipt`；`CONFIRMED` 只表示交易所受理撤单请求，订单只有收到 `CANCELLED` observation 后才显示已撤销。
- 新订单必须带显式 `book_id`、`order_type`、`price_source`、`price_at_ms`。`trader/trading/order_spec.py`
  是策略侧唯一规格构造入口；API、回测和适配器复用同一 `PlaceOrderCommand` 校验（`validate_order_command`）。
  `signal.metadata` 不再决定订单类型或价格来源。
- 划拨命令 `ALLOCATE`：`command_id + (account_id, book_id, asset, amount, reason)` 幂等；Control 只落
  `QUEUED`，Execution 在同一账户事务内应用；重复投递不会重复划拨，同 ID 不同金额返回 `Conflict`。
- 经济幂等身份包含 `book_id`、`price_source` 与 `settlement`；`price_at_ms` 只作审计，重试允许相同价格的不同观测时点。
- **唯一构造入口**：所有业务下单命令都由 `trader/trading/order_spec.py` 的 `build_order_spec()` /
  `OrderSpec.to_command()` 构造。策略、Control API、回测共用同一工厂；生产代码里除
  `store.decode_state()` 的持久化解码外，不得直接构造 `PlaceOrderCommand`。
  交易所证据重建订单意图走 `order_spec.adopted_venue_command()`：book 与价格来源保持为空，
  归属仍然未知，不得猜测。
- **市价买入的结算口径**：报价结算（`QUOTE`）时交易所用 `qty * price` 的报价额度成交，
  更好的成交价可以换回比 `qty` 更多的 base，因此 base 数量不再以 `qty` 为上界，
  但报价支出（累计 `execution.qty * execution.price`）不得超过 `qty * price`。
  `BASE` 口径（历史 bar 模拟器）仍以请求的 base 数量为上界。LIMIT 订单的边界完全不变。

### 13.2 事实与账务

| 类型 | 语义 |
|------|------|
| `OrderObservation` | REST/WS 累计观测；只更新 `observed_qty` / 状态 |
| `Execution` | 真实逐笔成交；唯一键 `venue:account_id:symbol:exec_id` |
| `Hold` | 本系统资金/资产预约；按 `cl_ord_id` 持有 |
| `CommandReceipt` | 命令持久状态；受理不等于成交 |
| `AccountRiskView` | 账户版本、同步代际、资产、预约、原因、估值完整性 |

- 只有 `Execution` 可以记账；不得用 REST 累计量虚构成交（旧 `:init` 成交不得复用）。
- 已撤销订单的迟到成交仍入账，但订单不得重新激活。
- 成交写入同一账户事务内完成：幂等键去重、订单累计、资产账本、费用、策略持仓、剩余预约、领域事件、outbox。
- 同键同内容重复成交是 no-op；同键不同内容是 `EXECUTION_KEY_CONFLICT`，成交数量越界是 `EXECUTION_QUANTITY_CONFLICT`；两者都保存证据并阻断新增风险。
- 卖出可预约资产 = 已核对资产 − 外部锁定 − 本系统全部 hold；交易所 `locked` 不得再次扣减。
- 费用以 `fee_asset` 原币种记账；缺少 `fee_asset` 的非零费用必须拒绝。
- `AccountState.books` 是账户内的稳定分区：`UNALLOCATED` + `book:{strategy_id}`。对每个资产，
  `account_total == UNALLOCATED + Σ books` 必须在每次提交时成立；`core.assert_book_conservation`
  在事务内校验，失败即整体回滚。
- 同一订单的账户层 `state.holds[cl_ord_id]` 与 book 层 `books[book_id].holds[cl_ord_id]` 在同一事务内创建、
  按成交比例释放、在撤单/拒绝/终态时一起释放；任一层失败都回滚整个账户事务。
  对 `QUEUED` 下单，发送前和恢复时均须核对两层预约。缺层、资产或金额不一致时保留原证据，
  记录 `ORDER_HOLD_UNRECONSTRUCTED` 并阻断发单，不得用风控重算的预约掩盖缺失。
- 归属不明的成交/订单不猜测策略：事实按 `UNALLOCATED` 记账以保持守恒，同时持久化
  `BOOK_ATTRIBUTION_UNKNOWN` 未决项并阻断新增风险；只有带逐单证据的 `RESOLVE` 才能解除。
- 报价结算的市价买入按累计报价支出记账：超出 `qty * price` 的成交被拒
  （`Execution exceeds the market quote budget`），不会静默多记账。
- **成交释放两层预约的真实口径**：BUY 每笔释放
  `execution.qty * execution.price`，仅当 `execution.fee_asset == command.quote_asset` 时再加
  `execution.fee`。admission 的 `fee_rate` 只是预约缓冲，不是实际成交费；BASE/第三币种手续费
  已在各自币种入账，不释放 quote hold。零费部分成交不得凭空消耗缓冲；账户层与 book 层完全同步。
- **终态清理覆盖两层**：终态观察、拒绝与剩余释放都按预约归属解析 book 层；迁移订单与
  仍无归属的订单，其镜像预约在 `UNALLOCATED` 上，必须与账户层一起释放，否则资金会被永久
  搁浅（`UNALLOCATED` 可用额度被幽灵预约占用）。
- **quote-settled MARKET BUY 的完成判据**：`booked_qty == command.qty` 不构成 FILLED，
  也不触发提前清理剩余预约；该订单在**报价预算耗尽**（`booked_quote >= qty * price`，交易所已无预算可花）
  或交易所终态观察（`FILLED` / `CANCELLED` / `REJECTED` 等）之前保持 PARTIALLY_FILLED，
  并保留真实剩余 quote 预算与配置缓冲。终态清理只释放真实剩余，不以请求 base 数量为完成目标。
  LIMIT 与 BASE-settled 的完全成交语义不变。
- 同一 book 同 symbol 存在**任何未终结订单**时，新的反向命令先拒绝
  `BOOK_OPPOSITE_ORDER_IN_FLIGHT`；报价结算的市价买入即使 base 已被超额覆盖，
  在交易所报告终态前仍属于未终结订单。终态订单只有在仍有预约时才继续阻断。
- 旧快照迁移时，归属仍属 `UNALLOCATED` 的账户层预约在 `UNALLOCATED` 账簿上**镜像**同一经济预约：
  这是同一笔预留的两层视图，不是第二次资产占用；`book_available` 因此反映真实可用额度。
  已有策略 book 的预约若缺失，属于缺陷，不会被迁移静默修复。

### 13.3 交易所端口

`ExchangePort` 必须区分：

| 结果 | 本地行为 |
|------|----------|
| `ACCEPTED` | 命令 `CONFIRMED`，建立订单观测 |
| `REJECTED` | 命令 `FAILED`，释放预约 |
| `NOT_FOUND` | 查询场景明确无记录；下单场景按未知处理 |
| `UNKNOWN` | 命令 `UNKNOWN`，保留预约，禁止自动重发 |
| `UNAVAILABLE` | 命令 `UNKNOWN`，保留预约 |

Binance 字段 `clientOrderId`、`orderId`、`executedQty` 只能在 `trader/adapters/broker/` 边界转换。

**新单的实时交易所规则门禁（2026-12-11）**：

- 每次 PLACE 发送前读取目标 `symbol` 的实时 `exchangeInfo`：返回中必须有唯一一行 symbol 与命令一致（按现有 broker 的 symbol 规范化：大写并去除 `-`、`/`），`status` 必须严格等于字面 `TRADING`（不折叠大小写或空白），`isSpotTradingAllowed` 缺省兼容、存在时必须为布尔 `true`。不得复用任何历史 `TRADING` 缓存；状态恢复 `TRADING` 只对之后的新命令生效。
- 上述检查失败（非字面 `TRADING`、缺失状态、空或错配 symbol、重复匹配行、非布尔或非 `true` 的现货标志）时订单在本地未发送，返回 `REJECTED` 并携带可审计原因码（`SYMBOL_NOT_TRADING:<status>`、`SYMBOL_NOT_FOUND:<symbol>`、`SYMBOL_AMBIGUOUS:<symbol>`、`SPOT_TRADING_NOT_ALLOWED`、`SPOT_TRADING_ALLOWED_FLAG_INVALID:<value>`）；Execution 按 13.1 的 `REJECTED` 语义置 `FAILED` 并释放预约。
- 该门禁只约束新单；查询与撤单不因此被阻断。读取 `exchangeInfo` 的网络失败仍按既有 `UNKNOWN` 处理并保留预约，不得记为交易所拒绝；已发送后的结果未知与交易所明确拒单的既有分类不变。

### 13.4 恢复对账

`ReconcileSnapshot` 字段：`account_id`、`checked_at_ms`、`generation`、`balances`、`external_locked`、`open_orders`、`executions`、`marks`、`stream_healthy`、`complete`。

- 首份完整快照初始化余额；后续快照先应用新成交事实，再用 `旧余额 + 新成交` 与交易所余额比较。
- 余额差异、未知外部成交、未知订单、未映射成交进入持久 `unresolved` 并阻断新增风险；人工 `resolve` 才能清除不可自动解释的差异。
- **余额差异未解释时，交易所余额只是观测**：保存在 `reconciliation.venue_balances`，不得覆盖权威内部余额。差异通过 `AccountRiskView.venue_balances` / `AccountRiskView.balance_differences` 与 `GET /v1/trading/metrics` 的 `venue_balances` / `balance_differences` 查询。
- `resolve(account_id, code, actor, evidence)` 必须携带解释证据：`kind`、`reference`、`reason` 均为非空字符串；`BALANCE_MISMATCH` 还必须逐资产给出与观测完全一致的 `internal` / `venue` / `difference`。证据一致时记入显式 `external_adjustment` 账目（含证据引用与操作员），再解除阻断；证据缺失、金额不符或账目已变化时保持阻断（`RESOLVE_REQUIRES_EVIDENCE` / `RESOLVE_EVIDENCE_INCOMPLETE` / `RESOLVE_EVIDENCE_AMOUNT_MISMATCH` / `RESOLVE_EVIDENCE_STALE`）。不得伪造无证据的调整分录。
- 可人工解除的差异码限于 `BALANCE_MISMATCH`、`EXECUTION_KEY_CONFLICT`、`UNKNOWN_EXECUTION`、`UNKNOWN_ORDER`；派生码（`UNKNOWN_COMMAND`、`ORDER_STATE_UNKNOWN`、快照新鲜度）只能由交易所证据解除，操作员命令返回 `RESOLVE_CODE_NOT_MANUALLY_RESOLVABLE`。
- 不完整分页、旧代际、旧时间戳、私有流不健康、未知 `SENDING/UNKNOWN` 命令都不得把账户恢复为 `READY`。
- `FILLED` 观测早于逐笔成交时产生 `FILL_OBSERVATION_MISMATCH`；逐笔成交补齐后自动解除。其余关键差异需要人工核对。

### 13.5 控制面 API

| 方法 | 路径 | 语义 |
|------|------|------|
| `POST` | `/v1/auth/login` | 设置 HttpOnly 会话 Cookie，返回 CSRF token |
| `POST` | `/v1/auth/logout` | 撤销会话 |
| `GET` | `/v1/auth/me` | 返回会话身份 |
| `POST` | `/v1/trading/orders` | 下单/策略重试；`202 + CommandReceipt` |
| `POST` | `/v1/trading/orders/{cl_ord_id}/cancel` | 撤单；`202 + CommandReceipt` |
| `POST` | `/v1/trading/control` | 控制命令：`BLOCK_NEW_RISK` / `RESUME_NEW_RISK` / `CANCEL_ALL` / `RECONNECT` / `RESOLVE` |
| `POST` | `/v1/trading/allocations` | 显式 book 划拨命令（`ALLOCATE`）；`202 + CommandReceipt` |
| `GET` | `/v1/trading/strategies` | 官方 Spot Demo 管理器的已安装策略、运行、资金与绩效快照 |
| `POST` | `/v1/trading/strategies/{strategy_id}/commands` | 逐策略提交 `LOAD` / `CONFIGURE` / `ALLOCATE` / `START` / `STOP`；`202 + CommandReceipt` |
| `GET` | `/v1/trading/books?account_id=` | 逐 book 余额、持仓、预约、可用预算、权益与估值完整性 |
| `GET` | `/v1/commands?account_id=&limit=&offset=` | 最近持久命令列表（account 隔离、稳定排序、显式 `has_more`） |
| `GET` | `/v1/commands/{command_id}?account_id=` | 查询命令持久状态、时间、原因、关联与子命令 |
| `GET` | `/v1/trading/orders/{cl_ord_id}?account_id=` | 查询订单与剩余数量 |
| `GET` | `/v1/trading/accounts/{account_id}/risk` | `AccountRiskView`，含 `venue_balances` 与 `balance_differences` |
| `GET` | `/v1/trading/metrics?account_id=` | UNKNOWN 命令、未补齐成交、余额异常、预约、对账年龄、outbox 积压、`venue_balances`、`balance_differences` |

- **控制面不暴露事实写入口**：`POST /v1/trading/executions`、`POST /v1/trading/observations`、
  `POST /v1/trading/reconcile`、`POST /v1/trading/resolve/{code}` 已从 Control API 移除。
  事实只能由 Execution 进程内部的 service / 端口调用写入；Control 进程不装配交易所 IO，也不写账户经济状态。
- `RESOLVE` 是操作员命令而不是事实入口：请求体 `{action:"RESOLVE", code, evidence}` 只在账户事务内落
  `QUEUED` 控制命令（`code` 与 `evidence` 参与命令幂等哈希），由 Execution 进程在 `resume_queued` 中
  按 13.4 的证据规则校验并应用；成功 `CONFIRMED`，证据失败 `FAILED` 且账户保持阻断。
  控制进程只做静态检查（`RESOLVE_REQUIRES_CODE` / `RESOLVE_CODE_NOT_MANUALLY_RESOLVABLE` /
  `RESOLVE_REQUIRES_EVIDENCE`），不判定任何账户事实。
- 写操作必须携带会话 Cookie 与 `x-csrf-token`。
- 审计身份只来自会话；请求体 `actor` / `requested_by` 不改变身份。
- 未登录返回 `401`；CSRF/Origin 失败返回 `403`；登录限流返回 `429`。
- `GET /v1/auth/me` 经会话鉴权返回 `{actor, csrf_token}`，设置 `Cache-Control: no-store`。
  前端刷新后以此恢复内存 CSRF token；开发免登录模式返回空 token；校验失败清除旧 token。
- `/health/live`、`/health/ready`、`/health/trading` 分别表示进程存活、API 可服务、交易就绪；交易未就绪返回 `503 + reasons`。
- `CANCEL_ALL` 必须为每个活动订单调用同一 `cancel()` 执行入口，子命令 ID 为 `{control_command_id}:{cl_ord_id}`；任一子撤单 `UNKNOWN` 时控制命令保持 `UNKNOWN`，不得显示全部已撤销。
- `GET /v1/commands` 的响应为 `{items,total,limit,offset,has_more}`；`limit` 1..200，默认 50，
  仅返回该 `account_id` 的命令。排序为已知 `created_at_ms` 新的在前，未知时间在后，同时间按
  `command_id` 升序；`has_more` 表示还有更早记录，不能把截断结果当作完整历史。
- 命令投影字段：`command_id`、`cl_ord_id`、`kind`、`action`、`status`、`error`、`actor`、
  `order_status`、`reason`、`resolution_code`、`evidence`、`created_at_ms`、`updated_at_ms`、
  `parent_command_id`、`children[]`（`command_id`/`cl_ord_id`/`status`/`error`/`order_status`）。
  时间只来自持久事件 trace；缺失为 `null`，不得填 0。`reason` 只来自持久控制请求；
  CANCEL_ALL 的父状态不等于子撤单结果，UI 必须逐子显示部分/失败/未知。
- `children[]` 只包含 CANCEL_ALL 受理时真实生成并持久化的 CANCEL 子命令：父命令必须是
  `CONTROL + CANCEL_ALL`，子命令 `kind=CANCEL`、`command_id` 必须等于
  `{parent_command_id}:{child.cl_ord_id}`，且 `cl_ord_id` 必须属于该 CANCEL_ALL 受理时
  持久化的 `active_orders` 捕获集；`parent_command_id` 用同一规则反推。
  父 `command_id` 允许包含 `:`；反推必须按完整 `:{cl_ord_id}` 后缀精确匹配，不得用
  `split(":")` 取第一段，也不得凭任意命令名的字符串前缀或形状相同的 ID 推断父子关联。
- `POST /v1/trading/control` 可带 `reason`（最多 500 字符），服务将其作为控制请求持久化原因，
  对 BLOCK_NEW_RISK、RESUME_NEW_RISK、CANCEL_ALL、RECONNECT、RESOLVE 均适用（RESOLVE 仍必须带
  `code` 与结构化 `evidence`，证据规则见 13.4）。提供的 reason 参与命令幂等身份；同一 command_id
  携带不同 reason 视为冲突，不得静默丢弃。
- Execution 在 `resume_queued` 重放 `QUEUED` 控制命令时，必须从持久
  `control.requests[command_id].reason` 重建与受理时相同的幂等身份；不得因省略 reason 触发
  `COMMAND_ID_REUSED_WITH_DIFFERENT_PARAMETERS` 而让命令永久停在 `QUEUED`。
- `BLOCK_NEW_RISK` 只阻断新增风险，查询和撤单仍可用；`RESUME_NEW_RISK` 解除人工阻断，但不能覆盖对账、余额或未知订单差异。
- 仅存在 `NEW_RISK_BLOCKED` 时，覆盖证明和快照校验通过的私有流仍接收成交与订单更新。私有流就绪不等于交易就绪：账户仍为 `BLOCKED`，直至 Execution 应用恢复命令且其他门禁全部满足。
- `ALLOCATE` 与 `RESOLVE` 都是持久命令：控制面只做结构检查并落 `QUEUED`，执行面在账户事务中校验余额/证据后应用。
  划拨不改变账户总额，未划拨资产始终保留在 `UNALLOCATED`。

#### 13.5.1 官方 Spot Demo 策略命令

- 两个端点仅接受已认证的控制台 owner，限 `binance_spot_demo`、当前 DEMO Execution
  和显式启用的管理器；写入还需 Origin / CSRF 校验。请求中的 `owner` 是执行实例，不是操作者。
  快照含 `account_id`、`owner`、`lease_token`、`observed_at_ms`、`ready`、`reasons`、
  `mark_price`、`unallocated_usdt` 和 `items[]`；策略、资金簿、部署分别用
  `strategy_id`、`book_id=book:{strategy_id}`、`deployment_id` 标识。
- 请求必须包含 `command_id`（`strategy-ui-` 加 1–100 位字母、数字、下划线或连字符）、
  `account_id`、`owner`、`lease_token`（正整数十进制字符串）、`code_hash`（64 位小写 hex）、
  `expected_revision`（非负整数）和 `action`。不接受模块路径或额外参数。
  命令按账户、ID 幂等，换操作者或参数冲突。同一策略一次只允许一个待处理命令。
- `NOT_LOADED` 可 `LOAD`；`LOADED` / `STOPPED` 可 `CONFIGURE`、`ALLOCATE` 或 `START`。
  加载、调整须同时给 `order_qty`（BTC）和 `max_exposure_usdt`；划拨只给 `amount_usdt`，
  从 `UNALLOCATED` 单向转入专属簿。以上均为正十进制字符串，整数最多 10 位，BTC 小数最多
  5 位，USDT 最多 2 位。通用划拨接口拒绝受管簿（`MANAGED_BOOK_RESERVED`）。
- 入队时检查当前租约与 30 秒内的运行观察。除 `STOP` 外，执行时还需原管理器、有效时限、
  风控与 DR 就绪。启动前校验资金、标记价、代码版本和未决人工订单。运行时禁止人工新增委托。
  `STARTING` / `RUNNING` / `BLOCKED` 可 `STOP`；已授权的停止绑定目标部署与修订，
  可由新租约持有者完成，不因心跳变旧失效，不能作用于替代部署。停止不撤单、不平仓。
- `202` 仅为受理。按原 ID 查询 `GET /v1/commands/{command_id}?account_id=binance_spot_demo`
  （`kind=STRATEGY`），并复核卡片状态、订单和账簿；超时或未知不得换 ID 补投。
- `items[].performance` 每次启动以预热完成时的本簿权益为基准。按 1m 收盘价计算
  `equity`、`pnl`（USDT）、`total_return`、`max_drawdown`、`benchmark_return`（小数比率）。
  `curve` 最多保留最近 60 点。仅相邻且间隔恰为一分钟的有效收益计入 `samples`；
  `sharpe` 采用零无风险利率，`information_ratio` 采用相对 BTCUSDT 买入持有的主动收益。
  两者按 365 × 1440 分钟年化，各自至少需要 30 个有效间隔及正样本方差，否则为 `null`。
  停止后按最后收盘价纳入该部署已入账的迟到成交和手续费，不纳入后续划拨，不新增收益样本。

### 13.6 运行拓扑

- Control API 进程：认证、命令查询、下单/撤单请求、研究管理和 SSE。
- Trading Runtime 进程：唯一账户执行实例；PostgreSQL `trading_runtime_leases` 租约防止双启动；启动顺序为存储 → 账本/风控/OMS → Adapter → 恢复对账 → 交易就绪 → 策略。
  有效租约只能凭原 owner 和 token 续租，同名实例不能重复获取。重新获取使用新的数据库完整事务 ID，
  不复用已释放或过期的 token；策略入队、消费、运行观察发布和发单准入在账户事务内校验租约。
  后台接管与显式启动串行；同一实例已持有租约时再次调用 `start()` 只复核当前就绪性，
  不重复创建服务、申请新租约、对账或重放队列。
- Research Worker 进程：`research.backtest_jobs` 租约 + fencing token；失败全量重跑；旧租约不得发布结果。
- 进程间只通过 PostgreSQL 表协调，不引入消息中间件。

实际独立入口：`trader.runtime.control_main`、`trader.runtime.trading_worker_main`、
`trader.runtime.research_worker_main`。控制面用 `TradingService(defer_send=True)` 在账户事务内
保存命令/风控预约，直接返回 `QUEUED`，不持有交易所 IO 端口；Runtime 周期消费。
`CONTROL` 请求在账户 `control.requests` 保留动作与活动订单，`CANCEL_ALL` 在所有子命令
明确前不得确认父命令；恢复不会把 `QUEUED` 控制动作当作未知发送。
控制面使用 PG 有效租约 owner/token 与账户 `control.runtime` 元数据交叉验证就绪，
恢复未完成、所有者未对齐或租约无效时新增风险返回 503。
新栈准入风控只有 `SpotRiskEngine`；执行进程通过 `risk.risk_policy_from_env()` 读取
`QTS_RISK_POLICY_JSON`（仅 `RiskPolicy` 字段，未知字段拒绝）与 `QTS_FEE_RATE`。
旧 `RiskService` 只是遗留配置/持久化 API，不构成第二套订单准入。
阶段 6 起 `trader.api.main` 已删除；`/v1/killswitch` 写入在 Control 上映射为持久
`BLOCK_NEW_RISK` / `RESUME_NEW_RISK` 命令，由 Execution 按租约应用，返回命令回执；
不存在进程内第二套 KillSwitch。`/v1/reconciler/trigger` 返回 503
`RECONCILIATION_IS_EXECUTION_OWNED`，`/v1/replay*`、`/v1/snapshots*` 返回 410
`LEGACY_REPLAY_RETIRED`，旧策略生命周期写入口返回 410
`LEGACY_STRATEGY_LIFECYCLE_RETIRED`。
独立入口强制会话鉴权，缺密码配置 fail-closed；缺 private WS 覆盖证明时真实执行入口
保持 `PRIVATE_STREAM_UNHEALTHY`，不能从 REST 成功推断就绪。

Runtime 的 `private_session_factory(runtime)` 在存储/service/账户租约之后构建
`PrivateTradingSession`；初次调用 `start()`，周期调用 `align()`，主动重连调用
`reconnect()`，均使用同一个 `RecoveryCoordinator` 门禁。`on_block(reason)` 持久关闭
账户 stream 健康和 runtime ready；`on_ready()` 只恢复流标记，会话与账户风险状态
均就绪后才最终发布 READY。缺会话报 `PRIVATE_SESSION_NOT_ASSEMBLED`，
缺覆盖证明报 `PRIVATE_STREAM_COVERAGE_UNPROVEN`；socket CONNECTED 不足以通过。

覆盖端口契约为
`coverage_provider(generation, first, last, connected_from_ms, buffered_through_ms) -> RecoveryCoverage | None`。
Binance 实现 `BinanceSpotCoverageProver` 仅以交易所服务器时间界定窗口：
`fetch_orders`/`fetch_trades` 必须报告分页完整，成交必须映射到本系统 `qts-` 订单，
窗口内无外部/重复成交，连续两遍回填逐字段一致，双快照成交均出现在回填中；
缓冲水位不得越过已证明窗口。任一不满足返回 `None`，`RecoveryCoordinator` 继续阻断。
REST 接收时间、本地 socket 状态或“观察到成交”均不能构造证明。
覆盖证明只扫描配置的 `QTS_SYMBOLS`；Runtime 以同一集合作为下单 allowlist，
`runtime.place()` 与持久 QUEUED 命令的 IO 边界都拒绝范围外 symbol，撤单/查询不限制。

`UnifiedStrategyRunner(runtime, deployment_id, plugin, instruments, strategy_id, warmup_events=0,
warmup_source=None, on_block=None)`
由独立执行入口可选装配，`on_market_data(MarketData, event_id=...)` 通过 `runtime.place()`；
事件重试使用相同持久命令，插件读取统一 `AccountRiskView`，不新建账本/预约/累计敞口。
门禁在账户恢复检查之后、进程重启后重新计数，不提供绕过开关。

指标预热契约（第四轮）：

- 插件可选声明 `stateful_indicators: bool` 与 `warmup_events: int`，由
  `describe_plugin_warmup(plugin)` 读取。未声明的插件按“有状态”处理：沉默不等于
  “可以冷启动交易”。声明 `stateful_indicators=False` 的插件无需预热。
- 预热长度取 `max(部署配置 warmup_events, 插件声明 warmup_events)`；插件声明是下界。
- 预热状态为 `PENDING / WARMING_UP / WARM / BLOCKED`，逐标的记录
  `{state, observations, required}`；所有标的都达到预热长度才进入 `WARM`。预热期间观察仍传给
  插件，但产生的信号一律丢弃，不提交订单。
- 同一 bar 身份（`bar_id` / `open_time_ms`）的重复或重放观测不得增加预热计数，也不得再次调用
  插件产生第二个决策；同一标的更旧的乱序 bar 直接丢弃。生产 bar 在 `available_at_ms` 之前不可见，
  预热窗口回放同样拒绝未完成 bar（`STRATEGY_WARMUP_UNFINISHED_BAR` /
  `STRATEGY_WARMUP_BAR_NOT_AVAILABLE`）。
- 预热与 live 共用同一 closed-KLINE 校验：**整个窗口先验证，再修改插件状态**。任一历史成员为
  非 KLINE 时以 `STRATEGY_WARMUP_NON_BAR_DATA` 阻断；缺少/矛盾/非法 bar 字段时以
  `STRATEGY_WARMUP_INVALID_BAR:<code>` 阻断；验证失败前不得调用插件、增加计数或进入 `WARM`。
- 预热窗口**重新采集**而非持久化：插件内部指标状态不可安全序列化，代码或参数变更后
  持久快照即失效。`warmup_source` 返回重新采集的历史观测（生产实现为 Binance 已收盘
  K 线），在恢复完成后回放；未完成 K 线不可见。
- 阻断原因：`STRATEGY_WARMUP_NOT_CONFIGURED`（有状态插件无预热长度）、
  `STRATEGY_WARMUP_HISTORY_EMPTY`、`STRATEGY_WARMUP_HISTORY_INCOMPLETE`、
  `STRATEGY_WARMUP_HISTORY_FAILED`、`STRATEGY_WARMUP_FAILED`、`STRATEGY_PLUGIN_ERROR`、
  `STRATEGY_WARMUP_NON_BAR_DATA`、`STRATEGY_WARMUP_INVALID_BAR:<code>`。
  阻断时 `on_block` 关闭账户新增风险，健康接口不得假装就绪。
- 就绪响应增加 `strategy_warmup_remaining`、`strategy_warmup_state`、
  `strategy_warmup_reason`、`strategy_warmup_instruments`、`strategy_ready`
  （未装配策略时为 `null`）。

执行入口的行情契约（阶段 3）：

- `MarketData` 增加 `available_at_ms`（整数毫秒）与 BAR_V1 元数据
  `bar_id` / `open_time_ms` / `close_time_ms` / `interval`。新栈 KLINE 必须携带显式
  `open_time_ms`、受支持的 `interval`、等于 `open_time_ms + interval_ms` 的 close/available
  字段以及 `kline_close`；缺失/矛盾字段分别抛 `BAR_OPEN_TIME_REQUIRED` /
  `BAR_INTERVAL_REQUIRED` / `BAR_CLOSE_TIME_REQUIRED` / `BAR_TIMESTAMP_INCONSISTENT` /
  `BAR_CLOSE_PRICE_REQUIRED` / `INVALID_BAR_CLOSE`，不得用 `timestamp` 或 `price` 伪造
  BAR_V1。K 线在 `available_at_ms > 决策时钟` 时抛 `BAR_NOT_AVAILABLE_YET`，插件与账本均不可见。
  `available_at_ms` 的 timestamp 回退仅保留给非新栈 legacy 消费者。
- Binance `closeTime` 是含尾毫秒（`open_time + interval - 1`），在适配边界归一化为
  BAR_V1 的 `close_time_ms = open_time_ms + interval_ms`；`available_at_ms = close_time_ms`。
  `_market_loop` / `warmup_source` 只从已收盘 K 线构造观测，REST ticker 不再作为新栈决策输入；
  缺少 K 线端口时抛 `CLOSED_BAR_SOURCE_REQUIRED`，不回退 ticker。
- 执行进程的决策时钟使用 `VenueClock`：每次采样保存 venue 时间锚点，并以独立可注入的
  **单调经过时间**推进；本地 wall clock（包括前跳/后跳）不得推进 bar 可见性。每次 feed 前
  重新采样，时间源失败/单调源回退直接阻断。策略可见性、feed、warmup 与对账使用同一 venue
  时间域。`local_clock` 参数仅为构造兼容保留，不参与决策。
- 新栈 `UnifiedStrategyRunner` 只接受已收盘 `MarketDataType.KLINE`；所有其它市场数据类型
  （TICKER / TRADE / DEPTH / FUNDING / INDEX_PRICE / MARK_PRICE）在插件与账户副作用之前
  抛 `NON_BAR_MARKET_DATA`。没有 ticker 默认旁路或生产 opt-out；legacy orchestrator 不属于
  新栈，阶段 6 删除。
- MARKET 参考价取触发 bar 的 close，`price_source = MARKET_REFERENCE_CLOSED_BAR`，
  `price_at_ms = close_time_ms`，`price_reference_id = bar_id`；LIMIT 仍取信号声明价。

## 14. Research Dataset / Event Runtime 契约

### 14.1 Dataset

`identity` 必填：`venue`、`market_type`（仅 `SPOT`）、`symbol`、`base_asset`、`quote_asset`、`interval`、`source`、`version`。

- `dataset_id` 为内容哈希；相同内容幂等，不同内容生成不同 ID。
- BAR_V1 要求固定周期、`close_time_ms = open_time_ms + interval_ms`、`available_at_ms = close_time_ms`。
- 不允许未完成 K 线；不同 dataset 混跑前必须校验市场、venue、计价资产、周期和完整 bar calendar。
- 数据集只读，不允许原地更新。

### 14.2 Event Backtest Runtime

- 信号在收盘 bar 产生，最早下一根 bar 开盘成交。
- 市价单使用开盘价加不利滑点；限价单按开盘/触价成交且不突破限价。
- 每个 bar 都产生净值；净值 = 现金 + 持仓市值。
- 策略数量原样进入风控；现货 `SHORT` / `CLOSE_SHORT` 明确拒绝，不转换为平多。
- 卖出不得超过当前持仓；第一笔成交后的持仓对后续信号可见。
- 结果必须包含 `equity_curve`、`cash`、`positions`、`fees`、`fills`、`risk`（通过/拒绝）、`rejections`、`closed_trades`、`win_rate`、`max_drawdown`、`manifest_hash`。
- `vectorbt` 只能用于 `research_screening`；`admission_evidence` 必须由 `event_runtime` 产生，且要求正费用与滑点。

### 14.3 回测任务

| 方法 | 路径 | 语义 |
|------|------|------|
| `POST` | `/v1/research/datasets` | 冻结数据集 |
| `GET` | `/v1/research/datasets` | **数据集目录**（只含元数据，不含行情载荷） |
| `GET` | `/v1/research/datasets/{dataset_id}` | 读取冻结数据集 |
| `GET` | `/v1/research/strategies` | 列出允许提交回测的已安装策略及参数 |
| `POST` | `/v1/research/backtests` | 提交冻结 manifest，返回持久 `run_id` |
| `GET` | `/v1/research/backtests` | 列出任务 |
| `GET` | `/v1/research/backtests/{run_id}` | 查询状态/结果 |
| `POST` | `/v1/research/backtests/{run_id}/cancel` | 请求取消 |
| `POST` | `/v1/research/backtests/{run_id}/retry` | 显式重试 `FAILED` 任务，返回 202 |

- Worker 每次 claim 增加 `attempt` 与 `fencing_token`；`finish` 必须匹配租约和 token。
- **`FAILED` 是终态**：claim 只领取 `QUEUED` 或租约过期的 `RUNNING`，绝不自动重跑确定性失败。
  重试必须由调用方显式触发（`POST .../retry`），且保留 `run_id`、冻结 manifest 与 manifest 哈希，
  `attempt` 累计增长；并发重试通过 `status='FAILED'` 的 CAS 保证幂等。
- 非 `FAILED` 状态调用 retry 返回 409；不存在的 `run_id` 返回 404。
- 旧租约提交必须失败；结果只发布一次。

### 14.3.1 数据集目录

`GET /v1/research/datasets` 只返回元数据（`dataset_id`、symbol/interval/month、bar 数、覆盖窗口、
质量标记、provenance 摘要、是否官方可用），**绝不加载行情载荷**。

| 参数 | 说明 |
|------|------|
| `symbol` | 按币对过滤 |
| `month` | 按 `YYYY-MM` 过滤 |
| `official_only` | 只返回具备可信发布关联的数据集 |
| `limit` / `offset` | 分页，`limit` 默认 50、最大 200 |

### 14.3.2 提交准入

- `dataset_ids` 必须是 `ds_*` 且已存在。
- `engine` 只允许 `event_runtime`；`purpose` 允许 `research_screening` 与 `admission_evidence`。
  提交非事件引擎返回 422。旧 vectorbt 通路（`POST /v1/backtests`）保持不变。
- 「官方可用」只来自**可信关联**（`research.dataset_links` + 已 `PUBLISHED` 的历史数据集），
  绝不依据调用方声明的 `source` 字符串。提交时校验发布状态与 provenance，
  执行前由 `ResearchExecutor` 复核冻结的 provenance 哈希与内容哈希。
- 阶段 3 起 `BacktestApplication` **必须**注入 eligibility 检查器；没有
  `eligibility=None` 构造或提交路径（`DATASET_ELIGIBILITY_GATE_UNAVAILABLE`）。每个数据集
  必须有 `official_eligible=true` 且带 `provenance_hash` 的可信关联
  （`DATASET_PROVENANCE_UNTRUSTED`）；调用方提供的 `provenance` 只能重复可信哈希，
  不能替换或遗漏（`DATASET_PROVENANCE_MISMATCH`）。Control 与组合开发入口
  （`runtime/trading_main.py`）共用 `runtime/history_plane.py` 的 fail-closed 装配。
- `retry` 在重新排队前重新核验资格与冻结 provenance；资格失败保持 `FAILED`，不改变
  `attempt` 或 manifest。历史存储不可用统一返回 `HISTORY_STORE_UNAVAILABLE`
  （API retry 映射 503）。
- 数据集集合在入队前校验 venue、market、interval、quote asset、唯一标的与**完整已收盘 bar
  日历**（`available_at_ms == close_time_ms`）；不满足直接拒绝，不产生排队任务。

### 14.4 回测报告模型标记

- `research.backtest_jobs` 查询记录必须返回 `model` 字段。
- `model=event_runtime` 仅当成功结果包含 `engine=event_runtime`；其余历史成功结果返回 `model=legacy`，不得作为准入证据。
- 旧结果不得原地改写；读取时标记，新运行使用冻结 manifest 全量重跑。

### 14.5 研究冻结输入与证据字段

- 共享核心经济模型版本为 `spot_bar_v2_shared`，新任务 manifest 与结果均显式记录此版本。无版本或旧 `spot_bar_v1` 任务执行前拒绝；旧结果读取标为 `model=legacy`，即使其 engine 名称仍为 `event_runtime`。不得静默用新核心重跑旧冻结任务，必须新建 manifest。
- `ResearchExecutor.execute` 在加载插件前重新校验冻结策略 `code_hash`，缺失或源码变化则拒绝；读取 dataset 后按 `freeze_dataset` 重算 ID，并校验实际 identity/bars 的内容哈希，不能在原 ID 下执行被修改的数据。
- 新研究结果的 `manifest_hash` 是任务中完整冻结 manifest 的哈希，包含策略源码、版本、参数及风控配置；`runtime_manifest_hash` 单独保留 BAR 模拟参数哈希，不得代替完整输入证明。执行前必须校验任务 manifest 与持久 hash 一致。
- `research_screening` 的 `admissible=false`；只有 `purpose=admission_evidence` 且无 `errors`、无执行拒绝时，事件运行结果才可报告 `admissible=true`。该字段不替代执行准入的其他门禁。
- 报告 `limitations` 必须声明 `BAR data cannot validate queue priority or market impact.`。
- BAR 与 `TradingService` 共用 `trader.trading.core.reserve_order`、`apply_ledger`、`apply_position`、`release_hold`，BAR 通过 `book_execution` 组合真实成交去重、聚合和账务；生产服务保留事务、冲突证据与 outbox 编排。BAR 撮合默认全量成交，部分成交通过共享逐笔入口验证。
- `risk_config` 仅允许 `RiskPolicy` 字段；金额/费率转为 `Decimal`，新鲜度字段为整数毫秒，未知字段必须拒绝。BAR 使用历史开盘/收盘时点及对应估值更新账户视图，然后调用与实盘相同的 `SpotRiskEngine`；委托和剩余预约计入相同组合限额。
- 策略持仓按实际基础资产净额计算：BUY 增加 qty、SELL 减少 qty；手续费资产为 base 时再扣 fee。手续费资产账本仍单列原币种费用，不能再重复扣余额。

### 14.6 联合回测冻结 manifest 与逐 book 结果（阶段 4）

提交 manifest 有两种互斥形态，二者不能同时出现：

- **单策略** `strategy`：既有行为与结果字段保持不变。
- **联合** `strategies`（至少 2 个）+ `book_allocations`。每个 `strategies[i]` 必须声明稳定的
  `strategy_id`，并可带 `module_path`、`params`、`version`、`code_hash`；冻结时补
  `book_id = book:{strategy_id}`。重复 `strategy_id` 或重复 book 在入队前拒绝。

联合冻结规则：

- `book_allocations` 的键必须**恰好**是全部策略 book；金额为正且总和必须等于 `initial_cash`。
  未声明策略的 book 或遗留 `UNALLOCATED` 余额不属于联合 manifest 的冻结输入。
- 冻结 manifest 包含排序后的 `dataset_ids`、`strategies`、`book_allocations`、`initial_cash`、
  `fee_bps`、`slippage_bps`、`engine`、`purpose`、`runtime_version`（`spot_bar_v2_shared`）、
  `risk_config` 与 `provenance`（dataset_id → 可信 provenance hash）。
- 提交、重试和执行共用 `normalize_backtest_manifest`。提交后调用方修改自己的嵌套 `params` /
  `book_allocations` 不会改变已存 manifest；重试或执行发现存储文档被改写（哈希不符）时拒绝，
  不静默改写、不沿用旧哈希执行。
- `manifest_hash = sha256(canonical(frozen manifest))`，`dataset_ids` 与策略按稳定键排序，
  因此相同输入不依赖调用方顺序。同一冻结 manifest 重复提交或在全新进程重跑必须得到相同
  `manifest_hash` 与确定性结果；`runtime_manifest_hash` 仍只代表 BAR 模拟参数，不能替代前者。
- 联合运行共享同一个账户现金，但每个信号按 `strategy_id` 路由到自己的 book；book 之间不得
  借用余额或预算。超出自身 book 预算的意图以 `BOOK_INSUFFICIENT_AVAILABLE_BALANCE` 明确拒绝，
  其他 book 的余额、预约、预算与交易能力不受影响。
- 逐 book 结果位于 `result.books[]`：`book_id`、`allocation`、`equity`、`valuation_complete`、
  `balances`、`positions`、`held`、`available`、`fees`、`valuations`；`result.book_fees` 是逐 book
  实际成交手续费，必须满足 `Σ book_fees == total_fees`，且各 book 权益之和等于账户权益。
  `result.fills[]` 逐笔携带 `book_id`、`strategy_id` 与 `cl_ord_id`；`result.rejected_intents[]`
  记录**准入与成交两个阶段**被拒意图的 `strategy_id`、`book_id`、方向、数量与原因码，
  供逐策略审计；成交阶段拒绝同时计入 `execution_rejections` 与 `errors`。
  回测侧逐 book 数值使用规范十进制文本（与研究结果其余字段一致）；实盘
  `GET /v1/trading/books` 仍沿用阶段 2 的快照序列化形式（数值相等，文本不保证归一）。
- **成交必须由所属 book 自有预算承担**：准入按参考价预留，成交按实际成交价结算；当不利
  滑点使实际成本超出该 book 的预留预算时，成交被明确拒绝
  （`BOOK_INSUFFICIENT_AVAILABLE_BALANCE`）并释放两层预约，book 余额不得为负。
  该规则由共享纯函数 `core.book_budget_available`（`books.book_available_including`）表达，
  回测与实盘共用同一 book 事实，不另建经济实现。
- `ResearchExecutor` 在执行前复核冻结 provenance **以及关联当前的可信状态**
  （`official_eligible`、历史数据集标识与 provenance hash）：排队期间关联失去官方资格时
  按 `Frozen provenance mismatch` 拒绝执行；数据集内容哈希先于结构校验比较，
  内容被改动时报 `Dataset content hash mismatch`。
- 订单由 `trader.trading.order_spec.build_order_spec`、`core.reserve_order` 与
  `core.book_execution` 产生，symbol/side/qty/price 与实盘命令语义一致：LIMIT 使用信号限价，
  MARKET 使用已收盘 bar 的 close 作为参考价；不新增第二套经济实现。
- `ResearchExecutor` 在加载插件前复核全部策略的冻结 `code_hash`、manifest 哈希、dataset
  内容哈希与 provenance；任一不符直接拒绝。结果继续携带 `dataset_ids`、`dataset_provenance`、
  `runtime_version`、`manifest_hash` 与 `runtime_manifest_hash`，供全链路追溯。
- Research Worker 只连接 Research 存储，不读取实盘账户/订单状态，也不写交易所。真实 PostgreSQL
  进程验收要求：仅存在 `research` schema 的隔离数据库也能完成 Control 提交、独立 Worker 执行
  与结果发布。

### 13.7 运行期对账、交易所规则与沙箱验证

- Trading Runtime 每 `QTS_RECONCILE_INTERVAL_SECONDS` 秒拉取完整 `ReconcileSnapshot`；撤单/成交终态必须来自快照中的订单观测或逐笔成交，不得由本地请求推断。
- 快照必须同时报告：
  - `openOrders` 中的本系统订单；
  - `allOrders` 中本系统前缀（默认 `qts-`）已关闭订单的终态，避免撤单后订单从 `openOrders` 消失导致永久无法确认；
  - 最近窗口内的逐笔成交。
- `UNKNOWN_ORDER` 仅在本系统无法归属的外部订单仍出现在完整快照中时保持阻断；完整快照确认其已消失后自动解除并保留审计事件。`BALANCE_MISMATCH`、`EXECUTION_KEY_CONFLICT`、`UNKNOWN_EXECUTION` 仍需人工核对。
- 交易所规则在 Adapter 边界归一化：`LOT_SIZE.stepSize` 向下取整数量、`PRICE_FILTER.tickSize` 取整价格、`NOTIONAL.minNotional` 预拒绝、`quoteAssetPrecision` 归一化 MARKET BUY 的 quote 金额；Core/Service 不接触原始 filter 字段。
- MARKET BUY 以 quote 金额结算，交易所成交的 base 数量可能小于请求数量；只要逐笔成交可对上账，`FILLED` 观测不要求 `cumulative_qty == command.qty`。LIMIT 订单仍要求 `FILLED` 精确覆盖委托数量。
- `POST /v1/trading/reconnect` 接收 `{command_id, account_id}`，返回 `202 + CommandReceipt`；
  动作 `RECONNECT` 由独立 Runtime 消费，先持久关闭 stream/ready 门禁再重建会话并对账。
  无覆盖证明保持阻断；必须等待命令确认及 `/health/trading` 重新 `READY`。
  中断或结果未知不得自动重复重连，命令状态保持可见。
- 沙箱验证脚本：`scripts/testnet_e2e.py`（下单/撤单/成交/重连，产出 `artifacts/e2e_evidence_final.json`）、`scripts/observe_trading_runtime.py` + `scripts/mark_observation.py` + `scripts/summarize_observation.py`（24h 观察窗口证据）。

### 13.8 阶段 0 冻结的进程责任矩阵（2026-11-02）

本节是阶段 0 对第 13 节的**增量冻结**，不改变第 13.1–13.7 节的既有契约语义。
阶段划分与验收项见 `docs/FOUNDATION_REFACTOR_PHASE0.md`。

**进程 / 凭据 / 命令 / 事实 / 查询责任矩阵**：

| 进程 | 交易所写凭据 | 命令（写） | 事实（写） | 查询（读） |
|---|---|---|---|---|
| Control API | 无 | PLACE / CANCEL / CONTROL 受理，落库为 `QUEUED` | **不得**暴露 | 命令状态、订单、风险视图、指标 |
| Execution | 有（唯一） | 消费 `QUEUED` 并发送 | **唯一**（REST 对账快照、WS 成交、订单观测） | 就绪状态、内部指标 |
| Research Worker | 无 | 无 | 无 | 发布冻结回测结果 |
| History Worker | 无 | 无 | 无 | 导入历史数据集 |

- Control API 进程**不装配任何交易所 IO 端口**，也不持有交易所写凭据；
  其事实写入口（`POST /v1/trading/executions`、`POST /v1/trading/observations`、
  `POST /v1/trading/reconcile`、`POST /v1/trading/resolve/{code}`）已按阶段 1 迁出 Control API
  （见 13.11），事实写入只保留 Execution 进程内部 service/端口调用。
- Execution 进程是账户经济状态的**唯一**写入者（账本、持仓、预约、成交、余额）。
- 进程间只通过 PostgreSQL 协调；不引入消息中间件。
- 覆盖范围与既有 13.6 运行拓扑一致；本节只把"谁持有凭据、谁能写事实"写成可判定条目。

### 13.9 `book_id` 策略子账本数据契约（阶段 2 已实现）

> 2026-11-02：阶段 2 已按本节契约实现（`AccountState.books`、双层预约、`ALLOCATE` 命令、
> `BOOK_ATTRIBUTION_UNKNOWN`、逐 book 查询）。以下冻结定义保持不变，实现细节与证据见 13.12；
> 历史“阶段 0 只冻结”的描述仅作基线记录。

**标识**

- `book_id` 形如 `book:{strategy_id}`，稳定于部署、重启与回测批次；实盘与回测共用同一 `book_id`。
- 未分配账簿使用保留标识 `UNALLOCATED`。
- `deployment_id` 保持"命令归属 / 幂等字段"语义，**不承担资产隔离职责**。
  现状核实：余额 / 持仓 / 预约当前是账户级（`trader/trading/models.py` 的 `AccountState`），
  策略间资金隔离当前不存在，由本契约补齐。

**守恒与结构**

- 对每个资产 `A`：`account_total[A] == UNALLOCATED[A] + Σ book[A]`，在同一事务内恒等。
- 只有**显式划拨**命令能把资产从未分配账簿移入某个 `book_id`；禁止按策略隐式归集。
- 一笔新订单在**同一账户事务**内完成账户层预约与 book 层预约；任一层失败整体回滚。
- 某 `book_id` 的可用资产只由该 book 自身的余额与持仓决定，**不得借用**其他 book 或账户总余额。
- 同一 `book_id` 上已有未终结的反向在途订单时，新的反向命令**先拒绝**（明确拒绝码），
  不排队、不自动净额。

**归属不明的事实**

- 无法明确归属到某个 `book_id` 的成交 / 余额差异：记入未决原因码并**阻断**新增风险。
  **不得猜测历史归属**，不得按 symbol、比例、时间顺序等启发式规则分摊。

**划拨**

- 显式划拨在余额不足时被拒绝（`ALLOCATION_INSUFFICIENT_UNALLOCATED`），账户总额与任何
  book 余额都不变。目标 book 的可见性按路径区分：直接（非 deferred）划拨在转账前登记目标 book，
  失败后空 book 可观察；Control 排队阶段不登记 book；Execution 处理失败时命令置 `FAILED`
  并写 `book.allocation_failed`。

**迁移**

- 迁移**不猜测历史归属**：存量资产一律留在 `UNALLOCATED`，直到人工显式划拨；
  归属仍在未分配账簿的存量预约也在该账簿上镜像，策略 book 的预约缺失不会被迁移修复。
- 迁移**不清库、不改写历史**：既有 `trading_accounts` 快照、`trading_ledger`、`trading_events`
  原样保留；`book_id` 以新增字段 / 新增投影方式落地。

### 13.10 阶段 0 记录的已知契约偏差（阶段 1 修）

阶段 0 用确定性 fake 复现了两处与本节既有契约语义不一致的行为。**本阶段不修改实现**，
仅登记偏差，修复与解除基线属阶段 1：

| # | 既有契约要求 | 当前实现 | 复现测试 |
|---|---|---|---|
| D1 | 13.4：余额差异进入持久 `unresolved` 并阻断新增风险；人工 `resolve` 才能清除**不可自动解释**的差异 | `_apply_reconcile_snapshot` 把交易所余额覆盖进权威余额，未解释的账实差异被吸收；`resolve` 只按原因码删除条目，之后账户回到 `READY` | `trader/tests/test_phase0_foundation_safety.py::test_balance_mismatch_keeps_blocking_until_the_difference_is_explained`（严格 xfail） |
| D2 | 13.1：`UNKNOWN` 命令保留预约、恢复只查询不自动重发；新增风险受阻断 | `resume_queued` 在存在 `UNKNOWN` 命令时仍继续发送后续命令；另一条命令 `ACCEPTED` / `REJECTED` 时账户级 `_resolve_unresolved(state, "UNKNOWN_COMMAND")` 清除该阻断 | `trader/tests/test_phase0_foundation_safety.py::test_unknown_command_blocks_further_sends_and_keeps_its_own_block`（严格 xfail） |

修复方向（阶段 1）：`resolve` 解除余额差异必须携带解释证据；`UNKNOWN` 的解除按 `command_id` 定向。
阶段 1 完成后删除两个 `xfail` 标记，安全断言转为普通通过断言。

### 13.11 阶段 1 安全修复（2026-11-02，已实现）

阶段 1 关闭了 13.10 记录的两处偏差，并移除了公开事实入口与数据资格回退旁路。实现与证据：

| # | 行为 | 稳定拒绝码 / 证据 | 测试 |
|---|---|---|---|
| D1 | 未解释余额差异不覆盖权威内部余额；交易所值作为 `reconciliation.venue_balances` 观测保留 | `BALANCE_MISMATCH` 保持阻断；`risk_view.venue_balances` / `balance_differences`、`metrics.balance_differences` 可查询 | `test_phase0_foundation_safety.py::test_balance_mismatch_keeps_blocking_until_the_difference_is_explained`；`test_trading_service.py::test_balance_mismatch_is_evidence_and_blocks_new_risk`；`test_phase1_foundation_safety.py::test_balance_difference_is_queryable_until_it_is_explained` |
| D1 | `resolve` 必须带证据；证据一致后记入显式 `external_adjustment` 账目 | `RESOLVE_REQUIRES_EVIDENCE`、`RESOLVE_EVIDENCE_INCOMPLETE`、`RESOLVE_EVIDENCE_AMOUNT_MISMATCH`、`RESOLVE_EVIDENCE_STALE`、`RESOLVE_CODE_NOT_MANUALLY_RESOLVABLE`、`RESOLVE_CODE_NOT_PENDING` | `test_phase1_foundation_safety.py::test_resolve_is_an_evidenced_command_applied_by_the_execution_process` |
| D1 | 操作员解除走 `RESOLVE` 控制命令：Control 只落 `QUEUED`，Execution 校验并应用 | 成功 `CONFIRMED`；失败 `FAILED` 且保持阻断 | 同上（含 control→execution 闭环） |
| D2 | 未决 `UNKNOWN` PLACE 阻断后续新风险；新 PLACE 明确拒绝 | `UNKNOWN_COMMAND_PENDING` | `test_phase0_foundation_safety.py::test_unknown_command_blocks_further_sends_and_keeps_its_own_block`；`test_phase1_foundation_safety.py::test_resume_queued_sends_no_new_risk_while_a_command_is_unknown` |
| D2 | `UNKNOWN_COMMAND` 按 `command_id` 定向解除，其他命令结果不影响 | 未决项带 `scope=<command_id>` | `test_phase1_foundation_safety.py::test_unknown_release_is_scoped_to_its_own_command`、`test_another_commands_result_cannot_clear_a_pending_unknown` |
| L5 | Control API 无事实写入口；Execution 保留唯一事实写入路径 | 路由表与 OpenAPI 断言 | `test_phase1_foundation_safety.py::test_control_api_exposes_no_fact_write_routes` |
| L5 | Control 进程无交易所写凭据，环境出现凭据也只排队 | `CONTROL_PROCESS_CANNOT_EXECUTE` | `test_phase1_foundation_safety.py::test_control_process_never_sends_even_with_credentials_in_the_environment` |
| L8 | 历史存储不可用时研究提交 fail-closed，无 `eligibility=None` 回退 | `HISTORY_STORE_UNAVAILABLE`（422） | `test_phase1_foundation_safety.py::test_history_store_failure_makes_research_submission_fail_closed`、`test_provenance_check_failure_is_a_stable_rejection`、`test_research_api_maps_the_fail_closed_rejection_to_422` |
| 1.9 | 重复 `exec_id` 幂等、乱序回报不二次记账、并发 place 只发送一次 | — | `test_phase1_foundation_safety.py::test_duplicate_execution_is_booked_once`、`test_out_of_order_execution_reports_are_booked_once`、`test_concurrent_place_with_the_same_command_sends_once` |
| 1.10 | 四种交易所结果的状态、预约与阻断语义 | `UNKNOWN`/`UNAVAILABLE`/下单 `NOT_FOUND` → 命令 `UNKNOWN`、保留预约、阻断；`REJECTED` → `FAILED`、释放预约、不阻断 | `test_phase1_foundation_safety.py::test_uncertain_place_outcomes_keep_the_hold_and_block`、`test_rejected_place_releases_the_hold_and_does_not_block`、`test_cancel_not_found_does_not_report_the_order_cancelled` |
| 1.11 | 真实 PG 同账户并发事务的快照与追加表一致，重启 `read()` 语义不变 | — | `test_trading_postgres.py::test_postgres_snapshot_and_append_tables_stay_consistent_across_restart`（需 `POSTGRES_CONNECTION_STRING`） |

约束：以上调整不引入新表、不改订单规格、不改部署拓扑；`UNKNOWN` 命令仍不自动重发；
操作员命令不能指定任何金额，调整额只能由 Execution 依据自身观测到的差异计算。

### 13.12 阶段 2 实现与验收证据（2026-11-02）

**统一订单规格（2.1–2.3）**

- `trader/trading/order_spec.py` 是策略侧唯一规格入口：`build_order_spec()` 从
  `Signal.order_type`、`Signal.price`、参考价、参考来源和时点构造 `OrderSpec`；
  `OrderSpec.to_command()` 生成 `PlaceOrderCommand`。`validate_order_command()` 同时用于
  service 准入与 Binance adapter，未知/缺失规格在本地拒绝，不静默换类型。
- `Signal` 新增显式 `order_type` / `time_in_force`；`signal.metadata` 不再读取订单类型或价格来源。
  内置策略显式声明 `OrderType.MARKET`。
- 价格来源枚举：`SIGNAL_LIMIT`、`MANUAL_LIMIT`、`MARKET_REFERENCE_TICKER`、
  `MARKET_REFERENCE_CLOSED_BAR`、`MANUAL_REFERENCE`、`BACKTEST_CLOSED_BAR`。
  LIMIT 保留信号价；MARKET 使用参考价并把来源/时点写入命令、`order.queued` 事件和订单查询。
  当前生产 ticker 输入如实标记为 `MARKET_REFERENCE_TICKER`，不伪称已收盘 bar；阶段 3 才替换输入。

**book 子账簿（2.4–2.10）**

- `trader/trading/books.py` 定义 `UNALLOCATED`、`book:{strategy_id}`、`BookLedger` 与
  `AccountState.books`。`book_id` 稳定于部署/重启/回测，`deployment_id` 只保留命令归属语义。
- 每次写事务校验逐资产守恒 `account_total == UNALLOCATED + Σ books`；失败关闭并回滚。
- 新订单在同一账户事务创建账户层与 book 层预约；成交按数量比例释放两层；撤单/拒绝/终态释放剩余预约。
- 同一 book 同 symbol 的未终结反向订单先拒绝 `BOOK_OPPOSITE_ORDER_IN_FLIGHT`；不排队、不净额。
  book 可用资产只来自自身余额减自身预约，账户余额不足或 book 预算不足分别返回
  `INSUFFICIENT_AVAILABLE_BALANCE` / `BOOK_INSUFFICIENT_AVAILABLE_BALANCE`。
- `ALLOCATE` 命令通过 Control→PostgreSQL→Execution 执行，幂等且只能从 `UNALLOCATED` 划入
  `book:{strategy_id}`；`GET /v1/trading/books` 返回每 book 的权益/预算，供阶段 4 使用。
- 归属不明的订单/成交：事实按 `UNALLOCATED` 记账（守恒），同时持久化
  `BOOK_ATTRIBUTION_UNKNOWN` 未决项并阻断新增风险；`RESOLVE` 要求逐单证据且只接受已完全成交、
  无剩余预约的订单，防止迟到成交使归属失效。旧无 scope `UNKNOWN_COMMAND` 仅在能证明
  `command_id` 归属时迁移，否则保留 `LEGACY_UNKNOWN_COMMAND_UNATTRIBUTED` 阻断。

**迁移（2.12）**

- `store.decode_state()` 对缺失 `books` 的旧快照把既有 `balances`/`positions` 全量放入
  `UNALLOCATED`，并标记既有在途订单为归属不明；不猜测策略、不清库、不改写
  `trading_ledger` / `trading_events` / 既有订单意图。完整操作步骤见
  `docs/PHASE2_BOOK_LEDGER_MIGRATION.md`。
- 重复解码/事务迁移幂等；真实 PG 用例验证旧行保持、重启后 book 与权益查询一致。

**风险配置（L9 / 2.9）**

- `risk.risk_policy_from_env()` 从 `QTS_RISK_POLICY_JSON` 读取 `RiskPolicy` 字段，
  `QTS_FEE_RATE` 提供费率；未知字段/非法值拒绝。Control 与 Execution 都使用该显式配置；
  Execution 在 `resume_queued` 发送 QUEUED PLACE 前用自身 policy 复检（临时移除该订单自身预约）：
  `RiskRejected` 标记命令 FAILED、订单 REJECTED 且释放两层预约。策略决策若在复检时
  `NotReady` 则拒绝本次未发送订单；非受管委托的临时风控未就绪保留 QUEUED。
  最后发送边界确认未发生交易所 IO 的准入失败才可拒绝并解冻；不确定的发送结果保留预约并查证。
  旧 `RiskService` 不再参与新栈准入判断。

**验收证据**

| 验收 | 主要证据 |
|---|---|
| 2.1 / 2.2 | `test_phase2_foundation_safety.py::test_strategy_order_type_comes_from_the_signal_field_not_metadata`、`test_limit_and_market_specs_are_explicit_auditable_and_idempotent`、`test_adapter_refuses_an_unsupported_spec_before_any_venue_io` |
| 2.3 | `test_market_reference_price_source_and_time_are_recorded`、`test_closed_bar_reference_is_labelled_as_a_closed_bar_not_a_ticker` |
| 2.4 | `test_book_id_is_stable_across_service_restart_and_queried_per_book`、`test_deployment_id_never_becomes_a_book_key...`、`test_phase2_postgres.py::test_postgres_books_allocation_and_order_survive_restart` |
| 2.5 | `test_every_commit_keeps_account_total_equal_to_book_partitions`、PG 原子回滚用例 |
| 2.6 | `test_allocation_is_a_durable_idempotent_control_to_execution_command`、`test_allocation_rejects_invalid_or_insufficient_requests...`、`test_concurrent_allocations...`、API 用例 |
| 2.7 | `test_account_and_book_holds_are_created_and_released_together`、`test_book_hold_failure_rolls_back...`、`test_execution_book_write_failure_rolls_back...`、PG 双层回滚用例 |
| 2.8 | `test_same_book_opposite_in_flight_order_is_refused_without_new_risk`、`test_sell_first_then_buy_on_the_same_book_is_refused`、`test_risk_engine_treats_an_unknown_order_hold...` |
| 2.9 | `test_account_balance_alone_cannot_fund_a_book_and_vice_versa`、`test_risk_policy_configuration_refuses_unknown_or_invalid_fields`、`test_execution_owner_rechecks_a_queued_order_against_its_own_limits` |
| 2.10 | `test_legacy_fill_without_a_book_is_recorded_in_unallocated_and_blocks`、`test_cancelled_partial_legacy_order...`、`test_legacy_unknown_command_is_migrated_only_when_its_owner_is_provable`、PG 归属证据用例 |
| 2.11 | `test_order_status_advances_monotonically...`、`test_stale_observation_cannot_regress_status_and_terminal_is_final`、阶段 0/1 安全回归 |
| 2.12 | `test_legacy_snapshot_migration_preserves_facts_and_is_idempotent`、`test_postgres_legacy_state_migrates_without_rewriting_history`、PG 投影重建后 book 查询一致、迁移 runbook |

### 13.13 阶段 2 第 2 轮审核修复（2026-11-02）

第 2 轮独立审核（report `phase2-review-round2-ec1f5c75`）判定 overall=fail，2.1–2.12 的
实现判据均通过，但指出了 4 项必须修复的缺陷。本节记录修复后的契约收敛与证据。

| # | 缺陷 | 修复后的契约 | 证据 |
|---|---|---|---|
| B1 | `backtest.py` 与 `api/routes/trading.py` 仍直接构造 `PlaceOrderCommand`，策略才是唯一规格入口 | 所有业务命令经 `order_spec.build_order_spec()` / `OrderSpec.to_command()` 构造；`StrategySignal.order_type` 改为必填，`metadata` 不再提供任何默认 | `test_phase2_round2_fixes.py::test_production_code_never_builds_a_place_order_command_outside_the_factory`、`::test_api_and_backtest_build_their_command_through_the_factory`、`::test_a_simulated_signal_must_state_its_order_type` |
| B2 | 市价买入按报价结算，交易所可换回多于 `qty` 的 base，但 `OrderAggregate.apply/observe` 仍以 `qty` 为上界 | 报价结算（`settlement=QUOTE`）时 base 数量上界改为报价预算 `qty * price`，超出即拒（`Execution exceeds the market quote budget`）；`BASE` 口径与 LIMIT 边界不变 | `test_phase2_review2_reproduction.py::test_b2_market_buy_overfill_must_be_booked_not_conflicted`、`::test_b2_market_filled_observation_may_exceed_order_qty`、`test_phase2_round2_fixes.py::test_market_buy_may_overfill_base_inside_the_quote_budget`、`::test_market_buy_may_not_spend_more_than_the_quote_budget`、`::test_limit_orders_keep_the_exact_base_boundary`、`::test_a_quote_settled_market_buy_stays_in_flight_for_opposite_orders` |
| B4 | 旧快照迁移只复制余额/持仓，账户层预约没有进入 `UNALLOCATED`，划拨可以动用已预留资金 | 归属仍在 `UNALLOCATED` 的存量预约在 `UNALLOCATED` 账簿上镜像同一经济预约（不是第二次占用）；`book_available` 真实；策略 book 的预约缺失属缺陷、不被迁移修复 | `test_phase2_review2_reproduction.py::test_b4_migration_mirrors_legacy_hold_into_unallocated`、`::test_b4_allocation_cannot_spend_reserved_unallocated_funds`、`test_phase2_round2_fixes.py::test_a_legacy_hold_is_mirrored_into_unallocated_only`、`::test_the_migration_mirror_is_idempotent_and_never_invents_a_strategy_book` |
| B5 | 回测固定使用 `book:backtest`，结果没有逐 book 输出 | `EventBacktestRuntime` 支持显式 `strategy_books`（`strategy_id -> book:{strategy_id}`）与显式 `initial_allocations`；每个信号按 `strategy_id` 路由到自己的 book；`BacktestResult.books` 复用 `books.book_snapshot` 输出逐 book 余额/持仓/预约/可用预算/权益；两个 `strategy_id` 映射到同一 book 时在建立账户/划拨前拒绝（`ValueError`，信息含 book id），不合并预算 | `test_phase2_round2_fixes.py::test_a_joint_backtest_reports_every_book_equity_and_budget`、`::test_a_joint_backtest_keeps_each_strategy_inside_its_own_budget`、`::test_a_joint_backtest_requires_explicit_allocations_and_explicit_strategy_books`、`::test_a_joint_backtest_refuses_a_signal_without_a_resolvable_book`、`::test_the_single_strategy_backtest_path_still_runs_and_reports_its_book` |

联合回测配置校验：`strategy_books` 的每个值必须唯一；重复映射在解析阶段拒绝
（`ValueError`，信息含 book id），此时尚未创建账户、未划拨、未产生事件。单策略无
`strategy_id` 的兼容路径不受影响；合法的 `alpha`/`beta` 映射与既有 `manifest_hash` 语义不变。
该补丁的工程师自测见 `test_phase2_round2_fixes.py`；独立复验由测试员/父 Agent 重新执行，
本节不宣称整体通过。

未改动的守卫：第 2 轮审核提到的 B3（终态 MARKET 成交释放两层预约）由独立测试证明无缺陷，
本轮未修改该路径，未改变任何独立测试的断言。唯一的独立测试文件改动是
`test_phase2_review2_reproduction.py` 的 import 顺序（isort）：该文件在本轮之前就已被
`artifacts/foundation/phase2/repro2-isort-1.log` 记录为 isort 失败，排序修正不改变任何
用例、断言或预期值。


### 13.14 阶段 2 第 4 轮修复（R3-B2-HOLDRELEASE / R3-B1-FIRETEST）

第 3 轮审核（`phase2-review-round3-26e58df`）指出两项生产缺陷；本轮按父 Agent 工作单修复，
不改变阶段 2 的其它契约，也不宣称整体通过。

| # | 缺陷 | 修复后的契约 | 工程师证据 |
|---|---|---|---|
| R4-F1 | 迁移/无归属订单终态只清账户层，UNALLOCATED 镜像预约永久滞留 | 终态释放按预约归属解析 book 层（`execution_book_id`）：无策略 book 的订单在 `UNALLOCATED` 上的镜像预约与账户层一起释放，资金不再搁浅；归属阻断语义保持不变 | `trader/tests/test_phase2_round4_fixes.py::test_a_legacy_terminal_order_releases_the_mirrored_unallocated_hold` |
| R3-B2 | BUY 部分成交用 `command.price * (1 + fee_rate)` 估算释放，零费成交也会消耗缓冲；quote-settled MARKET BUY 在 `booked_qty == qty` 时被本地判为完成并清掉真实剩余预算 | 释放 = 实际 `qty * execution.price` + 仅 quote 币种的实际 fee；admission `fee_rate` 仅为缓冲；BASE/第三币种费不释放 quote。quote-settled MARKET BUY 在报价预算耗尽或终态观察/显式终态事实时完成，终态清理释放真实剩余；LIMIT/BASE 完全成交语义不变 | `trader/tests/test_phase2_round4_fixes.py`（真实成交释放、零费缓冲、quote/base/第三币种费、同 book 预算不被早释放侵占、多笔累计与重放、终态清理、LIMIT/BASE 边界）；工程师自有 round2 测试同步修正为合同手算值 |
| R3-B1 | 内置 `fire_test` 未声明 `order_type`；`Signal.to_order_params` 硬编码 MARKET；旧 OMS `execute_signal` 按 `signal.price > 0` 猜 LIMIT | `fire_test` 显式 `OrderType.MARKET`（非零 price 仅参考价）；`to_order_params` 使用显式 `order_type`，缺失/非法 fail-closed，LIMIT 携带声明价、MARKET 不伪造限价；旧 OMS 在 broker/经济副作用前校验并使用显式 `order_type`，缺失 → `OMSCallbackError("ORDER_TYPE_REQUIRED")`，不支持 → `UNSUPPORTED_ORDER_TYPE`，不再按价格猜类型；不改旧 OMS 到新服务的接线与部署拓扑 | `test_phase2_round4_fixes.py`（fire_test、全部内置策略、to_order_params）；`test_builtin_strategies.py`；`test_oms_pretrade_balance.py`（MARKET 非零参考价、显式 LIMIT、缺失/非法零 broker 调用） |

独立测试的旧 hold 常量需由测试员按本契约重算（例如 1@90 零费部分成交后两层应保留真实剩余，
而不是清空；部分成交的 50.05 旧值应按实际成交价重算）。工程师未修改任何独立测试资产。

### 13.15 阶段 3 实现：closed-bar 决策输入与数据资格链（2026-11-03）

本节记录阶段 3 已落地的接口事实，不改变 BAR_V1 的冻结时序语义（半开区间、
`close_time_ms = open_time_ms + interval_ms`、`available_at_ms = close_time_ms`）。

| 验收 | 实现位置 | 可观察行为 |
|---|---|---|
| 3.1 | `trader/trading/strategy.py`、`trader/runtime/trading_worker_main.py` | K 线在决策时钟早于 `available_at_ms` 时抛 `BAR_NOT_AVAILABLE_YET`；Feed 只使用已收盘行；`_kline_observation` 归一化 Binance 含尾 `closeTime`；执行进程使用 venue 锚点 + 单调经过时间的 `VenueClock`，本地 wall 跳变不推进可见性，时间源/单调源失败即 fail-closed |
| 3.2 | `strategy.on_market_data`、`order_spec.build_order_spec` | MARKET 参考价 = 触发 bar close；`price_source=MARKET_REFERENCE_CLOSED_BAR`、`price_at_ms=close_time_ms`、`price_reference_id=bar_id`；LIMIT 仍用信号价 |
| 3.3 | `trading_worker_main.feed_market_once`、`strategy.on_market_data` | 不再调用 `get_ticker_prices`；缺少 kline 端口时 `CLOSED_BAR_SOURCE_REQUIRED`；新栈 runner 只接受已收盘 KLINE，所有非 KLINE 类型抛 `NON_BAR_MARKET_DATA`，无 ticker 默认旁路 |
| 3.4 | `strategy.UnifiedStrategyRunner` | `warmup_events = max(部署值, 插件声明)`；无状态插件显式零预热 |
| 3.5 | `strategy.instrument_warmup`、`runtime.readiness` | 逐标的 `{state, observations, required}`；全部 `WARM` 才放行 |
| 3.6 | `strategy.prepare_warmup` / `_feed` | 每次重启重新采集并回放；重复/乱序 bar 不重复计数；失败原因码阻断新增风险；预热信号不下单 |
| 3.7 / 3.8 / 3.11 | `trader/trading/jobs.py`、`trader/trading/eligibility.py`、`trader/runtime/history_plane.py` | 提交/重试强制资格门禁；无可信关联 `DATASET_PROVENANCE_UNTRUSTED`；存储故障 `HISTORY_STORE_UNAVAILABLE`；无 `eligibility=None` 入口 |
| 3.9 | `jobs.BacktestApplication.submit`、`backtest.validate_dataset_set` | 入队前校验 venue/market/interval/quote/标的唯一性/完整 bar 日历 |
| 3.10 | `trader/tests/test_phase3_postgres.py`、`.github/workflows/ci-gate.yml` | 真实 PG 上验证不可用存储与未发布 provenance 的拒绝；bridge PG 套件进入 `postgres-integration` |

阶段 3 的工程师测试：`trader/tests/test_phase3_closed_bar_warmup.py`、
`trader/tests/test_phase3_eligibility.py`、`trader/tests/test_phase3_postgres.py`。
独立测试员与逐轮只读审核证据在 `artifacts/foundation/phase3/` 与独立测试报告中单独记录。

### 13.16 阶段 5 运行契约：健康、凭据、告警、备份/恢复与 DR 证据（2026-11-03）

本节记录阶段 5 已落地的运行接口；不改变 13.1–13.15 的交易语义。

**健康端点**

| 端点 | 语义 | 成功 | 失败 |
|---|---|---|---|
| `GET /health/live` | 进程存活 | 200 `{"status":"ok","time":...}` | 进程不响应 |
| `GET /health/ready` | API 请求依赖已装配 | 200 `{"status":"ok","checks":{...}}` | 200 `status=degraded` + `reasons=["STORAGE_UNAVAILABLE",...]`（保留既有探测语义；硬门禁是 trading） |
| `GET /health/trading` | 交易就绪（账户风险、租约、运行态、DR 证据） | 200 `{"status":"ok","ready":true,"reasons":[]}` | 503 `{"status":"blocked","ready":false,"reasons":[...]}` |

`HealthCheckResponse` 新增 `reasons: string[]`；live 不携带原因。`/health/trading` 未配置 provider 时
固定返回 503 + `TRADING_RUNTIME_NOT_CONFIGURED`。交易原因码保留既有
`UNKNOWN_COMMAND_PENDING`、`BALANCE_MISMATCH`、`ACCOUNT_SNAPSHOT_STALE`、
`EXECUTION_INSTANCE_CONFLICT`、`EXECUTION_INSTANCE_UNAVAILABLE`、`EXECUTION_OWNER_NOT_ALIGNED`，
阶段 5 追加 DR 原因（见下）。任何 `503` 都不允许被调用方当作“可交易”。

**进程凭据边界**

- Control 禁止环境键：`BINANCE_API_KEY`、`BINANCE_SECRET_KEY`、`BINANCE_API_KEY_FILE`、
  `BINANCE_SECRET_KEY_FILE`。发现任一非空值即抛
  `CONTROL_EXCHANGE_CREDENTIALS_PRESENT` 并拒绝启动（非降级、非仅日志）。
- Execution 从 `BINANCE_API_KEY`/`BINANCE_SECRET_KEY` 或对应 `*_FILE` 读取；缺失返回
  `BINANCE_CREDENTIALS_MISSING`，文件不可读返回 `BINANCE_CREDENTIALS_UNREADABLE`，
  `BINANCE_ENV` 非 `demo/testnet/test` 返回 `BINANCE_ENV_NOT_SANDBOX`；进程以退出码 `2` 拒绝启动。
  拒绝日志只包含原因码，绝不包含密钥值。
- `scripts/check_credential_isolation.py` 只输出环境键名和存在性；`compose.yml` 通过 Docker
  secrets 文件挂载交易所密钥，`docker compose config` 不渲染文件内容。

**告警 webhook 与外部心跳**

- `QTS_ALERT_WEBHOOK_URL`、`QTS_ALERT_HEARTBEAT_URL` 配置接收服务；可选
  `QTS_ALERT_SIGNING_SECRET`（或 `_FILE`）；Control、Execution 与接收端必须配置同一值。请求体为 JSON，headers 含 `X-QTS-Event-Id`；
  签名头为 `X-QTS-Signature: sha256=<HMAC-SHA256(body)>`。
- 告警体字段：`event_id`、`code`、`severity`、`source`、`account_id`、`occurred_at_ms`、
  `reasons[]`、`details`。阻断映射：`UNKNOWN_COMMAND(_PENDING)`→`UNKNOWN_COMMAND`，
  `BALANCE_MISMATCH`→`BALANCE_MISMATCH`，租约类原因→`EXECUTION_LEASE_LOST`。
- 只有 HTTP 2xx 且响应 JSON `{"ack": true, ...}` 才记为 delivered；2xx 无 ack、非 2xx、
  超时或连接错误均保持 pending 并重试，绝不记为已投递。接收端按 `event_id` 去重。
- 心跳体字段：`heartbeat_id`、`source`、`account_id`、`sent_at_ms`、`ready`、`reasons[]`；
  接收端记录 `last_heartbeat_at_ms` 并检测缺失心跳。`scripts/alert_receiver.py` 是演练接收端，
  journal 落盘后才 ack。

**备份 manifest 与 DR 证据**

备份成功记录至少包含：`schema_version`、`run_id`、`status`、`started_at_ms`、
`completed_at_ms`、`cadence_seconds`、`source_database{host,database}`、
`backup{completed_at_ms,cadence_seconds,sha256,size_bytes,object_key,source_database,
target{kind,endpoint_host,bucket,off_host,identity_verified,attested_by},receipt,facts}`。
`facts` 是同一导出快照下 `trading_accounts/commands/executions/ledger/events/outbox` 的
规范化行摘要与计数。`receipt` 必须包含 `head_object` 长度/元数据核对和重新下载后的哈希。

DR gate 读取的 `dr-evidence.json` 结构：

```json
{
  "schema_version": 1,
  "backup": {"completed_at_ms": 0, "cadence_seconds": 300, "sha256": "<64 hex>",
             "object_key": "...", "target": {"kind": "s3_compatible",
             "endpoint_host": "...", "bucket": "...", "off_host": true,
             "identity_verified": true, "attested_by": "...",
             "transport": "direct|ssh_tunnel", "remote_host": "...",
             "tunnel_endpoint_host": "...", "ssh_host_key_verified": true}},
  "restore": {"completed_at_ms": 0, "rto_seconds": 0, "backup_sha256": "<same>",
              "verified": true, "source_database": {"host": "...", "database": "..."},
              "target_database": {"host": "...", "database": "..."},
              "checks": {"facts_match": true, "invariants_ok": true}}
}
```

Gate 原因码：`DR_EVIDENCE_PATH_NOT_CONFIGURED`、`DR_EVIDENCE_MISSING`、`DR_EVIDENCE_INVALID`、
`DR_BACKUP_EVIDENCE_MISSING`、`DR_BACKUP_STALE`、`DR_BACKUP_CADENCE_EXCEEDS_RPO`、
`DR_TARGET_NOT_VERIFIED_OFF_HOST`、`DR_RESTORE_EVIDENCE_MISSING`、`DR_RESTORE_UNVERIFIED`、
`DR_RTO_EXCEEDED`、`DR_RESTORE_BACKUP_MISMATCH`、`DR_RESTORE_EVIDENCE_STALE`、
`DR_RESTORE_TARGET_NOT_SEPARATE`、`DR_BACKUP_TIMESTAMP_INVALID`、`DR_RESTORE_TIMESTAMP_INVALID`、
`DR_RESTORE_FACTS_UNVERIFIED`（`restore.checks.facts_match` 与 `invariants_ok` 必须显式为 true；缺失或非对象即非 READY）。默认 `RPO=300s`、`RTO<=3600s`、恢复证据最长 7 天；
任一原因未消除，`/health/trading` 保持 503，Execution 拒绝新风险。

SSH 隧道模式下客户端可连接 `127.0.0.1` 转发端点，但证据必须同时记录真实远端
`remote_host`、`tunnel_endpoint_host`、`transport=ssh_tunnel` 与
`ssh_host_key_verified=true`；DR gate 不会把 loopback 本身当作异机，也不接受缺少
真实远端身份或严格 host-key 校验的隧道。本地 S3 emulator 的证据必须标记
`kind=local_emulator`、`off_host=false`，
因此必然被 `DR_TARGET_NOT_VERIFIED_OFF_HOST` 拒绝；不得作为 5.6/5.7 的通过证据。

**故障演练事实口径**

- 崩溃持久性比较的是同一 schema 下崩溃前后 `trading_accounts`（快照）、`trading_commands`、
  `trading_executions`、`trading_ledger`、`trading_events`、`trading_outbox` 的计数与规范化
  行摘要，并验证新 runtime 启动后的交易所发送次数为 0。
- 租约失效应同时满足：旧实例 `require_ownership` 拒绝（`EXECUTION_INSTANCE_CONFLICT`）、
  旧实例 readiness 转非 READY、旧实例发送数为 0、新实例 fencing token 递增并成功接管。
- 上述证据带时间戳、PID/容器 ID、argv 与直接退出码；历史证据不得冒充本次主机崩溃后的复验。

### 13.17 阶段 6 单栈与观察契约（2026-11-04）

- `create_trading_app()` 是唯一 HTTP 装配；`trader.api.main` 及 8080 进程不存在。
  Control 应用不得出现 `/v1/trading/executions`、`/v1/trading/observations`、
  `/v1/trading/reconcile`、`/v1/trading/resolve/{code}` 等事实写入口。
- 兼容读视图由 `trader/api/routes/control_views.py` 从统一账户聚合提供；它们不得构造
  交易所客户端、不得写订单/成交/账本，也不得写旧账户/投影表。无法诚实提供的字段
  （lot 历史、已实现盈亏、旧 replay 快照）返回空或稳定拒绝码，不得伪造。
- `/v1/trading/metrics` 的 `evidence` 字段包含 `executions.count/keys_sha256`、
  `ledger.count/entry_ids_sha256`、`events.count/event_ids_sha256`、
  `commands_by_status`、`orders_by_status`、`send_outcomes.repeated_send_commands`、
  `last_execution_at_ms`、`last_event_at_ms`；`coverage` 是最近一次成功私有 WS 覆盖
  证明的持久摘要，`runtime.strategy` 是当前策略/标的/预热状态。
- 观察 JSONL 每行至少包含：`ts_ms`、`monotonic_ms`、`seq`、`sample_gap_ms`、
  `health.status_code/body`、`metrics.evidence`、`metrics.unresolved_entries`、
  `metrics.coverage`、`risk.status/reasons`。凭据、DSN 与口令不得出现在 argv 或输出。
- 阶段 6 沙箱的出口按运行位置分别验证：宿主侧 preflight 可使用其显式解析的应用代理；
  容器内的 Demo REST、行情与 authenticated private WS 必须通过容器实际配置与网络上下文验证
  （允许直连）；离机 DR 保持其专属 LAN/strict-key SSH/S3 路径，并与 Demo/应用代理隔离。
  所有 venue 检查绑定同一 Demo 环境与账户、按各自协议使用正确 endpoint，不得静默代理回退或
  endpoint 替换；配置与观测证据必须标明哪项检查走了哪条路径。宿主 REST 成功不能替代容器
  REST/WS 就绪证据。
- 健康 reason 中的对账事实（BALANCE_MISMATCH、UNBOOKED_EXECUTIONS、UNKNOWN_EXECUTION、
  FILL_OBSERVATION_MISMATCH、TERMINAL_EXECUTION_MISMATCH、INCOMPLETE_SNAPSHOT、
  STALE_SNAPSHOT、UNKNOWN_ORDER、UNKNOWN_COMMAND）与未决侧一致，使用 30 分钟对账恢复界；
  `dr_backups_fresh` 的 300s RPO 仍是独立的严格判据。
- 观察客户端的 control 会话有界（默认 43200s）。会话到期后以 401 **响应**（不是异常）
  返回；观察客户端据此清除令牌并在**同一样本内**重新登录重试，因此每个采样行仍带完整
  `metrics` 证据体，不会因为会话过期在窗口后半段丢失覆盖证明与未决证据。
- 窗口门禁对证据密度 fail-closed：带完整 `metrics` 体的采样数必须达到预期采样的 90%，
  证据采样之间的最大间隔（含窗口末端到最后一个证据采样）不得超过采样间隔上限，覆盖证明
  必须在窗口末端仍然新鲜：新鲜度上界由 reconcile 节奏派生 `max(300s, 2×reconcile_interval + 采样间隔上限)`（默认 780s），`coverage.recorded_at_ms` 必填、缺失按 fail-closed 判否，`window.json` 输出 `coverage_fresh_limit_ms` 与 `coverage_missing_recorded_at_ms`；缺证据的采样不得清空未决状态，也不得被视为"无未决、无重复发送"。
- 连续沙箱窗口以 `window.json` 记录真实 `started_at_ms`/`ended_at_ms`、采样数、
  健康转换、DR 备份/恢复周期、覆盖证明时间与不变量判定；主机崩溃或监督进程重启
  必须写 `window_aborted`，不得用配置时长或 `exit 0` 代替实际窗口。
- 每次窗口启动由 supervisor 在产生任何 Demo/账户/Compose/DR 副作用之前取得
  本机级非阻塞独占 guard（身份跨 run ID/入口稳定，手动/包装/直接执行共用），并持有到
  安全清理结束：并发启动者以 `STARTUP_GUARD_HELD` 零副作用退出；锁空闲但存在存活
  observer/DR 隧道进程或运行中的 `qts_p6_sandbox_*` 容器时以
  `STARTUP_ORPHAN_DETECTED` fail-closed，Docker 不可用时
  `STARTUP_ORPHAN_CHECK_UNAVAILABLE`；supervisor 归属由 OS 锁裁决，启动中/退出中的
  非 owner supervisor 不作为孤儿；窗口结束或中止后停止本窗口容器（只 stop、保留容器
  与日志），崩溃路径由下一次启动的孤儿检测拦截。
- preflight 在完整 runtime reconciliation lookback 上按实时 venue 事实复核：无 qts- 成交
  （`SANDBOX_LOOKBACK_NOT_CLEAN`）且无挂单（`SANDBOX_ACCOUNT_HAS_OPEN_ORDERS`），
  不得以等待时间戳或本地账本重置掩盖孤儿订单/命令/占用。
- 窗口时长以 observer 起止 marker 的 `monotonic_ms` 差值计（双方均存在时）；仅旧 marker
  缺该字段时回退墙钟，整除截断只会低估、不会把短窗口伪造成 24h。

#### 13.17.1 分段累计与 resume（2026-11-10）

- 原始连续窗口 `20261109T011441Z-efbba899` 在声明停止时存在 481449ms 的离机 DR RPO 违约，
  已按 `not_acceptance_continuous` 归档；原始证据（`evidence_digest=6498dad2…`）与所有
  失败/中止段保留，不重写、不拼接。原窗口的连续 24h 不再是必要验收条件。
- 用户/父级授权采用**分段累计**：续跑段通过
  `scripts/sandbox_supervisor.py --resume-from-run 20261109T011441Z-efbba899 --segment-index <n>`
  启动，复用原 Compose 项目/卷/密钥/数据库身份与原端口（postgres 56430、control 56431、
  alert 56432），不新建数据库/凭据，不重新分配账户；每段启动前 lease/fencing token 递增，
  段内由执行进程持有。不得启动新的独立 24h 窗口，不得并行启动第二个 supervisor。
- 续跑段必须使用 observation-only 策略（`trader.strategies.observation_only` 插件，或
  `trader.strategies.fire_test` 的 `observation_only=true`）：保留原 book 身份，但不产生
  新信号/新命令。段内 commands/executions 必须保持不变；唯一例外是已披露的失败段
  `595fbb5b` 的 `resume_queued` 成交（`qts-83facbd2aaa50265fea81071` / trade `340241327`，
  Demo 非真实资金）。任何未披露的新订单/新成交都按 blocking finding 处理。
- 每段启动前必须同时满足：startup guard 取得本机级 OS 锁（并发 `STARTUP_GUARD_HELD`；
  孤儿 `STARTUP_ORPHAN_DETECTED`；Docker 不可用 `STARTUP_ORPHAN_CHECK_UNAVAILABLE`）；
  3 个连续 verified off-host DR cycle；continuation baseline 与段 preflight 的
  counts/identity 一致；无挂单；runtime lookback 内无 qts- 成交；原 DB identity
  （executions/ledger/events 稳定 ID 摘要）保持；原 secrets/volumes 未更换。
- 每段 `segment.json` 至少记录：`segment_index`、`resume_from`、`observation_only`、
  `dr_ready_cycles`、`lease_before/after`、`db_baseline`、`db_identity_hashes`、
  `original_evidence_digest`、`qualified_rule_version=qualified-v3`。当前 supervisor 在
  `segment.json` 写 `db_baseline` 路径；实际使用的 baseline sha256 与每段 preflight
  identity 记录在不可覆盖的 `segment-lineage-20261110.json`（历史段 2/3 的 `segment.json`
  无 sha 字段，属于 11:05 前的行为）；后续版本应在 `_write_segment_metadata` 增加
  `db_baseline_sha256`，届时以 `segment.json` 字段为准。
  失败/中止段归档到 `windows-aborted/<run_id>/`，保留 `window.json`/posthoc summary；
  已归档证据不得改写。
- guard 锁元数据仅作诊断：竞争失败者可能在同一窗口读到上一 owner 的 PID，但归属由
  OS 锁裁决，退出码保持 `[0,3]` 且无副作用（tester round18 advisory）。
- `qualified-v3` 累计口径（`scripts/phase6_segment_aggregate.py`）：每个采样必须
  `health.body.ready=true` 且 reasons 为空、metrics 证据完整、unresolved 清空、
  coverage/reconciliation/risk/DR 年龄在界内、sample gap ≤180s、`balance_anomalies=0`、
  余额差异为空或已证明；重复发送/执行回归/重启/中止/ready+unresolved/覆盖证明缺失/
  head 或 internal DR 违约等强不变量使整段失效；DR internal breach 使整段失效，
  tail breach 仅排除受影响的尾部。`acceptance_satisfied` 需要累计 qualified
  ≥86,400,000ms、所有段 `run_valid`、无未解释未决，并完成独立 tester + fresh reviewer
  签核；聚合工具本身不推进 6.1/6.2。
- 当前 final 证据（2026-11-11）：`segment-continuation-20261109/aggregate-final-20261111.json`
  （original 19,874,125ms / validation 872,313ms / segment5 73,664,222ms /
  cumulative 94,410,660ms / remaining 0 / `acceptance_satisfied=true`）。segment 5
  `20261110T075417Z-cc17f251` 的 24h `window.json` passed=true（20/20 criteria、
  2,872 samples、DR 712/0）。长段 `36448c34` 与 segment 4 `703b71af` 均零计入：前者按
  RFC tail 规则的 1,143,515ms 未采用（保守零计入），后者为 incident
  `P6-INC-20261110-01` 的并发 operator/engineer lease recovery + postgres stop；
  原始窗口的 `not_acceptance` 与 481449ms RPO 违约保留。tester round20 已 pass
  6.1–6.12；reviewer round14 的代码/门禁 findings 修复后的 fresh reviewer 签核
  是最终 handoff 的前置条件。
- 最终 continuation baseline `db-baseline-continuation-20261110.json`
  （67/721/65/199/319，role=`post_acceptance_record`，sha `ac406c0c…`）是验收记录，
  不再作为下一段锚点；`segment-lineage-20261110.json`（sha `9be523c0…`）记录各段
  preflight identity、451/721 事件归因与 segment 4 的 incident 更正。`segment.json`
  中段 2/3 的 `db_baseline` 路径字段按历史保留，不回写。
- 主机 WiFi/路由/代理/防火墙不得由自动化修改。备份机不可达或 DR 证据不满足时
  fail-closed，不启动新段；已启动段按窗口/段规则停止并保留证据。

---
## 15. 测试隔离与本地 Postgres

本节约束「单元测试不得隐式依赖本地真实数据库」这条跨模块约定。适用于 `conftest.py`（仓库根）
与 `trader/tests/conftest.py`。

### 15.1 环境变量来源

- `conftest.py` **只加载 `.env`**（Binance 演示配置），**绝不加载 `.env.postgres`**。
  历史上 `conftest.py` 检测到 `.env.postgres` 就 `load_dotenv(".env.postgres")`，
  导致只要开发者本地 PostgreSQL 可用，所有单元测试都会静默连上真实库。
- 需要真实 PostgreSQL 的集成测试必须**显式**传入 DSN：
  `POSTGRES_CONNECTION_STRING=postgresql://trader:trader_pwd@127.0.0.1:5432/trading python -m pytest ...`。
  CI 的 `postgres-integration` job 与 `run_tests.bat` 都是这样做的。

### 15.2 `.env.postgres` 不再入库

- `.env.postgres` 已从版本控制移除，并被 `.gitignore` 忽略；模板 `/.env.postgres.example` 仍然入库。
- 开发者本地用法：`cp .env.postgres.example .env.postgres` 后自行填写；该文件只用于本地手工启动，
  **不会被测试自动读取**。

### 15.3 repository 级别的隔离开关

- 单元测试涉及 `ExecutionRepository` 时必须显式传入 `allow_postgres=False`（见 11.4），
  或 monkeypatch `trader.adapters.persistence.execution_repository.check_postgres_connection`。
- 回归用例：`trader/tests/test_execution_projection_cursor.py::test_projection_cursor_never_touches_postgres_when_pinned_to_memory`
  ——把 PG 探测伪造成「可用」，并把 `PostgreSQLStorage` 替换为「一旦构造就失败」的桩，
  以此证明内存仓库在任何环境下都不会触碰真实库。

### 15.4 阶段 0 基线测试的隔离与 xfail 约定（2026-11-02）

- `trader/tests/test_phase0_foundation_safety.py` 是阶段 0 新增的**基线**测试：
  只使用 `MemoryTradingStore` 与确定性 fake 交易所，不访问网络、不访问 PostgreSQL、
  不接触真实账户，因此**不属于**需要显式 DSN 的集成测试，可直接运行：
  `python -m pytest -q trader/tests/test_phase0_foundation_safety.py --tb=short`。
- 阶段 0 期间该文件的两个用例用 `@pytest.mark.xfail(strict=True)` 固定"当前必须失败"的缺陷；
  约定是 **XPASS 视为失败**、不得把错误行为改写成通过断言、阶段 1 修复后删除标记。
- **阶段 1 已删除两个 `xfail` 标记**，安全断言转为普通通过断言；预期结果改为 **2 passed**。
  阶段 0 的 `2 xfailed` 结果只作为历史基线保留，不再适用于当前分支。
- 诊断历史失败点时曾用 `python -m pytest -q trader/tests/test_phase0_foundation_safety.py --runxfail --tb=short`
  确认失败点是目标断言而非 setup 错误；阶段 1 起不再需要该诊断命令。

---

## 16. 历史归档 → Research 桥接契约

本节描述「币安公开归档 → Research 不可变数据集 → 事件回测」这条通路的接口契约。
旧的手动导入（`POST /v1/data/ohlcv/import`）与旧的 vectorbt 回测路径保持不变。

### 16.1 投影规则（纯函数）

`trader.trading.research_bridge` 提供归档到 `BAR_V1` 的确定性映射，无 IO、无时钟：

| 规则 | 说明 |
|------|------|
| 时间单位 | 一律整数毫秒，禁止浮点时间戳 |
| `close_time_ms` | `open_time_ms + 60000` |
| `available_at_ms` | 等于 `close_time_ms`（bar 在收盘后才可见、才可成交） |
| OHLCV | 十进制字符串，保留精度，禁止 float |
| 连续性 | 相邻 bar 必须恰好相差 60000ms，否则拒绝 |
| `identity.version` | `<转换版本>_<归档 sha256[:12]>`，**不使用任务/作业随机 ID** |
| `identity.venue` / `market_type` | `BINANCE` / `SPOT` |
| `identity.base_asset` / `quote_asset` | 由白名单币对显式映射（`BTCUSDT` → `BTC`/`USDT`，`ETHUSDT` → `ETH`/`USDT`） |
| `identity.source` | `binance_vision`（**只是声明，不构成官方资格**） |

同一份归档字节永远产生同一个 `dataset_id`（内容哈希）。

### 16.2 provenance 关联表

`research.dataset_links` 记录「历史数据集 ↔ Research 数据集」的来源证据，
**不重复存行情**：

| 字段 | 说明 |
|------|------|
| `research_dataset_id` | 主键，`ds_*` |
| `history_dataset_id` | 唯一，`hds_*` |
| `source_url` / `checksum_url` | 官方来源地址 |
| `official_sha256` / `archive_sha256` | 官方 CHECKSUM 摘要 / 实际计算摘要 |
| `archive_version` | 归档修订版本号 |
| `feature_version` | 对应的 FeatureStore 版本 |
| `symbol` / `interval` / `month` | 定位信息 |
| `coverage_start_ms` / `coverage_end_ms` | UTC 覆盖窗口 `[start, end)` |
| `bar_count` | bar 数量 |
| `conversion_version` | 投影规则版本 |
| `quality` | 质量摘要（JSONB） |
| `provenance_hash` | 上述字段的规范 JSON SHA-256 |
| `official_eligible` | 由桥接事务在发布时写入 |

### 16.3 原子发布

归档导入的发布步骤在**同一个 PostgreSQL 事务**内完成：

1. 写入 `research.datasets`（数据集 + 目录元数据）
2. 写入 `research.dataset_links`（provenance 关联）
3. 更新 `history_datasets` → `PUBLISHED`、`persistence_ok`、`backtest_eligible`、`research_dataset_id`
4. 更新 `history_ingest_jobs` → `SUCCEEDED`

任一步失败整体回滚：不会出现「Research 有数据但历史任务未完成」这类半成品被下游选中。
重复发布同一份冻结输入是幂等的，不会产生第二个数据集。

### 16.4 导入拓扑

- 历史导入在**独立进程**运行：`python -m trader.runtime.history_worker_main`。
- 进程通过 PostgreSQL **session advisory lock** 保证同一个数据库只有一个 owner；
  只有 owner 才执行启动恢复（把残留 `RUNNING` 任务标记为 `FAILED` / `SERVICE_INTERRUPTED`）。
  启动恢复失败会重试，**恢复成功之前不领取任何任务**。
- 旧 API 的内嵌导入 worker 默认关闭（`QTS_ENABLE_EMBEDDED_HISTORY_WORKER=1` 可显式打开）。
- 中断的任务标记为 `FAILED`，由用户显式重试。

### 16.5 补录命令

`python scripts/backfill_research_dataset_links.py [--apply]` 为「桥接之前就已发布」的历史数据集
补登 Research 数据集与 provenance 关联。

- 默认 **dry-run**，不写库。
- 优先使用本地 ZIP，重新校验 SHA-256 与整月质量。
- 本地缺失时从官方重新下载，**必须**等于已登记的 SHA-256；官方修订报 `CONFLICT`，绝不发布。
- 不修改既有数据集 ID，也不回填历史报告。

### 16.6 报告字段

事件回测结果新增：

- `equity_points`：带明确估值时间的权益点（`at_ms` 为该根 K 线的收盘时间）。
  旧的 `equity_curve` 数组保留兼容。
- `report`：数据集身份与月覆盖、provenance、策略源码 `code_hash`、runtime 版本与哈希、
  成本（资金/费率/滑点/总费用）、收益与回撤、成交与拒绝统计、`limitations`。

`provenance` 在提交时冻结进 manifest 并参与 manifest 哈希，执行前由 worker 复核。

### 13.18 CI/CD 发布接口、环境键与证据字段（2026-11-04）

本节是 CI/CD 专项的增量契约，不改变 13.1–13.16 的公开 HTTP 语义、账本/预约守恒、
`QTS_DEPLOYMENT_ID` 的策略实例语义、租约/fencing 协议或 Control→Execution 命令边界。
操作步骤见 `docs/CI_CD_RELEASE_RUNBOOK.md`，拓扑见 `docs/PROJECT_ARCHITECTURE.md` 8.5。

**公开 API**

- 不新增公开路由；`/health/live`、`/health/ready`、`/v1/trading/metrics` 的响应字段不变。
  `/health/trading` 增加非秘密的 `release` 块（`release_id`/`commit`/`image_digest`/
  `environment`，来自进程环境），control 侧并给出 `instance_owner`/`lease_token`/
  `generation`，供观察窗口把每个样本绑定到实际运行的 release。`QTS_RELEASE_ID` 仍只用于
  Compose label、日志和证据关联，**不是**执行 owner、租约 token 或策略实例标识。
- `QTS_DEPLOYMENT_ID` 仍只表示策略运行实例；不得用 release id 替代或覆盖。

**Demo Compose 环境键（`deploy/demo.env.example`）**

| 键 | 语义 |
| --- | --- |
| `QTS_COMPOSE_PROJECT` | 必填；独立 Demo project，所有容器/卷按 project 隔离 |
| `QTS_RELEASE_IMAGE` | 必填；`repo@sha256:<64 hex>`，应用服务唯一镜像 |
| `QTS_EXPECTED_DIGEST` | 必填；必须与 `QTS_RELEASE_IMAGE` 的 digest 一致 |
| `QTS_RELEASE_ID` / `QTS_RELEASE_COMMIT` | 发布证据关联；commit 必须为 40 位小写 hex |
| `QTS_PREVIOUS_IMAGE_DIGEST` | 回滚目标 digest；用于 rollback evidence 校验 |
| `QTS_POSTGRES_IMAGE` / `QTS_ALERT_IMAGE` | 必填；postgres/python 运行镜像的 digest pin |
| `BINANCE_ENV` | overlay 硬编码为 `demo`；env 文件不能改成 testnet/production |
| `QTS_ACCOUNT_ID` / `QTS_SYMBOLS` / `QTS_INSTRUMENTS` | Demo 专用账户与对账范围；管理器模式必须有 BTCUSDT，可另含 ETHUSDT、USDCUSDT 供估值，映射必须逐一精确匹配；只允许 BTCUSDT 下单 |
| `QTS_AUTH_REQUIRED` / `QTS_USERNAME` | Control API 必须启用会话鉴权；`QTS_AUTH_REQUIRED` 必须为 `1`，否则预检返回 `AUTH_REQUIRED_NOT_ENABLED` |
| `QTS_DEMO_STRATEGY_MANAGER` | 默认 `0`；仅 `1` 在 Control 与 Execution 共同启用 Demo 管理器，bootstrap 禁用 |
| `QTS_STRATEGY_MODULE` / `QTS_DEPLOYMENT_ID` / `QTS_STRATEGY_CONFIG` / `QTS_STRATEGY_WARMUP_EVENTS` | 旧单插件配置；管理器模式下模块和部署 ID 必须为空，参数为空或 `{}`，预热下界为空或 `0` |
| `QTS_EXTERNAL_ALERT_WEBHOOK_URL` | 外部告警 ack 路径；必须 https 且不是集群内 alert-sink |
| `QTS_DR_REQUIRED` / `QTS_DR_EVIDENCE_PATH` / `QTS_BACKUP_RPO_SECONDS` / `QTS_BACKUP_OFF_HOST_ATTESTED` | DR gate 输入；RPO ≤300s，证据由 `trader.ops.dr_evidence` 校验 |
| `QTS_SCHEMA_VERSION` / `QTS_SCHEMA_COMPAT_EVIDENCE_PATH` / `QTS_ROLLBACK_COMPAT_EVIDENCE_PATH` | expand-only 迁移与旧 digest 回滚兼容证据；不可逆或不兼容时拒绝自动回滚 |
| `POSTGRES_PASSWORD` / `QTS_PASSWORD_HASH` / `QTS_ALERT_SIGNING_SECRET` | 只由受控 secret 注入；默认口令、占位符、缺失值均被预检拒绝 |

`deploy/compose.demo.yml` 对 control/execution/research/history/backup 使用
`QTS_RELEASE_IMAGE` 且 `build: !reset null`；宿主端口默认 65432（PG）、18090（Control）、
18085（alert-sink）；容器 label 记录 `com.qts.release.id`、`com.qts.release.commit` 和
`com.qts.environment=demo`。

**发布预检 reason code**

`scripts/deploy_preflight.py` 输出 `{ok, environment, release_id, release_commit,
release_digest, errors:[{code,key}], warnings, checked_keys, host_evidence_evaluated}`，
只含键名与稳定 code，不含值。`--no-host-evidence` 只用于不接触主机的远端 dry-run：
它把 DR/schema/rollback 主机文件检查标为 `HOST_EVIDENCE_DEFERRED`，不构成部署批准；
受保护 Demo runner 在启动容器前必须再执行一次完整预检（`host_evidence_evaluated=true`）。
稳定 code 包括：`BINANCE_ENV_NOT_DEMO`、`POSTGRES_PASSWORD_DEFAULT_OR_MISSING`、
`ALERT_SIGNING_SECRET_MISSING`、`AUTH_REQUIRED_NOT_ENABLED`、`CONTROL_PASSWORD_HASH_MISSING`、
`ACCOUNT_ID_MISSING`、`ACCOUNT_ID_NOT_DEDICATED`、`SYMBOLS_MISSING`、`INSTRUMENTS_MISSING`、
`INSTRUMENT_SYMBOL_MISMATCH`、`STRATEGY_MODULE_MISSING`、`STRATEGY_WARMUP_MISSING`、
`STRATEGY_MANAGER_SETTING_INVALID`、`STRATEGY_MANAGER_ACCOUNT_INVALID`、
`STRATEGY_MODULE_INCOMPATIBLE`、`STRATEGY_CONFIG_INCOMPATIBLE`、`STRATEGY_DEPLOYMENT_INCOMPATIBLE`、
`STRATEGY_WARMUP_INCOMPATIBLE`、`STRATEGY_MANAGER_SYMBOLS_INVALID`、
`STRATEGY_MANAGER_INSTRUMENTS_INVALID`、
`EXTERNAL_ALERT_MISSING`、`EXTERNAL_ALERT_HEARTBEAT_MISSING`、`DR_REQUIRED_NOT_ENABLED`、`DR_EVIDENCE_PATH_MISSING`、
`BACKUP_RPO_EXCEEDED`、`OFF_HOST_BACKUP_NOT_ATTESTED`、`RELEASE_ID_MISSING`、
`RELEASE_COMMIT_INVALID`、`RELEASE_IMAGE_DIGEST_MISSING`、`RELEASE_IMAGE_DIGEST_MISMATCH`、
`EXPECTED_DIGEST_MISSING`、`RELEASE_MANIFEST_COMMIT_MISMATCH`、`RELEASE_MANIFEST_DIGEST_MISMATCH`、
`RELEASE_MANIFEST_ID_MISMATCH`、`RELEASE_MANIFEST_EVIDENCE_MISSING:<key>`、
`RELEASE_MANIFEST_STARTUP_SMOKE_FAILED`、`SCHEMA_VERSION_MISSING`、`SCHEMA_COMPAT_EVIDENCE_MISSING`、
`SCHEMA_COMPAT_EVIDENCE_INVALID`、`PREVIOUS_DIGEST_MISSING`、`ROLLBACK_COMPAT_EVIDENCE_MISSING`、
`ROLLBACK_COMPAT_EVIDENCE_INVALID`、`ROLLBACK_DIGEST_MISMATCH`、
`ROLLBACK_RELEASE_DIGEST_MISMATCH`、`HOST_EVIDENCE_DEFERRED`（仅 warning，dry-run），
以及 DR gate 的 `DR_*`。

**Release manifest**

`scripts/release_manifest.py` 生成 JSON：`schema_version`、`release_id`、`created_at`、
`commit`、`tree_clean`、`ref`、`workflow`、`workflow_run`、`image`、`image_digest`、
`schema_version_applied`、`environment`、`dependencies.{ci_constraints,runtime_constraints}`
（路径、present、SHA-256）、`evidence.{junit,coverage,frontend,sbom,scan,startup_smoke}`（文件 SHA-256 或
目录树摘要）、`startup_smoke_summary.{passed,image,image_digest_ok,all_health}`、
`non_claims`。manifest 不包含秘密，也不构成部署或 Demo 验收声明。
默认（发布路径）**必须**提供全部必需证据：CI JUnit、coverage、前端 dist、SBOM、扫描
结果和固定 digest 的启动 smoke；缺任一项即 `RELEASE_EVIDENCE_MISSING:<key>`，
启动 smoke 未通过或 digest 不一致即 `RELEASE_STARTUP_SMOKE_NOT_PASSED` /
`RELEASE_STARTUP_SMOKE_DIGEST_MISMATCH`。`scripts/deploy_preflight.py` 在校验
release manifest 时重复检查这些证据（`RELEASE_MANIFEST_EVIDENCE_MISSING:<key>`、
`RELEASE_MANIFEST_STARTUP_SMOKE_FAILED`），不允许只声明不提供。

**Observation summary**

`scripts/summarize_observation.py` 保留原有字段并新增：`min_ready_ratio`、
`max_reconciliation_age_ms`、`reconciliation_age_evidence_present`、
`final_reconciliation_age_ms`、`final_outbox_backlog`、`final_unbooked_fills`、
`duplicate_or_resend_samples`、`release_binding`、`strict_release`。新增字段：
`min_hours`、`strict_min_hours`、`effective_min_hours`、`strict_metrics_checked`、
`strict_metrics_missing`、`strict_metrics_invalid`。新增 blocker：
`READY_RATIO_BELOW_THRESHOLD`、`RECONCILIATION_AGE_UNKNOWN`、`RECONCILIATION_AGE_EXCEEDED`、
`OUTBOX_BACKLOG_AT_END`、`UNBOOKED_FILLS_AT_END`、`DUPLICATE_OR_RESEND_EVIDENCE`、
`RELEASE_EVIDENCE_MISSING`、`RELEASE_EVIDENCE_INVALID`、`RELEASE_ENVIRONMENT_NOT_DEMO`、
`RELEASE_COMMIT_MISMATCH`、`RELEASE_COMMIT_INVALID`、`RELEASE_DIGEST_MISMATCH`、
`RELEASE_DIGEST_INVALID`、`RELEASE_ID_MISSING`、`STRICT_WINDOW_SHORTER_THAN_24H`、
`STRICT_METRICS_MISSING:<keys>` / `STRICT_METRICS_INVALID:<keys>`（聚合行）以及逐键 `STRICT_METRICS_MISSING:<key>` / `STRICT_METRICS_INVALID:<key>`、
`RELEASE_RUNTIME_BINDING_MISSING`、`RELEASE_RUNTIME_CHECKS_MISSING`、
`RELEASE_RUNTIME_CHECK_FAILED:<key>`、`RELEASE_RUNTIME_CONTAINERS_MISSING`、
`RELEASE_RUNTIME_BINDING_INVALID`。历史兼容模式不因缺少 metrics 字段而失败；
`--strict-release` 额外强制：窗口 ≥24h（`--strict-min-hours` 不得低于 24）、每个样本必须
带 `reconciliation_age_ms`/`outbox_backlog`/`unbooked_fills`/`unknown_commands`/
`balance_anomalies` 显式计数器（缺失或类型非法即阻断，缺席不等于零），且 release
evidence 必须是目标主机实际 inspect 得到的运行时绑定。

### 13.19 发布 provenance、运行时绑定与部署门禁（2026-11-05）

父级最终核验提出的 F-P1..F-P8 对应的可执行门禁，配置键与语义如下（均不输出秘密值）。

**`scripts/verify_release_provenance.py`（发布 provenance 门禁）**

- 输入：`--run-id`、`--repository`、`--manifest`、`--commit`、`--digest`、`--release-id`、
  可选 `--run-json`（离线测试用）或 `GITHUB_TOKEN`（在线拉取）。
- 通过条件：Release Build run 是 `workflow_run` 触发、路径为
  `.github/workflows/release-build.yml`、分支为 `main`、`status=completed`、
  `conclusion=success`、`head_sha` 等于请求 commit，且 manifest 的
  release_id/commit/image_digest/environment 与请求一致。
- 失败 code：`PROVENANCE_EVENT_MISMATCH`、`PROVENANCE_WORKFLOW_MISMATCH`、
  `PROVENANCE_BRANCH_MISMATCH`、`PROVENANCE_RUN_NOT_COMPLETED`、
  `PROVENANCE_RUN_NOT_SUCCESSFUL`、`PROVENANCE_HEAD_SHA_MISMATCH`、
  `PROVENANCE_RUN_ID_MISMATCH`、`PROVENANCE_REPOSITORY_MISMATCH`、
  `MANIFEST_COMMIT_MISMATCH`、`MANIFEST_DIGEST_MISMATCH`、
  `MANIFEST_RELEASE_ID_MISMATCH`、`MANIFEST_ENVIRONMENT_NOT_DEMO`、
  `EXPECTED_COMMIT_INVALID`、`EXPECTED_DIGEST_INVALID`。
- 受保护 Demo 工作流必须先跑该门禁，再 checkout `inputs.commit` 或执行带 secrets 的脚本。

**`scripts/collect_runtime_release_binding.py`（运行时绑定采集）**

- 输出 JSON：`runtime_inspected=true`、`compose_project`、`environment=demo`、
  `release_id`、`commit`、`image_digest`、`containers{<service>:{name,running,health,image,labels}}`、
  `health.{live,ready,trading}`、`owner_evidence`（健康端点不暴露租约 owner/fencing 时
  明确写出缺失原因）、`checks.{all_running,all_healthy,labels_match,
  image_digest_match,trading_ready}`、`errors`。
- 失败 code：`CONTAINER_MISSING:<service>`、`CONTAINER_NOT_RUNNING:<service>`、
  `CONTAINER_NOT_HEALTHY:<service>:<status>`、`LABEL_RELEASE_ID_MISMATCH:<service>`、
  `LABEL_RELEASE_COMMIT_MISMATCH:<service>`、`LABEL_ENVIRONMENT_MISMATCH:<service>`、
  `IMAGE_DIGEST_MISMATCH:<service>`、`HEALTH_LIVE_NOT_200`、`HEALTH_READY_NOT_200`、
  `HEALTH_TRADING_NOT_READY`。

**`scripts/deploy_gate.py`（部署前后门禁）**

- `--mode pre`：要求新增风险已关闭（`new_risk_blocked=true`）、命令已收敛
  （UNKNOWN/QUEUED/SENDING 均为 0）、outbox 无积压、无未入账成交、租约有效且
  runtime owner/fencing 与租约一致、live/ready 为 200。
- `--mode post`：在 pre 的基础上要求全部容器 healthy、应用容器 label/digest 与发布一致、
  `/health/trading` 200 且 `ready=true`（发布前已关闭新增风险时允许 503 且 reasons 恰为
  `NEW_RISK_BLOCKED`）。
- `--wait-timeout`/`--poll-interval`：post 门禁在有界超时内轮询
  （`up -d` 返回时容器仍为 starting），超时后才判定失败；pre 门禁不等待。脚本 argparse
  默认 0（单次），`deploy-demo.yml` 显式传 600s/15s。
- 事实采集：PostgreSQL 布尔经 `psql -tAc` 渲染为 `t`/`f`，实现按 `t/true/1/yes/on` 与
  `f/false/0/no/off` 解析；空值或无法解析的值是“未知”，不是零。
- 失败 code：`NEW_RISK_NOT_BLOCKED`、`NEW_RISK_STATE_UNKNOWN`、
  `UNKNOWN_COMMANDS_PRESENT`、`COMMANDS_NOT_CONVERGED:QUEUED`、
  `COMMANDS_NOT_CONVERGED:SENDING`、`OUTBOX_PENDING`、`UNBOOKED_FILLS_PRESENT`、
  `EXECUTION_LEASE_INVALID`、`EXECUTION_OWNER_NOT_ALIGNED`、
  `EXECUTION_FENCING_NOT_ALIGNED`、`FACTS_INVALID:<key>`（缺失或不可解析的事实，
  含 `FACTS_INVALID:lease`、`FACTS_INVALID:runtime`）（健康/容器/label/digest 失败码同上）。

**Demo 发布 v2 补充（优先于以下历史单镜像字段）**

- `release-manifest.json` 的 `schema_version=2` 不改变交易库 `schema_version_applied`。
  `image` 与 `ui_image` 为同仓库 runtime 与 `-ui` 包的完整不可变引用；`image_digest`、
  `ui_image_digest` 是不同的 `sha256:<64 hex>`。`evidence.ui_sbom`、`evidence.ui_scan`
  与 `startup_smoke_summary.{ui_image,ui_image_digest_ok,web_ok}` 必须与该发布绑定。
  旧版报告可历史读取，不准作为本次部署输入。受保护消费端不接受仅上传裸 digest。
- `deploy-demo.yml` 的 `deploy_mode` 仅接受 `bootstrap`、`activate`、`upgrade`。
  公开个人路径的审批作业名为 `Demo pull <mode> <manifest 原始字节 SHA256>`，限定
  main 当前提交、首轮成功、该环境所有者人工批准、一小时内一次。它不是安装成功证据。
- 首装通过 `TradingService.control` 写唯一 `demo-bootstrap-block-v1`，actor 为
  `demo-bootstrap`，reason 绑定项目、账户、commit 和版本。PG 审计与阻断位必须同事务成立。
  `QUEUED` 不等于执行器确认；首装要求 `/health/trading` 为 503，原因集合精确为
  `ACCOUNT_NOT_RECONCILED`、`NEW_RISK_BLOCKED`、`EXECUTION_INSTANCE_UNAVAILABLE`、
  `DR_EVIDENCE_MISSING`；首次激活前仅最后一项应消失。
- 正式 post 和运行时绑定单独检查 Web 镜像、同源 SPA 和代理的 release 身份。v2 绑定
  增加 `ui_image_digest`、`web.{root,live,trading}`、`checks.web_ready`。正式观察摘要
  传 `--expected-ui-digest` 以防改用旧七服务报告。健康页不替代登录、交易或 24h 验收。

### 13.20 父级第 2 轮核验：采集边界、运行时身份、输入注入与 artifact 传递链（2026-11-05）

父级第 2 次核验（F-P1/F-P2/F-P3/F-P5/F-P8）后的可执行契约，取代 13.19 中对应的宽松语义。

**观察窗口边界（F-P1）**

`scripts/observe_trading_runtime.py` 的窗口从**第一个实际记录样本**起算（在 HTTP client
初始化之后），末样本取到“首样本时间 + 请求时长”或之后：请求 24h 必须得到 ≥24h 的跨度，
不会因 client 初始化/请求耗时或“时长减一个采样间隔”而缩短。strict 的 24h 下限不因此放宽。

整合后观察器保留阶段 6 的 `kind=sample` / `kind=marker` / `kind=transition`、`seq`、
`monotonic_ms`、`attempts` 与 supervisor 证据，并在每个 sample 增加 `runtime` 身份；密码只经
`--password-file`/环境读取，不接受 argv 明文。`summarize_observation.py` 只把 `kind=sample`
（或无 `kind` 的旧格式）计为样本，marker/transition 不计入样本，但 marker 仍用于窗口门禁。

**运行时身份（F-P2）**

- `/health/trading` 的响应新增 `release` 块：`release_id`、`commit`、`image_digest`、
  `environment`；control 侧同时给出 `instance_owner` 与 `lease_token`。
- 观察器把该身份写进**每个样本**的 `runtime` 字段
  （`release_id`、`commit`、`image_digest`、`environment`、`instance_owner`、
  `lease_token`、`observed_at_ms`）。
- `scripts/collect_runtime_release_binding.py` 的 binding 新增 `runtime` 块（取自同一次
  健康响应）与 `errors`（采集错误必须为空）。
- `summarize_observation.py` 新增 `--expected-release-id`：由已验证 manifest 提供 release id，
  用于锚定 binding 的 release label 校验；不传时退化为 binding 自身一致性检查（自指），
  受保护工作流始终传入。
- `scripts/release_binding.py` 校验实际事实而不是声明的布尔位：
  - binding 事实：`RELEASE_RUNTIME_BINDING_MISSING`、`RELEASE_RUNTIME_CHECKS_MISSING`、
    `RELEASE_RUNTIME_CHECK_FAILED:<key>`、`RELEASE_RUNTIME_ERRORS_MISSING`（缺 `errors`
    键不等于采集无错误）、`RELEASE_RUNTIME_ERRORS_INVALID`、`RELEASE_RUNTIME_ERROR_PRESENT:<code>`、
    `RELEASE_RUNTIME_GENERATED_AT_INVALID`、`RELEASE_RUNTIME_CONTAINERS_MISSING`、
    `RELEASE_RUNTIME_CONTAINER_MISSING:<service>`、
    `RELEASE_RUNTIME_CONTAINER_NOT_PRESENT:<service>`、
    `RELEASE_RUNTIME_CONTAINER_NOT_RUNNING:<service>`、
    `RELEASE_RUNTIME_CONTAINER_UNHEALTHY:<service>:<status>`、
    `RELEASE_RUNTIME_CONTAINER_IMAGE_MISMATCH:<service>`、
    `RELEASE_RUNTIME_LABEL_MISMATCH:<service>:<field>`、
    `RELEASE_RUNTIME_HEALTH_MISSING`、`RELEASE_RUNTIME_HEALTH_NOT_READY:<live|ready|trading>`、
    `RELEASE_RUNTIME_IDENTITY_MISSING[:<field>]`、`RELEASE_RUNTIME_IDENTITY_MISMATCH:<field>`、
    `RELEASE_RUNTIME_OWNER_MISSING`。
  - 样本归属：`SAMPLE_RUNTIME_IDENTITY_MISSING[:<field>]`、
    `SAMPLE_RUNTIME_IDENTITY_MISMATCH:<field>`、
    `SAMPLE_RUNTIME_TIMESTAMP_MISSING`、`SAMPLE_RUNTIME_TIMESTAMP_MISMATCH`、
    `RELEASE_BINDING_WINDOW_MISMATCH`（binding 的采集时间必须落在窗口内）。
    比较的样本身份字段是 release_id/commit/image_digest/environment；owner 记录在样本中
    供审计，fencing token 可能因窗口内受控重启而推进，因此不作为全窗口相等条件。
  - 兼容性读取模式（非 strict）不使用这些规则。

**输入注入（F-P5）**

两个受保护工作流把操作员输入放进 step `env`，用 `[[ ... =~ ... ]]` 校验格式后再以
`"$VAR"` 引用；`run:` 脚本中不再出现 `${{ inputs.* }}` 展开。校验失败码：
`RELEASE_BUILD_RUN_ID_INVALID`、`RELEASE_COMMIT_INVALID`、`RELEASE_IMAGE_DIGEST_INVALID`、
`RELEASE_ID_INVALID`、`OBSERVATION_HOURS_INVALID`、`OBSERVATION_HOURS_BELOW_24`。
Demo secrets 只注入到需要它们的步骤（E2E/观察/预检/部署），provenance 步骤没有 Demo 密钥。

**artifact 传递链（F-P8）**

- Release Build 只上传 `reports/` 一个根：下载后 `release-manifest.json` 位于 artifact 顶层，
  启动 smoke 位于 `compose-smoke/compose-smoke.json`。
- 消费工作流把证据下载到 `${{ runner.temp }}/qts-release`，第二次 checkout（默认
  `clean=true`）不会删除它；preflight/provenance 使用同一路径。
- `demo-evidence.yml` 在观察窗口**之后**采集运行时绑定，strict 摘要据此比对窗口与身份。

**真实采集验证**

`scripts/verify_deploy_gate_live.py` 在任务自有 Compose 项目（独立 project/端口/卷）中，
通过真实 `docker compose exec -T postgres psql -tAc` 采集事实并验证门禁；它不接触既有
`qts-postgres`/`qts_pgdata`。

**外部告警接线**

`deploy/compose.demo.yml` 将 control/execution 的 `QTS_ALERT_WEBHOOK_URL` 与
`QTS_ALERT_HEARTBEAT_URL` 显式绑定到 `QTS_EXTERNAL_ALERT_WEBHOOK_URL` /
`QTS_EXTERNAL_ALERT_HEARTBEAT_URL`（必须 https 且非集群内主机）；`alert-sink` 只保留为
本地演练路径，Demo 发布不得把外部告警指向它。

### 13.21 真实只读管理工作台运行事实契约（2026-11-22）

`GET /v1/console/runtime-facts` 是 Control Plane 的认证只读投影，只读取 Execution 在
`state.control["runtime"]` 已发布的事实；它不是写接口，也不接受任意配置名或环境变量查询。
该端点与公开的 `/health/trading` 保持职责分离：后者继续提供进程/交易阻断原因与发布身份，
不承载策略或风险配置摘要。

响应字段与约束：

| 字段 | 类型 | 语义 |
|---|---|---|
| `deployment_role` | `"PREVIEW" \| "DEMO" \| "LIVE" \| "PRODUCTION" \| "UNKNOWN"` | Execution 发布的可信部署用途，不代表交易环境；缺证据为 UNKNOWN，不硬编码 |
| `execution_environment` | `"DEMO" \| "LIVE" \| "UNKNOWN"` | 只从 Execution 可信观察读取；Control 自己的 BINANCE_ENV/release 不能替代，未知不得默认 Demo |
| `account_id` | `string \| null` | Control 配置的账户作用域 |
| `checked_at` | `string \| null` | Execution 观察到的 UTC 时间；缺失时未知 |
| `execution.published` | `boolean` | Execution 是否发布过租约保护的 runtime 事实 |
| `execution.owner` / `execution.lease_token` | `string \| null` | 发布观察时的实例身份与 fencing token |
| `execution.config.strategy_config_sha256` | `string \| null` | Execution 从自身装配计算的安全摘要 |
| `execution.config.risk_policy_sha256` | `string \| null` | Execution 从自身有效 `RiskPolicy` 计算的安全摘要 |
| `execution.strategy` | object \| null | 部署、策略、book、版本、交易对、预热与就绪身份 |
| `execution.strategy_manager` / `execution.managed_active` | boolean | 前者标识执行端管理器，后者表示有待执行 START 或 STARTING / RUNNING / BLOCKED 策略；均不代表交易就绪 |
| `control_admission` | object | 明确标记为 `CONTROL_LOCAL_CONFIG`，不得冒充 Execution 配置 |
| `release` | object | 非秘密发布身份，仅来自服务端可信配置 |

Execution 在 `TradingRuntime._publish_runtime_state()` 中发布观测；`status=current` 必须同时
满足 owner/token 非空、观察时间非未来且不超过 30 秒，并由 Control 的只读 lease reader
独立确认当前有效租约的 owner/token 与观察一致。缺失、失效、切换、无法检查或时间异常均为
`unknown`/`stale`，不用写入或续租实现查询。

策略摘要在 worker 装配边界从规范化实际配置（模块路径、配置、可证明的源码哈希）计算，
不从 `plugin.__dict__` 或运行缓存推断；不同参数必须得到不同摘要，同一配置在行情/缓存变化后
保持不变，无法证明时为 `null`。风险摘要只使用运行中的 `RiskPolicy`。原始环境、凭据、
完整配置值和任意 key 不进入响应。前端对资产和风险读取必须执行 Zod 边界校验，`external_locked`
是外部冻结量，不是交易所余额；交易所余额观察和未解释差异必须独立展示。该投影不改变
订单 CAS、成交去重、租约、风控或账本语义。

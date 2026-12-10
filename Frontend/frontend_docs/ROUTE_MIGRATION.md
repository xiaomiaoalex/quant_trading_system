# 旧路由迁移表（第四阶段）

- 日期：2026-12-10
- 基线：`3b9efe71ba0a5c6cebd513c3651ad9f1d906b937`（`feat/foundation-refactor`）
- 实现：`Frontend/src/routes/routeMigration.ts`、`LegacyRedirect.tsx`、`NotFoundPage.tsx`、`App.tsx`
- 测试：`Frontend/tests/components/routeMigration.independent.test.tsx`、`Frontend/tests/api/retiredClients.independent.test.ts`

## 规则

1. 六个一级入口是权威入口：`/overview`、`/strategies`、`/trading`、`/data`、`/research`、`/risk`。
2. 旧 URL 只允许三种处理：**保留**（有效详情）、**转向**（显式规则）、**退役**（页面与写客户端删除，
   旧 URL 转向所属域）。不把全部旧页面统一重定向到总览。
3. 转向使用 `replace`，逐条声明保留的查询参数；未声明的参数丢弃，hash 按规则保留。
4. 目标不得是任何旧路径（无重定向环），也不得指向自身。
5. 未列出的路径由 `NotFoundPage` 给出六域可恢复入口，并显示原路径。
6. 认证仍由 `LoginGate` 在 `App` 外层统一生效；深链接刷新不绕过登录。

## 逐条映射

| 旧 URL | 处理 | 目标 | 保留查询参数 | 保留 hash | 原因 |
|---|---|---|---|---|---|
| `/monitor` | 退役 → 转向 | `/overview` | 无 | 是 | 旧 Monitor 把 `daily_pnl` 等占位零值当作事实，且以 KillSwitch 等级代表控制效果；运行/健康事实由总览真实读取替代，旧告警/等级写客户端已删除 |
| `/orders` | 保留 | `/orders` | 页面读取 `cl_ord_id`、`account_id` | 是 | 有效订单列表与撤单；作为交易域详情，由 `/trading` 链接进入 |
| `/reconcile` | 保留 | `/reconcile` | 无 | 是 | 有效对账报告/差异/触发；作为交易域详情，由 `/trading` 链接进入 |
| `/crypto-risk` | 保留 | `/crypto-risk` | 无 | 是 | 有效加密风险预算/探针/审计；作为风险域详情，由 `/risk` 链接进入 |
| `/chat` | 保留 | `/chat` | 无 | 是 | AI 建议会话；标注为“非交易审计”，由 `/research` 链接进入 |
| `/audit` | 保留 | `/audit` | 无 | 是 | AI 建议审计；标注为“非交易审计”，由 `/research` 链接进入 |
| `/research/data` | 转向 | `/data` | `dataset_id`、`run_id`、`job_id` | 是 | 数据集目录与历史导入属于数据管理域；`/data` 已包含同一真实读取能力，并支持 `dataset_id`/`job_id` 深链接 |
| `/research/backtests` | 转向 | `/research` | `dataset_id`、`run_id` | 是 | 研究回测属于研究与回测域；运行选择与冻结输入由 `/research` 承载 |
| `/backtests` | 退役 → 转向 | `/research` | `dataset_id`、`run_id` | 是 | 旧 `/v1/backtests` 与候选策略端点未挂载；事件回测与结果追溯统一由研究域提供 |
| `/reports` | 退役 → 转向 | `/research` | `run_id` | 是 | 旧报告读取依赖未挂载的 `/v1/backtests`；运行报告在 `/research` 的运行详情中真实可读 |
| `/portfolio-allocation` | 退役 → 转向 | `/strategies` | `deployment_id` | 是 | `PUT /v1/allocations/{id}` 返回 503 `LEGACY_ALLOCATION_RETIRED`；不保留必然失败的写入口 |
| `/portfolio-autopilot` | 退役 → 转向 | `/strategies` | `deployment_id` | 是 | `/v1/portfolio-autopilot/*` 未挂载；不保留占位入口 |
| `/replay` | 退役 → 转向 | `/trading` | `job_id`、`command_id` | 是 | `POST /v1/replay` 返回 410 `LEGACY_REPLAY_RETIRED`，列表为空占位；订单/成交/命令事实改由交易域查看 |

## 旧 URL 未保留的写入口

| 端点 | 状态 | 处理 |
|---|---|---|
| `POST /v1/strategies/{id}/load`、`/v1/deployments/{id}/{unload,start,stop,pause,resume}`、`/v1/strategies/{id}/start`、`POST /v1/strategies/registry`、`/v1/strategies/{id}/force-resume` | 410 `LEGACY_STRATEGY_LIFECYCLE_RETIRED` | 客户端、hooks、旧页面入口删除；策略页只保留目录/运行观察 |
| `PUT /v1/strategies/{id}/params` | 未挂载 | 客户端与 hook 删除 |
| `POST /v1/replay` | 410 `LEGACY_REPLAY_RETIRED` | 客户端、hook、页面删除 |
| `PUT /v1/allocations/{id}` | 503 `LEGACY_ALLOCATION_RETIRED` | 客户端、页面删除 |
| `/v1/backtests*`、`/v1/strategy-candidates*`、`/v1/portfolio-autopilot*` | 未挂载 | 客户端、hooks、页面/组件删除 |
| `/v1/monitor/rules*`、`/v1/monitor/alerts/*/clear*` | 未挂载 | 旧 Monitor 写客户端与页面入口删除 |
| `POST /v1/killswitch` | 已挂载，但映射为持久控制命令（`BLOCK_NEW_RISK` / `RESUME_NEW_RISK`），不是等级直写 | 旧 KillSwitch 等级控件与客户端删除；风险操作统一走 `/v1/trading/control` 持久命令 |

端点口径补充（避免把只读与写入混为一谈）：

- 仍挂载且被只读页使用：`GET /v1/monitor/snapshot`、`GET /v1/monitor/alerts`、`GET /v1/killswitch`。
- `POST /v1/killswitch` 仍挂载，但映射为持久控制命令（`BLOCK_NEW_RISK` / `RESUME_NEW_RISK`），
  不再是等级直写；旧 KillSwitch 等级控件已删除，风险动作统一走 `/v1/trading/control`。
- 退休的是写入口：`/v1/monitor/rules*`、`/v1/monitor/alerts/*/clear*` 及旧客户端方法
  （`setKillSwitch`、`clearAlert`、`clearAllAlerts`、`createAlertRule`、`deleteAlertRule`）。

删除证据：`retiredClients.independent.test.ts` 静态检查 App/API/hooks 中不再出现上述路径，
并用运行时模块检查固定 `@/pages` 不导出退休页面组件；`research.test.ts` 用运行时属性检查
断言退休方法不可调用，并保留 `/v1/allocations` 读取投影的调用形状测试；调用搜索记录见本阶段
`artifacts/quant-console/20261210/phase-migration-closeout/raw/retired-callers-search.txt`。

## 未执行/限制

- 本表只覆盖源码与本地验证；服务器预览、Demo/Live、真实账户验收不在本阶段范围，未执行。
- 旧页面组件 `Data.tsx`、`ResearchData.tsx`、`ResearchBacktests.tsx`、`Strategies.tsx` 仍保留在
  `src/pages`（其中后三者有既有测试），但未挂载到任何路由；它们不属于可达 UI。
  退休写客户端已删除，因此这些未挂载页面不再包含 410/未挂载写调用。

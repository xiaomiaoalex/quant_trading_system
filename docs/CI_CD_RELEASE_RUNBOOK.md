# CI/CD 发布与回滚手册（Binance Spot Demo）

版本：2026-11-04。适用于 `feat/foundation-refactor`/`main` 验收后的 CI/CD 交付。
本文是操作手册，不是已执行记录；当前分支没有执行任何远端发布、真实 Demo 交易、
24h 当前 digest 观察或生产部署。**Demo 是本项目最高外部验收环境，不要求 testnet。**

## 0. 日常改动的实际入口（2026-11-18 更新）

| 阶段 | 责任 | 实际命令 / 门禁 |
|---|---|---|
| Windows 编辑 | 开发者 | 编辑后运行 `python -m isort --check-only --profile black --line-length 100 trader/ scripts/...` 与 `python -m black --check --line-length 100 trader/ scripts/...`；shell 文件由 `.gitattributes` 固定 LF |
| Linux 本地验证 | 开发者 | `python scripts/run_ci_checks.py --scope manifest|p0|offline|loopback|postgres|research-ai|windows-guard|linux-docker --reports-dir reports`；scope 与 CI job 共用参数、检查器和零 skip/xfail/coverage 规则 |
| PR 候选镜像 | CI | `pr-preview-smoke-gate` 在测试用 merge SHA 的干净 checkout 上构建 runtime/UI，分别记录 image ID 和 PR head/tested merge SHA；本地 image ID 不等同于 registry digest |
| 隔离预览 | CI | `preview-stack` scope 在 `compose up` 前渲染并校验实际配置，随后仅启动任务自有 project 的允许服务；真实浏览器检查登录与阻断状态，成功失败均清理该 project |
| 合并 main | CI / 维护者 | `CI Required` 必须所有依赖 job 为 success；它失败时 PR 不得合并，不能把已通过的旧 digest 当作新 merge SHA 的证据 |
| 正式发布 | 受保护环境 | `Release Build` 在成功 main CI 后构建一次并推送不可变 digest；后续 provenance、预检、固定 digest 启动、观察和人工批准按本手册第 2–10 节执行 |

统一 runner 会记录平台、源版本、参数、命令 stdout/stderr、退出码、开始结束时间和证据是否齐全。
失败、超时和缺失 JUnit/coverage 都是非零退出；证据目录包含 runner 记录，由 `if: always()` 的
upload 步骤上传。它不会生成空 passed XML，也不会复用旧报告。`pr-preview-smoke-gate` 已进入
`CI Required` 的 `needs`，因此 failure/cancelled/skipped 都会阻断 PR。

合并 SHA 改变后必须重新执行候选镜像与 Required 检查；同一已验证发布构件不得在预览主机重建或重打标签。schema 向前回滚不能替代容器回滚：
`docs/CI_CD_RELEASE_RUNBOOK.md` 第 5/9 节要求先判断兼容性与账务守恒，再决定是否固定旧
digest 重启。历史 Demo/Demo 观察证据绑定当时的 commit + digest，不能直接绑定到新 digest。

## 1. 不可混淆的结论

| 事件 | 能证明 | 不能证明 |
| --- | --- | --- |
| PR 的 `CI Required` 成功 | 该 commit 通过声明的本地/托管检查 | 该 commit 的镜像已发布或 Demo 已验收 |
| `Release Build` 推送 digest | 同一 commit 构建出唯一应用镜像 | 该 digest 已部署或运行健康 |
| `Deploy Demo` dry-run 通过 | 公开项目仅核对发布；私有项目额外验证配置 | 已连接主机或启动容器 |
| 公开项目受保护审批完成 | 允许指定 manifest 和操作在限时内拉取一次 | 主机已安装、风险已恢复或交易已就绪 |
| 主机首装成功 | 四服务启动且新增风险持久阻断 | Execution、真实登录、交易或 24h 验收通过 |
| `summarize_observation.py --strict-release` 通过 | 指定窗口满足观察门禁 | 历史窗口自动适用于新 digest |

## 2. 发布前输入

1. `workflow_run` 触发的 `Release Build` 产物 `release-evidence`：
   `release-manifest.json`、`sbom.cdx.json`、`trivy.sarif`、`ui-sbom.cdx.json`、`ui-trivy.sarif`。
   两个 SARIF 门禁都可能因任何可修复项而失败，不得仅凭 HIGH/CRITICAL 为零放行。
2. v2 manifest 中的 `commit`、`image` 与 `ui_image`（`repo@sha256:<64 hex>`）、两份 digest、
   `workflow_run`、依赖约束文件 SHA-256、测试/前端 artifact 摘要。
3. 运维填写并审批的变更单：变更内容、风险、schema 兼容结论、回滚目标 digest、
   批准人、观察窗口。不得在 workflow 中自动生成批准。
4. 私有项目使用受保护 `demo` 的 secrets/vars；个人公开项目使用主机私有配置。仓库不保存实际值。

### 2.1 个人项目：审批与主机拉取

1. GitHub `demo` 自定义部署分支只允许 branch `main`，唯一 required reviewer 为仓库所有者。
   个人项目允许本人审批自己的 dispatch；这是两次人工操作，不是独立人员复核。不得自动批准、
   管理员跳过、用标签规则代替分支限制，或给公开仓库注册连到 Demo 主机的 Runner。
   在管理工作站用 `python scripts/check_demo_infrastructure.py --repository OWNER/REPO --personal-pull --json-out artifacts/demo/infra.json`
   审计。该报告不证明主机准备好。私有仓库不传 `--personal-pull`，仍需禁止自审、独立审核、专用 Linux x64 runner 与完整环境配置。
2. 用受信工作站下载成功的 main Release Build 的 `release-evidence`。不改写、不重新序列化
   `release-manifest.json`，按字节传给主机。主机使用干净的同一 main checkout，工作目录外
   的 `/srv/qts-demo/` 归专用部署用户，权限 700；预建 `dr-evidence/`（运行用户可读），
   及对应的 `bootstrap.env` / `activate.env` / `upgrade.env`（属主为部署用户，600，不是符号链接）。
   参照 `deploy/demo.env.example`，逐行纯文本 `KEY=value`，不要加引号或通过 Shell source。
   设 `QTS_DEMO_REPOSITORY=OWNER/REPO`、`QTS_COMPOSE_PROJECT=qts_demo`、`QTS_ACCOUNT_ID=binance_spot_demo`。
   `QTS_POSTGRES_IMAGE` 默认使用 Docker Hub 的 `postgres:16@sha256:<64 位小写十六进制>`。
   Docker Hub 超时时，可手动改用 Amazon ECR Public 官方 Docker Library 的唯一获准引用（与模板默认值同摘要）：
   `QTS_POSTGRES_IMAGE=public.ecr.aws/docker/library/postgres:16@sha256:5db6dac2ef5dcff512f4f00a009c3c332b9f2f28f24277175bf3e4a3d02ef83a`。
   `bootstrap.env` 和 `activate.env` 必须使用同一完整引用，激活时按原文核对运行中的 PG 镜像。
   不自动切源，不接受其他镜像站、其他 ECR 摘要或未固定摘要的标签；仍须按原流程审批、拉取和预检。
   release 身份、runtime/UI 镜像、模式由已核验的 manifest 和批准记录注入；无需在主机放 GitHub API 令牌。
   私有 GHCR 包仍需由操作员给 Docker 配置只读拉取权限。不得把凭据写入参数、聊天或日志。
3. 在 `main` 上手动运行 Deploy Demo，传 build run ID、完整 `image`、commit、release ID、模式。
   先 dry-run。实际请求另设 `dry_run=false` 和 `confirm_deploy=true`，本人在 GitHub
   Review deployments 核对模式与 manifest SHA 后批准。托管作业不接触主机或交易凭据。
4. 主机执行 `python3 -m scripts.apply_demo_pull --approval-run <Deploy运行ID> --mode bootstrap --manifest <原始清单路径>`。
   先不加 `--apply` 检查；确认后同命令追加 `--apply`。主机匿名读取 GitHub API，检查实际
   approvals、作业名、原始 manifest SHA、main、发布来源和完成时间；网络错误、一小时过期、
   重跑、已消费、审批不匹配均拒绝。主机使用互斥锁，每次申请只允许一次实际尝试；
   失败保留 `approval-<ID>/` 和现场，禁止清卷、删除消费记录、将部分安装误作新装。

| 模式 | 先决条件与结果 |
|---|---|
| `bootstrap` | 只接受没有已停容器、卷、网络或旧 DR 文件的专用项目。保留认证、外部告警、DR required 和 RPO 配置；不填旧 digest、策略/预热、部署 ID、交易密钥文件路径、S3 密钥。PG 先启动，Control 一次性进程持久化人工阻断，再启动告警、Control 和 Web。经 18091 检查同源空登录 422、错误 Origin 403；不创建会话。 |
| `activate` | 同一发布另行审批。真实异机备份/独立恢复证据、schema 兼容证据、获批策略/预热和部署 ID、专属 S3 凭据与 `quant-trading/` 前缀、两个不同的 Demo 文件（`/srv/qts-demo/secrets/` 下，UID 10001、0400/0600）全部满足，旧 digest 留空。冻结写入口、重验唯一阻断和无租约，再启四个剩余服务，运行正式 post。若中断，保留阻断并人工调查，不自动解封。 |
| `upgrade` | 仅完整在线栈，额外要求真实上版 digest 和回滚兼容证据，原 pre/post、账务与租约检查不变。 |

首装至激活完成前冻结 main；若 main 前移，停止操作并专项核对版本与恢复方案，不替换首装标记。
首装与激活之间须经受控备份/恢复演练产生真实证据；不能复用其他数据库或历史项目的文件。
公开仓库的 `demo-evidence.yml` 不使用自托管 runner；按 $7 在主机受控执行，受限交易仍需另行确认。

## 3. 发布预检（fail-closed）

在任何 checkout `inputs.commit` 或执行带 secrets 的仓库脚本之前，必须先通过
**发布 provenance 门禁**：Release Build run 必须是 `workflow_run` 触发、位于 `main`、
`conclusion=success`、`head_sha` 等于请求 commit，且 release manifest 的
release_id/commit/image_digest/environment 与请求一致：

```bash
python scripts/verify_release_provenance.py \
  --repository "$GITHUB_REPOSITORY" \
  --run-id "$RELEASE_BUILD_RUN_ID" \
  --manifest artifacts/release/release-manifest.json \
  --commit "$COMMIT" --digest "$IMAGE_DIGEST" --release-id "$RELEASE_ID" \
  --run-json-out artifacts/release/release-build-run.json \
  --json-out artifacts/release/provenance.json
```

远端 dry-run（不接触主机）使用 `--no-host-evidence`，把 DR/schema/rollback 主机文件
检查标记为 `HOST_EVIDENCE_DEFERRED`；它不是部署批准。受保护 Demo runner 在启动任何
容器之前必须再执行一次完整预检（不带 `--no-host-evidence`）：

受保护工作流的证据与输入规则（父级第 2 轮核验后）：

- Release Build 只上传 `reports/` 一个根，下载后 `release-manifest.json` 位于 artifact
  顶层，启动 smoke 位于 `compose-smoke/compose-smoke.json`；混用多个根会让 upload-artifact
  取共同祖先，把 manifest 挪到别处。
- 消费工作流把证据下载到 `${{ runner.temp }}/qts-release`。第二次 checkout 默认
  `clean=true`，会删除工作树里未跟踪的 `artifacts/`，所以证据不能放在 checkout 目录内。
- 操作员输入（run id、commit、digest、release id、观察时长）只经 step `env` 传入，先用
  `[[ ... =~ ... ]]` 校验格式，再以 `"$VAR"` 引用；`run:` 脚本里不展开 `${{ inputs.* }}`。
- Demo secrets 只注入真正需要它们的步骤；provenance 步骤不需要 Demo 密钥。
- `--release-manifest` 始终由工作流传入；本地不传时预检只做配置检查，并给出警告
  `RELEASE_MANIFEST_NOT_PROVIDED`，不冒充已复核证据。

```bash
# 远端 dry-run（不连接主机）
python scripts/deploy_preflight.py \
  --release-manifest artifacts/release/release-manifest.json \
  --no-host-evidence \
  --json-out artifacts/release/preflight.json

# 目标 Demo 主机上、启动容器前（完整检查）
python scripts/deploy_preflight.py \
  --release-manifest artifacts/release/release-manifest.json \
  --json-out artifacts/release/preflight-host.json
```

正式激活或升级时选择一种运行模式。Control 与 Execution 默认关闭管理器；
启用时将 `QTS_DEMO_STRATEGY_MANAGER` 设为 `1`，不设置旧插件模块、部署 ID、参数和额外预热。
关闭时必须提供旧单插件所需的模块、部署 ID 及正预热长度。bootstrap 不启用任何策略执行路径。
管理器对账范围必须有 BTCUSDT，附加 ETHUSDT / USDCUSDT 仅供估值，不能获得下单权限。

预检只输出 reason code 和配置键名，不输出秘密值。任一错误即停止发布：

| 类别 | 典型 reason code |
| --- | --- |
| 环境 | `BINANCE_ENV_NOT_DEMO` |
| 凭据 | `POSTGRES_PASSWORD_DEFAULT_OR_MISSING`、`ALERT_SIGNING_SECRET_MISSING`、`AUTH_REQUIRED_NOT_ENABLED`、`CONTROL_PASSWORD_HASH_MISSING` |
| Demo 账户/范围 | `ACCOUNT_ID_MISSING`、`SYMBOLS_MISSING`、`INSTRUMENTS_MISSING`、`INSTRUMENT_SYMBOL_MISMATCH`、`STRATEGY_MODULE_MISSING`、`STRATEGY_WARMUP_MISSING` |
| 策略管理器 | `STRATEGY_MANAGER_SETTING_INVALID`、`STRATEGY_MANAGER_ACCOUNT_INVALID`、`STRATEGY_MODULE_INCOMPATIBLE`、`STRATEGY_CONFIG_INCOMPATIBLE`、`STRATEGY_DEPLOYMENT_INCOMPATIBLE`、`STRATEGY_WARMUP_INCOMPATIBLE`、`STRATEGY_MANAGER_SYMBOLS_INVALID`、`STRATEGY_MANAGER_INSTRUMENTS_INVALID` |
| 告警/DR | `EXTERNAL_ALERT_MISSING`、`EXTERNAL_ALERT_HEARTBEAT_MISSING`、`DR_REQUIRED_NOT_ENABLED`、`DR_EVIDENCE_PATH_MISSING`、`BACKUP_RPO_EXCEEDED`、`OFF_HOST_BACKUP_NOT_ATTESTED`，以及 `trader.ops.dr_evidence` 的 `DR_*` |
| Release 绑定 | `RELEASE_ID_MISSING`、`RELEASE_COMMIT_INVALID`、`RELEASE_IMAGE_DIGEST_MISSING`、`RELEASE_IMAGE_DIGEST_MISMATCH`、`RELEASE_MANIFEST_*_MISMATCH` |
| Release 证据 | `RELEASE_MANIFEST_EVIDENCE_MISSING:<key>`、`RELEASE_MANIFEST_STARTUP_SMOKE_FAILED` |
| schema/回滚 | `SCHEMA_COMPAT_EVIDENCE_MISSING`、`SCHEMA_COMPAT_EVIDENCE_INVALID`、`ROLLBACK_COMPAT_EVIDENCE_MISSING`、`ROLLBACK_DIGEST_MISMATCH`、`ROLLBACK_RELEASE_DIGEST_MISMATCH` |

预检通过只表示“允许进入受控发布”，不是健康或验收证明。禁止用
`docker compose config --quiet` 代替真实启动；启动验证见第 6 节。

## 4. 停止新增风险与目标身份

1. 通过既有 Control 入口 `BLOCK_NEW_RISK` 停止新增风险；查询、撤单和策略允许的
   风险降低动作保持可用。**不得直接写 KillSwitch 投影、删除事件或改余额。**
2. 等待 `QUEUED`/`SENDING`/`UNKNOWN` 命令收敛；未知结果不得假定安全，不得自动重发。
3. 确认目标 Compose project、端口、卷与现有 `qts-postgres`/`qts_pgdata` 不同：
   `deploy/compose.demo.yml` 强制 `QTS_COMPOSE_PROJECT`，端口默认
   65432/18090/18091/18095，卷名带 project 前缀。浏览器只访问 `http://127.0.0.1:18091`。
4. 确认当前执行 owner/fencing token 唯一；旧 owner 不得继续写入。

## 5. 数据副本上的迁移与兼容验证

仅对任务自有的临时 schema/容器执行；**禁止对已有 PG 数据或卷做迁移演练**。

1. expand-only：迁移脚本只允许 `CREATE TABLE/INDEX`、`ALTER TABLE ... ADD COLUMN`；
   `test_cicd_migration_safety.py` 静态拒绝 `DROP TABLE/COLUMN/SCHEMA/TYPE/INDEX`、
   `TRUNCATE`、`ALTER COLUMN`、`DELETE FROM`、`UPDATE ... SET`、`INSERT INTO`、
   `RENAME COLUMN/TO`。该检测器是破坏性语句黑名单，不是完整 SQL 白名单解析；
   其余语句仍需人工审查，不能把“测试通过”当成任意 DDL 都被允许。
2. 旧版读取：`test_cicd_migration_compat.py` 在 v2 数据副本上应用 v3，六个经济表
   （accounts/commands/executions/ledger/events/outbox）逐表行数与 SHA-256 不变；
   新 projection 表为空，可由 `rebuild_query_projections()` 重建。
3. 旧 runtime 不得打开新 schema：`initialize_trading_schema` 在
   `max(version) > 当前 runtime 最新版本` 时抛错，自动回滚被拒绝，转人工。
4. 事件回放/投影重建：只重建可丢弃的查询投影；账务事实、事件日志、余额和历史不得
   被“回滚”删除或覆盖。回放/守恒证据必须绑定当前 commit 与 schema 版本。
5. 若迁移不可逆、旧版不兼容或守恒校验失败：停止发布，保持新增风险关闭，按第 9 节
   转人工向前修复或专项恢复。

## 6. 固定 digest 启动与对账

通过 $2.1 或私有项目受保护 job 编排，不直接全栈 `up`。Web 使用独立 digest，
alert-sink 从同版 runtime 读取内置脚本，禁止挂载临时 runner 源码。下列要求适用激活和升级。

启动后必须同时满足：

- 每个被启动容器 `healthy`（`scripts/compose_smoke.py` 会把 `starting`、`none`、
  `unhealthy` 全部判失败）；
- `/health/live` 与 `/health/ready` 为 200；`/health/trading` 只有在恢复/对账/租约/
  DR 全部通过后才为 200，否则 503 + reasons；
- 单一有效 owner/fencing token；无 `UNKNOWN` 命令、无未入账成交、无未解释余额差异；
- REST 对账已重新执行，WS/REST 并发同一成交只入账一次；
- 告警心跳/ack、外部告警路径、备份与异机证明正常；
- Control 无交易凭据，Execution 只引用挂载的 secret 文件，非 Demo 环境拒绝启动。

`scripts/compose_smoke.py --image <repo@sha256:...> --ui-image <repo-ui@sha256:...> --commit <SHA> --require-digest` 是隔离启动的最低
证据；它使用任务自有 project，验证前后既有资源身份完全一致（包括原本不存在），并
确认清理后无残留容器/卷。

正式在线升级在容器切换前后各跑一次可执行门禁：

```bash
# 启动前：新增风险已关闭、命令收敛、单一 owner/有效 fencing
python scripts/deploy_gate.py --mode pre \
  --project "$QTS_COMPOSE_PROJECT" \
  --compose-file compose.yml --compose-file deploy/compose.demo.yml \
  --control-url "http://127.0.0.1:${QTS_DEMO_CONTROL_PORT:-18090}" \
  --account-id "$QTS_ACCOUNT_ID" \
  --expected-release-id "$QTS_RELEASE_ID" \
  --expected-commit "$QTS_RELEASE_COMMIT" \
  --expected-digest "${QTS_RELEASE_IMAGE#*@}" \
  --expected-ui-digest "$QTS_UI_DIGEST" --web-url "$QTS_ORIGIN" \
  --output artifacts/deploy/pre-gate.json

# 启动后：全部容器 healthy、固定 digest/label、/health/trading ready、无未入账成交
python scripts/deploy_gate.py --mode post ... --output artifacts/deploy/post-gate.json
```

发布前已通过 Control `BLOCK_NEW_RISK` 阻断新增风险，因此 post 门禁允许
`/health/trading` 返回 503 且 reasons 仅有 `NEW_RISK_BLOCKED`；出现任何其他原因即失败。
post 门禁通过后，才由操作员通过既有 Control 入口恢复新增风险，再进入 Demo 证据窗口；
运行时绑定在证据工作流中、恢复后采集。

`deploy-demo.yml` 与 `demo-evidence.yml` 共用同一个 concurrency 组
（`qts-demo-<QTS_COMPOSE_PROJECT>`），同一 Demo 目标的部署与证据采集不会并发互相替换。

post 门禁在 `--wait-timeout` 与 `--poll-interval` 的边界内轮询：`deploy-demo.yml` 通过
env 传入 600s / 15s；`deploy_gate.py` 的 argparse 默认是 0（单次判定），轮询节奏由工作流
显式启用。`up -d` 返回时容器仍处于 `starting`，单次判定会把启动竞态当成失败；pre 门禁
不等待。

事实来自真实 PostgreSQL：`psql -tAc` 把布尔渲染为 `t`/`f`，实现据此解析；空值或不可解析
的值是“未知”，门禁按未知失败处理（`FACTS_INVALID:<key>`），不按零处理。可复现命令：

```bash
python scripts/verify_deploy_gate_live.py --output artifacts/cicd/raw/deploy-gate-live.json
```

该脚本在任务自有 Compose project（独立端口/卷）中通过真实 `docker compose exec` 采集并
验证，随后销毁该项目；它不接触既有 `qts-postgres`/`qts_pgdata`。

## 7. Demo E2E 与 24h 观察

仅通过 `demo-evidence.yml`（手动、受保护环境、self-hosted Demo runner）或本地受控入口
执行；不得自动触发真实外部账户操作，不索取 testnet 凭据。

```bash
python scripts/observe_trading_runtime.py --duration 86400 --interval 60 \
  --out artifacts/demo/observation.jsonl
# 运维按演练脚本写入 runtime_restart_start/end 与 active_reconnect 标记
python scripts/summarize_observation.py \
  --input artifacts/demo/observation.jsonl \
  --min-hours 24 \
  --strict-release \
  --release-evidence artifacts/demo/release-binding.json \
  --expected-release-id <release-id> \
  --expected-commit <40hex> --expected-digest sha256:<64hex> \
  --expected-ui-digest sha256:<UI-64hex> \
  --json-out artifacts/demo/observation-summary.json
```

显式阈值（均可在命令行审计）：

| 指标 | 默认 | 说明 |
| --- | --- | --- |
| `--min-ready-ratio` | 0.60 | 已验收历史 Demo 基线为 0.6252；0.60 是保守下限，不追溯否定历史证据 |
| `--max-reconciliation-age-ms` | 60000 | 末样本必须存在，超出即阻断 |
| `--max-outbox-backlog` | 0 | 看末样本；窗口内瞬时积压单独记录 |
| `--max-unbooked-fills` | 0 | 看末样本；瞬时未入账后补齐可接受 |
| 重复/重发/覆盖证据 | 0 | 样本含 `duplicate_*`/`resend_*`/`overwrite_*` 数值键且 >0 时阻断；当前运行时主要经 `unresolved` 的 `DUPLICATE`/`RESEND`/`OVERWRITE`/`REPLAY` 代码触发同一 blocker |

当前 `TradingService.metrics()` 不产出上述数值键；数值键是向前兼容的显式入口，不能把“运行时未产出”当作零重复证据。

`--strict-release` 还要求：窗口 **不少于 24 小时**（`--strict-min-hours` 不得低于 24，
`--min-hours` 更小时按 24 计算并给出 `STRICT_WINDOW_SHORTER_THAN_24H`）；每个样本都必须
带 `reconciliation_age_ms`、`outbox_backlog`、`unbooked_fills`、`unknown_commands`、
`balance_anomalies` 显式计数器（缺失或类型非法即阻断，缺席不等于零）；release evidence
必须是目标主机实际 inspect 得到的运行时绑定（`runtime_inspected=true`、容器 label/digest
与 release 一致、`/health/trading` ready），commit/digest/environment 与期望一致。
缺失、过期或不匹配一律阻断。历史兼容读取模式不使用 strict，但不会把旧证据自动套到
新 commit/digest。

strict 进一步核对**实际事实**而不是声明位（`scripts/release_binding.py`）：

- binding 必须无采集错误（`errors` 为空）、`generated_at` 是真实带时区时间戳、
  control/execution 容器 present/running/healthy、镜像 digest 与 release label 与期望一致、
  健康端点 live/ready/trading 全部就绪；
- binding 必须带 `runtime` 身份块（release_id/commit/image_digest/environment/owner）；
- **每个样本**必须带同一份运行时身份（`runtime` 字段）且 `observed_at_ms` 与样本时间一致，
  否则 `SAMPLE_RUNTIME_IDENTITY_MISSING` / `SAMPLE_RUNTIME_IDENTITY_MISMATCH` 阻断；
- binding 的采集时间必须落在样本窗口内（否则 `RELEASE_BINDING_WINDOW_MISMATCH`）——
  这就是为什么证据工作流在观察窗口结束**之后**才采集绑定。

观察器的窗口从首个实际记录样本起算（HTTP client 初始化之后），末样本取到“首样本时间 +
请求时长”或之后，所以“请求 24h”得到的是 ≥24h 的窗口，不因初始化/请求耗时或
“时长减一个采样间隔”而缩短。

运行时绑定由目标主机采集，不能由操作者手写：

```bash
python scripts/collect_runtime_release_binding.py \
  --project "$QTS_COMPOSE_PROJECT" \
  --control-url "http://127.0.0.1:${QTS_DEMO_CONTROL_PORT:-18090}" \
  --expected-release-id "$QTS_RELEASE_ID" \
  --expected-commit "$QTS_RELEASE_COMMIT" \
  --expected-digest "${QTS_RELEASE_IMAGE#*@}" \
  --output artifacts/demo/release-binding.json
```

## 8. 观察通过后的发布提交

只有以下全部成立才可记录发布完成：

1. 预检、固定 digest 启动、健康、对账、告警、备份/DR 通过；
2. 观察窗口满足阈值且证据绑定当前 commit + digest + Demo 环境；
3. 无未解决差异、无重复发送、无账务异常；
4. 人工批准记录和变更单齐备。

发布完成仍不等于生产/真实资金获批；生产是独立项目。

## 9. 回滚与恢复边界

| 情形 | 动作 |
| --- | --- |
| 发布前失败 | 保持原版本，不打开新增风险；修复后重新预检 |
| 启动失败且 schema 兼容 | 固定旧 digest 重启，重新 REST 对账，确认不重复发送；旧 digest 必须在 manifest 中 |
| 事件/账务/风控语义异常 | 立即禁止新增风险，人工核对交易所与 append-only 事实；不得删除事件、改余额或撤销历史 |
| 不可逆 schema/旧 runtime 不兼容 | 禁止自动回滚；停止发布，人工专项向前修复或恢复 |
| 数据灾难 | 按已验证 DR 恢复到独立环境，校验 RPO/RTO、事实摘要和守恒后再人工切换 |

`scripts/model_rollback_manager.py` 不是运行系统回滚器。模型/策略回滚是独立业务变更：
固定已验证策略 artifact 和配置，走候选/影子/人工审批/暂停接口，不能以改 registry
文件替代停止信号、预算重估、在途订单处理和审计。

## 10. 证据清单

| 证据 | 路径/产物 |
| --- | --- |
| 发布 provenance | `provenance.json`、`release-build-run.json`（成功 main Release Build + manifest 绑定） |
| CI 必需检查 | `CI Required` job；各 job JUnit 与 coverage artifact |
| 测试分类 | `reports/test-manifest.json` |
| 镜像 | `repo@sha256:<64 hex>`、`release-manifest.json` |
| 固定 digest 启动 | `compose-smoke.json`（发布路径必须 `passed=true` 且 digest 已核验） |
| SBOM/扫描 | `sbom.cdx.json`、`trivy.sarif` |
| 预检 | `preflight.json` |
| 隔离启动 | `compose-smoke.json`（含 health、清理、既有资源身份） |
| 部署前后门禁 | `pre-gate.json`、`post-gate.json`（风险关闭/收敛/单 owner/健康/守恒） |
| 运行时绑定 | `release-binding.json`（`runtime_inspected=true`、`errors=[]`、容器 label/digest/health、`runtime` 身份块） |
| 样本身份 | 每个观察样本的 `runtime` 字段（release_id/commit/image_digest/environment/owner/observed_at_ms） |
| 真实采集验证 | `scripts/verify_deploy_gate_live.py` 的 JSON 输出（真实 `docker compose exec` + `psql`） |
| 迁移/守恒 | `test_cicd_migration_safety.py`、`test_cicd_migration_compat.py` 的 JUnit |
| Demo E2E/观察 | `e2e.json`、`observation.jsonl`、`observation-summary.json`、release binding |
| 回滚目标 | 运维输入 `QTS_PREVIOUS_IMAGE_DIGEST`、rollback compat evidence；非 release manifest 字段 |

所有证据必须绑定 commit + digest + 环境；任何未执行项在交付报告中明确列出，不得以
历史 artifacts 或旧 digest 结果替代。

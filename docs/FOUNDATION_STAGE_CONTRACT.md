# 阶段契约模板（v4 自动衔接）

> 每个阶段派工前由工程师填写。审核员与测试员只读本文件，不依赖聊天历史。
> 风险等级决定审核员是否必须新会话；写入范围决定脚本自动提交时是否允许纳入。

## 基本信息

- phase: `<N>`
- workflow_version: 4
- base_commit: `<由脚本运行时自动取 HEAD，无需人工填写>`
- branch: `<由 git 自动读取，无需人工填写>`
- risk_level: `low | medium | high`
- high_risk_triggers: `业务契约 | 权限 | 真实账户 | 资金路径`

> 请勿手填 base_commit 或 branch。断言守卫与自动门禁不读这两个字段，
> 它们只作人工阅读说明。基线由脚本运行时取 HEAD：每次提交只查自身增量，
> 连续提交逐段接力覆盖全程。手填任何 SHA 都不会生效，只会误导读者。

## 目标与非目标

- goal: `<本阶段要交付的行为>`
- non_goals: `<明确不做的事>`

## 验收

- business_items: `<从 FOUNDATION_REFACTOR_PHASE0.md 原编号逐条列出，如 2.1–2.12>`
- general_constraints: `G1–G6`
- role_specific: `<T1–T8 或本阶段专项>`
- required_checks: `<精确命令、退出码要求、原始输出路径>`

## 接口与证据

- interface_contract: `docs/INTERFACE_CONTRACTS.md 的相关章节`
- architecture_ref: `docs/PROJECT_ARCHITECTURE.md 的相关章节`
- evidence_bundle: `artifacts/foundation/phase<N>/handoff.json`
- behavior_baseline: `<旧实现路径或 none；重构阶段必填，用于行为差异指纹>`
- assertion_guard: `base=auto(HEAD); waivers=none`

## 写入范围

- engineer: `<允许修改的路径>`
- tester: `<独立测试、fixtures、报告路径>`
- reviewer: `只读`
- forbidden: `<真实账户、权限、部署、push/merge>`

## 升级与停止

- three_attempt_rule: `同一 finding 三次修复复验未解即冻结并升级父 Agent`
- blocked_events: `权限错误、会话错误、证据不匹配`
- auto_commit: `scripts/auto_gate_commit.py --phase <N>（仅本地提交）`

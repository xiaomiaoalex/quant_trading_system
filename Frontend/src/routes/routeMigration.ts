/**
 * 旧 URL 迁移规则（第四阶段 CLOSE-01）。
 *
 * 规则是显式的：每条旧路径声明目标、保留哪些查询参数以及是否保留 hash。
 * 目标必须属于六域或明确保留的详情页；不得指向另一条旧路径（无重定向环）。
 * 未列出的路径由 NotFoundPage 给出可恢复落点，而不是静默猜测。
 */
export type LegacyRouteDecision = 'redirect' | 'keep' | 'retire'

export interface LegacyRouteRule {
  /** 旧路径（精确匹配，不含 query/hash）。 */
  from: string
  /** redirect 目标；keep 为自身。 */
  to: string
  decision: LegacyRouteDecision
  /** 目标仍使用的查询参数；未列出的参数丢弃。 */
  preserveQuery: string[]
  keepHash: boolean
  reason: string
}

export const CANONICAL_ROUTES = [
  '/overview',
  '/strategies',
  '/trading',
  '/data',
  '/research',
  '/risk',
] as const

/**
 * 保留的旧详情页：有效只读/既有操作，仍由所属域链接进入。
 * 它们不是一级导航，避免第七、第八个入口。
 */
export const RETAINED_DETAIL_ROUTES = [
  '/orders',
  '/reconcile',
  '/crypto-risk',
  '/chat',
  '/audit',
] as const

export const LEGACY_ROUTE_RULES: LegacyRouteRule[] = [
  {
    from: '/monitor',
    to: '/overview',
    decision: 'redirect',
    preserveQuery: [],
    keepHash: true,
    reason:
      '旧 Monitor 页把占位零值（daily_pnl 等）当作事实，并以 KillSwitch 等级代表控制效果；运行与健康事实已由总览的真实读取替代，旧启停/安全门写入口随之退役。',
  },
  {
    from: '/research/data',
    to: '/data',
    decision: 'redirect',
    preserveQuery: ['dataset_id', 'run_id', 'job_id'],
    keepHash: true,
    reason: '数据集目录与历史导入属于数据管理域；/data 已包含同一真实读取能力。',
  },
  {
    from: '/research/backtests',
    to: '/research',
    decision: 'redirect',
    preserveQuery: ['dataset_id', 'run_id'],
    keepHash: true,
    reason: '研究回测属于研究与回测域；运行选择与冻结输入由 /research 承载。',
  },
  {
    from: '/backtests',
    to: '/research',
    decision: 'redirect',
    preserveQuery: ['dataset_id', 'run_id'],
    keepHash: true,
    reason:
      '旧 /v1/backtests 与候选策略端点未挂载，页面不再可用；事件回测与结果追溯统一由研究域提供。',
  },
  {
    from: '/reports',
    to: '/research',
    decision: 'redirect',
    preserveQuery: ['run_id'],
    keepHash: true,
    reason: '旧报告读取依赖未挂载的 /v1/backtests；运行报告在 /research 的运行详情中真实可读。',
  },
  {
    from: '/portfolio-allocation',
    to: '/strategies',
    decision: 'redirect',
    preserveQuery: ['deployment_id'],
    keepHash: true,
    reason:
      '旧 allocation 写接口返回 503 LEGACY_ALLOCATION_RETIRED；资金归属与策略运行观察由策略/交易域的真实事实承载。',
  },
  {
    from: '/portfolio-autopilot',
    to: '/strategies',
    decision: 'redirect',
    preserveQuery: ['deployment_id'],
    keepHash: true,
    reason: '自动组合端点未挂载；不保留会失败或占位的入口。',
  },
  {
    from: '/replay',
    to: '/trading',
    decision: 'redirect',
    preserveQuery: ['job_id', 'command_id'],
    keepHash: true,
    reason:
      '事件回放写接口返回 410 LEGACY_REPLAY_RETIRED，列表为空占位；订单、成交与命令事实改由交易域查看。',
  },
]

const RULE_BY_PATH = new Map(LEGACY_ROUTE_RULES.map(rule => [rule.from, rule]))

export function legacyRuleFor(pathname: string): LegacyRouteRule | undefined {
  return RULE_BY_PATH.get(pathname)
}

export function buildMigrationTarget(
  rule: LegacyRouteRule,
  search: string,
  hash: string,
): string {
  const source = new URLSearchParams(search)
  const kept = new URLSearchParams()
  for (const key of rule.preserveQuery) {
    for (const value of source.getAll(key)) kept.append(key, value)
  }
  const query = kept.toString()
  return `${rule.to}${query ? `?${query}` : ''}${rule.keepHash ? hash : ''}`
}

/** 目标不得回到任何旧路径，也不得指向自身。 */
export function findRedirectLoop(): string | null {
  const legacyPaths = new Set(LEGACY_ROUTE_RULES.map(rule => rule.from))
  for (const rule of LEGACY_ROUTE_RULES) {
    if (rule.decision !== 'redirect') continue
    if (legacyPaths.has(rule.to)) return `${rule.from} -> ${rule.to}`
    if (rule.to === rule.from) return `${rule.from} -> ${rule.to}`
  }
  return null
}

export const KEPT_DETAIL_ROUTE_SET = new Set<string>(RETAINED_DETAIL_ROUTES)
export const CANONICAL_ROUTE_SET = new Set<string>(CANONICAL_ROUTES)

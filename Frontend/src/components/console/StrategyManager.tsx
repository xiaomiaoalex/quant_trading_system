import { useId, useState } from 'react'
import type { ManagedStrategy } from '@/api/strategyManager'
import { EmptyState, ErrorState, LoadingState } from '@/components/ui'
import type { ConsoleFoundationView } from '@/hooks/useConsoleFoundation'
import { riskBlocked, useStrategyManager, type StrategySession } from '@/hooks/useStrategyManager'
import { StrategyControls } from './StrategyControls'

const statuses = {
  NOT_LOADED: ['未加载', 'bg-slate-700/60 text-slate-200'],
  LOADED: ['已加载', 'bg-sky-950 text-sky-200'],
  STARTING: ['启动中', 'bg-cyan-950 text-cyan-200'],
  RUNNING: ['运行中', 'bg-emerald-950 text-emerald-300'],
  STOPPED: ['已停止', 'bg-slate-700/60 text-slate-300'],
  BLOCKED: ['已阻断', 'bg-rose-950 text-rose-200'],
} as const

const percentage = new Intl.NumberFormat('zh-CN', {
  style: 'percent', minimumFractionDigits: 2, maximumFractionDigits: 4,
})
const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
  hour12: false,
})

function rate(value: string | null) {
  return value === null ? '—' : percentage.format(Number(value))
}

function time(value: number | null) {
  return value === null ? '—' : timeFormat.format(value)
}

function withUnit(value: string | null, unit: string) {
  return value === null ? '—' : value + ' ' + unit
}

function profitColor(value: string | null) {
  if (Number(value) > 0) return 'text-emerald-300'
  if (Number(value) < 0) return 'text-rose-300'
  return 'text-slate-100'
}

function Metric({ label, value, tone = 'text-slate-100' }: {
  label: string; value: string | number | null; tone?: string
}) {
  return (
    <span className="block min-w-0 space-y-1">
      <span className="block text-xs font-normal text-slate-400">{label}</span>
      <span className={'block font-medium ' + tone}>{value ?? '—'}</span>
    </span>
  )
}

function EquityCurve({ curve }: { curve: ManagedStrategy['performance']['curve'] }) {
  const samples = [...curve].sort((left, right) => left.at_ms - right.at_ms)
  const first = samples[0]
  const last = samples[samples.length - 1]
  if (!first || !last || last.at_ms === first.at_ms) {
    return <p className="py-5 text-sm text-slate-400">权益曲线暂无足够的时间点。</p>
  }
  const high = samples.reduce((best, point) => Number(point.equity) > Number(best.equity) ? point : best)
  const low = samples.reduce((best, point) => Number(point.equity) < Number(best.equity) ? point : best)
  const range = Number(high.equity) - Number(low.equity)
  const points = samples.map(point => {
    const elapsed = (point.at_ms - first.at_ms) / (last.at_ms - first.at_ms)
    const level = range ? (Number(point.equity) - Number(low.equity)) / range : 0.5
    return (elapsed * 600).toFixed(2) + ',' + (132 - level * 124).toFixed(2)
  }).join(' ')

  return (
    <figure className="space-y-1 text-xs text-slate-400">
      <figcaption className="flex flex-wrap justify-between gap-2">
        <span>区间低点 {low.equity}</span><span>区间高点 {high.equity}</span>
      </figcaption>
      <svg viewBox="0 0 600 140" preserveAspectRatio="none" className="h-36 w-full text-cyan-300"
        role="img" aria-label={'权益曲线，从 ' + first.equity + ' 至 ' + last.equity + ' USDT'}>
        <path d="M0 8H600 M0 70H600 M0 132H600" stroke="#334155" strokeDasharray="4 5" />
        <polygon points={'0,140 ' + points + ' 600,140'} fill="currentColor" opacity="0.07" />
        <polyline points={points} stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke" fill="none" />
      </svg>
      <div className="flex justify-between gap-3">
        <span>{time(first.at_ms)}</span><span className="text-right">{time(last.at_ms)}</span>
      </div>
    </figure>
  )
}

function StrategyDetails({ item }: { item: ManagedStrategy }) {
  const performance = item.performance
  const flow = [
    ['行情 · 已收盘 1m', item.bars], ['预热', item.warmup_state],
    ['信号', item.signals], ['订单', item.orders], ['成交', item.fills],
  ] as const
  return (
    <div className="space-y-5 border-t border-slate-700/60 bg-slate-950/40 p-4 text-sm sm:p-5">
      <section className="space-y-3">
        <h4 className="font-semibold text-white">数据流 · BTCUSDT</h4>
        <ol className="grid gap-2 sm:grid-cols-5">
          {flow.map(([label, value], index) => (
            <li key={label} className="flex items-center justify-between gap-2 rounded-lg bg-slate-800/70 p-3">
              <Metric label={label} value={value} />
              {index < flow.length - 1 && <span className="rotate-90 text-cyan-400 sm:rotate-0" aria-hidden>→</span>}
            </li>
          ))}
        </ol>
        <div className="grid gap-3 sm:grid-cols-3">
          <Metric label="最后收盘 K 线" value={time(item.last_bar_ms)} />
          <Metric label="预热剩余（根）" value={item.warmup_remaining} />
          <Metric label="最近信号" value={item.last_signal} />
        </div>
      </section>
      <section className="space-y-3">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h4 className="font-semibold text-white">权益曲线 · USDT</h4>
          <span className="text-xs text-slate-400">{performance.samples} 个样本 · 截至 {time(performance.as_of_ms)}</span>
        </div>
        <div className="grid items-center gap-5 lg:grid-cols-2">
          <EquityCurve curve={performance.curve} />
          <div className="grid grid-cols-2 gap-4">
            <Metric label="初始权益（USDT）" value={performance.initial_equity} />
            <Metric label="最大回撤" value={rate(performance.max_drawdown)} />
            <Metric label="BTC 买入持有收益率" value={rate(performance.benchmark_return)} />
            <Metric label="当前敞口（USDT）" value={item.exposure_usdt} />
          </div>
        </div>
        <p className="text-xs leading-5 text-slate-400">
          夏普比率采用零无风险利率，信息率以同期 BTCUSDT 买入持有为基准。均按 365 × 1440 年化，至少需 30 个间隔。— 表示暂无可用数据。
        </p>
      </section>
      <div className="grid gap-3 border-t border-slate-700/60 pt-4 sm:grid-cols-2 lg:grid-cols-4">
        <Metric label="最近启动" value={time(item.started_at_ms)} />
        <Metric label="最近停止" value={time(item.stopped_at_ms)} />
        <Metric label="部署 ID" value={item.deployment_id} />
        <Metric label={'代码摘要 · 修订 ' + item.revision} value={item.code_hash} />
      </div>
    </div>
  )
}

function StrategyCard({ item, session }: { item: ManagedStrategy; session: StrategySession }) {
  const [expanded, setExpanded] = useState(false)
  const panelId = useId()
  const [status, color] = statuses[item.status]
  const { performance } = item
  const name = item.name || item.strategy_id
  return (
    <article aria-label={name} className={'flex min-w-0 flex-col rounded-2xl border bg-gradient-to-br from-slate-800 to-slate-900 shadow-lg shadow-black/10 [overflow-wrap:anywhere] '
      + (expanded ? 'col-span-full border-cyan-500/60' : 'border-slate-700 hover:border-slate-500')}>
      <h3>
        <button type="button" aria-expanded={expanded} aria-controls={panelId}
          aria-label={(expanded ? '收起' : '查看') + name + '详情'} onClick={() => setExpanded(!expanded)}
          className="block w-full space-y-4 rounded-xl p-4 text-left text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300 sm:p-5">
          <span className="flex items-start justify-between gap-2">
            <span className="min-w-0">
              <span className="block text-lg font-semibold text-white">{name}</span>
              <span className="mt-1 block font-mono text-xs text-slate-400">{item.strategy_id} · {item.version || '—'}</span>
            </span>
            <span className={'inline-flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-1 text-xs ' + color}>
              <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden />
              {session.blocked ? '上次：' : ''}{status}
            </span>
          </span>
          <span className="grid grid-cols-2 gap-3 text-xl tracking-tight">
            <Metric label="策略权益（USDT）" value={performance.equity} />
            <Metric label="策略盈亏（USDT）" value={performance.pnl} tone={profitColor(performance.pnl)} />
          </span>
          <span className="grid grid-cols-3 gap-2 rounded-lg bg-slate-950/50 p-3">
            <Metric label="收益率" value={rate(performance.total_return)} tone={profitColor(performance.total_return)} />
            <Metric label="夏普比率" value={performance.sharpe} />
            <Metric label="信息率" value={performance.information_ratio} />
          </span>
          <span className="grid grid-cols-2 gap-3">
            <Metric label="当前持仓" value={withUnit(item.position_btc, 'BTC')} />
            <Metric label="账簿可用" value={withUnit(item.available_usdt, 'USDT')} />
            <Metric label="单笔数量" value={withUnit(item.order_qty, 'BTC')} />
            <Metric label="最大敞口" value={withUnit(item.max_exposure_usdt, 'USDT')} />
          </span>
          <span className="flex items-center justify-between gap-3 text-xs">
            <span className="font-mono text-slate-400">{item.book_id}</span>
            <span className="shrink-0 font-medium text-cyan-300">{expanded ? '收起详情 ↑' : '查看详情 ↓'}</span>
          </span>
        </button>
      </h3>
      {item.last_error && <p role="alert" className="px-4 pb-3 text-sm text-rose-300">最近错误：{item.last_error}</p>}
      <div id={panelId} hidden={!expanded}>{expanded && <StrategyDetails item={item} />}</div>
      <StrategyControls item={item} session={session} />
    </article>
  )
}

export function StrategyManager({ foundation }: { foundation: ConsoleFoundationView }) {
  const { session, error, paused, refetch } = useStrategyManager(foundation)
  if (!session) {
    if (error || paused) {
      return <ErrorState title="策略管理不可用，已阻断操作" message={error || '网络离线'} onRetry={() => void refetch()} />
    }
    return <LoadingState message="正在读取策略快照…" />
  }
  const { snapshot, blocked } = session
  const restricted = riskBlocked(foundation, snapshot)
  return (
    <section aria-labelledby="manager-title" className="space-y-4 tabular-nums">
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-slate-700 bg-slate-950/60 p-4">
        <div>
          <h2 id="manager-title" className="font-semibold text-white">策略管理 · Binance Spot Demo</h2>
          <p className="mt-1 text-xs text-slate-400">{snapshot.account_id} · {time(snapshot.observed_at_ms)}</p>
        </div>
        <div className="flex flex-wrap gap-x-6 gap-y-3 text-sm [overflow-wrap:anywhere]">
          <Metric label="未分配（USDT）" value={snapshot.unallocated_usdt} />
          <Metric label="BTCUSDT 标记价" value={snapshot.mark_price} />
          <Metric label="策略准入" value={blocked ? '不可确认' : restricted ? '受限' : '就绪'}
            tone={blocked || restricted ? 'text-amber-200' : 'text-emerald-300'} />
        </div>
      </div>
      {blocked && <p role="alert" className="rounded-lg bg-rose-950/60 p-3 text-sm text-rose-200">
        {blocked}。仅显示上次快照，已阻断全部操作。
      </p>}
      {restricted && <p role="status" className="rounded-lg bg-amber-950/60 p-3 text-sm text-amber-200 [overflow-wrap:anywhere]">
        账户未就绪，暂停加载、调整仓位、划拨和启动。{!blocked && '仍可停止活动策略。'} {snapshot.reasons.join(' · ')}
      </p>}
      {snapshot.items.length ? (
        <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,22rem),1fr))] gap-4">
          {snapshot.items.map(item => <StrategyCard key={item.strategy_id} item={item} session={session} />)}
        </div>
      ) : <EmptyState title="暂无可管理策略" message="本次快照未包含策略。" />}
    </section>
  )
}

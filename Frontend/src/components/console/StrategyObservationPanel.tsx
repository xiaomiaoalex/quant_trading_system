import { useEffect, useState } from 'react'
import {
  isExecutionObservationCurrent,
  OBSERVATION_MAX_AGE_MS,
  type ConsoleRuntimeFacts,
  type ExecutionStrategyIdentity,
} from '@/contracts/consoleFoundation'
import {
  useStrategyBookObservation,
  useDeploymentExecutionObservation,
} from '@/hooks/useStrategyObservation'
import { formatAPIError } from '@/api/client'

interface StrategyObservationPanelProps {
  facts: ConsoleRuntimeFacts | null
  requestActive?: boolean
  refreshFailed?: boolean
  /** 可注入时钟，与 RuntimeFactsPanel.now 一致；缺省用 Date.now()。 */
  now?: number
}

interface TrustedObservationProps {
  facts: ConsoleRuntimeFacts
  strategy: ExecutionStrategyIdentity
}

/**
 * DEMO-STRATEGY-OBS：仅在运行时事实 current、新鲜且身份明确时展示只读观察。
 * 资金簿可能含人工准备交易，不能等同策略收益；这里不推导任何盈亏数字。
 *
 * 外层只做静态判定，不调用任何 hook；只有可信时才渲染内层查询组件。
 * 这样不可信路径既不发起请求，也不需要 QueryClient 上下文。
 */
export function StrategyObservationPanel({
  facts,
  requestActive = false,
  refreshFailed = false,
  now,
}: StrategyObservationPanelProps) {
  const [, forceTick] = useState(0)
  const [networkPaused, setNetworkPaused] = useState(
    () => typeof navigator !== 'undefined' && navigator.onLine === false,
  )
  const [reactivatedAt, setReactivatedAt] = useState(0)

  const observation = facts?.execution
  const strategy = observation?.strategy ?? null
  const observedAt = observation?.observed_at ? Date.parse(observation.observed_at) : Number.NaN
  const expiresAt = Number.isFinite(observedAt) ? observedAt + OBSERVATION_MAX_AGE_MS + 1 : null
  const offline = networkPaused || refreshFailed

  useEffect(() => {
    setNetworkPaused(typeof navigator !== 'undefined' && navigator.onLine === false)
    const goOffline = () => setNetworkPaused(true)
    const goOnline = () => {
      setNetworkPaused(false)
      setReactivatedAt(Date.now())
    }
    const onVisible = () => {
      if (document.visibilityState === 'visible') setReactivatedAt(Date.now())
    }
    window.addEventListener('offline', goOffline)
    window.addEventListener('online', goOnline)
    window.addEventListener('focus', onVisible)
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      window.removeEventListener('offline', goOffline)
      window.removeEventListener('online', goOnline)
      window.removeEventListener('focus', onVisible)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [])

  useEffect(() => {
    if (expiresAt === null) return
    const delay = expiresAt - Date.now()
    if (delay <= 0) {
      forceTick((tick) => tick + 1)
      return
    }
    const timer = window.setTimeout(() => forceTick((tick) => tick + 1), delay)
    return () => window.clearTimeout(timer)
  }, [expiresAt, facts])

  // 断网/失焦后台恢复后，clock 取 max(now, reactivatedAt)，旧数据不能滞留为 current。
  const clockNow = Math.max(now ?? Date.now(), reactivatedAt)
  const trusted = Boolean(
    facts &&
      strategy &&
      isExecutionObservationCurrent(observation!, facts.status, {
        now: clockNow,
        requestActive,
        refreshFailed: offline,
      }) &&
      facts.account_id &&
      strategy.deployment_id &&
      strategy.strategy_id &&
      strategy.book_id,
  )

  if (!trusted || !facts || !strategy) {
    return (
      <section aria-labelledby="strategy-observation-heading">
        <h2 id="strategy-observation-heading" className="mb-3 text-base font-semibold text-white">
          策略运行与评价观察
        </h2>
        <div role="status" className="rounded-lg border border-gray-700 bg-gray-800/40 p-3 text-sm text-gray-400">
          运行事实不可信（过期、读取失败或身份不明），不展示策略观察，也不发起观察请求。
        </div>
      </section>
    )
  }

  return <TrustedStrategyObservation facts={facts} strategy={strategy} />
}

function TrustedStrategyObservation({ facts, strategy }: TrustedObservationProps) {
  const accountId = facts.account_id as string
  const deploymentId = strategy.deployment_id
  const bookId = strategy.book_id

  const booksQuery = useStrategyBookObservation(accountId, true)
  const executionsQuery = useDeploymentExecutionObservation(accountId, deploymentId, true)

  const matchedBook = booksQuery.data?.find((item) => item.book_id === bookId)
  const bookMismatch = !booksQuery.isLoading && !booksQuery.isError && booksQuery.data && !matchedBook
  const warmup = strategy.warmup_state || '未知'
  const readyLabel = strategy.strategy_ready === null || strategy.strategy_ready === undefined
    ? '未知'
    : strategy.strategy_ready
      ? '准备完成'
      : '尚未就绪'

  return (
    <section aria-labelledby="strategy-observation-heading" className="space-y-3">
      <h2 id="strategy-observation-heading" className="text-base font-semibold text-white">
        策略运行与评价观察
      </h2>
      <div className="rounded-lg border border-gray-700 bg-gray-800/40 p-3 text-sm">
        <div className="text-gray-300">
          身份：账户 {facts.account_id} · 策略 {strategy.strategy_id} ·{' '}
          部署 {strategy.deployment_id} · 资金簿 {strategy.book_id}
        </div>
        <div className="mt-1 text-gray-300">
          预热状态：{warmup} · 策略就绪：{readyLabel}
        </div>
        <div className="mt-1 text-gray-400">仅观察：以上为执行端发布的事实，不代表交易就绪。</div>
      </div>

      {booksQuery.isError ? (
        <div role="alert" className="text-sm text-red-300">
          资金簿读取失败：{formatAPIError(booksQuery.error)}
        </div>
      ) : booksQuery.isLoading ? (
        <div className="text-sm text-gray-400">正在读取资金簿事实…</div>
      ) : bookMismatch ? (
        <div role="status" className="text-sm text-gray-400">身份不匹配：运行事实的 book_id 无对应资金簿。</div>
      ) : !matchedBook ? null : (
        <div className="rounded-lg border border-gray-700 bg-gray-800/40 p-3 text-sm text-gray-300">
          <div>
            估值完整性：{matchedBook.valuation_complete ? '估值完整' : '估值不完整'} · 权益：
            {matchedBook.valuation_complete && matchedBook.equity !== null
              ? matchedBook.equity
              : '权益不可用'}
          </div>
          <div className="mt-1">
            持仓：{Object.entries(matchedBook.positions).map(([symbol, qty]) => `${symbol} ${qty}`).join('，') || '无'}
          </div>
          <div className="mt-1">
            可用/冻结（USDT）：{matchedBook.available.USDT ?? '—'} / {matchedBook.held.USDT ?? '—'}
          </div>
          <div className="mt-1 text-gray-400">
            资金簿可能包含人工准备交易，不等同策略收益；此处不计算盈亏。
          </div>
        </div>
      )}

      {executionsQuery.isError ? (
        <div role="alert" className="text-sm text-red-300">成交读取失败：{formatAPIError(executionsQuery.error)}</div>
      ) : executionsQuery.isLoading ? (
        <div className="text-sm text-gray-400">正在读取本部署成交…</div>
      ) : executionsQuery.data?.length ? (
        <div className="overflow-x-auto rounded-lg border border-gray-700">
          <table className="min-w-full divide-y divide-gray-700 text-sm">
            <thead className="bg-gray-800/60 text-left text-xs text-gray-400">
              <tr>
                <th scope="col" className="px-3 py-2">成交</th>
                <th scope="col" className="px-3 py-2">数量</th>
                <th scope="col" className="px-3 py-2">价格</th>
                <th scope="col" className="px-3 py-2">费用（原币种）</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-700">
              {executionsQuery.data.map((item) => (
                <tr key={item.execution_key}>
                  <td className="px-3 py-2 font-mono text-xs text-gray-300">{item.exec_id}</td>
                  <td className="px-3 py-2 text-gray-300">{item.fill_qty}</td>
                  <td className="px-3 py-2 text-gray-300">{item.fill_price}</td>
                  <td className="px-3 py-2 text-gray-300">
                    {item.fee === null ? '—' : `${item.fee} ${item.fee_currency ?? ''}`}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div role="status" className="text-sm text-gray-400">本部署暂无成交。</div>
      )}
    </section>
  )
}

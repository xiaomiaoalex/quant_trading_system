import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { apiGetValidated } from '@/api/client'
import { AccountRiskViewSchema } from '@/contracts/consoleFoundation'
import { reconcileAPI } from '@/api/reconcile'
import { PageHeader } from '@/components/layout'
import { ErrorState, LoadingState } from '@/components/ui'
import { HealthReasonsPanel } from '@/components/console'
import { consoleFoundationKeys, useConsoleFoundation } from '@/hooks/useConsoleFoundation'

export function ConsoleTrading() {
  const { facts, health, healthError, factsError, refetch } = useConsoleFoundation()
  const accountId = facts?.account_id ?? null
  const risk = useQuery({
    queryKey: consoleFoundationKeys.risk(accountId),
    queryFn: () =>
      apiGetValidated(
        `/v1/trading/accounts/${encodeURIComponent(accountId ?? '')}/risk`,
        AccountRiskViewSchema,
      ),
    enabled: Boolean(accountId),
    staleTime: 10_000,
    retry: 1,
  })
  const reconcile = useQuery({
    queryKey: consoleFoundationKeys.reconcile(accountId),
    queryFn: () => reconcileAPI.getReport(),
    enabled: Boolean(accountId),
    staleTime: 30_000,
    retry: 1,
  })

  return (
    <div className="min-h-screen bg-gray-900">
      <PageHeader title="交易与资产" />
      <div className="space-y-6 p-6">
        <nav aria-label="交易详情入口" className="flex flex-wrap gap-2 text-sm">
          <Link
            to="/orders"
            className="rounded border border-gray-700 bg-gray-800/40 px-3 py-2 text-gray-200 hover:bg-gray-700/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
          >
            订单与撤单详情
          </Link>
          <Link
            to="/reconcile"
            className="rounded border border-gray-700 bg-gray-800/40 px-3 py-2 text-gray-200 hover:bg-gray-700/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
          >
            对账报告与差异
          </Link>
          <Link
            to="/risk"
            className="rounded border border-gray-700 bg-gray-800/40 px-3 py-2 text-gray-200 hover:bg-gray-700/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
          >
            交易命令事实（风险控制页）
          </Link>
        </nav>
        {!facts && factsError ? <ErrorState title="运行上下文不可用" message={factsError} onRetry={() => void refetch()} /> : null}
        {facts && factsError ? (
          <div role="alert" className="rounded border border-red-800 bg-red-950/30 px-3 py-2 text-sm text-red-300">
            运行事实刷新失败，当前显示可能过期；旧状态不能继续视为当前有效：{factsError}
          </div>
        ) : null}
        {risk.isLoading || reconcile.isLoading ? <LoadingState message="正在读取账本、交易所观察与差异…" /> : null}
        {risk.isError ? <ErrorState title="资产读取失败" message={risk.error instanceof Error ? risk.error.message : '请求失败'} /> : null}
        {reconcile.isError ? <ErrorState title="对账读取失败" message={reconcile.error instanceof Error ? reconcile.error.message : '请求失败'} /> : null}

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {risk.data ? Object.entries(risk.data.assets).map(([asset, values]) => (
            <div key={asset} className="rounded-lg border border-gray-700 bg-gray-800/40 p-4">
              <div className="text-sm font-semibold text-white">{asset}</div>
              <div className="mt-2 text-xs text-gray-400">本地账本：{values.total}</div>
              <div className="mt-1 text-xs text-gray-400">冻结：{values.held}</div>
              <div className="mt-1 text-xs text-gray-400">可用：{values.available}</div>
              <div className="mt-1 text-xs text-amber-300">
                外部冻结：<span>{values.external_locked}</span>
              </div>
              <div className="mt-1 text-xs text-sky-300">
                交易所余额观察：<span>{risk.data?.venue_balances?.[asset] ?? '未知'}</span>
              </div>
              {risk.data?.balance_differences?.[asset] && (
                <div className="mt-1 text-xs text-red-300">
                  未解释差异：
                  <span>{risk.data.balance_differences[asset].difference}</span>
                </div>
              )}
            </div>
          )) : null}
        </div>

        {reconcile.data ? (
          <section aria-labelledby="reconcile-heading" className="rounded-lg border border-gray-700 bg-gray-800/40 p-4">
            <h2 id="reconcile-heading" className="text-sm font-semibold text-white">对账报告</h2>
            <div className="mt-2 text-xs text-gray-400">
              检查时间：{reconcile.data.timestamp ?? '未知'} · 差异：{reconcile.data.diverged_count}
            </div>
            <div className="mt-1 text-xs text-gray-400">
              资产事实时间：
              {risk.data?.checked_at_ms
                ? new Date(risk.data.checked_at_ms).toISOString()
                : '未知'}{' '}
              · 账户版本：{risk.data?.account_version ?? '未知'}
            </div>
            {reconcile.data.drifts.length > 0 && (
              <ul className="mt-3 space-y-2">
                {reconcile.data.drifts.map((drift) => (
                  <li
                    key={`${drift.cl_ord_id}-${drift.drift_type}-${drift.detected_at}`}
                    className="rounded border border-gray-700 bg-gray-900/40 p-2 text-xs text-gray-300"
                  >
                    <div className="font-mono text-white">{drift.cl_ord_id}</div>
                    <div>
                      本地状态：<span>{drift.local_status ?? '未知'}</span> · 交易所状态：
                      <span>{drift.exchange_status ?? '未知'}</span>
                    </div>
                    <div>
                      本地成交：<span>{drift.filled_quantity ?? '未知'}</span> · 交易所成交：
                      <span>{drift.exchange_filled_quantity ?? '未知'}</span> · 检测时间：
                      <span>{drift.detected_at ?? '未知'}</span>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        ) : null}

        <HealthReasonsPanel health={health} error={healthError} />
      </div>
    </div>
  )
}

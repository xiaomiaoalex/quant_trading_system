import { useQuery } from '@tanstack/react-query'
import { apiGetValidated } from '@/api/client'
import { AccountRiskViewSchema } from '@/contracts/consoleFoundation'
import { PageHeader } from '@/components/layout'
import { HealthReasonsPanel, RuntimeFactsPanel } from '@/components/console'
import { ErrorState, LoadingState } from '@/components/ui'
import { consoleFoundationKeys, useConsoleFoundation } from '@/hooks/useConsoleFoundation'

export function ConsoleRisk() {
  const { facts, health, healthError, factsError, isRefreshing, refetch } = useConsoleFoundation()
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

  return (
    <div className="min-h-screen bg-gray-900">
      <PageHeader title="风险控制" />
      <div className="space-y-6 p-6">
        {!facts && factsError ? <ErrorState title="运行上下文不可用" message={factsError} onRetry={() => void refetch()} /> : null}
        {risk.isLoading ? <LoadingState message="正在读取阻断原因与有效风险身份…" /> : null}
        {risk.isError ? <ErrorState title="风险状态读取失败" message={risk.error instanceof Error ? risk.error.message : '请求失败'} /> : null}
        {factsError ? (
          <div role="alert" className="rounded border border-red-800 bg-red-950/30 px-3 py-2 text-sm text-red-300">
            {facts
              ? `运行事实刷新失败，当前显示可能过期；旧状态不能继续视为当前有效：${factsError}`
              : `运行事实刷新失败，旧状态不能继续视为当前有效：${factsError}`}
          </div>
        ) : null}

        {risk.data ? (
          <section aria-labelledby="risk-status-heading" className="rounded-lg border border-gray-700 bg-gray-800/40 p-4">
            <h2 id="risk-status-heading" className="text-base font-semibold text-white">当前阻断</h2>
            <div className="mt-2 text-sm text-gray-300">账户状态：{risk.data.status}</div>
            <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-gray-300">
              {(risk.data.reasons.length ? risk.data.reasons : ['无阻断原因']).map((reason) => (
                <li key={reason} className="font-mono">{reason}</li>
              ))}
            </ul>
          </section>
        ) : null}

        <HealthReasonsPanel health={health} error={healthError} />
        <RuntimeFactsPanel facts={facts} requestActive={isRefreshing} refreshFailed={Boolean(factsError)} />
        <p className="text-xs text-gray-400">
          有效风险配置摘要只取 Execution 已发布事实；Control 本地准入配置单独标注。风险热更新不在本阶段范围。
        </p>
      </div>
    </div>
  )
}

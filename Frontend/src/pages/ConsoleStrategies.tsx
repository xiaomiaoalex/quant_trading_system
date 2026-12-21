import { Link } from 'react-router-dom'
import { useStrategyRegistry, useLoadedStrategies } from '@/hooks'
import { RuntimeFactsPanel, HealthReasonsPanel } from '@/components/console'
import { StrategyManager } from '@/components/console/StrategyManager'
import { StrategyObservationPanel } from '@/components/console/StrategyObservationPanel'
import { useConsoleFoundation } from '@/hooks/useConsoleFoundation'
import { hasStrategyManager } from '@/hooks/useStrategyManager'
import { PageHeader } from '@/components/layout'
import { EmptyState, ErrorState, LoadingState } from '@/components/ui'

export function ConsoleStrategies() {
  const foundation = useConsoleFoundation()
  const { facts, health, healthError, factsError, isRefreshing, refetch } = foundation
  const managed = hasStrategyManager(facts)

  return (
    <div className="min-h-screen bg-gray-900">
      <PageHeader title="策略">
        <button
          type="button"
          onClick={() => {
            void refetch()
          }}
          className="rounded-md bg-gray-800 px-3 py-1.5 text-sm font-medium text-gray-300 hover:bg-gray-700 focus-visible:ring-2 focus-visible:ring-gray-500"
        >
          刷新
        </button>
      </PageHeader>
      <div className="space-y-6 p-3 sm:p-6">
        <nav aria-label="Demo 交易旅程" className="flex flex-wrap gap-2 text-sm">
          <Link
            to="/research"
            className="rounded border border-gray-700 bg-gray-800/40 px-3 py-2 text-gray-200 hover:bg-gray-700/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
          >
            用已安装策略进行研究回测
          </Link>
          <Link
            to="/trading"
            className="rounded border border-gray-700 bg-gray-800/40 px-3 py-2 text-gray-200 hover:bg-gray-700/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
          >
            查看交易与资产事实
          </Link>
          <Link
            to="/risk"
            className="rounded border border-gray-700 bg-gray-800/40 px-3 py-2 text-gray-200 hover:bg-gray-700/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
          >
            查看风险控制事实
          </Link>
        </nav>
        {managed ? (
          <StrategyManager foundation={foundation} />
        ) : !facts && !factsError && (foundation.isLoading || isRefreshing) ? (
          <LoadingState message="正在确认策略运行环境…" />
        ) : (
          <>
            <LegacyStrategyCatalog />
            <StrategyObservationPanel
              facts={facts}
              requestActive={isRefreshing}
              refreshFailed={Boolean(factsError)}
            />
          </>
        )}
        <HealthReasonsPanel health={health} error={healthError} />
        <RuntimeFactsPanel facts={facts} requestActive={isRefreshing} refreshFailed={Boolean(factsError)} />
        {factsError && <div role="alert" className="text-sm text-red-300">{factsError}</div>}
      </div>
    </div>
  )
}

function LegacyStrategyCatalog() {
  const registry = useStrategyRegistry()
  const loaded = useLoadedStrategies()

  return (
    <>
        {registry.isLoading || loaded.isLoading ? <LoadingState message="正在读取策略目录与运行观察…" /> : null}
        {registry.isError || loaded.isError ? (
          <ErrorState
            title="策略观察不可用"
            message={registry.error instanceof Error ? registry.error.message : loaded.error instanceof Error ? loaded.error.message : '请求失败'}
            onRetry={() => {
              void registry.refetch()
              void loaded.refetch()
            }}
          />
        ) : null}

        <section aria-labelledby="strategy-catalog-heading">
          <h2 id="strategy-catalog-heading" className="mb-3 text-base font-semibold text-white">
            已安装目录
          </h2>
          {registry.data?.length ? (
            <div className="overflow-x-auto rounded-lg border border-gray-700">
              <table className="min-w-full divide-y divide-gray-700 text-sm">
                <thead className="bg-gray-800/60 text-left text-xs text-gray-400">
                  <tr>
                    <th scope="col" className="px-3 py-2">策略</th>
                    <th scope="col" className="px-3 py-2">入口</th>
                    <th scope="col" className="px-3 py-2">版本</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-700">
                  {registry.data.map((strategy) => (
                    <tr key={strategy.strategy_id}>
                      <td className="px-3 py-2 text-white">{strategy.name || strategy.strategy_id}</td>
                      <td className="break-all px-3 py-2 font-mono text-xs text-gray-300">{strategy.entrypoint ?? '未知'}</td>
                      <td className="px-3 py-2 text-gray-300">{strategy.version ?? '未知'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : registry.isError || registry.isLoading ? null : (
            <EmptyState title="没有已安装策略" message="目录为空或后端尚未提供可信策略目录。" />
          )}
        </section>

        <section aria-labelledby="strategy-runtime-heading">
          <h2 id="strategy-runtime-heading" className="mb-3 text-base font-semibold text-white">
            运行观察
          </h2>
          {loaded.data?.length ? (
            <div className="space-y-2">
              {loaded.data.map((runtime) => (
                <div key={runtime.deployment_id} className="rounded-lg border border-gray-700 bg-gray-800/40 p-3 text-sm">
                  <div className="font-mono text-white">{runtime.deployment_id}</div>
                  <div className="mt-1 text-gray-400">
                    {runtime.strategy_id} · 历史观察状态：{runtime.status}（新运行事实不可确认时不代表当前） ·{' '}
                    {runtime.symbols.join(', ') || '无交易对'}
                  </div>
                </div>
              ))}
            </div>
          ) : loaded.isError || loaded.isLoading ? null : (
            <EmptyState title="没有运行中的策略" message="Execution 未发布运行观察；部署需要先满足执行端条件。" />
          )}
        </section>

    </>
  )
}

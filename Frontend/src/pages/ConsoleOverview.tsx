import { useConsoleFoundation } from '@/hooks/useConsoleFoundation'
import { HealthReasonsPanel, OpsDetailsPanel, RuntimeFactsPanel } from '@/components/console'
import { PageHeader } from '@/components/layout'
import { ErrorState, LoadingState } from '@/components/ui'

export function ConsoleOverview() {
  const {
    facts,
    health,
    isLoading,
    isRefreshing,
    factsError,
    healthError,
    factsUpdatedAt,
    healthUpdatedAt,
    refetch,
  } = useConsoleFoundation()

  return (
    <div className="min-h-screen bg-gray-900">
      <PageHeader title="运行总览">
        <button
          type="button"
          onClick={() => void refetch()}
          className="rounded-md bg-gray-800 px-3 py-1.5 text-sm font-medium text-gray-300 hover:bg-gray-700 focus-visible:ring-2 focus-visible:ring-gray-500"
        >
          刷新
        </button>
      </PageHeader>
      <div className="space-y-6 p-6">
        {isLoading && <LoadingState message="正在读取真实运行状态…" />}
        {factsError && !facts && (
          <ErrorState title="运行事实不可用" message={factsError} onRetry={() => void refetch()} />
        )}
        {factsError && facts && (
          <div role="alert" className="rounded border border-red-800 bg-red-950/30 px-3 py-2 text-sm text-red-300">
            运行事实刷新失败，当前显示可能过期；旧状态不能继续视为当前有效：{factsError}
          </div>
        )}
        <HealthReasonsPanel health={health} error={healthError} />
        <OpsDetailsPanel
          health={health}
          facts={facts}
          healthError={healthError}
          factsError={factsError}
          healthUpdatedAt={healthUpdatedAt ?? null}
          factsUpdatedAt={factsUpdatedAt ?? null}
        />
        <RuntimeFactsPanel facts={facts} requestActive={isRefreshing} refreshFailed={Boolean(factsError)} />
      </div>
    </div>
  )
}

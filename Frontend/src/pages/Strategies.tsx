import { useMemo, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  useLoadedStrategies,
  useSSE,
  useStrategyRegistry,
  useStrategyFills,
  useAutoPausedStrategies,
} from '@/hooks'
import type { AutoPauseRecord, StrategyRuntimeInfo } from '@/types'
import {
  STRATEGY_STATUS_DISPLAY,
  deriveStrategySummary,
  groupRuntimeByStrategy,
} from '@/types'
import { LoadingState, ErrorState, EmptyState } from '@/components/ui'
import { MetricCard } from '@/components/monitor'
import { StrategyDetailModal } from '@/components/strategies'
import { PageHeader } from '@/components/layout'
import { LiveNAVChart } from '@/components/charts'
import { strategyKeys } from '@/hooks/useStrategies'

function normalizeStatus(status: string): StrategyRuntimeInfo['status'] {
  const lower = status.toLowerCase()
  if (lower === 'loaded') return 'loaded'
  if (lower === 'running') return 'running'
  if (lower === 'paused') return 'paused'
  if (lower === 'stopped') return 'stopped'
  if (lower === 'error') return 'error'
  return 'stopped'
}

export function Strategies() {
  const queryClient = useQueryClient()
  useSSE(['monitor'], () => {
    queryClient.invalidateQueries({ queryKey: strategyKeys.loaded() })
  })

  const {
    data: registeredStrategies,
    isLoading: isLoadingRegistry,
    isError: isRegistryError,
    error: registryError,
    refetch: refetchRegistry,
  } = useStrategyRegistry()
  const {
    data: loadedStrategies = [],
    isLoading: isLoadingLoaded,
    isError: isLoadedError,
    error: loadedError,
    refetch: refetchLoaded,
  } = useLoadedStrategies()
  const { data: autoPausedData } = useAutoPausedStrategies()
  const [detailStrategyId, setDetailStrategyId] = useState<string | null>(null)
  const [fillsDeployment, setFillsDeployment] = useState<StrategyRuntimeInfo | null>(null)

  const autoPausedMap = useMemo(() => {
    const map = new Map<string, AutoPauseRecord>()
    for (const record of autoPausedData?.paused_strategies ?? []) map.set(record.deployment_id, record)
    return map
  }, [autoPausedData])

  const normalizedLoaded = useMemo(
    () => loadedStrategies.map((info) => ({ ...info, status: normalizeStatus(info.status) })),
    [loadedStrategies],
  )
  const deploymentsByStrategy = useMemo(
    () => groupRuntimeByStrategy(normalizedLoaded),
    [normalizedLoaded],
  )
  const summary = useMemo(
    () => deriveStrategySummary(normalizedLoaded, registeredStrategies?.length ?? 0),
    [normalizedLoaded, registeredStrategies],
  )
  const detailStrategy = (registeredStrategies ?? []).find((item) => item.strategy_id === detailStrategyId) ?? null

  if (isLoadingRegistry || isLoadingLoaded) {
    return <div className="p-6"><LoadingState message="正在读取策略目录与运行观察…" /></div>
  }
  if (isRegistryError || isLoadedError) {
    return (
      <div className="p-6">
        <ErrorState
          title="策略观察不可用"
          message={
            registryError instanceof Error
              ? registryError.message
              : loadedError instanceof Error
                ? loadedError.message
                : '请求失败'
          }
          onRetry={() => { void refetchRegistry(); void refetchLoaded() }}
        />
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-gray-900">
      <PageHeader title="策略">
        <button
          type="button"
          onClick={() => { void refetchRegistry(); void refetchLoaded() }}
          className="rounded-md bg-gray-800 px-3 py-1.5 text-sm font-medium text-gray-300 hover:bg-gray-700"
        >
          刷新
        </button>
      </PageHeader>
      <div className="space-y-6 p-6">
        <div role="note" className="rounded border border-blue-900 bg-blue-950/20 px-3 py-2 text-sm text-blue-300">
          旧策略生命周期写入口已退役。这里只显示已安装目录与 Execution 已发布的运行观察；启动配置由部署环境提供。
        </div>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
          <MetricCard title="目录" value={summary.totalTemplates} />
          <MetricCard title="运行" value={summary.running} />
          <MetricCard title="加载" value={summary.loaded} />
          <MetricCard title="暂停" value={summary.paused} />
          <MetricCard title="停止/错误" value={summary.stopped + summary.error} />
        </div>

        <section aria-labelledby="legacy-strategy-catalog" className="overflow-x-auto rounded-lg border border-gray-700">
          <table className="min-w-full divide-y divide-gray-700 text-sm">
            <thead className="bg-gray-800/60 text-left text-xs text-gray-400">
              <tr>
                <th scope="col" className="px-3 py-2">策略</th>
                <th scope="col" className="px-3 py-2">入口</th>
                <th scope="col" className="px-3 py-2">版本</th>
                <th scope="col" className="px-3 py-2">运行观察</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-700">
              {(registeredStrategies ?? []).map((strategy) => {
                const runtimes = deploymentsByStrategy.get(strategy.strategy_id) ?? []
                return (
                  <tr key={strategy.strategy_id}>
                    <td className="px-3 py-2 text-white">{strategy.name || strategy.strategy_id}</td>
                    <td className="break-all px-3 py-2 font-mono text-xs text-gray-300">{strategy.entrypoint ?? '未知'}</td>
                    <td className="px-3 py-2 text-gray-300">{strategy.version ?? '未知'}</td>
                    <td className="px-3 py-2">
                      {runtimes.length ? (
                        <button
                          type="button"
                          onClick={() => setDetailStrategyId(strategy.strategy_id)}
                          className="text-blue-300 hover:text-blue-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
                        >
                          查看详情
                        </button>
                      ) : (
                        <span className="text-gray-500">
                          无运行实例；旧部署深链接已迁移，见 <a href="/overview" className="text-blue-300">运行总览</a>
                        </span>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </section>

        {normalizedLoaded.length === 0 ? (
          <EmptyState title="没有运行观察" message="Execution 未发布运行实例，不能推断已部署或已就绪。" />
        ) : (
          <section aria-labelledby="legacy-strategy-runtime" className="space-y-3">
            <h2 id="legacy-strategy-runtime" className="text-base font-semibold text-white">运行观察</h2>
            {normalizedLoaded.map((runtime) => {
              const status = STRATEGY_STATUS_DISPLAY[runtime.status]
              const autoPause = autoPausedMap.get(runtime.deployment_id)
              return (
                <div key={runtime.deployment_id} className="rounded-lg border border-gray-700 bg-gray-800/40 p-3 text-sm">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-white">{runtime.deployment_id}</span>
                    <span className={`rounded px-2 py-0.5 text-xs ${status.bgColor} ${status.color}`}>{status.label}</span>
                    {autoPause && <span className="text-xs text-orange-300">风险暂停</span>}
                  </div>
                  <div className="mt-2 text-xs text-gray-400">
                    {runtime.strategy_id} · {runtime.symbols.join(', ') || '无交易对'} · 执行环境未知（兼容字段不作为证据）
                  </div>
                  {runtime.blocked_reason && <div className="mt-1 text-xs text-amber-300">{runtime.blocked_reason}</div>}
                  <div className="mt-2 flex gap-3 text-xs">
                    <button type="button" onClick={() => setFillsDeployment(runtime)} className="text-blue-300">成交观察</button>
                  </div>
                  <LiveNAVChart deploymentId={runtime.deployment_id} strategyId={runtime.strategy_id} />
                </div>
              )
            })}
          </section>
        )}
      </div>

      {detailStrategy && (
        <StrategyDetailModal
          strategy={detailStrategy}
          runtime={deploymentsByStrategy.get(detailStrategy.strategy_id)?.[0] ?? null}
          isOpen
          onClose={() => setDetailStrategyId(null)}
        />
      )}
      {fillsDeployment && <FillsDialog deployment={fillsDeployment} onClose={() => setFillsDeployment(null)} />}
    </div>
  )
}

function FillsDialog({ deployment, onClose }: { deployment: StrategyRuntimeInfo; onClose: () => void }) {
  const { data: fills, isLoading } = useStrategyFills(deployment.deployment_id)
  return (
    <div className="dialog-backdrop" onClick={onClose}>
      <div className="dialog-panel" role="dialog" aria-modal="true" aria-labelledby="fills-title" onClick={(event) => event.stopPropagation()}>
        <h2 id="fills-title" className="text-lg font-semibold text-white">成交观察 · {deployment.deployment_id}</h2>
        {isLoading ? <p className="mt-3 text-sm text-gray-400">正在读取…</p> : (
          <ul className="mt-3 space-y-1 text-xs text-gray-300">
            {(fills ?? []).map((fill, index) => (
              <li key={`${fill.event_id ?? index}`} className="font-mono">{fill.event_type} · {fill.ts_ms}</li>
            ))}
          </ul>
        )}
        <button type="button" onClick={onClose} className="mt-4 rounded bg-gray-700 px-3 py-1.5 text-sm text-white">关闭</button>
      </div>
    </div>
  )
}

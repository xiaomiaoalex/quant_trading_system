import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import {
  ResearchBacktestForm,
  ResearchDatasetCatalog,
  ResearchBacktestReport,
  ResearchBacktestRunList,
} from '@/components/research'
import { PageHeader } from '@/components/layout'
import { EmptyState, ErrorState, LoadingState } from '@/components/ui'
import { formatAPIError } from '@/api/client'
import {
  useResearchBacktestRun,
  useResearchBacktestRuns,
  useResearchDatasets,
  useResearchStrategies,
  useRetryResearchBacktest,
  useSubmitResearchBacktest,
} from '@/hooks/useResearchBacktests'

export function ConsoleResearch() {
  const [searchParams, setSearchParams] = useSearchParams()
  const selectedRunId = searchParams.get('run_id')
  const selectedDatasetId = searchParams.get('dataset_id')
  const datasets = useResearchDatasets()
  const strategies = useResearchStrategies()
  const runs = useResearchBacktestRuns()
  const run = useResearchBacktestRun(selectedRunId)
  const submit = useSubmitResearchBacktest()
  const retry = useRetryResearchBacktest()
  const [writeNotice, setWriteNotice] = useState<string | null>(null)

  const selectRun = (runId: string) => {
    const next = new URLSearchParams(searchParams)
    next.set('run_id', runId)
    setSearchParams(next, { replace: true })
  }

  const selectDataset = (datasetId: string) => {
    const next = new URLSearchParams(searchParams)
    if (datasetId) next.set('dataset_id', datasetId)
    else next.delete('dataset_id')
    setSearchParams(next, { replace: true })
  }

  return (
    <div className="min-h-screen bg-gray-900">
      <PageHeader title="研究与回测" />
      <div className="space-y-6 p-6">
        <nav aria-label="研究详情入口" className="flex flex-wrap gap-2 text-sm">
          <Link
            to="/data"
            className="rounded border border-gray-700 bg-gray-800/40 px-3 py-2 text-gray-200 hover:bg-gray-700/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
          >
            数据管理与数据集目录
          </Link>
          <Link
            to="/chat"
            className="rounded border border-gray-700 bg-gray-800/40 px-3 py-2 text-gray-200 hover:bg-gray-700/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
          >
            AI 策略建议（非交易审计）
          </Link>
          <Link
            to="/audit"
            className="rounded border border-gray-700 bg-gray-800/40 px-3 py-2 text-gray-200 hover:bg-gray-700/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
          >
            AI 建议审计（非交易审计）
          </Link>
        </nav>
        <section className="rounded-lg border border-gray-700 bg-gray-800/30 p-4 text-sm text-gray-300">
          <h2 className="text-base font-semibold text-white">独立研究工作域</h2>
          <p className="mt-2 text-xs text-gray-400">
            研究与回测不依赖交易账户 ready；数据集与研究资格来自真实服务端关联。
          </p>
        </section>

        {writeNotice && (
          <div role="status" className="rounded border border-amber-900/50 bg-amber-950/20 p-3 text-xs text-amber-300">
            {writeNotice}
          </div>
        )}

        <ResearchDatasetCatalog
          datasets={datasets.data ?? []}
          isLoading={datasets.isLoading}
          isError={datasets.isError}
          errorMessage={datasets.error instanceof Error ? datasets.error.message : null}
          onRetry={() => void datasets.refetch()}
          isFetching={datasets.isFetching}
          lastUpdatedAt={datasets.dataUpdatedAt || undefined}
          selectedDatasetId={selectedDatasetId}
          runId={selectedRunId}
          onSelect={selectDataset}
        />

        <ResearchBacktestForm
          datasets={datasets.data ?? []}
          datasetId={selectedDatasetId}
          onDatasetChange={selectDataset}
          strategies={strategies.data ?? []}
          datasetsLoading={datasets.isLoading}
          datasetsError={datasets.error instanceof Error ? datasets.error.message : null}
          strategiesLoading={strategies.isLoading}
          strategiesError={strategies.error instanceof Error ? strategies.error.message : null}
          isSubmitting={submit.isPending}
          submitError={submit.error}
          onSubmit={(request) => {
            setWriteNotice(null)
            void submit.submit(request).then((outcome) => {
              if (outcome.kind === 'confirmed') {
                selectRun(outcome.value.run_id)
              } else if (outcome.kind === 'unknown') {
                setWriteNotice('回测提交结果未知（未确认受理）；请先刷新运行列表查询，不要重复提交。')
                void runs.refetch()
              }
            })
          }}
        />

        <ResearchBacktestRunList
          runs={runs.data ?? []}
          selectedRunId={selectedRunId}
          onSelect={selectRun}
          onRetry={(runId) => {
            setWriteNotice(null)
            void retry.retry(runId).then((outcome) => {
              if (outcome.kind === 'confirmed') {
                selectRun(outcome.value.run_id)
              } else if (outcome.kind === 'unknown') {
                setWriteNotice('重试结果未知（未确认受理）；请先刷新运行列表查询，不要重复重试。')
                void runs.refetch()
              } else {
                setWriteNotice(`运行操作失败：${outcome.error}`)
              }
            })
          }}
          retryingRunId={retry.isPending ? selectedRunId : null}
          isLoading={runs.isLoading}
          isError={runs.isError}
          errorMessage={runs.error instanceof Error ? runs.error.message : null}
          onReload={() => void runs.refetch()}
          isFetching={runs.isFetching}
        />

        <div className="rounded-lg border border-gray-700 bg-gray-800/40 p-4">
          {!selectedRunId ? (
            <EmptyState title="未选择运行结果" message="选择一次真实回测运行以查看冻结输入和结果。" />
          ) : run.isLoading && !run.data ? (
            <LoadingState message="Loading Research backtest run..." />
          ) : run.isError && !run.data ? (
            <ErrorState
              title="加载运行详情失败"
              message={formatAPIError(run.error)}
              onRetry={() => void run.refetch()}
            />
          ) : run.data ? (
            <>
              {run.isError && (
                <div className="mb-3 rounded bg-yellow-950/20 p-2 text-xs text-yellow-300">
                  运行详情刷新失败，展示的是可能已过期的缓存数据：
                  {formatAPIError(run.error)}
                </div>
              )}
              <ResearchBacktestReport run={run.data} datasetCatalog={datasets.data ?? []} />
            </>
          ) : null}
        </div>
      </div>
    </div>
  )
}

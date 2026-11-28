import { useState } from 'react'
import {
  ResearchBacktestForm,
  ResearchBacktestReport,
  ResearchBacktestRunList,
} from '@/components/research'
import { PageHeader } from '@/components/layout'
import { EmptyState } from '@/components/ui'
import {
  useResearchBacktestRun,
  useResearchBacktestRuns,
  useResearchDatasets,
  useResearchStrategies,
  useRetryResearchBacktest,
  useSubmitResearchBacktest,
} from '@/hooks/useResearchBacktests'

export function ConsoleResearch() {
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null)
  const datasets = useResearchDatasets()
  const strategies = useResearchStrategies()
  const runs = useResearchBacktestRuns()
  const run = useResearchBacktestRun(selectedRunId)
  const submit = useSubmitResearchBacktest()
  const retry = useRetryResearchBacktest()

  return (
    <div className="min-h-screen bg-gray-900">
      <PageHeader title="研究与回测" />
      <div className="space-y-6 p-6">
        <section className="rounded-lg border border-gray-700 bg-gray-800/30 p-4 text-sm text-gray-300">
          <h2 className="text-base font-semibold text-white">独立研究工作域</h2>
          <p className="mt-2 text-xs text-gray-400">
            研究与回测不依赖交易账户 ready；数据集与研究资格来自真实服务端关联。
          </p>
        </section>

        <ResearchBacktestForm
          datasets={datasets.data ?? []}
          strategies={strategies.data ?? []}
          datasetsLoading={datasets.isLoading}
          datasetsError={datasets.error instanceof Error ? datasets.error.message : null}
          strategiesLoading={strategies.isLoading}
          strategiesError={strategies.error instanceof Error ? strategies.error.message : null}
          isSubmitting={submit.isPending}
          submitError={submit.error}
          onSubmit={(request) => {
            void submit.submit(request).then((created) => {
              if (created) setSelectedRunId(created.run_id)
            })
          }}
        />

        <ResearchBacktestRunList
          runs={runs.data ?? []}
          selectedRunId={selectedRunId}
          onSelect={setSelectedRunId}
          onRetry={(runId) => void retry.retry(runId)}
          retryingRunId={retry.isPending ? selectedRunId : null}
          isLoading={runs.isLoading}
          isError={runs.isError}
          errorMessage={runs.error instanceof Error ? runs.error.message : null}
          onReload={() => void runs.refetch()}
          isFetching={runs.isFetching}
        />

        {run.data ? (
          <ResearchBacktestReport run={run.data} datasetCatalog={datasets.data ?? []} />
        ) : (
          <EmptyState title="未选择运行结果" message="选择一次真实回测运行以查看冻结输入和结果。" />
        )}
      </div>
    </div>
  )
}

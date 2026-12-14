import { Link, useSearchParams } from 'react-router-dom'
import { HistoryDataPanel, ResearchDatasetCatalog } from '@/components'
import { PageHeader } from '@/components/layout'
import { useResearchDatasets } from '@/hooks/useResearchBacktests'

/**
 * /data：数据管理域。
 *
 * - 历史归档导入任务与发布数据集（真实 /v1/data/history/*）。
 * - Research 数据集目录与官方资格（真实 /v1/research/datasets）。
 * - 深链接：?dataset_id= 选择数据集，?job_id= 定位历史任务；不在最近列表中时显式说明。
 */
export function ConsoleData() {
  const [searchParams, setSearchParams] = useSearchParams()
  const selectedDatasetId = searchParams.get('dataset_id')
  const selectedJobId = searchParams.get('job_id')
  const datasets = useResearchDatasets()

  const selectDataset = (datasetId: string) => {
    const next = new URLSearchParams(searchParams)
    if (datasetId) next.set('dataset_id', datasetId)
    else next.delete('dataset_id')
    setSearchParams(next, { replace: true })
  }

  const selectedDataset = datasets.data?.find(item => item.dataset_id === selectedDatasetId)

  return (
    <div className="min-h-screen bg-gray-900">
      <PageHeader title="数据管理">
        <Link
          to={
            selectedDatasetId
              ? `/research?dataset_id=${encodeURIComponent(selectedDatasetId)}`
              : '/research'
          }
          className="rounded-md bg-gray-800 px-3 py-1.5 text-sm font-medium text-gray-300 hover:bg-gray-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
        >
          {selectedDatasetId ? '用所选数据集去回测' : '研究与回测'}
        </Link>
      </PageHeader>
      <div className="space-y-6 p-6">
        <section className="rounded-lg border border-gray-700 bg-gray-800/30 p-4 text-sm text-gray-300">
          <h2 className="text-base font-semibold text-white">采集与数据集</h2>
          <p className="mt-2 text-xs text-gray-400">
            采集任务、发布状态、覆盖/缺口与官方资格来自真实后端事实；研究入口不依赖交易账户 ready。
            数据集目录只读；只有 official_eligible=true 的数据集允许提交事件回测。
          </p>
          {selectedDataset && (
            <p className="mt-2 text-xs text-cyan-300">
              当前深链接数据集：<span className="font-mono">{selectedDataset.dataset_id}</span>
              {selectedDataset.official_eligible ? '（官方合格）' : '（资格不足）'}
            </p>
          )}
        </section>

        <ResearchDatasetCatalog
          datasets={datasets.data ?? []}
          isLoading={datasets.isLoading}
          isError={datasets.isError}
          errorMessage={datasets.error instanceof Error ? datasets.error.message : null}
          onRetry={() => void datasets.refetch()}
          isFetching={datasets.isFetching}
          lastUpdatedAt={datasets.dataUpdatedAt || undefined}
          selectedDatasetId={selectedDatasetId}
          onSelect={selectDataset}
        />

        <HistoryDataPanel selectedJobId={selectedJobId} />
      </div>
    </div>
  )
}

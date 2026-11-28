import { HistoryDataPanel } from '@/components'
import { PageHeader } from '@/components/layout'
import { EmptyState } from '@/components/ui'

export function ConsoleData() {
  return (
    <div className="min-h-screen bg-gray-900">
      <PageHeader title="数据管理" />
      <div className="space-y-6 p-6">
        <section className="rounded-lg border border-gray-700 bg-gray-800/30 p-4 text-sm text-gray-300">
          <h2 className="text-base font-semibold text-white">采集与数据集</h2>
          <p className="mt-2 text-xs text-gray-400">
            本页沿用当前可工作的真实数据入口。第二阶段将补全采集任务、数据集详情与研究资格的迁移视图；
            交易账户是否就绪不阻断数据管理。
          </p>
        </section>
        <HistoryDataPanel />
        <EmptyState title="数据与回测旅程迁移点" message="数据集资格、血缘和回测提交将在下一阶段接入本域。" />
      </div>
    </div>
  )
}

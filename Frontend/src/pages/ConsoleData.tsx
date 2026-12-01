import { Link } from 'react-router-dom'
import { HistoryDataPanel } from '@/components'
import { PageHeader } from '@/components/layout'

export function ConsoleData() {
  return (
    <div className="min-h-screen bg-gray-900">
      <PageHeader title="数据管理">
        <Link
          to="/research/data"
          className="rounded-md bg-gray-800 px-3 py-1.5 text-sm font-medium text-gray-300 hover:bg-gray-700"
        >
          数据集与研究资格
        </Link>
      </PageHeader>
      <div className="space-y-6 p-6">
        <section className="rounded-lg border border-gray-700 bg-gray-800/30 p-4 text-sm text-gray-300">
          <h2 className="text-base font-semibold text-white">采集与数据集</h2>
          <p className="mt-2 text-xs text-gray-400">
            采集任务、发布状态、覆盖/缺口与官方资格来自真实后端事实；研究入口不依赖交易账户 ready。
          </p>
        </section>
        <HistoryDataPanel />
      </div>
    </div>
  )
}

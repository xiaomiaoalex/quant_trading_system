import { Link, useLocation } from 'react-router-dom'
import { PageHeader } from '@/components/layout'
import { CANONICAL_ROUTES } from './routeMigration'

const ROUTE_LABELS: Record<string, string> = {
  '/overview': '运行总览',
  '/strategies': '策略',
  '/trading': '交易与资产',
  '/data': '数据管理',
  '/research': '研究与回测',
  '/risk': '风险控制',
}

/**
 * 未知 URL 的明确落点：列出六域入口并保留用户可恢复路径，
 * 不做静默重定向、不渲染空白页。
 */
export function NotFoundPage() {
  const location = useLocation()
  return (
    <div className="min-h-screen bg-gray-900">
      <PageHeader title="页面不存在或已迁移" />
      <div className="mx-auto max-w-2xl space-y-4 p-6 text-sm text-gray-300">
        <p role="alert">
          无法识别路径 <span className="font-mono text-amber-300">{location.pathname}</span>
          。旧入口可能已迁移；请从下面六个一级入口继续。
        </p>
        <nav aria-label="可恢复入口">
          <ul className="grid gap-2 sm:grid-cols-2">
            {CANONICAL_ROUTES.map(route => (
              <li key={route}>
                <Link
                  to={route}
                  className="block rounded border border-gray-700 bg-gray-800/40 px-3 py-2 text-gray-200 hover:bg-gray-700/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
                >
                  {ROUTE_LABELS[route]}
                  <span className="ml-2 font-mono text-xs text-gray-500">{route}</span>
                </Link>
              </li>
            ))}
          </ul>
        </nav>
        <p className="text-xs text-gray-500">
          原始查询参数不会被猜测复用；如需定位对象，请从对应域的列表重新选择。
        </p>
      </div>
    </div>
  )
}

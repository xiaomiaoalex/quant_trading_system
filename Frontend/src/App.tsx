import { Routes, Route, Navigate, useLocation } from 'react-router-dom'
import { Suspense } from 'react'
import { AppShell } from '@/components/layout'
import { LoadingSpinner } from '@/components/ui'
import { LegacyRedirect, NotFoundPage, LEGACY_ROUTE_RULES } from './routes'
import {
  ConsoleOverview,
  ConsoleStrategies,
  ConsoleTrading,
  ConsoleData,
  ConsoleResearch,
  ConsoleRisk,
  Reconcile,
  Chat,
  Audit,
  CryptoRiskOps,
  Orders,
} from './pages'

function PageFallback() {
  return (
    <div className="flex h-full items-center justify-center p-12">
      <LoadingSpinner size="md" />
    </div>
  )
}

function App() {
  const location = useLocation()
  return (
    <AppShell>
      <div key={location.pathname} className="animate-page-enter">
        <Suspense fallback={<PageFallback />}>
          <Routes>
            <Route path="/" element={<Navigate to="/overview" replace />} />
            {/* 六个一级入口 */}
            <Route path="/overview" element={<ConsoleOverview />} />
            <Route path="/strategies" element={<ConsoleStrategies />} />
            <Route path="/trading" element={<ConsoleTrading />} />
            <Route path="/data" element={<ConsoleData />} />
            <Route path="/research" element={<ConsoleResearch />} />
            <Route path="/risk" element={<ConsoleRisk />} />

            {/* 保留的域内详情：由对应六域入口链接进入，不作为一级导航 */}
            <Route path="/orders" element={<Orders />} />
            <Route path="/reconcile" element={<Reconcile />} />
            <Route path="/crypto-risk" element={<CryptoRiskOps />} />
            <Route path="/chat" element={<Chat />} />
            <Route path="/audit" element={<Audit />} />

            {/* 旧 URL 迁移：显式规则、保留声明的 query/hash、replace 跳转 */}
            {LEGACY_ROUTE_RULES.map(rule => (
              <Route
                key={rule.from}
                path={rule.from}
                element={<LegacyRedirect rule={rule} />}
              />
            ))}

            {/* 未知路径的可恢复落点 */}
            <Route path="*" element={<NotFoundPage />} />
          </Routes>
        </Suspense>
      </div>
    </AppShell>
  )
}

export default App

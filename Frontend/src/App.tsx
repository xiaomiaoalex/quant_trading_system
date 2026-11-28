import { Routes, Route, Navigate, useLocation } from 'react-router-dom'
import { Suspense } from 'react'
import { AppShell } from '@/components/layout'
import { LoadingSpinner } from '@/components/ui'
import {
  ConsoleOverview,
  ConsoleStrategies,
  ConsoleTrading,
  ConsoleData,
  ConsoleResearch,
  ConsoleRisk,
  Monitor,
  Reconcile,
  Backtests,
  Reports,
  Chat,
  Audit,
  Replay,
  ResearchData,
  ResearchBacktests,
  PortfolioAllocation,
  PortfolioAutopilot,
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
            <Route path="/overview" element={<ConsoleOverview />} />
            <Route path="/strategies" element={<ConsoleStrategies />} />
            <Route path="/trading" element={<ConsoleTrading />} />
            <Route path="/data" element={<ConsoleData />} />
            <Route path="/research" element={<ConsoleResearch />} />
            <Route path="/risk" element={<ConsoleRisk />} />

            {/* Existing working surfaces remain available until the next migration stage. */}
            <Route path="/monitor" element={<Monitor />} />
            <Route path="/research/data" element={<ResearchData />} />
            <Route path="/research/backtests" element={<ResearchBacktests />} />
            <Route path="/orders" element={<Orders />} />
            <Route path="/reconcile" element={<Reconcile />} />
            <Route path="/backtests" element={<Backtests />} />
            <Route path="/portfolio-allocation" element={<PortfolioAllocation />} />
            <Route path="/portfolio-autopilot" element={<PortfolioAutopilot />} />
            <Route path="/crypto-risk" element={<CryptoRiskOps />} />
            <Route path="/reports" element={<Reports />} />
            <Route path="/chat" element={<Chat />} />
            <Route path="/audit" element={<Audit />} />
            <Route path="/replay" element={<Replay />} />
          </Routes>
        </Suspense>
      </div>
    </AppShell>
  )
}

export default App
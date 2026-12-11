import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { researchAPI } from '@/api'
import { HistoryDataPanel } from '@/components/history/HistoryDataPanel'
import { useCreateHistoryJob, useRetryHistoryJob } from '@/hooks/useHistoryData'
import { useSubmitResearchBacktest, useRetryResearchBacktest } from '@/hooks/useResearchBacktests'

vi.mock('@/api', () => ({
  researchAPI: {
    createHistoryJob: vi.fn(),
    retryHistoryJob: vi.fn(),
    createResearchBacktest: vi.fn(),
    retryResearchBacktest: vi.fn(),
    listHistoryJobs: vi.fn(),
    listHistoryDatasets: vi.fn(),
  },
}))

function wrapper({ children }: { children: React.ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(researchAPI.listHistoryJobs).mockResolvedValue([])
  vi.mocked(researchAPI.listHistoryDatasets).mockResolvedValue([])
})
afterEach(cleanup)

describe('DATA-PARENT-03 remaining write outcomes', () => {
  it.each(['history-create', 'history-retry', 'research-create', 'research-retry'])(
    '%s preserves unknown acceptance after gateway timeout',
    async operation => {
      const gatewayTimeout = { code: 'HTTP_504', message: 'Gateway timeout after upstream acceptance' }
      const hooks = renderHook(() => ({
        historyCreate: useCreateHistoryJob(),
        historyRetry: useRetryHistoryJob(),
        researchCreate: useSubmitResearchBacktest(),
        researchRetry: useRetryResearchBacktest(),
      }), { wrapper })
      const serverAccepted: string[] = []
      const respond = async () => {
        serverAccepted.push(operation)
        throw gatewayTimeout
      }
      vi.mocked(researchAPI.createHistoryJob).mockImplementation(respond)
      vi.mocked(researchAPI.retryHistoryJob).mockImplementation(respond)
      vi.mocked(researchAPI.createResearchBacktest).mockImplementation(respond)
      vi.mocked(researchAPI.retryResearchBacktest).mockImplementation(respond)
      let outcome: { kind: string } | undefined
      await act(async () => {
        if (operation === 'history-create') outcome = await hooks.result.current.historyCreate.create({ symbol: 'BTCUSDT', month: '2026-09' })
        if (operation === 'history-retry') outcome = await hooks.result.current.historyRetry.retry('job')
        if (operation === 'research-create') outcome = await hooks.result.current.researchCreate.submit({} as never)
        if (operation === 'research-retry') outcome = await hooks.result.current.researchRetry.retry('run')
      })
      expect(serverAccepted).toEqual([operation])
      expect(outcome?.kind).toBe('unknown')
    },
  )

  it.each(['confirmed', 'unknown'])(
    'batch retains BTC %s when ETH is rejected',
    async initialOutcome => {
      vi.mocked(researchAPI.createHistoryJob).mockImplementation(async request => {
        if (request.symbol === 'ETHUSDT') throw { code: 'HTTP_400', message: 'ETH rejected' }
        if (initialOutcome === 'unknown') throw { code: 'NETWORK_ERROR', message: 'Response lost' }
        return { job_id: 'accepted-btc' } as never
      })
      render(<HistoryDataPanel />, { wrapper })
      fireEvent.click(screen.getByRole('button', { name: '下载' }))
      await waitFor(() => expect(screen.queryByText(/ETHUSDT.*已明确拒绝|已明确拒绝.*ETHUSDT/)).not.toBeNull())
      expect(researchAPI.createHistoryJob).toHaveBeenCalledTimes(2)
      expect(
        screen.queryByText(initialOutcome === 'unknown' ? /BTCUSDT.*未知|未知.*BTCUSDT/ : /BTCUSDT.*已确认|已确认.*BTCUSDT/),
      ).not.toBeNull()
    },
  )
})

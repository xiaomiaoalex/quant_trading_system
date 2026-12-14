import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { researchAPI } from '@/api'
import { classifyWriteError, useCreateHistoryJob, useRetryHistoryJob } from '@/hooks/useHistoryData'
import { useSubmitResearchBacktest, useRetryResearchBacktest } from '@/hooks/useResearchBacktests'

vi.mock('@/api', () => ({
  researchAPI: {
    createHistoryJob: vi.fn(),
    retryHistoryJob: vi.fn(),
    createResearchBacktest: vi.fn(),
    retryResearchBacktest: vi.fn(),
  },
}))

function wrapper({ children }: { children: React.ReactNode }) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}
afterEach(cleanup)

describe.each(['HTTP_500', 'HTTP_502', 'HTTP_503', 'HTTP_504'])('%s after acceptance', errorCode => {
  it.each(['history-create', 'history-retry', 'research-create', 'research-retry'])(
    '%s must not assert definite rejection',
    async operation => {
      vi.resetAllMocks()
      const hooks = renderHook(() => ({
        historyCreate: useCreateHistoryJob(),
        historyRetry: useRetryHistoryJob(),
        researchCreate: useSubmitResearchBacktest(),
        researchRetry: useRetryResearchBacktest(),
      }), { wrapper })
      const accepted: string[] = []
      const failAfterAcceptance = async () => {
        accepted.push(operation)
        throw { code: errorCode, message: 'Error response after upstream accepted write' }
      }
      vi.mocked(researchAPI.createHistoryJob).mockImplementation(failAfterAcceptance)
      vi.mocked(researchAPI.retryHistoryJob).mockImplementation(failAfterAcceptance)
      vi.mocked(researchAPI.createResearchBacktest).mockImplementation(failAfterAcceptance)
      vi.mocked(researchAPI.retryResearchBacktest).mockImplementation(failAfterAcceptance)
      let outcome: { kind: string } | undefined
      await act(async () => {
        if (operation === 'history-create') outcome = await hooks.result.current.historyCreate.create({ symbol: 'BTCUSDT', month: '2026-09' })
        if (operation === 'history-retry') outcome = await hooks.result.current.historyRetry.retry('job')
        if (operation === 'research-create') outcome = await hooks.result.current.researchCreate.submit({} as never)
        if (operation === 'research-retry') outcome = await hooks.result.current.researchRetry.retry('run')
      })
      expect(accepted).toEqual([operation])
      expect(outcome?.kind).toBe('unknown')
    },
  )
})

describe('write outcome classification contract', () => {
  it.each(['HTTP_400','HTTP_401','HTTP_403','HTTP_404','HTTP_409','HTTP_422'])(
    '%s is a confirmed pre-write rejection',
    code => {
      expect(classifyWriteError({ code, message: 'rejected' })).toBe('failed')
    },
  )

  it.each(['HTTP_429','HTTP_500','HTTP_502','HTTP_503','HTTP_504','NETWORK_ERROR','UNKNOWN_ERROR'])(
    '%s cannot prove non-acceptance',
    code => {
      expect(classifyWriteError({ code, message: 'uncertain' })).toBe('unknown')
    },
  )

  it('keeps non-API and malformed errors unknown', () => {
    expect(classifyWriteError(new Error('socket hang up'))).toBe('unknown')
    expect(classifyWriteError({ message: 'no code' })).toBe('unknown')
    expect(classifyWriteError(null)).toBe('unknown')
  })
})

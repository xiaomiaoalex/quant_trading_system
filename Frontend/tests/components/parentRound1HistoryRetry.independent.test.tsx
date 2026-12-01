/* 永久回归：历史任务 retry 写结果未知时必须给出查询恢复边界，且不自动重复写。 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { HistoryDataPanel } from '@/components/history/HistoryDataPanel'
import { researchAPI } from '@/api'
import type { HistoryJob } from '@/types'

vi.mock('@/api', () => ({
  researchAPI: {
    listHistoryJobs: vi.fn(),
    listHistoryDatasets: vi.fn(),
    getHistoryDataset: vi.fn(),
    createHistoryJob: vi.fn(),
    retryHistoryJob: vi.fn(),
  },
}))

const failedJob: HistoryJob = {
  job_id: 'job_failed',
  source: 'binance_vision',
  market: 'spot',
  symbol: 'BTCUSDT',
  interval: '1m',
  month: '2026-09',
  status: 'FAILED',
  stage: 'FAILED',
  dataset_id: null,
  feature_version: null,
  rows_processed: 0,
  bytes_downloaded: 0,
  error_code: 'NETWORK_ERROR',
  error_reason: null,
  requested_by: 'tester',
  attempt: 1,
  created_at: '2026-11-29T00:00:00Z',
}

const responseLost = Object.assign(new Error('socket hang up after server accepted'), {
  code: 'NETWORK_ERROR',
})

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(researchAPI.listHistoryJobs).mockResolvedValue([failedJob])
  vi.mocked(researchAPI.listHistoryDatasets).mockResolvedValue([])
})

describe('必要回归：历史 retry 结果未知', () => {
  it('后端已受理 retry 但响应丢失时显示查询恢复，不自动再次重试', async () => {
    const user = userEvent.setup()
    vi.mocked(researchAPI.retryHistoryJob).mockImplementation(async () => {
      throw responseLost
    })

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <HistoryDataPanel />
      </QueryClientProvider>,
    )

    const retryButton = await screen.findByRole('button', { name: '重试' })
    await user.click(retryButton)

    await waitFor(() => {
      expect(researchAPI.retryHistoryJob).toHaveBeenCalledTimes(1)
    })
    expect(researchAPI.retryHistoryJob).toHaveBeenCalledTimes(1)
    expect(screen.queryByText(/重试失败|写入失败|提交失败/)).toBeNull()
    expect(screen.getByText(/结果未知|未确认|请先查询|查询任务/)).toBeDefined()
  })
})

/**
 * 父级 NOT_ACCEPTED / DATA-PARENT-03 独立复现。
 *
 * 后端已受理写请求但响应丢失：不得显示确定失败，不得自动再发写请求，
 * 必须给出查询恢复入口/边界；同时覆盖 research submit 与 retry。
 * HTTP 边界使用受控 fake，HistoryDataPanel / ConsoleResearch / 真实 Router 与表单均不替换。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider, createMemoryRouter, useLocation } from 'react-router-dom'
import { HistoryDataPanel } from '@/components/history/HistoryDataPanel'
import { ConsoleResearch } from '@/pages/ConsoleResearch'
import { researchAPI } from '@/api'
import type {
  HistoryJob,
  ResearchBacktestRun,
  ResearchDatasetSummary,
  ResearchStrategySummary,
} from '@/types'

vi.mock('@/api', () => ({
  researchAPI: {
    listHistoryJobs: vi.fn(),
    listHistoryDatasets: vi.fn(),
    getHistoryDataset: vi.fn(),
    createHistoryJob: vi.fn(),
    retryHistoryJob: vi.fn(),
    listResearchDatasets: vi.fn(),
    listResearchStrategies: vi.fn(),
    listResearchBacktests: vi.fn(),
    getResearchBacktest: vi.fn(),
    createResearchBacktest: vi.fn(),
    retryResearchBacktest: vi.fn(),
  },
}))

const responseLost = Object.assign(new Error('socket hang up after server accepted'), {
  code: 'NETWORK_ERROR',
})

function acceptedJob(request: { symbol: string; month: string }): HistoryJob {
  return {
    job_id: `job_${request.symbol}`,
    source: 'binance_vision',
    market: 'spot',
    symbol: request.symbol,
    interval: '1m',
    month: request.month,
    status: 'QUEUED',
    stage: 'QUEUED',
    dataset_id: null,
    feature_version: null,
    rows_processed: 0,
    bytes_downloaded: 0,
    error_code: null,
    error_reason: null,
    requested_by: 'tester',
    attempt: 1,
    created_at: '2026-11-29T00:00:00Z',
  }
}

function dataset(datasetId: string): ResearchDatasetSummary {
  return {
    dataset_id: datasetId,
    symbol: 'BTCUSDT',
    interval: '1m',
    month: '2026-09',
    venue: 'BINANCE',
    market_type: 'SPOT',
    base_asset: 'BTC',
    quote_asset: 'USDT',
    source: 'binance_vision',
    version: 'v1',
    bar_count: 43200,
    coverage_start_ms: 1788220800000,
    coverage_end_ms: 1790812740000,
    complete: true,
    history_dataset_id: `history_${datasetId}`,
    official_eligible: true,
    archive_sha256: 'a'.repeat(64),
    official_sha256: 'a'.repeat(64),
    source_url: 'https://example/a.zip',
    checksum_url: 'https://example/a.zip.CHECKSUM',
    provenance_hash: 'p'.repeat(64),
    conversion_version: 'binance_vision_1m_v1',
    published_at: '2026-10-01T00:00:00Z',
    created_at: '2026-10-01T00:00:00Z',
  }
}

const strategy: ResearchStrategySummary = {
  module_path: 'trader.strategies.ema_cross_btc',
  strategy_id: 'ema_cross_btc',
  name: 'EMA Cross BTC',
  version: '1.0.0',
  code_hash: 'd'.repeat(64),
  params: [],
}

function runFixture(runId: string, status: ResearchBacktestRun['status']): ResearchBacktestRun {
  return {
    run_id: runId,
    status,
    model: 'event_runtime',
    manifest: { dataset_ids: ['ds_A'] },
    result: null,
    error: null,
    created_at: '2026-11-29T00:00:00Z',
    updated_at: '2026-11-29T00:00:00Z',
  }
}

function renderHistoryPanel() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <HistoryDataPanel />
    </QueryClientProvider>,
  )
}

function LocationProbe() {
  const location = useLocation()
  return <output data-testid="research-location">{location.search}</output>
}

async function renderConsoleResearch(initialEntry: string) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  const router = createMemoryRouter(
    [
      {
        path: '/research',
        element: (
          <>
            <LocationProbe />
            <ConsoleResearch />
          </>
        ),
      },
    ],
    { initialEntries: [initialEntry] },
  )
  const view = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  await waitFor(() => {
    expect(screen.getByLabelText('Research dataset')).toBeDefined()
  })
  return view
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(researchAPI.listHistoryJobs).mockResolvedValue([])
  vi.mocked(researchAPI.listHistoryDatasets).mockResolvedValue([])
  vi.mocked(researchAPI.getHistoryDataset).mockResolvedValue({} as never)
  vi.mocked(researchAPI.createHistoryJob).mockResolvedValue(acceptedJob({ symbol: 'BTCUSDT', month: '2026-09' }))
  vi.mocked(researchAPI.retryHistoryJob).mockResolvedValue(acceptedJob({ symbol: 'BTCUSDT', month: '2026-09' }))
  vi.mocked(researchAPI.listResearchDatasets).mockResolvedValue([dataset('ds_A')])
  vi.mocked(researchAPI.listResearchStrategies).mockResolvedValue([strategy])
  vi.mocked(researchAPI.listResearchBacktests).mockResolvedValue([])
  vi.mocked(researchAPI.getResearchBacktest).mockResolvedValue(runFixture('run_created', 'QUEUED'))
  vi.mocked(researchAPI.createResearchBacktest).mockResolvedValue(runFixture('run_created', 'QUEUED'))
  vi.mocked(researchAPI.retryResearchBacktest).mockResolvedValue(runFixture('run_created', 'QUEUED'))
})

describe('DATA-PARENT-03：写结果未知不得误报失败或自动重复写', () => {
  it('采集任务已被后端受理但响应丢失：不显示确定失败、不自动重试、给查询恢复入口', async () => {
    const user = userEvent.setup()
    const serverJobs: HistoryJob[] = []
    vi.mocked(researchAPI.listHistoryJobs).mockImplementation(async () => [...serverJobs])
    vi.mocked(researchAPI.createHistoryJob).mockImplementation(async request => {
      serverJobs.push(acceptedJob(request))
      throw responseLost
    })

    renderHistoryPanel()
    await user.click(screen.getByLabelText('Select ETHUSDT')) // 只保留 BTCUSDT，隔离单写语义
    await user.click(screen.getByRole('button', { name: '下载' }))

    await waitFor(() => {
      expect(researchAPI.createHistoryJob).toHaveBeenCalledTimes(1)
    })
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: /下载|提交中/ })).not.toBeNull()
    })

    expect(researchAPI.createHistoryJob).toHaveBeenCalledTimes(1)
    expect(screen.queryByText(/创建任务失败|写入失败|提交失败/)).toBeNull()
    expect(screen.getByText(/结果未知|未确认|请先查询|查询任务/)).toBeDefined()
  })

  it('两币对部分受理后响应丢失：分别展示已确认/未知，不重新提交整批', async () => {
    const user = userEvent.setup()
    const serverJobs: HistoryJob[] = []
    vi.mocked(researchAPI.listHistoryJobs).mockImplementation(async () => [...serverJobs])
    vi.mocked(researchAPI.createHistoryJob).mockImplementation(async request => {
      const job = acceptedJob(request)
      serverJobs.push(job)
      if (request.symbol === 'ETHUSDT') throw responseLost
      return job
    })

    renderHistoryPanel()
    await user.click(screen.getByRole('button', { name: '下载' }))

    await waitFor(() => {
      expect(researchAPI.createHistoryJob).toHaveBeenCalledTimes(2)
    })
    expect(researchAPI.createHistoryJob).toHaveBeenCalledTimes(2)
    expect(screen.queryByText(/创建任务失败|写入失败|提交失败/)).toBeNull()
    expect(screen.getByText(/BTCUSDT.*已确认|已确认.*BTCUSDT/)).toBeDefined()
    expect(screen.getByText(/ETHUSDT.*未知|未知.*ETHUSDT/)).toBeDefined()
    expect(screen.getByText(/请先查询|查询任务/)).toBeDefined()
  })

  it('research submit 已被后端受理但响应丢失：不显示确定失败、不自动再提交、说明查询恢复', async () => {
    const user = userEvent.setup()
    const serverRuns: ResearchBacktestRun[] = []
    vi.mocked(researchAPI.listResearchBacktests).mockImplementation(async () => [...serverRuns])
    vi.mocked(researchAPI.createResearchBacktest).mockImplementation(async request => {
      const run = runFixture('run_created', 'QUEUED')
      serverRuns.push({ ...run, manifest: { ...request.manifest } })
      throw responseLost
    })

    await renderConsoleResearch('/research?dataset_id=ds_A')
    await waitFor(() => {
      expect(within(screen.getByLabelText('Installed strategy')).getAllByRole('option')).toHaveLength(2)
    })
    await user.selectOptions(screen.getByLabelText('Installed strategy'), strategy.module_path)
    await user.click(screen.getByRole('button', { name: '提交事件回测' }))

    await waitFor(() => {
      expect(researchAPI.createResearchBacktest).toHaveBeenCalledTimes(1)
    })
    expect(researchAPI.createResearchBacktest).toHaveBeenCalledTimes(1)
    expect(screen.queryByText(/提交失败|创建失败|写入失败/)).toBeNull()
    expect(screen.getAllByText(/结果未知|未确认|请先刷新|查询运行/).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: '刷新列表' })).toBeDefined()
  })

  it('research retry 已被后端受理但响应丢失：不显示确定失败、不自动再重试、说明查询恢复', async () => {
    const user = userEvent.setup()
    const failedRun = runFixture('run_failed', 'FAILED')
    let currentRun = failedRun
    vi.mocked(researchAPI.listResearchBacktests).mockImplementation(async () => [currentRun])
    vi.mocked(researchAPI.getResearchBacktest).mockImplementation(async () => currentRun)
    vi.mocked(researchAPI.retryResearchBacktest).mockImplementation(async () => {
      currentRun = runFixture('run_failed', 'QUEUED')
      throw responseLost
    })

    await renderConsoleResearch('/research?run_id=run_failed')
    const retryButton = await screen.findByRole('button', { name: '重试' })
    await user.click(retryButton)

    await waitFor(() => {
      expect(researchAPI.retryResearchBacktest).toHaveBeenCalledTimes(1)
    })
    expect(screen.queryByText(/重试失败|写入失败|提交失败/)).toBeNull()
    expect(researchAPI.retryResearchBacktest).toHaveBeenCalledTimes(1)
    expect(screen.getAllByText(/结果未知|未确认|请先刷新|查询运行/).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: '刷新列表' })).toBeDefined()
  })
})

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { ResearchData } from '@/pages/ResearchData'
import { researchAPI } from '@/api'
import type { ResearchDatasetSummary } from '@/types'

vi.mock('@/api', async importOriginal => {
  const actual = (await importOriginal()) as Record<string, unknown>
  return {
    ...actual,
    researchAPI: {
      listResearchDatasets: vi.fn(),
      listHistoryJobs: vi.fn(),
      listHistoryDatasets: vi.fn(),
      createHistoryJob: vi.fn(),
      retryHistoryJob: vi.fn(),
    },
  }
})

const dataset: ResearchDatasetSummary = {
  dataset_id: 'ds_catalog',
  symbol: 'BTCUSDT',
  interval: '1m',
  month: '2026-09',
  venue: 'BINANCE',
  market_type: 'SPOT',
  base_asset: 'BTC',
  quote_asset: 'USDT',
  source: 'binance_vision',
  version: 'binance_vision_1m_v1_aaaaaaaaaaaa',
  bar_count: 43200,
  coverage_start_ms: 1788220800000,
  coverage_end_ms: 1790812740000,
  complete: true,
  history_dataset_id: 'hds_1',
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

function LocationProbe() {
  const location = useLocation()
  return <div data-testid="location">{`${location.pathname}${location.search}`}</div>
}

function renderPage(entry = '/research/data') {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[entry]}>
        <ResearchData />
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('ResearchData page', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(researchAPI.listResearchDatasets).mockResolvedValue([dataset])
    vi.mocked(researchAPI.listHistoryJobs).mockResolvedValue([])
    vi.mocked(researchAPI.listHistoryDatasets).mockResolvedValue([])
  })

  it('shows the Research dataset catalog and reuses the archive import capability', async () => {
    renderPage()

    expect(await screen.findByText('Research 数据集目录')).toBeInTheDocument()
    expect(await screen.findByText('ds_catalog')).toBeInTheDocument()
    expect(screen.getByText('官方合格')).toBeInTheDocument()

    // 复用既有历史归档导入能力（下载 / 校验 / 发布）
    expect(screen.getByText('历史归档导入')).toBeInTheDocument()
    expect(await screen.findByText('暂无历史任务')).toBeInTheDocument()
    expect(await screen.findByText('暂无数据集')).toBeInTheDocument()
  })

  it('restores and selects a research dataset from a deep link', async () => {
    renderPage('/research/data?dataset_id=ds_catalog&run_id=bt_deep')

    expect(await screen.findByText('ds_catalog')).toBeInTheDocument()
    expect(screen.getByText(/已选择/)).toBeInTheDocument()
    expect(screen.getByTestId('location').textContent).toBe(
      '/research/data?dataset_id=ds_catalog&run_id=bt_deep',
    )

    const backtestLink = screen.getByRole('link', { name: /用该版本回测/ })
    expect(backtestLink.getAttribute('href')).toBe(
      '/research/backtests?dataset_id=ds_catalog&run_id=bt_deep',
    )
  })

  it('links a succeeded history job to its published research dataset', async () => {
    vi.mocked(researchAPI.listHistoryJobs).mockResolvedValue([
      {
        job_id: 'hjob_1',
        source: 'binance_vision',
        market: 'spot',
        symbol: 'BTCUSDT',
        interval: '1m',
        month: '2026-09',
        status: 'SUCCEEDED',
        stage: 'PUBLISHED',
        dataset_id: 'hds_1',
        research_dataset_id: 'ds_catalog',
        feature_version: null,
        rows_processed: 43200,
        bytes_downloaded: 0,
        error_code: null,
        error_reason: null,
        requested_by: 'owner',
        attempt: 1,
      },
    ])

    renderPage()

    expect(await screen.findByRole('link', { name: /查看已发布研究版本/ })).toHaveAttribute(
      'href',
      '/research/data?dataset_id=ds_catalog',
    )
  })
})

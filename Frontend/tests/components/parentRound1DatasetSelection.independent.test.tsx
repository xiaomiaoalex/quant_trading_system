/**
 * 父级 NOT_ACCEPTED / DATA-PARENT-02 独立复现。
 *
 * 真实 Router + ConsoleResearch + ResearchDatasetCatalog + ResearchBacktestForm；
 * 只在 HTTP 边界使用受控 fake。此文件描述期望行为，修复后作为永久回归，覆盖目录选择、下拉选择与提交 payload 单一来源。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  RouterProvider,
  createMemoryRouter,
  useLocation,
} from 'react-router-dom'
import { ConsoleResearch } from '@/pages/ConsoleResearch'
import { researchAPI } from '@/api'
import type {
  ResearchBacktestRun,
  ResearchDatasetSummary,
  ResearchStrategySummary,
} from '@/types'

vi.mock('@/api', () => ({
  researchAPI: {
    listResearchDatasets: vi.fn(),
    listResearchStrategies: vi.fn(),
    listResearchBacktests: vi.fn(),
    getResearchBacktest: vi.fn(),
    createResearchBacktest: vi.fn(),
    retryResearchBacktest: vi.fn(),
  },
}))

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
    version: 'binance_vision_1m_v1',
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

const createdRun: ResearchBacktestRun = {
  run_id: 'run_created',
  status: 'QUEUED',
  model: 'event_runtime',
  manifest: { dataset_ids: ['ds_A'] },
  result: null,
  error: null,
  created_at: null,
  updated_at: null,
}

function LocationProbe() {
  const location = useLocation()
  return <output data-testid="location-search">{location.search}</output>
}

async function renderResearch(initialEntry: string) {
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
  return { ...view, router }
}

async function waitForDatasetOptions() {
  await waitFor(() => {
    expect(within(screen.getByLabelText('Research dataset')).getAllByRole('option')).toHaveLength(3)
  })
}

function catalogRow(datasetId: string): HTMLElement {
  const matches = screen.getAllByText(datasetId, { exact: true })
  const row = matches.map(node => node.closest('tr')).find(Boolean)
  if (!row) throw new Error(`catalog row ${datasetId} not found`)
  return row as HTMLElement
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(researchAPI.listResearchDatasets).mockResolvedValue([dataset('ds_A'), dataset('ds_B')])
  vi.mocked(researchAPI.listResearchStrategies).mockResolvedValue([strategy])
  vi.mocked(researchAPI.listResearchBacktests).mockResolvedValue([])
  vi.mocked(researchAPI.getResearchBacktest).mockResolvedValue(createdRun)
  vi.mocked(researchAPI.createResearchBacktest).mockResolvedValue(createdRun)
  vi.mocked(researchAPI.retryResearchBacktest).mockResolvedValue(createdRun)
})

describe('DATA-PARENT-02：目录选择与表单选择必须只有一个来源', () => {
  it('A→B 目录选择后 URL 与高亮为 B，但表单仍提交 A（反例）', async () => {
    const user = userEvent.setup()
    const view = await renderResearch('/research?dataset_id=ds_A')
    await waitForDatasetOptions()
    expect(screen.getByLabelText('Research dataset')).toHaveValue('ds_A')

    await user.click(within(catalogRow('ds_B')).getByRole('button', { name: '选择该版本' }))

    expect(screen.getByTestId('location-search')).toHaveTextContent('dataset_id=ds_B')
    expect(catalogRow('ds_B')).toHaveClass('bg-cyan-950/20')
    // 反例断言：真实表单没有跟随目录选择。
    expect(screen.getByLabelText('Research dataset')).toHaveValue('ds_B')

    await user.selectOptions(screen.getByLabelText('Installed strategy'), strategy.module_path)
    await user.click(screen.getByRole('button', { name: '提交事件回测' }))
    await waitFor(() => {
      expect(researchAPI.createResearchBacktest).toHaveBeenCalledTimes(1)
    })
    const request = vi.mocked(researchAPI.createResearchBacktest).mock.calls[0]?.[0]
    expect(request?.manifest.dataset_ids).toEqual(['ds_B'])
    view.unmount()
  })

  it('下拉选择 B 不更新 URL，刷新后回到 A（反例）', async () => {
    const user = userEvent.setup()
    const first = await renderResearch('/research?dataset_id=ds_A')
    await waitForDatasetOptions()
    expect(screen.getByLabelText('Research dataset')).toHaveValue('ds_A')

    await user.selectOptions(screen.getByLabelText('Research dataset'), 'ds_B')
    expect(screen.getByLabelText('Research dataset')).toHaveValue('ds_B')
    // 反例断言：表单下拉没有回写 Router 查询参数。
    expect(screen.getByTestId('location-search')).toHaveTextContent('dataset_id=ds_B')

    const urlAfterRefresh = screen.getByTestId('location-search').textContent ?? ''
    first.unmount()
    const second = await renderResearch(`/research${urlAfterRefresh}`)
    await waitForDatasetOptions()
    expect(screen.getByLabelText('Research dataset')).toHaveValue('ds_B')
    second.unmount()
  })

  it('目录 B 后实际 create 请求的 dataset_ids 应与用户选择一致（反例）', async () => {
    const user = userEvent.setup()
    const view = await renderResearch('/research?dataset_id=ds_A')
    await waitForDatasetOptions()

    await user.click(within(catalogRow('ds_B')).getByRole('button', { name: '选择该版本' }))
    await act(async () => {
      await Promise.resolve()
    })
    await user.selectOptions(screen.getByLabelText('Installed strategy'), strategy.module_path)
    await user.click(screen.getByRole('button', { name: '提交事件回测' }))
    await waitFor(() => {
      expect(researchAPI.createResearchBacktest).toHaveBeenCalledTimes(1)
    })

    const request = vi.mocked(researchAPI.createResearchBacktest).mock.calls[0]?.[0]
    expect(request?.manifest.dataset_ids).toEqual(['ds_B'])
    view.unmount()
  })
})

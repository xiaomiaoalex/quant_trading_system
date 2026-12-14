/**
 * 第四阶段 CLOSE-03 独立测试：六域运维详情与真实入口关联。
 *
 * 期望值来源：work-order §3、CLOSE-03、RFC §1/§2（来源/时间/错误状态分离，
 * 无占位成功或零值伪事实）。hook/HTTP 用受控 mock，被测页面不改。
 */
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ConsoleOverview } from '@/pages/ConsoleOverview'
import { ConsoleTrading } from '@/pages/ConsoleTrading'
import { ConsoleRisk } from '@/pages/ConsoleRisk'
import { ConsoleData } from '@/pages/ConsoleData'
import { useConsoleFoundation } from '@/hooks/useConsoleFoundation'
import { useResearchDatasets } from '@/hooks/useResearchBacktests'
import { apiGet } from '@/api/client'
import { reconcileAPI } from '@/api/reconcile'
import type * as ClientModule from '@/api/client'
import type { ConsoleRuntimeFacts } from '@/contracts/consoleFoundation'
import type { AccountRiskView } from '@/types'
import type { ResearchDatasetSummary } from '@/types'
import type { ReconcileReport } from '@/types/reconcile'

vi.mock('@/hooks/useConsoleFoundation', () => ({
  consoleFoundationKeys: {
    all: ['console-foundation'],
    risk: (accountId: string | null) => ['console-foundation', 'risk', accountId],
    reconcile: (accountId: string | null) => ['console-foundation', 'reconcile', accountId],
  },
  useConsoleFoundation: vi.fn(),
}))

vi.mock('@/hooks/useResearchBacktests', () => ({
  useResearchDatasets: vi.fn(),
}))

vi.mock('@/hooks', () => ({
  useHistoryJobs: () => ({
    data: [
      {
        job_id: 'job_deep',
        symbol: 'BTCUSDT',
        month: '2026-09',
        status: 'SUCCEEDED',
        stage: 'published',
        dataset_id: 'hds_1',
        feature_version: 'v1',
        research_dataset_id: 'ds_deep',
        rows_processed: 43200,
        bytes_downloaded: 1024,
        error_code: null,
        error_reason: null,
        requested_by: 'dev',
        attempt: 1,
        created_at: '2026-10-01T00:00:00Z',
        started_at: null,
        finished_at: null,
        updated_at: null,
      },
    ],
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
    isFetching: false,
  }),
  useHistoryDatasets: () => ({
    data: [],
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
  useCreateHistoryJob: () => ({ create: vi.fn(), isPending: false }),
  useRetryHistoryJob: () => ({ retry: vi.fn(), isPending: false }),
}))

vi.mock('@/hooks/useTradingCommands', () => ({
  tradingCommandKeys: { all: ['trading-commands'] },
  useTradingCommands: () => ({
    data: { items: [], total: 0, limit: 50, offset: 0, has_more: false },
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
  useTradingCommand: () => ({
    data: null,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
  useSubmitTradingControl: () => ({ submit: vi.fn(), isPending: false }),
}))

vi.mock('@/api/client', async importOriginal => {
  const actual = await importOriginal<typeof ClientModule>()
  const apiGetMock = vi.fn()
  const apiGetValidated = (async (
    url: string,
    schema: {
      safeParse: (
        value: unknown,
      ) => { success: boolean; data?: unknown; error?: { errors: Array<{ message: string }> } }
    },
    config?: unknown,
  ): Promise<unknown> => {
    const raw = await apiGetMock(url, config)
    const parsed = schema.safeParse(raw)
    if (!parsed.success) {
      throw new Error(
        `Contract validation failed for ${url}: ${
          parsed.error?.errors.map(item => item.message).join(', ') ?? 'unknown'
        }`,
      )
    }
    return parsed.data
  }) as unknown as typeof actual.apiGetValidated
  return { ...actual, apiGet: apiGetMock, apiGetValidated }
})

vi.mock('@/api/reconcile', () => ({
  reconcileAPI: { getReport: vi.fn() },
}))

const mockedUseConsoleFoundation = vi.mocked(useConsoleFoundation)
const mockedUseResearchDatasets = vi.mocked(useResearchDatasets)
const mockedApiGet = vi.mocked(apiGet)
const mockedGetReport = vi.mocked(reconcileAPI.getReport)

function factsFor(): ConsoleRuntimeFacts {
  return {
    status: 'current',
    deployment_role: 'PREVIEW',
    execution_environment: 'UNKNOWN',
    account_id: 'acct-1',
    checked_at: '2026-12-10T01:59:50Z',
    release: { release_id: 'rel-9', commit: 'abc123', image_digest: 'sha256:deadbeef' },
    execution: {
      published: true,
      owner: 'exec-owner',
      lease_token: 'lease-77',
      observed_at: new Date().toISOString(),
      config: { strategy_config_sha256: 'a'.repeat(64), risk_policy_sha256: 'b'.repeat(64) },
      strategy: null,
    },
    control_admission: {
      policy_source: 'CONTROL_LOCAL_CONFIG',
      policy_sha256: null,
      observed_at: null,
    },
  }
}

function foundation(overrides: Partial<ReturnType<typeof useConsoleFoundation>> = {}) {
  return {
    facts: factsFor(),
    health: {
      status: 'ok' as const,
      ready: true,
      reasons: [],
      account_id: 'acct-1',
      release: {
        release_id: 'rel-9',
        commit: 'abc123',
        image_digest: 'sha256:deadbeef',
        environment: 'preview',
      },
    },
    isLoading: false,
    factsError: null,
    healthError: null,
    factsUpdatedAt: Date.now(),
    healthUpdatedAt: Date.now(),
    refetch: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  }
}

function riskView(): AccountRiskView {
  return {
    account_id: 'acct-1',
    status: 'READY',
    account_version: 1,
    generation: 1,
    checked_at_ms: 1_700_000_000_000,
    reasons: [],
    assets: { USDT: { total: '10', external_locked: '0', held: '0', available: '10' } },
    positions: {},
    valuation_complete: true,
  }
}

const emptyReport = {
  timestamp: '2026-12-10T00:00:00Z',
  total_orders_checked: 0,
  drifts: [],
  ghost_count: 0,
  phantom_count: 0,
  diverged_count: 0,
  within_grace_period_count: 0,
} satisfies ReconcileReport

function dataset(): ResearchDatasetSummary {
  return {
    dataset_id: 'ds_deep',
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
}

function renderPage(ui: ReactElement, entry = '/') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[entry]}>{ui}</MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('运行总览：发布身份、Execution 租约与观察新鲜度', () => {
  beforeEach(() => {
    mockedUseConsoleFoundation.mockReset()
    mockedUseConsoleFoundation.mockReturnValue(foundation())
  })

  it('显示真实 release 身份与当前有效的观察', () => {
    renderPage(<ConsoleOverview />)
    expect(screen.getByText('运维详情')).toBeDefined()
    expect(screen.getAllByText('rel-9').length).toBeGreaterThan(0)
    expect(screen.getAllByText('sha256:deadbeef').length).toBeGreaterThan(0)
    expect(screen.getAllByText('exec-owner').length).toBeGreaterThan(0)
    expect(screen.getAllByText('lease-77').length).toBeGreaterThan(0)
    expect(screen.getByText('是（通过租约与新鲜度门禁）')).toBeDefined()
  })

  it('观察过期时不标为当前有效', () => {
    const stale = factsFor()
    stale.execution.observed_at = new Date(Date.now() - 60_000).toISOString()
    mockedUseConsoleFoundation.mockReturnValue(foundation({ facts: stale }))
    renderPage(<ConsoleOverview />)
    expect(screen.getByText('否/不可确认')).toBeDefined()
    expect(screen.getAllByText(/不能标为当前有效配置/).length).toBeGreaterThan(0)
  })
})

describe('交易与资产：对账与命令事实入口', () => {
  beforeEach(() => {
    mockedUseConsoleFoundation.mockReset()
    mockedUseConsoleFoundation.mockReturnValue(foundation())
    mockedApiGet.mockReset().mockResolvedValue(riskView())
    mockedGetReport.mockReset().mockResolvedValue(emptyReport)
  })

  it('提供订单、对账与命令事实的真实入口', () => {
    renderPage(<ConsoleTrading />)
    expect(screen.getByRole('link', { name: '订单与撤单详情' }).getAttribute('href')).toBe('/orders')
    expect(screen.getByRole('link', { name: '对账报告与差异' }).getAttribute('href')).toBe(
      '/reconcile',
    )
    expect(
      screen.getByRole('link', { name: '交易命令事实（风险控制页）' }).getAttribute('href'),
    ).toBe('/risk')
  })
})

describe('风险控制：加密风险详情入口', () => {
  beforeEach(() => {
    mockedUseConsoleFoundation.mockReset()
    mockedUseConsoleFoundation.mockReturnValue(foundation())
    mockedApiGet.mockReset().mockResolvedValue(riskView())
  })

  it('链接到真实挂载的加密风险运维页', () => {
    renderPage(<ConsoleRisk />)
    expect(
      screen.getByRole('link', { name: '加密风险预算与审计详情' }).getAttribute('href'),
    ).toBe('/crypto-risk')
  })
})

describe('数据管理：dataset_id / job_id 深链接身份', () => {
  beforeEach(() => {
    mockedUseResearchDatasets.mockReset()
    mockedUseResearchDatasets.mockReturnValue({
      data: [dataset()],
      isLoading: false,
      isError: false,
      error: null,
      refetch: vi.fn(),
      isFetching: false,
      dataUpdatedAt: Date.now(),
    } as never)
  })

  it('从 URL 恢复数据集选择并定位历史任务', () => {
    renderPage(<ConsoleData />, '/data?dataset_id=ds_deep&job_id=job_deep')
    expect(screen.getAllByText('ds_deep').length).toBeGreaterThan(0)
    expect(screen.getByText(/已定位深链接任务/)).toBeDefined()
    expect(screen.getByRole('link', { name: '用所选数据集去回测' }).getAttribute('href')).toBe(
      '/research?dataset_id=ds_deep',
    )
  })

  it('未找到的 job_id 明示不在最近任务中，不静默忽略', () => {
    renderPage(<ConsoleData />, '/data?job_id=job_missing')
    expect(screen.getByText(/不在最近 100 条任务中/)).toBeDefined()
  })
})

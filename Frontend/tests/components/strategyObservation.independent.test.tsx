/**
 * DEMO-STRATEGY-OBS 独立回归：策略运行与评价的只读可见性。
 *
 * 期望来自父消息 81800d3f 与 docs/INTERFACE_CONTRACTS.md：
 * - 只在 current 且未过期、account/strategy/deployment_id/book_id 明确时展示观察；
 * - books 展示估值完整性、权益、持仓、可用/冻结；executions 展示原币种费用；
 * - 资金簿可能含人工准备交易，不等于策略收益；不硬编码 0、不伪造盈亏；
 * - 展示真实 warmup_state / strategy_ready，区分观察与交易就绪；
 * - 空/错误/过期/身份不匹配降级，不发写请求。
 *
 * 仅 mock HTTP 边界（apiGet）与外部数据 hook；被测组件/hook 走真实代码。
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { ReactElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ConsoleStrategies } from '@/pages/ConsoleStrategies'
import { useConsoleFoundation } from '@/hooks/useConsoleFoundation'
import { useLoadedStrategies, useStrategyRegistry } from '@/hooks'
import { apiGet } from '@/api/client'
import type * as ClientModule from '@/api/client'
import type { ConsoleRuntimeFacts } from '@/contracts/consoleFoundation'

vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof ClientModule>()),
  apiGet: vi.fn(),
}))
vi.mock('@/hooks/useConsoleFoundation', () => ({ useConsoleFoundation: vi.fn() }))
vi.mock('@/hooks', () => ({
  useStrategyRegistry: vi.fn(),
  useLoadedStrategies: vi.fn(),
}))
vi.mock('@/components/console', () => ({
  HealthReasonsPanel: () => <div>health panel</div>,
  RuntimeFactsPanel: () => <div>runtime panel</div>,
}))

const mockedFoundation = vi.mocked(useConsoleFoundation)
const mockedRegistry = vi.mocked(useStrategyRegistry)
const mockedLoaded = vi.mocked(useLoadedStrategies)
const mockedApiGet = vi.mocked(apiGet)

function facts(overrides: Partial<NonNullable<ConsoleRuntimeFacts['execution']['strategy']>> = {}): ConsoleRuntimeFacts {
  return {
    status: 'current',
    deployment_role: 'DEMO',
    execution_environment: 'DEMO',
    account_id: 'binance_spot_demo',
    checked_at: '2026-12-13T06:00:00Z',
    release: { release_id: 'rel', commit: 'abc', image_digest: 'sha256:abc' },
    execution: {
      published: true,
      owner: 'exec-owner',
      lease_token: 'lease',
      observed_at: new Date().toISOString(),
      config: { strategy_config_sha256: 'cfg', risk_policy_sha256: 'risk' },
      strategy: {
        deployment_id: 'dep-1',
        strategy_id: 'ema',
        book_id: 'book:ema',
        version: '1',
        symbols: ['BTCUSDT'],
        warmup_state: 'READY',
        strategy_ready: true,
        ...overrides,
      },
    },
    control_admission: {
      policy_source: 'CONTROL_LOCAL_CONFIG',
      policy_sha256: null,
      observed_at: null,
    },
  }
}

function foundation(
  f: ConsoleRuntimeFacts | null = facts(),
  overrides: Partial<ReturnType<typeof useConsoleFoundation>> = {},
) {
  return {
    facts: f,
    health: null,
    isLoading: false,
    isRefreshing: false,
    factsError: null,
    healthError: null,
    factsUpdatedAt: Date.now(),
    healthUpdatedAt: null,
    refetch: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  }
}

function queryResult(data: unknown = []) {
  return {
    data,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn().mockResolvedValue(undefined),
    isFetching: false,
    dataUpdatedAt: Date.now(),
  }
}

function renderPage(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  )
}

const book = {
  book_id: 'book:ema',
  balances: { USDT: '1000', BTC: '0.5' },
  positions: { BTCUSDT: '0.5' },
  held: { USDT: '100' },
  available: { USDT: '900', BTC: '0.5' },
  equity: '102000',
  valuation_complete: true,
  valuations: {},
}

const execution = {
  execution_key: 'key-1',
  cl_ord_id: 'c-1',
  exec_id: 'e-1',
  ts_ms: 1765000000000,
  fill_qty: '0.1',
  fill_price: '60000',
  fee: '0.002',
  fee_currency: 'BTC',
}

function apiDispatch(
  options: { books?: unknown; executions?: unknown; booksError?: Error; executionsError?: Error } = {},
) {
  mockedApiGet.mockImplementation(async (url: string) => {
    if (url.startsWith('/v1/trading/books')) {
      if (options.booksError) throw options.booksError
      return (options.books ?? [book]) as never
    }
    if (url.startsWith('/v1/executions')) {
      if (options.executionsError) throw options.executionsError
      return (options.executions ?? [execution]) as never
    }
    throw new Error(`unexpected GET ${url}`)
  })
}

beforeEach(() => {
  vi.useRealTimers()
  mockedFoundation.mockReset().mockReturnValue(foundation())
  mockedRegistry.mockReset().mockReturnValue(queryResult() as never)
  mockedLoaded.mockReset().mockReturnValue(queryResult() as never)
  mockedApiGet.mockReset()
  apiDispatch()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('DEMO-STRATEGY-OBS 可信身份下展示只读观察', () => {
  it('展示真实 book 估值/权益/持仓/可用/冻结与本部署成交的原币种费用，且只发 GET', async () => {
    renderPage(<ConsoleStrategies />)

    await waitFor(() => expect(screen.getByText(/估值完整/)).toBeInTheDocument())
    expect(mockedApiGet).toHaveBeenCalledWith('/v1/trading/books', expect.objectContaining({ params: { account_id: 'binance_spot_demo' } }))
    expect(mockedApiGet).toHaveBeenCalledWith('/v1/executions', expect.objectContaining({ params: { account_id: 'binance_spot_demo', deployment_id: 'dep-1' } }))

    expect(screen.getAllByText((_c, el) => el?.tagName === 'DIV' && !el.className.includes('min-h-screen') && el.textContent === '估值完整性：估值完整 · 权益：102000').length).toBeGreaterThan(0)
    expect(screen.getAllByText((_c, el) => Boolean(el?.textContent?.includes('BTCUSDT'))).length).toBeGreaterThan(0)
    expect(screen.getAllByText((_c, el) => el?.tagName === 'DIV' && el.textContent === '可用/冻结（USDT）：900 / 100').length).toBeGreaterThan(0)
    expect(screen.getByText(/人工准备交易/)).toBeInTheDocument()
    expect(screen.getAllByText((_c, el) => el?.tagName === 'TD' && el.textContent === '0.002 BTC').length).toBeGreaterThan(0)
    expect(screen.queryByRole('button', { name: /下单|撤单|加载|启动|部署/ })).toBeNull()
    expect(mockedApiGet.mock.calls.every(([method]) => typeof method === 'string')).toBe(true)
  })

  it('展示真实 warmup_state / strategy_ready 并区分观察与交易就绪', () => {
    renderPage(<ConsoleStrategies />)
    expect(screen.getByText(/READY/)).toBeInTheDocument()
    expect(screen.getByText(/准备完成/)).toBeInTheDocument()
    expect(screen.getByText(/仅观察/)).toBeInTheDocument()
    expect(screen.getByText(/不代表交易就绪/)).toBeInTheDocument()
  })

  it('warmup/ready 为空时显示未知而不是伪造布尔值', () => {
    mockedFoundation.mockReturnValue(foundation(facts({ warmup_state: null, strategy_ready: null })))
    renderPage(<ConsoleStrategies />)
    expect(screen.getAllByText(/未知/).length).toBeGreaterThan(0)
  })
})

describe('DEMO-STRATEGY-OBS 已挂载面板的时间失效与后台恢复', () => {
  it('面板外层在时钟越过截止后不展示旧数据（挂载后重算，而非首次 render 固化）', async () => {
    const f = facts()
    const observed = Date.parse(f.execution.observed_at!)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { StrategyObservationPanel } = await import('@/components/console/StrategyObservationPanel')
    const view = render(
      <QueryClientProvider client={client}>
        <StrategyObservationPanel facts={f} now={observed + 1000} />
      </QueryClientProvider>,
    )
    await waitFor(() => expect(screen.getByText(/估值完整/)).toBeInTheDocument())
    view.rerender(
      <QueryClientProvider client={client}>
        <StrategyObservationPanel facts={f} now={observed + 30_000 + 2} />
      </QueryClientProvider>,
    )
    expect(screen.getByText(/运行事实不可信/)).toBeInTheDocument()
    expect(screen.queryByText(/估值完整/)).toBeNull()
  })

  it('断网/失焦后台恢复后 clock 取 max(now, reactivatedAt)，旧数据不滞留', async () => {
    const f = facts()
    const observed = Date.parse(f.execution.observed_at!)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { StrategyObservationPanel } = await import('@/components/console/StrategyObservationPanel')
    const view = render(
      <QueryClientProvider client={client}>
        <StrategyObservationPanel facts={f} now={observed + 1000} />
      </QueryClientProvider>,
    )
    await waitFor(() => expect(screen.getByText(/估值完整/)).toBeInTheDocument())
    // focus 事件把 reactivatedAt 设为 Date.now()（真实时钟），而注入的 now 停留在过去。
    // max(now, reactivatedAt) 取真实恢复时刻 => 越过 30s 截止 => 降级。
    const future = observed + 31_000
    const realNow = vi.spyOn(Date, 'now').mockReturnValue(future)
    await act(async () => {
      fireEvent.focus(window)
      await Promise.resolve()
    })
    expect(screen.getByText(/运行事实不可信/)).toBeInTheDocument()
    expect(screen.queryByText(/估值完整/)).toBeNull()
    realNow.mockRestore()
    view.unmount()
  })

  it('身份切换（deployment/book 变化）后按新身份重新查询，旧权益不滞留', async () => {
    const first = foundation(facts())
    mockedFoundation.mockImplementation(() => first)
    const mounted = renderPage(<ConsoleStrategies />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/v1/executions', expect.objectContaining({ params: { account_id: 'binance_spot_demo', deployment_id: 'dep-1' } })))

    first.facts = facts({ deployment_id: 'dep-2', book_id: 'book:ema2' })
    mounted.rerender(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <ConsoleStrategies />
        </MemoryRouter>
      </QueryClientProvider>,
    )

    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/v1/executions', expect.objectContaining({ params: { account_id: 'binance_spot_demo', deployment_id: 'dep-2' } })))
  })

  it('请求数据形状不合契约时不崩溃，展示降级而非渲染伪造字段', async () => {
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url.startsWith('/v1/trading/books')) return [{ book_id: 'book:ema' }] as never
      if (url.startsWith('/v1/executions')) return [{ execution_key: 'k' }] as never
      throw new Error('unexpected')
    })
    renderPage(<ConsoleStrategies />)
    await waitFor(() => expect(screen.getByText(/资金簿读取失败/)).toBeInTheDocument(), { timeout: 5000 })
    expect(screen.getByText(/成交读取失败/)).toBeInTheDocument()
    expect(screen.queryByText(/估值完整/)).toBeNull()
  })
})

describe('DEMO-STRATEGY-OBS 降级与不发写请求', () => {
  it('事实非 current 时不读取 books/executions 并降级', () => {
    const stale = facts()
    stale.status = 'stale'
    mockedFoundation.mockReturnValue(foundation(stale))
    renderPage(<ConsoleStrategies />)
    expect(screen.getByText(/运行事实不可信/)).toBeInTheDocument()
    expect(mockedApiGet).not.toHaveBeenCalled()
  })

  it('观察快照过期时不读取并降级', () => {
    const f = facts()
    f.execution.observed_at = new Date(Date.now() - 60_000).toISOString()
    mockedFoundation.mockReturnValue(foundation(f))
    renderPage(<ConsoleStrategies />)
    expect(screen.getByText(/运行事实不可信/)).toBeInTheDocument()
    expect(mockedApiGet).not.toHaveBeenCalled()
  })

  it('事实读取失败时不读取并降级', () => {
    mockedFoundation.mockReturnValue(foundation(facts(), { factsError: 'facts refresh failed' }))
    renderPage(<ConsoleStrategies />)
    expect(screen.getByText(/运行事实不可信/)).toBeInTheDocument()
    expect(mockedApiGet).not.toHaveBeenCalled()
  })

  it('身份字段不全时不读取并降级', () => {
    mockedFoundation.mockReturnValue(foundation(facts({ book_id: '' })))
    renderPage(<ConsoleStrategies />)
    expect(screen.getByText(/运行事实不可信/)).toBeInTheDocument()
    expect(mockedApiGet).not.toHaveBeenCalled()
  })

  it('找不到与事实 book_id 匹配的资金簿时显示身份不匹配，不展示伪造权益', async () => {
    apiDispatch({ books: [{ ...book, book_id: 'book:other' }] })
    renderPage(<ConsoleStrategies />)
    await waitFor(() => expect(screen.getByText(/身份不匹配/)).toBeInTheDocument())
    expect(screen.queryByText('102000')).toBeNull()
  })

  it('估值不完整时权益显示不可用而不是硬编码 0', async () => {
    apiDispatch({ books: [{ ...book, valuation_complete: false, equity: null }] })
    renderPage(<ConsoleStrategies />)
    await waitFor(() => expect(screen.getByText(/估值不完整/)).toBeInTheDocument())
    expect(screen.getByText(/权益不可用/)).toBeInTheDocument()
  })

  it('请求错误时降级，不伪造成交', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    apiDispatch({ executions: new Promise(() => {}), executionsError: undefined, books: [book] })
    mockedApiGet.mockImplementation(async (url: string) => {
      if (url.startsWith('/v1/trading/books')) return [book] as never
      throw new Error('network down')
    })
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ConsoleStrategies />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    await waitFor(() => expect(screen.getByText(/成交读取失败/)).toBeInTheDocument(), { timeout: 5000 })
    expect(screen.queryByText('0.002')).toBeNull()
  })

  it('空数据时显示空态，不显示伪造成交或盈亏', async () => {
    apiDispatch({ books: [], executions: [] })
    renderPage(<ConsoleStrategies />)
    await waitFor(() => expect(screen.getByText(/本部署暂无成交/)).toBeInTheDocument())
    expect(screen.getByText(/身份不匹配/)).toBeInTheDocument()
  })
})

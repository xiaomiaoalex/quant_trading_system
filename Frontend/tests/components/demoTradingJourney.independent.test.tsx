/**
 * DEMO-TRADING-JOURNEY 独立回归：Demo 交易旅程的前端最小闭环。
 *
 * 期望来自父消息 41c18bc1、Frontend/AGENTS.md 与 F-ORDERS-01 复核：
 * - 账户只能来自运行时事实或明确的历史来源，不得写死 binance_spot。
 * - 只读历史可使用有明确来源的账户；写入必须满足当前、新鲜、无错误、无冲突快照。
 * - 确认期间账户变化必须阻止撤单；NEW_RISK_BLOCKED 不阻止同账户安全撤单。
 * - 策略到回测、交易/风控观察入口必须真实可导航。
 */
import { render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import userEvent from '@testing-library/user-event'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { Orders } from '@/pages/Orders'
import { ConsoleStrategies } from '@/pages/ConsoleStrategies'
import { useConsoleFoundation } from '@/hooks/useConsoleFoundation'
import { useCancelOrder, useCommandStatus, useOrders, useTradingRisk } from '@/hooks/useTrading'
import { useLoadedStrategies, useStrategyRegistry } from '@/hooks'
import type { ConsoleRuntimeFacts } from '@/contracts/consoleFoundation'

vi.mock('@/hooks/useConsoleFoundation', () => ({
  useConsoleFoundation: vi.fn(),
}))

vi.mock('@/hooks/useTrading', () => ({
  useOrders: vi.fn(),
  useTradingRisk: vi.fn(),
  useCancelOrder: vi.fn(),
  useCommandStatus: vi.fn(),
}))

vi.mock('@/hooks', () => ({
  useStrategyRegistry: vi.fn(),
  useLoadedStrategies: vi.fn(),
}))

vi.mock('@/components/console', () => ({
  HealthReasonsPanel: () => <div>health panel</div>,
  RuntimeFactsPanel: () => <div>runtime panel</div>,
}))

const mockedFoundation = vi.mocked(useConsoleFoundation)
const mockedOrders = vi.mocked(useOrders)
const mockedRisk = vi.mocked(useTradingRisk)
const mockedCancel = vi.mocked(useCancelOrder)
const mockedCommand = vi.mocked(useCommandStatus)
const mockedRegistry = vi.mocked(useStrategyRegistry)
const mockedLoaded = vi.mocked(useLoadedStrategies)
const cancelMutate = vi.fn()

function facts(accountId: string | null, deploymentRole: ConsoleRuntimeFacts['deployment_role'] = 'DEMO'): ConsoleRuntimeFacts {
  return {
    status: 'current',
    deployment_role: deploymentRole,
    execution_environment: 'DEMO',
    account_id: accountId,
    checked_at: '2026-12-12T14:00:00Z',
    release: { release_id: 'rel', commit: 'abc', image_digest: 'sha256:abc' },
    execution: {
      published: true,
      owner: 'exec-owner',
      lease_token: 'lease',
      observed_at: new Date().toISOString(),
      config: { strategy_config_sha256: null, risk_policy_sha256: null },
      strategy: null,
    },
    control_admission: {
      policy_source: 'CONTROL_LOCAL_CONFIG',
      policy_sha256: null,
      observed_at: null,
    },
  }
}

function foundation(accountId: string | null, overrides: Partial<ReturnType<typeof useConsoleFoundation>> = {}) {
  return {
    facts: facts(accountId),
    health: {
      status: 'ok' as const,
      ready: true,
      reasons: [],
      account_id: accountId ?? undefined,
      release: { release_id: 'rel', commit: 'abc', image_digest: 'sha256:abc', environment: 'demo' },
    },
    isLoading: false,
    isRefreshing: false,
    factsError: null,
    healthError: null,
    factsUpdatedAt: Date.now(),
    healthUpdatedAt: Date.now(),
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

const activeOrder = {
  cl_ord_id: 'ord-1',
  symbol: 'BTCUSDT',
  side: 'BUY',
  qty: '1',
  booked_qty: '0',
  remaining_qty: '1',
  status: 'OPEN',
}

function renderPage(ui: ReactElement, entry = '/') {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      {ui}
    </MemoryRouter>,
  )
}

async function requestCancel() {
  await userEvent.click(screen.getByRole('button', { name: 'Request cancel' }))
}

async function confirmCancel() {
  const dialog = screen.getByRole('dialog')
  await userEvent.click(within(dialog).getByRole('button', { name: 'Request cancel' }))
}

beforeEach(() => {
  cancelMutate.mockReset().mockResolvedValue(undefined)
  mockedFoundation.mockReset()
  mockedOrders.mockReset()
  mockedRisk.mockReset()
  mockedCancel.mockReset()
  mockedCommand.mockReset()
  mockedRegistry.mockReset()
  mockedLoaded.mockReset()
  mockedFoundation.mockReturnValue(foundation('binance_spot_demo'))
  mockedOrders.mockReturnValue(queryResult([activeOrder]) as never)
  mockedRisk.mockReturnValue(queryResult() as never)
  mockedCancel.mockReturnValue({ mutateAsync: cancelMutate, isPending: false, isError: false, error: null } as never)
  mockedCommand.mockReturnValue(queryResult(null) as never)
  mockedRegistry.mockReturnValue(queryResult() as never)
  mockedLoaded.mockReturnValue(queryResult() as never)
})

describe('Orders 账户来源与导航', () => {
  it('无深链账户时使用运行时事实账户查询订单', () => {
    renderPage(<Orders />)
    expect(mockedOrders).toHaveBeenCalledWith('binance_spot_demo')
    expect(mockedRisk).toHaveBeenCalledWith('binance_spot_demo')
  })

  it('Demo 深链账户一致时使用该账户并保留导航', () => {
    renderPage(<Orders />, '/orders?account_id=binance_spot_demo')
    expect(mockedOrders).toHaveBeenCalledWith('binance_spot_demo')
    expect(screen.getByRole('link', { name: '返回交易与资产' }).getAttribute('href')).toBe('/trading')
  })

  it('无可用账户时阻断撤单，刷新仍可用', () => {
    mockedFoundation.mockReturnValue(foundation(null, { facts: facts(null), health: null }))
    mockedOrders.mockReturnValue(queryResult([activeOrder]) as never)
    renderPage(<Orders />, '/orders?account_id=binance_spot')
    expect(screen.getByRole('alert')).toHaveTextContent(/账户/)
    expect(mockedOrders).toHaveBeenCalledWith('binance_spot')
    expect(screen.getByRole('button', { name: 'Refresh' })).not.toBeDisabled()
    expect(screen.getByRole('button', { name: 'Request cancel' })).toBeDisabled()
  })

  it('深链接账户与运行时账户不一致时只读查询深链来源但禁止撤单', () => {
    mockedFoundation.mockReturnValue(foundation('binance_spot_demo'))
    mockedOrders.mockReturnValue(queryResult([activeOrder]) as never)
    renderPage(<Orders />, '/orders?account_id=binance_spot')
    expect(screen.getByRole('alert')).toHaveTextContent(/不一致/)
    expect(mockedOrders).toHaveBeenCalledWith('binance_spot_demo')
    expect(screen.getByRole('button', { name: 'Request cancel' })).toBeDisabled()
  })
})

describe('F-ORDERS-01 写入账户快照', () => {
  it('事实过期时保留只读历史与刷新入口，但禁止撤单', () => {
    const stale = facts('binance_spot_demo')
    stale.status = 'stale'
    mockedFoundation.mockReturnValue(foundation('binance_spot_demo', {
      facts: stale,
      factsUpdatedAt: Date.now() - 60_000,
    }))
    renderPage(<Orders />)
    expect(mockedOrders).toHaveBeenCalledWith('binance_spot_demo')
    expect(screen.getByRole('button', { name: 'Refresh' })).not.toBeDisabled()
    expect(screen.getByRole('alert')).toHaveTextContent(/stale/)
    expect(screen.getByRole('button', { name: 'Request cancel' })).toBeDisabled()
  })

  it('事实读取失败但有缓存账户时展示缓存错误并禁止撤单', () => {
    mockedFoundation.mockReturnValue(foundation('binance_spot_demo', {
      factsError: 'facts refresh failed',
    }))
    mockedOrders.mockReturnValue(queryResult([activeOrder]) as never)
    renderPage(<Orders />)
    expect(mockedOrders).toHaveBeenCalledWith('binance_spot_demo')
    expect(screen.getByRole('alert')).toHaveTextContent(/刷新失败/)
    expect(screen.getByRole('button', { name: 'Refresh' })).not.toBeDisabled()
    expect(screen.getByRole('button', { name: 'Request cancel' })).toBeDisabled()
  })

  it('health 与 facts 账户冲突时只读查询 facts 账户但禁止撤单', () => {
    const base = foundation('binance_spot_demo')
    base.health = {
      ...base.health!,
      account_id: 'binance_spot',
    }
    mockedFoundation.mockReturnValue(base)
    mockedOrders.mockReturnValue(queryResult([activeOrder]) as never)
    renderPage(<Orders />)
    expect(mockedOrders).toHaveBeenCalledWith('binance_spot_demo')
    expect(screen.getByRole('alert')).toHaveTextContent(/不一致/)
    expect(screen.getByRole('button', { name: 'Request cancel' })).toBeDisabled()
  })

  it('确认期间账户切换为不同账户时阻止撤单', async () => {
    const state = foundation('binance_spot_demo')
    mockedFoundation.mockImplementation(() => state)
    mockedOrders.mockReturnValue(queryResult([activeOrder]) as never)
    const mounted = renderPage(<Orders />)
    await requestCancel()
    expect(screen.getByRole('dialog')).toBeInTheDocument()

    mockedFoundation.mockReturnValue(foundation('binance_spot'))
    mounted.rerender(
      <MemoryRouter>
        <Orders />
      </MemoryRouter>,
    )

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).toBeNull()
    })
    expect(cancelMutate).not.toHaveBeenCalled()
    expect(cancelMutate).not.toHaveBeenCalled()
  })

  it('NEW_RISK_BLOCKED 但账户快照安全时仍可撤单', async () => {
    mockedRisk.mockReturnValue(queryResult({
      account_id: 'binance_spot_demo',
      status: 'NEW_RISK_BLOCKED',
      account_version: 1,
      generation: 1,
      checked_at_ms: null,
      reasons: ['NEW_RISK_BLOCKED'],
      assets: {},
      positions: {},
      valuation_complete: true,
    }) as never)
    mockedOrders.mockReturnValue(queryResult([activeOrder]) as never)
    renderPage(<Orders />)
    expect(screen.getByText(/New risk is blocked/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Request cancel' })).not.toBeDisabled()
    await requestCancel()
    await confirmCancel()
    await waitFor(() => expect(cancelMutate).toHaveBeenCalledTimes(1))
    expect(mockedCancel).toHaveBeenCalledWith('binance_spot_demo')
    expect(cancelMutate).toHaveBeenCalledWith({ clOrdId: 'ord-1', commandId: expect.stringMatching(/^cancel-/) })
  })
})

describe('策略到回测的真实入口', () => {
  it('提供前往真实挂载研究回测页的链接，不新增加载按钮', () => {
    renderPage(<ConsoleStrategies />)
    const link = screen.getByRole('link', { name: '用已安装策略进行研究回测' })
    expect(link.getAttribute('href')).toBe('/research')
    expect(screen.queryByRole('button', { name: /加载策略|部署策略|启动策略/ })).toBeNull()
  })
})

import type { ReactNode } from 'react'
import { act, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { tradingAPI } from '@/api/trading'
import { OBSERVATION_MAX_AGE_MS } from '@/contracts/consoleFoundation'
import { useConsoleFoundation } from '@/hooks/useConsoleFoundation'
import { useCancelOrder, useCommandStatus, useOrders } from '@/hooks/useTrading'
import { Orders } from '@/pages/Orders'

vi.mock('@/hooks/useConsoleFoundation', () => ({ useConsoleFoundation: vi.fn() }))
vi.mock('@/hooks/useTrading', async importOriginal => ({
  ...await importOriginal<Record<string, unknown>>(),
  useOrders: vi.fn(),
  useTradingRisk: () => ({}),
  useCommandStatus: vi.fn(),
}))

const initial = Date.parse('2026-12-12T21:59:15.000Z')
const account = 'demo-only'
const order = { cl_ord_id: 'test-1', symbol: 'BTCUSDT', status: 'OPEN', side: 'BUY' }
let client: QueryClient

function provider({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  )
}

function publish(
  at: number,
  status = 'OPEN',
  accountAt = at,
  list = [{ ...order, status }],
) {
  vi.mocked(useConsoleFoundation).mockReturnValue({
    facts: {
      status: 'current', account_id: account,
      execution: { published: true, owner: 'test-owner', lease_token: '1', observed_at: new Date(accountAt).toISOString() },
    },
    health: { account_id: account },
    factsUpdatedAt: accountAt, healthUpdatedAt: accountAt,
  } as ReturnType<typeof useConsoleFoundation>)
  vi.mocked(useOrders).mockReturnValue({
    data: list, dataUpdatedAt: at,
  } as ReturnType<typeof useOrders>)
}

function publishCommand(data: unknown = null, isError = false) {
  vi.mocked(useCommandStatus).mockReturnValue({
    data,
    isLoading: false,
    isError,
    error: isError ? new Error('GET /v1/commands 404') : null,
    refetch: vi.fn().mockResolvedValue(undefined),
    isFetching: false,
    dataUpdatedAt: Date.now(),
  } as unknown as ReturnType<typeof useCommandStatus>)
}

function failOrders() {
  vi.mocked(useOrders).mockReturnValue({
    data: undefined,
    isLoading: false,
    isError: true,
    error: new Error('orders unavailable'),
    refetch: vi.fn().mockResolvedValue(undefined),
    isFetching: false,
    dataUpdatedAt: 0,
  } as unknown as ReturnType<typeof useOrders>)
}

function panelText(): string {
  return screen.getAllByRole('status').map(node => node.textContent ?? '').join(' ')
}

function commandQueries(): Array<[string, string]> {
  return vi.mocked(useCommandStatus).mock.calls.map(call => [call[0], call[1] ?? ''])
}

function lastCommandQuery(): [string, string] {
  const calls = commandQueries()
  const last = calls[calls.length - 1]
  if (!last) throw new Error('useCommandStatus was not called')
  return last
}

function openDialog() {
  const mounted = render(<Orders />, { wrapper: provider })
  fireEvent.click(screen.getByRole('button', { name: 'Request cancel' }))
  expect(screen.getByRole('dialog')).toBeInTheDocument()
  return mounted
}

async function confirmDialog() {
  const dialog = screen.getByRole('dialog')
  await act(async () => {
    fireEvent.click(within(dialog).getByRole('button', { name: 'Request cancel' }))
    await Promise.resolve()
    await Promise.resolve()
    await Promise.resolve()
  })
}

async function flushMutation() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1)
  })
}

function commandRecord(status: string, commandId: string) {
  return {
    command_id: commandId,
    cl_ord_id: 'test-1',
    kind: 'CANCEL',
    action: 'CANCEL',
    status,
    error: status === 'FAILED' ? 'venue rejected' : '',
    actor: 'tester',
    order_status: 'OPEN',
    reason: null,
    resolution_code: null,
    evidence: null,
    created_at_ms: initial,
    updated_at_ms: initial,
    parent_command_id: null,
    children: [],
  }
}

describe('撤单只接受仍然有效的确认', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(initial)
    client = new QueryClient()
    vi.spyOn(tradingAPI, 'cancelOrder').mockRejectedValue(new Error('unexpected request'))
    publish(initial)
    publishCommand(null)
  })

  afterEach(() => {
    client.clear()
    onlineManager.setOnline(true)
    vi.restoreAllMocks()
    vi.useRealTimers()
  })

  it('没有新响应时 30 秒边界仍有效，多 1 ms 自动撤销确认，刷新不复活', () => {
    const mounted = openDialog()
    act(() => vi.advanceTimersByTime(OBSERVATION_MAX_AGE_MS))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    act(() => vi.advanceTimersByTime(1))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('button', { name: 'Request cancel' })).toBeDisabled()
    publish(Date.now())
    mounted.rerender(<Orders />)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('button', { name: 'Request cancel' })).toBeEnabled()
    expect(tradingAPI.cancelOrder).not.toHaveBeenCalled()
  })

  it('后台定时器尚未运行时点击确认仍会重新判定时效', async () => {
    openDialog()
    const confirm = within(screen.getByRole('dialog')).getByRole('button', { name: 'Request cancel' })
    vi.setSystemTime(initial + OBSERVATION_MAX_AGE_MS + 1)
    await act(async () => { fireEvent.click(confirm) })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(tradingAPI.cancelOrder).not.toHaveBeenCalled()
  })

  it('断网清空确认，重连后只刷新订单不能恢复写权限', () => {
    const mounted = openDialog()
    act(() => window.dispatchEvent(new Event('offline')))
    expect(screen.queryByRole('dialog')).toBeNull()
    act(() => vi.advanceTimersByTime(1000))
    act(() => window.dispatchEvent(new Event('online')))
    act(() => vi.advanceTimersByTime(1))
    publish(Date.now(), 'OPEN', initial)
    mounted.rerender(<Orders />)
    expect(screen.getByRole('button', { name: 'Request cancel' })).toBeDisabled()
    publish(Date.now())
    mounted.rerender(<Orders />)
    expect(screen.getByRole('button', { name: 'Request cancel' })).toBeEnabled()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('订单已经成交时撤销旧确认', () => {
    const mounted = openDialog()
    publish(initial, 'FILLED')
    mounted.rerender(<Orders />)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(tradingAPI.cancelOrder).not.toHaveBeenCalled()
  })

  it('离线撤单不在恢复联网时自动发送', async () => {
    const { result } = renderHook(() => useCancelOrder(account), { wrapper: provider })
    onlineManager.setOnline(false)
    const pending = result.current.mutateAsync({ clOrdId: 'test-1', commandId: 'test-cancel' })
    const rejection = expect(pending).rejects.toThrow(/离线/)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) })
    onlineManager.setOnline(true)
    await rejection
    expect(tradingAPI.cancelOrder).not.toHaveBeenCalled()
  })
})

describe('撤单响应丢失后的原命令留存', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(initial)
    client = new QueryClient()
    vi.spyOn(tradingAPI, 'cancelOrder').mockRejectedValue(new Error('network timeout'))
    publish(initial)
    publishCommand(null)
  })

  afterEach(() => {
    client.clear()
    onlineManager.setOnline(true)
    vi.restoreAllMocks()
    vi.useRealTimers()
  })

  it('网络丢响应后仍显示原 command_id 与 cl_ord_id，同单按钮禁用且重连不自动重发', async () => {
    const mounted = openDialog()
    await confirmDialog()
    const [queriedAccount, commandId] = lastCommandQuery()
    expect(commandId).toMatch(/^cancel-/)
    expect(panelText()).toContain(`command ${commandId}`)
    expect(panelText()).toContain('order test-1')
    expect(screen.getByRole('button', { name: 'Request cancel' })).toBeDisabled()
    expect(tradingAPI.cancelOrder).toHaveBeenCalledTimes(1)

    act(() => window.dispatchEvent(new Event('online')))
    await act(async () => { await Promise.resolve() })
    mounted.rerender(<Orders />)
    expect(tradingAPI.cancelOrder).toHaveBeenCalledTimes(1)
    expect(queriedAccount).toBe(account)
  })

  it('命令查询临时 404 时保留原命令，只按原账户和原 ID 查询，不生成新命令', async () => {
    const mounted = openDialog()
    await confirmDialog()
    const [, commandId] = lastCommandQuery()
    publishCommand(null, true)
    mounted.rerender(<Orders />)
    expect(lastCommandQuery()).toEqual([account, commandId])
    expect(panelText()).toContain(commandId)
    expect(panelText()).toContain('Unable to read command state')
    expect(tradingAPI.cancelOrder).toHaveBeenCalledTimes(1)
  })

  it.each(['UNKNOWN', 'QUEUED', 'SENDING', 'CONFIRMED'] as const)(
    '%s 且订单仍活跃时保留原命令，禁止同单换 ID 重投',
    async status => {
      const mounted = openDialog()
      await confirmDialog()
      const [, commandId] = lastCommandQuery()
      publishCommand(commandRecord(status, commandId))
      mounted.rerender(<Orders />)
      expect(panelText()).toContain(commandId)
      expect(panelText()).toContain('order test-1')
      expect(screen.getByRole('button', { name: 'Request cancel' })).toBeDisabled()
      expect(tradingAPI.cancelOrder).toHaveBeenCalledTimes(1)
    },
  )

  it('命令明确 FAILED 后才允许重新人工确认，且产生新 ID', async () => {
    vi.mocked(tradingAPI.cancelOrder).mockResolvedValue({} as never)
    const mounted = openDialog()
    await confirmDialog()
    const [, firstId] = lastCommandQuery()
    publishCommand(commandRecord('FAILED', firstId))
    mounted.rerender(<Orders />)
    expect(screen.getByRole('button', { name: 'Request cancel' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Request cancel' }))
    await confirmDialog()
    const [, secondId] = lastCommandQuery()
    expect(secondId).not.toBe(firstId)
    expect(tradingAPI.cancelOrder).toHaveBeenCalledTimes(2)
  })

  it('账号切换后原命令只按原账户查询，不串查新账户', async () => {
    const mounted = openDialog()
    await confirmDialog()
    const [, commandId] = lastCommandQuery()
    vi.mocked(useConsoleFoundation).mockReturnValue({
      facts: {
        status: 'current', account_id: 'other-account',
        execution: { published: true, owner: 'test-owner', lease_token: '1', observed_at: new Date(initial).toISOString() },
      },
      health: { account_id: 'other-account' },
      factsUpdatedAt: initial,
      healthUpdatedAt: initial,
    } as ReturnType<typeof useConsoleFoundation>)
    mounted.rerender(<Orders />)
    expect(commandQueries()).toContainEqual([account, commandId])
    expect(commandQueries()).not.toContainEqual(['other-account', commandId])
    expect(panelText()).toContain(commandId)
    expect(panelText()).toContain('原账户')
    expect(tradingAPI.cancelOrder).toHaveBeenCalledTimes(1)
  })

  it('订单读取失败时仍可找回原 command_id 与 cl_ord_id', async () => {
    const mounted = openDialog()
    await confirmDialog()
    const [, commandId] = lastCommandQuery()
    failOrders()
    mounted.rerender(<Orders />)
    expect(screen.getByText(/Failed to load orders/)).toBeInTheDocument()
    expect(panelText()).toContain(commandId)
    expect(panelText()).toContain('order test-1')
  })

  it('确定未发送的离线拦截不保留为已发送，恢复网络也不自动补发', async () => {
    onlineManager.setOnline(false)
    openDialog()
    await confirmDialog()
    expect(screen.getAllByText(/未发送/).length).toBeGreaterThan(0)
    expect(screen.getAllByText(/未发送/)[0]?.getAttribute('role')).toBe('alert')
    expect(screen.queryByText(/command cancel-/)).toBeNull()
    onlineManager.setOnline(true)
    await act(async () => { await Promise.resolve() })
    expect(tradingAPI.cancelOrder).not.toHaveBeenCalled()
  })

  it('锁定同单不影响其它活动单继续确认', async () => {
    publish(initial, 'OPEN', initial, [order, { ...order, cl_ord_id: 'test-2' }])
    render(<Orders />, { wrapper: provider })
    const buttons = screen.getAllByRole('button', { name: 'Request cancel' })
    expect(buttons).toHaveLength(2)
    fireEvent.click(buttons[0]!)
    await confirmDialog()
    await flushMutation()
    const buttonsAfterLock = screen.getAllByRole('button', { name: 'Request cancel' })
    expect(buttonsAfterLock).toHaveLength(2)
    expect(buttonsAfterLock[0]).toBeDisabled()
    expect(buttonsAfterLock[1]).toBeEnabled()
    expect(panelText()).toContain('command cancel-')
  })

  it('同账户两单顺序确认时各自保留原 ID，第二单不覆盖第一单也不换 ID 重投', async () => {
    publish(initial, 'OPEN', initial, [order, { ...order, cl_ord_id: 'test-2' }])
    render(<Orders />, { wrapper: provider })
    const buttons = screen.getAllByRole('button', { name: 'Request cancel' })
    fireEvent.click(buttons[0]!)
    await confirmDialog()
    await flushMutation()
    const [firstAccount, firstId] = lastCommandQuery()

    const enabled = screen.getAllByRole('button', { name: 'Request cancel' }).filter(button => !button.hasAttribute('disabled'))
    expect(enabled).toHaveLength(1)
    fireEvent.click(enabled[0]!)
    await confirmDialog()
    await flushMutation()
    const [secondAccount, secondId] = lastCommandQuery()

    expect(firstAccount).toBe(account)
    expect(secondAccount).toBe(account)
    expect(secondId).not.toBe(firstId)
    expect(commandQueries()).toContainEqual([account, firstId])
    expect(commandQueries()).toContainEqual([account, secondId])
    const panels = screen.getAllByRole('status').map(node => node.textContent ?? '')
    expect(panels.some(text => text.includes(firstId) && text.includes('order test-1'))).toBe(true)
    expect(panels.some(text => text.includes(secondId) && text.includes('order test-2'))).toBe(true)
    expect(screen.getAllByRole('button', { name: 'Request cancel' }).every(button => button.hasAttribute('disabled'))).toBe(true)
    expect(tradingAPI.cancelOrder).toHaveBeenCalledTimes(2)
  })

  it('明确失败与订单终态只影响本单，另一单仍按原 ID 锁定', async () => {
    publish(initial, 'OPEN', initial, [order, { ...order, cl_ord_id: 'test-2' }])
    const mounted = render(<Orders />, { wrapper: provider })
    const buttons = screen.getAllByRole('button', { name: 'Request cancel' })
    fireEvent.click(buttons[0]!)
    await confirmDialog()
    await flushMutation()
    const [, firstId] = lastCommandQuery()
    const enabled = screen.getAllByRole('button', { name: 'Request cancel' }).filter(button => !button.hasAttribute('disabled'))
    expect(enabled).toHaveLength(1)
    fireEvent.click(enabled[0]!)
    await confirmDialog()
    await flushMutation()
    const [, secondId] = lastCommandQuery()

    publishCommand(commandRecord('FAILED', firstId))
    mounted.rerender(<Orders />)
    const afterFailed = screen.getAllByRole('button', { name: 'Request cancel' })
    expect(afterFailed.filter(button => button.hasAttribute('disabled'))).toHaveLength(1)
    expect(panelText()).toContain(secondId)

    publishCommand(commandRecord('FAILED', secondId))
    mounted.rerender(<Orders />)
    const afterBothFailed = screen.getAllByRole('button', { name: 'Request cancel' })
    expect(afterBothFailed.filter(button => button.hasAttribute('disabled'))).toHaveLength(0)
  })
})

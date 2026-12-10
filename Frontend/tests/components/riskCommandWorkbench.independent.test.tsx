/**
 * 风险—命令闭环反例：状态/效果分列、未知响应恢复、确认与防双击、
 * 父子撤单部分成功、RESOLVE 证据边界。HTTP 边界使用受控 fake。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RiskCommandWorkbench } from '@/components/risk/RiskCommandWorkbench'
import { tradingAPI } from '@/api/trading'
import type { TradingCommand, TradingCommandList } from '@/contracts/tradingCommands'

vi.mock('@/api/trading', () => ({
  tradingAPI: {
    listCommands: vi.fn(),
    getCommand: vi.fn(),
    controlCommand: vi.fn(),
  },
}))

const parent: TradingCommand = {
  command_id: 'ctl-cancel-all',
  cl_ord_id: '',
  kind: 'CONTROL',
  action: 'CANCEL_ALL',
  status: 'CONFIRMED',
  error: '',
  actor: 'owner',
  order_status: '',
  reason: null,
  resolution_code: null,
  evidence: null,
  created_at_ms: 1_700_000_000_000,
  updated_at_ms: 1_700_000_010_000,
  parent_command_id: null,
  children: [
    {
      command_id: 'ctl-cancel-all:qts-1',
      cl_ord_id: 'qts-1',
      status: 'CONFIRMED',
      error: '',
      order_status: 'CANCELLED',
    },
    {
      command_id: 'ctl-cancel-all:qts-2',
      cl_ord_id: 'qts-2',
      status: 'UNKNOWN',
      error: '',
      order_status: 'OPEN',
    },
  ],
}

const block: TradingCommand = {
  ...parent,
  command_id: 'ctl-block',
  action: 'BLOCK_NEW_RISK',
  children: [],
  created_at_ms: 1_700_000_000_000,
  updated_at_ms: 1_700_000_000_000,
}

function listOf(items: TradingCommand[] = []): TradingCommandList {
  return { items, total: items.length, limit: 50, offset: 0, has_more: false }
}

function renderWorkbench(options: {
  selectedCommandId?: string | null
  riskReasons?: string[]
  balanceDifferences?: Record<string, { internal: string; venue: string; difference: string }>
  executionReachability?: string | null
} = {}) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  const onSelectCommand = vi.fn()
  render(
    <QueryClientProvider client={queryClient}>
      <RiskCommandWorkbench
        accountId="acct"
        riskReasons={options.riskReasons ?? []}
        balanceDifferences={options.balanceDifferences ?? {}}
        selectedCommandId={options.selectedCommandId ?? null}
        onSelectCommand={onSelectCommand}
        executionReachability={options.executionReachability ?? null}
      />
    </QueryClientProvider>,
  )
  return { onSelectCommand }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(tradingAPI.listCommands).mockResolvedValue(listOf([]))
  vi.mocked(tradingAPI.getCommand).mockResolvedValue(block)
  vi.mocked(tradingAPI.controlCommand).mockResolvedValue({
    command_id: 'ctl-new',
    cl_ord_id: '',
    kind: 'CONTROL',
    status: 'CONFIRMED',
    order_status: '',
    error: '',
  })
})

describe('RiskCommandWorkbench', () => {
  it('separates command acceptance from CANCEL_ALL child outcomes', async () => {
    vi.mocked(tradingAPI.listCommands).mockResolvedValue(listOf([parent]))
    vi.mocked(tradingAPI.getCommand).mockResolvedValue(parent)
    renderWorkbench({ selectedCommandId: 'ctl-cancel-all' })

    expect(await screen.findByText('受理状态与效果事实分离')).toBeInTheDocument()
    expect(await screen.findByText('子撤单效果')).toBeInTheDocument()
    expect(screen.getByText('qts-1')).toBeInTheDocument()
    expect(screen.getByText('qts-2')).toBeInTheDocument()
    // Parent CONFIRMED must not be rendered as all children confirmed.
    expect(screen.queryByText(/全部已撤|所有订单已撤/)).not.toBeInTheDocument()
    expect(screen.getAllByText(/不等于.*全部|父命令状态.*子撤单/).length).toBeGreaterThan(0)
  })

  it('shows a missing command as not found instead of as an empty list', async () => {
    vi.mocked(tradingAPI.getCommand).mockRejectedValue({
      code: 'HTTP_404',
      message: 'Command not found',
    })
    renderWorkbench({ selectedCommandId: 'missing' })

    expect(await screen.findByText('命令不存在或不属于该账户', {}, { timeout: 4000 })).toBeInTheDocument()
    expect(screen.queryByText('暂无命令')).not.toBeInTheDocument()
  })

  it('keeps the same command id and queries it after an unknown response', async () => {
    const user = userEvent.setup()
    vi.mocked(tradingAPI.controlCommand).mockRejectedValue({
      code: 'NETWORK_ERROR',
      message: 'socket hang up',
    })
    const { onSelectCommand } = renderWorkbench()

    await user.click(screen.getByRole('button', { name: /阻断新增风险/ }))
    await user.type(screen.getByLabelText('操作原因（必填）'), 'maintenance')
    await user.click(screen.getByRole('button', { name: '确认提交' }))

    await waitFor(() => expect(tradingAPI.controlCommand).toHaveBeenCalledTimes(1))
    const request = vi.mocked(tradingAPI.controlCommand).mock.calls[0]?.[0]
    expect(request?.command_id).toBeTruthy()
    expect(request?.action).toBe('BLOCK_NEW_RISK')
    expect(request?.reason).toBe('maintenance')
    expect(onSelectCommand).toHaveBeenCalledWith(request?.command_id)
    expect(screen.getByText(/结果未知/)).toBeInTheDocument()
    expect(screen.getByText(/不要重复提交/)).toBeInTheDocument()
    const actionButtons = screen.getAllByRole('button', {
      name: /阻断新增风险|恢复新增风险|撤销全部活动订单|重连交易所/,
    })
    expect(actionButtons.length).toBeGreaterThan(0)
    expect(actionButtons.every(button => (button as HTMLButtonElement).disabled)).toBe(true)
    expect(tradingAPI.controlCommand).toHaveBeenCalledTimes(1)
  })

  it('submits one command for a double-clicked confirmation', async () => {
    const user = userEvent.setup()
    let resolve: (value: Awaited<ReturnType<typeof tradingAPI.controlCommand>>) => void =
      () => undefined
    vi.mocked(tradingAPI.controlCommand).mockImplementation(
      () =>
        new Promise(resolvePromise => {
          resolve = resolvePromise
        }),
    )
    renderWorkbench()

    await user.click(screen.getByRole('button', { name: /阻断新增风险/ }))
    await user.type(screen.getByLabelText('操作原因（必填）'), 'maintenance')
    await user.dblClick(screen.getByRole('button', { name: '确认提交' }))
    expect(tradingAPI.controlCommand).toHaveBeenCalledTimes(1)
    resolve({
      command_id: 'ctl-new',
      cl_ord_id: '',
      kind: 'CONTROL',
      status: 'CONFIRMED',
      order_status: '',
      error: '',
    })
    await waitFor(() => expect(screen.queryByRole('button', { name: '确认提交' })).toBeNull())
    expect(tradingAPI.controlCommand).toHaveBeenCalledTimes(1)
  })

  it('states the account and current execution reachability before confirming', async () => {
    const user = userEvent.setup()
    renderWorkbench({ executionReachability: 'ok / ready' })

    await user.click(screen.getByRole('button', { name: /阻断新增风险/ }))
    const dialog = await screen.findByRole('alertdialog')
    const text = dialog.textContent ?? ''
    expect(text).toContain('账户：acct')
    expect(text).toContain('执行可达性：ok / ready')
    expect(text).toContain('提交只代表 Control 受理')
  })

  it('only offers RESOLVE with the persisted code and exact balance evidence', async () => {
    const user = userEvent.setup()
    renderWorkbench({
      riskReasons: ['BALANCE_MISMATCH', 'NEW_RISK_BLOCKED'],
      balanceDifferences: {
        USDT: { internal: '100', venue: '90', difference: '-10' },
      },
      executionReachability: 'ok / ready',
    })

    expect(screen.queryByLabelText('任意 JSON 证据')).not.toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText('解除代码'), 'BALANCE_MISMATCH')
    await user.type(screen.getByLabelText('证据类型'), 'venue statement')
    await user.type(screen.getByLabelText('证据引用'), 'statement-1')
    await user.type(screen.getByLabelText('证据原因'), 'venue fee correction')
    await user.click(screen.getByRole('button', { name: '提交证据解除' }))

    const dialog = await screen.findByRole('alertdialog')
    expect(dialog.textContent).toContain('账户：acct')
    expect(dialog.textContent).toContain('执行可达性：ok / ready')
    expect(dialog.textContent).toContain('请勿粘贴系统凭据')
    expect(tradingAPI.controlCommand).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: '确认提交解除' }))
    await waitFor(() => expect(tradingAPI.controlCommand).toHaveBeenCalledTimes(1))
    const request = vi.mocked(tradingAPI.controlCommand).mock.calls[0]?.[0]
    expect(request?.action).toBe('RESOLVE')
    expect(request?.code).toBe('BALANCE_MISMATCH')
    expect(request?.evidence).toEqual({
      kind: 'venue statement',
      reference: 'statement-1',
      reason: 'venue fee correction',
      assets: { USDT: { internal: '100', venue: '90', difference: '-10' } },
    })
  })

  it('separates a network detail failure from no data', async () => {
    vi.mocked(tradingAPI.getCommand).mockRejectedValue({
      code: 'NETWORK_ERROR',
      message: 'Unable to reach server',
    })
    const first = renderWorkbench({ selectedCommandId: 'ctl-network' })
    expect(
      await screen.findByText('命令详情读取失败', {}, { timeout: 4000 }),
    ).toBeInTheDocument()
    expect(screen.queryByText('未选择命令')).not.toBeInTheDocument()
    first.onSelectCommand.mockClear()
  })

  it('shows a command list read failure instead of an empty command list', async () => {
    vi.mocked(tradingAPI.listCommands).mockRejectedValue({
      code: 'HTTP_503',
      message: 'Trading store unavailable',
    })
    renderWorkbench()

    expect(
      await screen.findByText('命令列表读取失败', {}, { timeout: 4000 }),
    ).toBeInTheDocument()
    expect(screen.queryByText('暂无交易命令')).not.toBeInTheDocument()
  })

})

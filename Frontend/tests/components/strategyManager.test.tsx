import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import type { AxiosRequestConfig } from 'axios'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type * as ClientModule from '@/api/client'
import type { ManagedStrategy, StrategyCommand, StrategySnapshot, StrategyTerms } from '@/api/strategyManager'
import { StrategyManager } from '@/components/console/StrategyManager'
import { OBSERVATION_MAX_AGE_MS } from '@/contracts/consoleFoundation'
import type { CommandReceiptContract, TradingCommand } from '@/contracts/tradingCommands'
import type { ConsoleFoundationView } from '@/hooks/useConsoleFoundation'

const { get, post } = vi.hoisted(() => ({
  get: vi.fn<(url: string, config?: AxiosRequestConfig) => Promise<unknown>>(),
  post: vi.fn<(url: string, body: StrategyCommand, config: AxiosRequestConfig) => Promise<unknown>>(),
}))

vi.mock('@/api/client', async original => ({
  ...await original<typeof ClientModule>(),
  APIClient: class {
    get = get
    post = post
  },
}))

const identity = { account_id: 'binance_spot_demo', owner: 'demo-worker', lease_token: '17' } as const
const path = '/v1/trading/strategies'
const emaKey = 'qts:strategy:binance_spot_demo:ema_cross_btc'
const lookup = vi.fn<typeof get>()
let client: QueryClient
let snapshot: StrategySnapshot
let ema: ManagedStrategy
let grid: ManagedStrategy

function strategy(strategy_id: string, name: string, code_hash: string): ManagedStrategy {
  return {
    strategy_id, name, version: '1.0.0', code_hash, book_id: 'book:' + strategy_id,
    status: 'NOT_LOADED', revision: 0, deployment_id: null, order_qty: null, max_exposure_usdt: null,
    available_usdt: '0', position_btc: '0', exposure_usdt: null, started_at_ms: null, stopped_at_ms: null,
    warmup_state: null, warmup_remaining: null, last_bar_ms: null, bars: 0, signals: 0, orders: 0, fills: 0,
    last_signal: null, last_error: null, pending_command_id: null,
    performance: {
      initial_equity: null, equity: null, pnl: null, total_return: null, max_drawdown: null,
      sharpe: null, information_ratio: null, benchmark_return: null, samples: 0, as_of_ms: null, curve: [],
    },
  }
}

function foundation(): ConsoleFoundationView {
  const observed = new Date().toISOString()
  const release = { release_id: 'demo-1', commit: 'abc', image_digest: 'sha256:abc', environment: 'demo' }
  const { account_id, owner, lease_token } = identity
  return {
    facts: {
      account_id, status: 'current', deployment_role: 'DEMO', execution_environment: 'DEMO', release,
      checked_at: observed,
      execution: {
        published: true, owner, lease_token, observed_at: observed, strategy_manager: true, strategy: null,
        config: { strategy_config_sha256: null, risk_policy_sha256: null },
      },
      control_admission: { policy_source: 'CONTROL_LOCAL_CONFIG', policy_sha256: null, observed_at: observed },
    },
    health: { account_id, instance_owner: owner, lease_token, ready: true, status: 'ok', reasons: [], release },
    factsError: null, healthError: null, isLoading: false, refetch: vi.fn(),
  }
}

function receipt(command_id: string): CommandReceiptContract {
  return { command_id, cl_ord_id: '', kind: 'STRATEGY', status: 'QUEUED', order_status: '', error: '' }
}

function detail(command_id: string, action: StrategyTerms['action'], status: TradingCommand['status']): TradingCommand {
  return {
    ...receipt(command_id), action, status, actor: 'owner', reason: null, resolution_code: null, evidence: null,
    created_at_ms: null, updated_at_ms: null, parent_command_id: null, children: [],
  }
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.resetAllMocks()
  localStorage.clear()
  Object.defineProperty(navigator, 'locks', {
    configurable: true,
    value: { request: vi.fn(async (name, _options, run) => run({ name })) },
  })
  ema = strategy('ema_cross_btc', 'EMA Cross BTC', 'a'.repeat(64))
  grid = strategy('rsi_grid', 'RSI Grid', 'b'.repeat(64))
  snapshot = {
    ...identity, observed_at_ms: Date.now(), ready: true, reasons: [], unallocated_usdt: '100',
    mark_price: '50000', items: [ema, grid],
  }
  get.mockImplementation(async (url, config) => url === path ? snapshot : lookup(url, config))
  post.mockImplementation(async (_url, body) => receipt(body.command_id))
})

afterEach(() => {
  cleanup()
  client.clear()
  Reflect.deleteProperty(navigator, 'locks')
  localStorage.clear()
  vi.useRealTimers()
})

async function tick(ms = 1) {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms) })
}

function panel(view: ConsoleFoundationView) {
  return <QueryClientProvider client={client}><StrategyManager foundation={view} /></QueryClientProvider>
}

async function open(view = foundation()) {
  client = new QueryClient({ defaultOptions: { queries: { staleTime: 30_000, refetchOnWindowFocus: false } } })
  const page = render(panel(view))
  await tick()
  return page
}

function card(item = ema) {
  return within(screen.getByRole('article', { name: item.name }))
}

function click(name: string, item = ema) {
  fireEvent.click(card(item).getByRole('button', { name }))
}

function fill(label: string, value: string, item = ema) {
  fireEvent.change(card(item).getByLabelText(label), { target: { value } })
}

function editSize(item: ManagedStrategy, quantity: string, cap: string) {
  click('加载', item)
  fill('单笔数量（BTC）', quantity, item)
  fill('最大敞口（USDT）', cap, item)
}

function confirm(label: string) {
  const dialog = within(screen.getByRole('dialog'))
  const id = dialog.getByText(/^strategy-ui-/).textContent!
  const button = dialog.getByRole('button', { name: '确认' + label })
  fireEvent.click(button)
  fireEvent.click(button)
  return id
}

async function apply(label: string, terms: StrategyTerms, changes: Partial<ManagedStrategy>, item = ema) {
  const previous = post.mock.calls.length
  const revision = item.revision
  const key = 'qts:strategy:binance_spot_demo:' + item.strategy_id
  const id = confirm(label)
  expect(id).toMatch(/^strategy-ui-[a-zA-Z0-9_-]{1,100}$/)
  lookup.mockResolvedValue(detail(id, terms.action, 'QUEUED'))
  await tick()
  await tick()
  expect(post).toHaveBeenCalledTimes(previous + 1)
  expect(post).toHaveBeenLastCalledWith(path + '/' + item.strategy_id + '/commands', {
    ...identity, command_id: id, code_hash: item.code_hash, expected_revision: revision, ...terms,
  }, expect.any(Object))
  const validate = post.mock.calls[previous]![2].validateStatus!
  expect(validate(202)).toBe(true)
  expect(validate(200)).toBe(false)
  expect(card(item).getByText(/已收到回执，不代表操作已生效/)).toBeVisible()
  expect(card(item).getByText(id + ' · QUEUED')).toBeVisible()
  expect(localStorage.getItem(key)).toBe(id)
  expect(lookup).toHaveBeenLastCalledWith('/v1/commands/' + id, { params: { account_id: identity.account_id } })
  Object.assign(item, changes, { revision: revision + 1 })
  lookup.mockResolvedValue(detail(id, terms.action, 'CONFIRMED'))
  await tick(2_000)
  await tick()
  expect(card(item).getByText(/命令已确认，效果以策略快照为准/)).toHaveTextContent(id)
  expect(localStorage.getItem(key)).toBeNull()
}

const loaded = { status: 'LOADED', revision: 1, order_qty: '0.00015', max_exposure_usdt: '30.00' } as const

describe('StrategyManager · Binance Spot Demo', () => {
  it('独立编辑两张卡片，加载需确认；重排和调整仓位不串参数或账簿', async () => {
    await open()
    editSize(grid, '0.00035', '45')
    editSize(ema, loaded.order_qty, loaded.max_exposure_usdt)
    click('预览加载')
    const dialog = screen.getByRole('dialog', { name: '确认加载 · EMA Cross BTC' })
    expect(dialog).toHaveTextContent('策略账簿：book:ema_cross_btc')
    expect(dialog).toHaveTextContent('单笔 0.00015 BTC · 最大敞口 30.00 USDT')
    expect(dialog).toHaveTextContent('加载后需另行划拨和启动')
    fireEvent.click(within(dialog).getByRole('button', { name: '返回核对' }))
    expect(screen.queryByRole('dialog')).toBeNull()
    click('预览加载')
    expect(post).not.toHaveBeenCalled()
    snapshot.items.reverse()
    await apply('加载', { action: 'LOAD', order_qty: '0.00015', max_exposure_usdt: '30.00' }, loaded)
    expect(card().getByRole('button', { name: '启动' })).toBeDisabled()
    click('调整仓位')
    expect(card().getByLabelText('单笔数量（BTC）')).toHaveValue('0.00015')
    fill('单笔数量（BTC）', '0.00025')
    fill('最大敞口（USDT）', '40.00')
    click('预览调整仓位')
    const terms = { order_qty: '0.00025', max_exposure_usdt: '40.00' }
    await apply('调整仓位', { action: 'CONFIGURE', ...terms }, terms)
    expect(card().getByText('0.00025 BTC')).toBeVisible()
    expect(card(grid).getByLabelText('单笔数量（BTC）')).toHaveValue('0.00035')
    expect(card(grid).getByLabelText('最大敞口（USDT）')).toHaveValue('45')
    expect(localStorage.getItem('qts:strategy:binance_spot_demo:rsi_grid')).toBeNull()
    click('预览加载', grid)
    expect(screen.getByRole('dialog')).toHaveTextContent('策略账簿：book:rsi_grid')
    const gridSize = { order_qty: '0.00035', max_exposure_usdt: '45' }
    await apply('加载', { action: 'LOAD', ...gridSize }, { status: 'LOADED', ...gridSize }, grid)
    expect(card(grid).getByText('0.00035 BTC')).toBeVisible()
    expect(card().getByText('0.00025 BTC')).toBeVisible()
  })

  it('显式划拨后才能启动；受限时只允许停止，运行效果来自快照而非回执', async () => {
    Object.assign(ema, loaded)
    await open()
    expect(card().getByRole('button', { name: '启动' })).toBeDisabled()
    click('划拨资金')
    fill('划拨金额（USDT）', '100.01')
    click('预览划拨资金')
    expect(card().getByText('未分配余额不足。')).toBeVisible()
    fill('划拨金额（USDT）', '20.50')
    click('预览划拨资金')
    expect(screen.getByRole('dialog')).toHaveTextContent('从 UNALLOCATED 单向划入 20.50 USDT')
    expect(post).not.toHaveBeenCalled()
    await apply('划拨资金', { action: 'ALLOCATE', amount_usdt: '20.50' }, { available_usdt: '20.50' })
    click('启动')
    expect(screen.getByRole('dialog')).toHaveTextContent('自动提交 Demo 订单')
    expect(post).toHaveBeenCalledTimes(1)
    await apply('启动', { action: 'START' }, { status: 'STARTING', deployment_id: 'demo-ema' })
    expect(card().getByText('启动中')).toBeVisible()
    ema.status = 'RUNNING'
    snapshot.ready = false
    snapshot.reasons = ['NEW_RISK_BLOCKED']
    await tick(5_000)
    expect(card().getByText('运行中')).toBeVisible()
    expect(card(grid).getByRole('button', { name: '加载' })).toBeDisabled()
    click('停止')
    expect(screen.getByRole('dialog')).toHaveTextContent('停止不会自动平仓或撤单')
    expect(post).toHaveBeenCalledTimes(2)
    await apply('停止', { action: 'STOP' }, { status: 'STOPPED' })
    expect(card().getByText('已停止')).toBeVisible()
    expect(card().getByText('20.50 USDT')).toBeVisible()
    expect(new Set(post.mock.calls.map(([, body]) => body.command_id)).size).toBe(3)
  })

  it('按卡片展开真实指标和权益曲线，空值不冒充零收益', async () => {
    const now = Date.now()
    Object.assign(ema, loaded, {
      status: 'RUNNING', deployment_id: 'demo-ema', bars: 37, warmup_state: 'WARM', warmup_remaining: 0,
      signals: 8, orders: 6, fills: 4, last_signal: 'BUY', position_btc: '0.00015', exposure_usdt: '7.50',
    })
    ema.performance = {
      initial_equity: '100', equity: '102.5', pnl: '2.5', total_return: '0.025', max_drawdown: '0.01',
      sharpe: '1.23', information_ratio: '-0.42', benchmark_return: '-0.005', samples: 37, as_of_ms: now,
      curve: [{ at_ms: now - 60_000, equity: '101' }, { at_ms: now, equity: '102.5' }],
    }
    await open()
    expect(card(grid).getByText('收益率').nextElementSibling).toHaveTextContent('—')
    click('查看EMA Cross BTC详情')
    for (const [label, value] of Object.entries({
      '策略权益（USDT）': '102.5', '策略盈亏（USDT）': '2.5', 收益率: '2.50%', 夏普比率: '1.23', 信息率: '-0.42',
      '行情 · 已收盘 1m': '37', 预热: 'WARM', 信号: '8', 订单: '6', 成交: '4', 最近信号: 'BUY',
      最大回撤: '1.00%', 'BTC 买入持有收益率': '-0.50%', '当前敞口（USDT）': '7.50', '部署 ID': 'demo-ema',
    })) expect(card().getByText(label).nextElementSibling?.textContent).toBe(value)
    expect(card().getByRole('img', { name: '权益曲线，从 101 至 102.5 USDT' })).toBeVisible()
    expect(card(grid).queryByText('数据流 · BTCUSDT')).toBeNull()
    click('收起EMA Cross BTC详情')
    click('查看RSI Grid详情', grid)
    expect(card(grid).getByText('权益曲线暂无足够的时间点。')).toBeVisible()
    expect(screen.queryByRole('img')).toBeNull()
    expect(post).not.toHaveBeenCalled()
  })

  it('观察过期后阻断操作，新的观察也不能复活旧预览', async () => {
    Object.assign(ema, loaded, { available_usdt: '20' })
    const page = await open()
    click('启动')
    expect(screen.getByRole('dialog')).toBeVisible()
    await tick(OBSERVATION_MAX_AGE_MS + 1)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('alert')).toHaveTextContent('已阻断全部操作')
    expect(card().getByRole('button', { name: '启动' })).toBeDisabled()
    page.rerender(panel(foundation()))
    expect(screen.getByRole('alert')).toHaveTextContent('策略快照已过期')
    snapshot.observed_at_ms = Date.now()
    await tick(5_000)
    expect(card().getByRole('button', { name: '启动' })).toBeEnabled()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(post).not.toHaveBeenCalled()
  })

  it('执行观察与快照按时刷新也不能延长确认窗口', async () => {
    Object.assign(ema, loaded, { available_usdt: '20' })
    const page = await open()
    click('启动')
    await tick(20_000)
    snapshot.observed_at_ms = Date.now()
    page.rerender(panel(foundation()))
    await tick(OBSERVATION_MAX_AGE_MS - 20_000)
    expect(screen.getByRole('dialog')).toBeVisible()
    await tick()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(card().getByText('预览已过期，请重新预览。')).toBeVisible()
    expect(card().getByRole('button', { name: '启动' })).toBeEnabled()
    expect(post).not.toHaveBeenCalled()
  })

  it.each([{ lease_token: '18' }, { unallocated_usdt: '10.4999' }, { ready: false }])(
    '确认划拨时复核最新快照，变化 %j 时不发命令', async changes => {
      Object.assign(ema, loaded)
      await open()
      click('划拨资金')
      fill('划拨金额（USDT）', '10.50')
      click('预览划拨资金')
      Object.assign(snapshot, changes)
      confirm('划拨资金')
      await tick()
      expect(get).toHaveBeenCalledTimes(2)
      expect(post).not.toHaveBeenCalled()
      expect(localStorage.getItem(emaKey)).toBeNull()
    })

  it('确认不能复用点击前发起的轮询，余额已不足时不划拨', async () => {
    Object.assign(ema, loaded)
    await open()
    click('划拨资金')
    fill('划拨金额（USDT）', '20')
    click('预览划拨资金')
    const previous = { ...snapshot }
    let finishPoll!: (result: StrategySnapshot) => void
    get.mockImplementationOnce(() => new Promise<StrategySnapshot>(resolve => { finishPoll = resolve }))
    await tick(5_000)
    expect(get).toHaveBeenCalledTimes(2)
    snapshot.unallocated_usdt = '19.99'
    confirm('划拨资金')
    finishPoll(previous)
    await tick()
    expect(post).not.toHaveBeenCalled()
    expect(localStorage.getItem(emaKey)).toBeNull()
    expect(card().getByText(/复核失败，未发送/)).toBeVisible()
  })

  it('命令终态后的复核快照租约不符时保留原 ID，恢复后再解锁', async () => {
    const id = 'strategy-ui-confirmed'
    localStorage.setItem(emaKey, id)
    lookup.mockImplementation(async () => {
      snapshot.lease_token = '18'
      return detail(id, 'LOAD', 'CONFIRMED')
    })
    await open()
    await tick()
    await tick()
    expect(screen.getByRole('alert')).toHaveTextContent('租约身份不一致')
    expect(localStorage.getItem(emaKey)).toBe(id)
    snapshot.lease_token = identity.lease_token
    Object.assign(ema, loaded)
    await tick(5_000)
    await tick()
    expect(localStorage.getItem(emaKey)).toBeNull()
    expect(card().getByText('已加载')).toBeVisible()
    expect(post).not.toHaveBeenCalled()
  })

  it('快照报告待决时锁定对应卡片，命令确认但快照仍待决时不解锁', async () => {
    const id = 'strategy-ui-pending'
    Object.assign(ema, loaded, { pending_command_id: id })
    lookup.mockResolvedValue(detail(id, 'ALLOCATE', 'CONFIRMED'))
    await open()
    await tick()
    expect(card().getByText(id + ' · CONFIRMED')).toBeVisible()
    expect(card().queryByRole('button', { name: '划拨资金' })).toBeNull()
    expect(localStorage.getItem(emaKey)).toBe(id)
    expect(card(grid).getByRole('button', { name: '加载' })).toBeEnabled()
    Object.assign(ema, { pending_command_id: null, available_usdt: '18', revision: 2 })
    await tick(5_000)
    await tick()
    expect(card().getByText('18 USDT')).toBeVisible()
    expect(card().getByRole('button', { name: '启动' })).toBeEnabled()
    expect(localStorage.getItem(emaKey)).toBeNull()
    expect(post).not.toHaveBeenCalled()
  })

  it('观察已过期且服务端另有待决命令，仍只查询本地未决原 ID', async () => {
    const id = 'strategy-ui-local'
    localStorage.setItem(emaKey, id)
    ema.pending_command_id = 'strategy-ui-other'
    snapshot.observed_at_ms -= OBSERVATION_MAX_AGE_MS + 1
    lookup.mockResolvedValue(detail(id, 'LOAD', 'UNKNOWN'))
    await open()
    await tick(4_001)
    expect(screen.getByRole('alert')).toHaveTextContent('策略快照已过期')
    expect(card().getByText(id + ' · UNKNOWN')).toBeVisible()
    expect(card().getByText(/服务端另有待决命令：strategy-ui-other/)).toBeVisible()
    expect(lookup.mock.calls.map(([url]) => url)).toEqual(Array(3).fill('/v1/commands/' + id))
    expect(localStorage.getItem(emaKey)).toBe(id)
    expect(post).not.toHaveBeenCalled()
  })

  it.each(['超时', '错类型', '错 ID'])('提交%s：404、错回执、重载后仅查原 ID，不重发', async failure => {
    Object.assign(ema, loaded, { available_usdt: '20' })
    post.mockImplementationOnce(async (_url, body) => {
      if (failure === '超时') throw { code: 'HTTP_504', message: 'timeout' }
      return failure === '错类型' ? { ...receipt(body.command_id), kind: 'PLACE' } : receipt('strategy-ui-other')
    })
    lookup.mockRejectedValueOnce({ code: 'HTTP_404', message: 'Command not found' })
    const page = await open()
    click('启动')
    const id = confirm('启动')
    await tick()
    await tick()
    expect(card().getByText(/提交结果未知，只追踪原命令/)).toBeVisible()
    expect(card().getByText(/查询失败：HTTP_404/)).toBeVisible()
    expect(card(grid).getByRole('button', { name: '加载' })).toBeEnabled()
    lookup.mockResolvedValue(detail(id, 'START', 'UNKNOWN'))
    for (const wrongResult of [
      { ...detail(id, 'START', 'CONFIRMED'), kind: 'CONTROL' },
      detail('strategy-ui-other', 'START', 'CONFIRMED'),
    ]) {
      lookup.mockResolvedValueOnce(wrongResult)
      await tick(2_000)
      expect(card().getByText(/查询结果与策略命令身份不符/)).toBeVisible()
      expect(localStorage.getItem(emaKey)).toBe(id)
    }
    page.unmount()
    client.clear()
    await open()
    await tick()
    expect(card().getByText(id + ' · UNKNOWN')).toBeVisible()
    expect(card().queryByRole('button', { name: '启动' })).toBeNull()
    lookup.mockResolvedValue({ ...detail(id, 'START', 'FAILED'), error: 'STRATEGY_INTENT_EXPIRED' })
    await tick(2_000)
    await tick()
    expect(card().getByText(/命令失败 · STRATEGY_INTENT_EXPIRED/)).toHaveTextContent(id)
    expect(localStorage.getItem(emaKey)).toBeNull()
    expect(post).toHaveBeenCalledTimes(1)
    expect(lookup).toHaveBeenCalledTimes(5)
    for (const call of lookup.mock.calls) {
      expect(call).toEqual(['/v1/commands/' + id, { params: { account_id: identity.account_id } }])
    }
  })

  it.each([
    ['加载', '单笔数量（BTC）'], ['加载', '最大敞口（USDT）'], ['划拨资金', '划拨金额（USDT）'],
  ])('%s拒绝后端不接受的 11 位整数部分：%s', async (action, label) => {
    if (action === '划拨资金') Object.assign(ema, loaded)
    await open()
    if (action === '加载') editSize(ema, '0.00015', '30')
    else click(action)
    fill(label, '00000000001')
    click('预览' + action)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(card().getByRole('status')).toHaveTextContent('10 位')
    expect(post).not.toHaveBeenCalled()
  })

  it('不可将另一个策略的账簿展示为本策略的划拨目标', async () => {
    Object.assign(ema, loaded, { book_id: grid.book_id })
    await open()
    expect(screen.queryByRole('button', { name: '划拨资金' })).toBeNull()
    expect(screen.getByText(/策略快照格式异常/)).toBeVisible()
    expect(post).not.toHaveBeenCalled()
  })

  it('健康状态尚未返回时不开放新增风险', async () => {
    Object.assign(ema, loaded, { available_usdt: '20' })
    await open({ ...foundation(), health: null, isRefreshing: true })
    expect(card().getByRole('button', { name: '启动' })).toBeDisabled()
    expect(card(grid).getByRole('button', { name: '加载' })).toBeDisabled()
  })
})

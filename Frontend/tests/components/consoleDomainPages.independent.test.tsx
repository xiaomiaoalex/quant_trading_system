/**
 * 独立测试员 round 1→4：六域页面反例（策略页无退休写入口、交易与资产页金额/观察展示）。
 *
 * 期望值来源：work-order READ-01 / READ-06、docs/PROJECT_ARCHITECTURE.md 8.7、
 * docs/QUANT_CONSOLE_REDESIGN_RFC.md（2026-11-22 修订）与
 * artifacts/quant-console/20261122/phase-read-foundation/parent-review-round1.md
 * （round 4 追加：READ-05-1 缓存+刷新失败提示、READ-06-1 100/5/90/-10 契约展示、
 * READ-03-2 API 边界 Zod 与 loading/error/empty 分离）。hook/HTTP 层用受控 mock，
 * 被测页面组件本身不改。
 */
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { ReactElement } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ConsoleOverview } from '@/pages/ConsoleOverview'
import { ConsoleStrategies } from '@/pages/ConsoleStrategies'
import { ConsoleRisk } from '@/pages/ConsoleRisk'
import { ConsoleTrading } from '@/pages/ConsoleTrading'
import { useStrategyRegistry, useLoadedStrategies } from '@/hooks'
import { useConsoleFoundation } from '@/hooks/useConsoleFoundation'
import { apiGet } from '@/api/client'
import { tradingAPI } from '@/api/trading'
import { reconcileAPI } from '@/api/reconcile'
import type { AccountRiskView } from '@/types'
import type { ReconcileReport } from '@/types/reconcile'
import type { ConsoleRuntimeFacts } from '@/contracts/consoleFoundation'
import type * as ClientModule from '@/api/client'
import type { RegisteredStrategy, StrategyRuntimeInfo } from '@/types/strategies'

vi.mock('@/hooks', () => ({
  useStrategyRegistry: vi.fn(),
  useLoadedStrategies: vi.fn(),
}))

vi.mock('@/hooks/useConsoleFoundation', () => ({
  consoleFoundationKeys: {
    all: ['console-foundation'],
    risk: (accountId: string | null) => ['console-foundation', 'risk', accountId],
    reconcile: (accountId: string | null) => ['console-foundation', 'reconcile', accountId],
  },
  useConsoleFoundation: vi.fn(),
}))

// 保留原模块（APIClient 等类）再覆盖 apiGet：经 layout/index → Topbar → @/api → auth/monitor
// 的导入链仍需要真实 APIClient 类，整体替换会在模块收集期崩溃。
// parentfix 后页面改用 apiGetValidated：其真实实现闭包引用模块内部 apiGet 绑定，
// 仅替换命名空间 apiGet 不生效；按真实语义在 mock 内重实现（mocked 传输层 +
// 页面传入的真实 Zod schema），保证 Zod 边界仍被真实校验。
vi.mock('@/api/client', async (importOriginal) => {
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
          parsed.error?.errors.map((item) => item.message).join(', ') ?? 'unknown'
        }`,
      )
    }
    return parsed.data
  }) as unknown as typeof actual.apiGetValidated
  return { ...actual, apiGet: apiGetMock, apiGetValidated }
})

vi.mock('@/api/reconcile', () => ({
  reconcileAPI: {
    getReport: vi.fn(),
  },
}))

vi.mock('@/api/trading', () => ({
  tradingAPI: {
    listCommands: vi.fn().mockResolvedValue({
      items: [],
      total: 0,
      limit: 50,
      offset: 0,
      has_more: false,
    }),
    getCommand: vi.fn(),
    controlCommand: vi.fn(),
  },
}))

const mockedRegistry = vi.mocked(useStrategyRegistry)
const mockLoaded = vi.mocked(useLoadedStrategies)
const mockedUseConsoleFoundation = vi.mocked(useConsoleFoundation)
const mockedApiGet = vi.mocked(apiGet)
const mockedGetReport = vi.mocked(reconcileAPI.getReport)

function factsFor(accountId: string | null): ConsoleRuntimeFacts {
  return {
    status: 'unknown',
    deployment_role: 'PREVIEW',
    execution_environment: 'UNKNOWN',
    account_id: accountId,
    checked_at: null,
    release: { release_id: '', commit: '', image_digest: '', environment: '' },
    execution: {
      published: false,
      owner: null,
      lease_token: null,
      observed_at: null,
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

function queryResult<T>(data: T) {
  return {
    data,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn().mockResolvedValue({}),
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

describe('策略页：真实目录对象与无可达退休生命周期写入口（READ-01）', () => {
  beforeEach(() => {
    mockedRegistry.mockReset()
    mockLoaded.mockReset()
    mockedUseConsoleFoundation.mockReset()
    mockedUseConsoleFoundation.mockReturnValue({
      facts: factsFor('acct-independent'),
      health: null,
      isLoading: false,
      factsError: null,
      healthError: null,
      refetch: vi.fn().mockResolvedValue(undefined),
    })
  })

  it('渲染已安装目录与运行观察对象', () => {
    const registryItems: RegisteredStrategy[] = [
      { strategy_id: 'fire-test', name: 'Fire Test', entrypoint: 'mod:Plugin', version: '1' },
    ]
    const runtimes: StrategyRuntimeInfo[] = [
      {
        deployment_id: 'dep-independent-1',
        strategy_id: 'fire-test',
        version: '1',
        status: 'running',
        symbols: ['BTCUSDT'],
        account_id: 'acct-independent',
        venue: 'binance',
        mode: 'demo',
        loaded_at: null,
        started_at: null,
        last_tick_at: null,
        tick_count: 0,
        signal_count: 0,
        error_count: 0,
        last_error: null,
        stop_reason: null,
        config: {},
        blocked_reason: null,
      },
    ]
    mockedRegistry.mockReturnValue(queryResult(registryItems) as never)
    mockLoaded.mockReturnValue(queryResult(runtimes) as never)
    renderPage(<ConsoleStrategies />)
    expect(screen.getByText('Fire Test')).toBeDefined()
    expect(screen.getByText('dep-independent-1')).toBeDefined()
    expect(screen.getByText('已安装目录')).toBeDefined()
    expect(screen.getByText('运行观察')).toBeDefined()
  })

  it('不渲染任何退休策略生命周期写入口', () => {
    mockedRegistry.mockReturnValue(queryResult([]) as never)
    mockLoaded.mockReturnValue(queryResult([]) as never)
    renderPage(<ConsoleStrategies />)
    for (const label of ['部署', '加载', '启动', '停止', '暂停', '恢复', '卸载']) {
      expect(screen.queryByRole('button', { name: new RegExp(label) })).toBeNull()
      expect(screen.queryByRole('link', { name: new RegExp(label) })).toBeNull()
    }
    expect(screen.queryByRole('form')).toBeNull()
  })
})

describe('风险命令页：URL 命令选择恢复（RISK-06）', () => {
  beforeEach(() => {
    mockedUseConsoleFoundation.mockReset()
    mockedUseConsoleFoundation.mockReturnValue({
      facts: factsFor('acct-independent'),
      health: null,
      isLoading: false,
      factsError: null,
      healthError: null,
      refetch: vi.fn().mockResolvedValue(undefined),
    })
    mockedApiGet.mockReset()
    mockedApiGet.mockResolvedValue(contractRiskView())
  })

  it('keeps BLOCK available when Execution facts are unavailable but Control reports the account', async () => {
    mockedUseConsoleFoundation.mockReturnValue({
      facts: null,
      health: {
        status: 'blocked',
        ready: false,
        reasons: ['EXECUTION_UNAVAILABLE'],
        account_id: 'acct-control',
        release: { release_id: '', commit: '', image_digest: '', environment: '' },
      },
      isLoading: false,
      factsError: 'Execution facts unavailable',
      healthError: null,
      refetch: vi.fn().mockResolvedValue(undefined),
    })
    mockedApiGet.mockResolvedValue(contractRiskView())
    renderPage(<ConsoleRisk />)

    const block = await screen.findByRole('button', { name: /阻断新增风险/ })
    expect(block).toBeEnabled()
  })

  it('restores the selected command from command_id in the URL', async () => {
    vi.mocked(tradingAPI.getCommand).mockResolvedValue({
      command_id: 'ctl-block',
      cl_ord_id: '',
      kind: 'CONTROL',
      action: 'BLOCK_NEW_RISK',
      status: 'CONFIRMED',
      error: '',
      actor: 'owner',
      order_status: '',
      reason: 'maintenance',
      resolution_code: null,
      evidence: null,
      created_at_ms: 1_700_000_000_000,
      updated_at_ms: 1_700_000_000_000,
      parent_command_id: null,
      children: [],
    })
    renderPage(<ConsoleRisk />, '/risk?command_id=ctl-block')

    expect(await screen.findByText('命令详情')).toBeDefined()
    expect(await screen.findByText(/maintenance/)).toBeDefined()
    expect(vi.mocked(tradingAPI.getCommand)).toHaveBeenCalledWith(
      'ctl-block',
      'acct-independent',
    )
  })
})

describe('交易与资产页：金额字符串语义与两侧事实独立展示（READ-06）', () => {
  beforeEach(() => {
    mockedUseConsoleFoundation.mockReset()
    mockedUseConsoleFoundation.mockReturnValue({
      facts: factsFor('acct-independent'),
      health: null,
      isLoading: false,
      factsError: null,
      healthError: null,
      refetch: vi.fn().mockResolvedValue(undefined),
    })
    mockedApiGet.mockReset()
    mockedGetReport.mockReset()
  })

  it('本地账本逐字呈现十进制字符串且不产生浮点真值', async () => {
    const riskView: AccountRiskView = {
      account_id: 'acct-independent',
      status: 'READY',
      account_version: 1,
      generation: 1,
      checked_at_ms: 1_700_000_000_000,
      reasons: [],
      assets: {
        USDT: { total: '0.10', external_locked: '0.02', held: '0.03', available: '0.05' },
      },
      positions: {},
      valuation_complete: true,
    }
    mockedApiGet.mockResolvedValue(riskView)
    mockedGetReport.mockResolvedValue({
      timestamp: '2023-11-14T22:13:20Z',
      total_orders_checked: 0,
      drifts: [],
      ghost_count: 0,
      phantom_count: 0,
      diverged_count: 0,
      within_grace_period_count: 0,
    } satisfies ReconcileReport)
    renderPage(<ConsoleTrading />)
    expect(await screen.findByText('本地账本：0.10')).toBeDefined()
    expect(screen.getByText('可用：0.05')).toBeDefined()
    expect(screen.getByText('冻结：0.03')).toBeDefined()
    // 浏览器不以浮点求和生成账户真相
    expect(screen.queryByText(/0\.30000000000000004/)).toBeNull()
    expect(screen.getByText(/检查时间：2023-11-14T22:13:20Z · 差异：0/)).toBeDefined()
    // READ-06-1：缺 venue_balances/balance_differences 时显示未知，不得以 0 充数
    expect(screen.getByText('未知')).toBeDefined()
    expect(screen.queryByText('未解释差异：')).toBeNull()
  })

  it('READ-06-1：外部冻结/场所余额/未解释差异按真实契约独立展示（100/5/90/-10）', async () => {
    // parent-review READ-06-1 验收：本地 100、外部冻结 5、场所余额 90、
    // 未解释差异 -10 分别来自 AccountRiskView.assets/venue_balances/
    // balance_differences；external_locked 是外部冻结量，不是"交易所观察"场所余额。
    const riskView: AccountRiskView = {
      account_id: 'acct-independent',
      status: 'READY',
      account_version: 1,
      generation: 1,
      checked_at_ms: 1_700_000_000_000,
      reasons: [],
      assets: {
        USDT: { total: '100', external_locked: '5', held: '0.00', available: '95.00' },
      },
      positions: {},
      valuation_complete: true,
      venue_balances: { USDT: '90' },
      balance_differences: { USDT: { internal: '100', venue: '90', difference: '-10' } },
    }
    mockedApiGet.mockResolvedValue(riskView)
    mockedGetReport.mockResolvedValue({
      timestamp: '1999-01-01T00:00:00Z',
      total_orders_checked: 0,
      drifts: [],
      ghost_count: 0,
      phantom_count: 0,
      diverged_count: 0,
      within_grace_period_count: 0,
    } satisfies ReconcileReport)
    renderPage(<ConsoleTrading />)
    expect(await screen.findByText('本地账本：100')).toBeDefined()
    expect(screen.getByText('外部冻结：')).toBeDefined()
    expect(screen.getByText('5')).toBeDefined()
    expect(screen.getByText('交易所余额观察：')).toBeDefined()
    expect(screen.getByText('90')).toBeDefined()
    expect(screen.getByText('未解释差异：')).toBeDefined()
    expect(screen.getByText('-10')).toBeDefined()
    // 金额为字符串逐字呈现，无浮点真值
    expect(screen.queryByText(/0\.30000000000000004/)).toBeNull()
  })

  it('READ-06-1 反例（预期失败）：余额观察时间与账户版本应随资产事实保留展示', async () => {
    // parent-review READ-06-1 验收"保留时间/版本"：checked_at_ms 换算的观察时间与
    // account_version 应在资产事实处可见。当前实现未渲染 → 执行失败即缺陷复现。
    // 对账报告时间戳用 1999 以免与 checked_at_ms 的 2023 时间混淆。
    const riskView: AccountRiskView = {
      account_id: 'acct-independent',
      status: 'READY',
      account_version: 2,
      generation: 7,
      checked_at_ms: 1_700_000_000_000,
      reasons: [],
      assets: {
        USDT: { total: '100', external_locked: '5', held: '0.00', available: '95.00' },
      },
      positions: {},
      valuation_complete: true,
      venue_balances: { USDT: '90' },
      balance_differences: { USDT: { internal: '100', venue: '90', difference: '-10' } },
    }
    mockedApiGet.mockResolvedValue(riskView)
    mockedGetReport.mockResolvedValue({
      timestamp: '1999-01-01T00:00:00Z',
      total_orders_checked: 0,
      drifts: [],
      ghost_count: 0,
      phantom_count: 0,
      diverged_count: 0,
      within_grace_period_count: 0,
    } satisfies ReconcileReport)
    renderPage(<ConsoleTrading />)
    await screen.findByText('本地账本：100')
    expect(screen.getByText(/2023-11-14T22:13:20/)).toBeDefined()
    expect(screen.getByText(/账户版本：2/)).toBeDefined()
  })
})

function contractRiskView(): AccountRiskView {
  return {
    account_id: 'acct-independent',
    status: 'READY',
    account_version: 2,
    generation: 7,
    checked_at_ms: 1_700_000_000_000,
    reasons: [],
    assets: {
      USDT: { total: '100', external_locked: '5', held: '0.00', available: '95.00' },
    },
    positions: {},
    valuation_complete: true,
    venue_balances: { USDT: '90' },
    balance_differences: { USDT: { internal: '100', venue: '90', difference: '-10' } },
  }
}

const emptyReport = {
  timestamp: '1999-01-01T00:00:00Z',
  total_orders_checked: 0,
  drifts: [],
  ghost_count: 0,
  phantom_count: 0,
  diverged_count: 0,
  within_grace_period_count: 0,
} satisfies ReconcileReport

describe('READ-05-1：已有缓存事实时刷新失败必须显式提示（Trading/Risk/Overview）', () => {
  beforeEach(() => {
    mockedApiGet.mockReset()
    mockedGetReport.mockReset()
    mockedUseConsoleFoundation.mockReset()
  })

  function seedHook(factsError: string | null) {
    mockedUseConsoleFoundation.mockReturnValue({
      facts: factsFor('acct-independent'),
      health: null,
      isLoading: false,
      factsError,
      healthError: null,
      refetch: vi.fn().mockResolvedValue(undefined),
    })
  }

  it('Trading 页缓存事实 + 刷新失败显示过期警示且保留缓存事实（正例）', async () => {
    seedHook('后端失联')
    mockedApiGet.mockResolvedValue(contractRiskView())
    mockedGetReport.mockResolvedValue(emptyReport)
    renderPage(<ConsoleTrading />)
    expect(await screen.findByText(/运行事实刷新失败，当前显示可能过期/)).toBeDefined()
    // 风险/对账查询异步解析，须 await 而非同步断言（round 4 夹具修复）
    expect(await screen.findByText('本地账本：100')).toBeDefined()
  })

  it('READ-05-1 反例（预期失败）：Risk 页缓存事实 + 刷新失败不得无说明继续显示旧状态', async () => {
    seedHook('后端失联')
    mockedApiGet.mockResolvedValue(contractRiskView())
    renderPage(<ConsoleRisk />)
    await screen.findByText('账户状态：READY')
    expect(screen.getByText(/旧状态不能继续视为当前有效/)).toBeDefined()
  })

  it('READ-05-1 反例（预期失败）：Overview 页缓存事实 + 刷新失败同样必须提示', async () => {
    seedHook('后端失联')
    renderPage(<ConsoleOverview />)
    await screen.findByText('运行事实来源')
    expect(screen.getByText(/后端失联/)).toBeDefined()
  })
})

describe('READ-03-2：API 边界 Zod 校验与加载/错误/空分离', () => {
  beforeEach(() => {
    mockedApiGet.mockReset()
    mockedGetReport.mockReset()
    mockedUseConsoleFoundation.mockReset()
    mockedUseConsoleFoundation.mockReturnValue({
      facts: factsFor('acct-independent'),
      health: null,
      isLoading: false,
      factsError: null,
      healthError: null,
      refetch: vi.fn().mockResolvedValue(undefined),
    })
  })

  it('Trading 页错误资产 DTO 触发契约错误而非崩溃渲染', async () => {
    const invalid = { ...contractRiskView(), assets: null }
    mockedApiGet.mockResolvedValue(invalid)
    mockedGetReport.mockResolvedValue(emptyReport)
    renderPage(<ConsoleTrading />)
    // 页面 retry:1 的错误退避超过 findByText 默认 1s（round 4 夹具修复）
    expect(await screen.findByText('资产读取失败', {}, { timeout: 4000 })).toBeDefined()
    expect(screen.queryByText(/本地账本/)).toBeNull()
    expect(screen.queryByText('外部冻结：')).toBeNull()
  })

  it('Risk 页错误风险 DTO 触发契约错误且不触达 reasons.length', async () => {
    const invalid = { ...contractRiskView(), reasons: 'not-an-array' }
    mockedApiGet.mockResolvedValue(invalid)
    renderPage(<ConsoleRisk />)
    expect(await screen.findByText('风险状态读取失败', {}, { timeout: 4000 })).toBeDefined()
    expect(screen.queryByText('当前阻断')).toBeNull()
  })

  it('READ-03-2 反例（预期失败）：策略页加载中不得渲染"没有已安装/运行策略"空态', () => {
    // parent-review READ-03-2：loading/error/empty 必须分离；请求进行中且无 data
    // 时渲染空态即"加载冒充空目录"缺陷复现。
    mockedRegistry.mockReturnValue({
      data: undefined,
      isLoading: true,
      isError: false,
      error: null,
      refetch: vi.fn().mockResolvedValue({}),
    } as never)
    mockLoaded.mockReturnValue({
      data: undefined,
      isLoading: true,
      isError: false,
      error: null,
      refetch: vi.fn().mockResolvedValue({}),
    } as never)
    renderPage(<ConsoleStrategies />)
    expect(screen.getByText('正在读取策略目录与运行观察…')).toBeDefined()
    expect(screen.queryByText('没有已安装策略')).toBeNull()
    expect(screen.queryByText('没有运行中的策略')).toBeNull()
  })

  it('策略页请求失败时显示错误态且不另报目录为空（正例）', () => {
    // 两条查询均失败：失败查询的空态必须被错误态取代（round 4 夹具修复：
    // 上一版 loaded 未设 error，其空态属合法展示，不该断言缺失）。
    const errorQuery = {
      data: undefined,
      isLoading: false,
      isError: true,
      error: new Error('registry offline'),
      refetch: vi.fn().mockResolvedValue({}),
    }
    mockedRegistry.mockReturnValue({ ...errorQuery } as never)
    mockLoaded.mockReturnValue({ ...errorQuery, error: new Error('runtime offline') } as never)
    renderPage(<ConsoleStrategies />)
    expect(screen.getByText('策略观察不可用')).toBeDefined()
    expect(screen.queryByText('没有已安装策略')).toBeNull()
    expect(screen.queryByText('没有运行中的策略')).toBeNull()
  })
})

describe('READ-02-2 round5：兼容 loaded.running 不得覆盖新运行事实失效', () => {
  beforeEach(() => {
    mockedRegistry.mockReset()
    mockLoaded.mockReset()
    mockedUseConsoleFoundation.mockReset()
    mockedApiGet.mockReset()
    mockedGetReport.mockReset()
  })

  it('新运行事实过期/失联时，loaded.status=running 只作为历史观察展示', () => {
    const staleFacts: ConsoleRuntimeFacts = {
      ...factsFor('acct-independent'),
      status: 'stale',
      deployment_role: 'UNKNOWN',
      execution_environment: 'UNKNOWN',
      checked_at: new Date(Date.now() - 31_000).toISOString(),
      execution: {
        published: true,
        owner: 'old-owner',
        lease_token: '7',
        observed_at: new Date(Date.now() - 31_000).toISOString(),
        config: { strategy_config_sha256: 'a'.repeat(64), risk_policy_sha256: 'b'.repeat(64) },
        strategy: null,
      },
    }
    mockedUseConsoleFoundation.mockReturnValue({
      facts: staleFacts,
      health: null,
      isLoading: false,
      isRefreshing: false,
      factsError: '运行事实刷新失败，当前显示可能过期',
      healthError: null,
      refetch: vi.fn().mockResolvedValue(undefined),
    })
    mockedRegistry.mockReturnValue(queryResult([]) as never)
    mockLoaded.mockReturnValue(
      queryResult<StrategyRuntimeInfo[]>([
        {
          deployment_id: 'dep-historical-1',
          strategy_id: 'fire-test',
          version: '1',
          status: 'running',
          symbols: ['BTCUSDT'],
          account_id: 'acct-independent',
          venue: 'binance',
          mode: 'demo',
          loaded_at: null,
          started_at: null,
          last_tick_at: null,
          tick_count: 0,
          signal_count: 0,
          error_count: 0,
          last_error: null,
          stop_reason: null,
          config: {},
          blocked_reason: null,
        },
      ]) as never,
    )

    renderPage(<ConsoleStrategies />)
    expect(screen.getByText(/历史观察状态：running（新运行事实不可确认时不代表当前）/)).toBeDefined()
    expect(screen.getByText(/执行端观察已过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).toBeNull()
    expect(screen.queryByText('LIVE')).toBeNull()
    expect(screen.queryByText('PRODUCTION')).toBeNull()
  })
})

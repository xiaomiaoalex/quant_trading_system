/**
 * 独立测试员 round 1→4：只读基础前端反例（读取契约/hook/导航/登录清理）。
 *
 * 期望值来源：docs/INTERFACE_CONTRACTS.md 13.21、docs/PROJECT_ARCHITECTURE.md 8.7、
 * docs/QUANT_CONSOLE_REDESIGN_RFC.md（2026-11-22 修订）与
 * artifacts/quant-console/20261122/phase-read-foundation/parent-review-round1.md
 * （round 4 追加：后端 status 判定优先、READ-02-2 部署角色/环境来源与 Zod 边界）。
 * 不取自被测实现的回答；mock 仅隔离 HTTP 层，不改变被测组件/hook 行为。
 */
import { render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { ReactElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { Sidebar } from '@/components/layout/Sidebar'
import { RuntimeFactsPanel } from '@/components/console/RuntimeFactsPanel'
import { HealthReasonsPanel } from '@/components/console/HealthReasonsPanel'
import { LoginGate } from '@/components/auth/LoginGate'
import { useConsoleFoundation, consoleFoundationKeys } from '@/hooks/useConsoleFoundation'
import { consoleFoundationAPI } from '@/api/consoleFoundation'
import { apiGet, APIClient } from '@/api/client'
import { authAPI } from '@/api'
import type { ConsoleRuntimeFacts, TradingHealth } from '@/contracts/consoleFoundation'
import type * as ClientModule from '@/api/client'
import type * as ConsoleFoundationModule from '@/api/consoleFoundation'

vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof ClientModule>()),
  apiGet: vi.fn(),
}))

vi.mock('@/api/consoleFoundation', () => ({
  consoleFoundationAPI: {
    getRuntimeFacts: vi.fn(),
  },
}))

vi.mock('@/api', () => ({
  authAPI: {
    me: vi.fn(),
    login: vi.fn(),
    logout: vi.fn(),
  },
}))

const mockedGetRuntimeFacts = vi.mocked(consoleFoundationAPI.getRuntimeFacts)
const mockedApiGet = vi.mocked(apiGet)
const mockedMe = vi.mocked(authAPI.me)

function baseFacts(overrides: Partial<ConsoleRuntimeFacts> = {}): ConsoleRuntimeFacts {
  return {
    status: 'unknown',
    deployment_role: 'PREVIEW',
    execution_environment: 'UNKNOWN',
    account_id: 'acct-independent',
    checked_at: null,
    release: { release_id: 'rel-1', commit: 'abc', image_digest: '', environment: '' },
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
    ...overrides,
  }
}

function renderWithClient(ui: ReactElement, queryClient?: QueryClient) {
  const client = queryClient ?? new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return {
    queryClient: client,
    ...render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>),
  }
}

describe('六域导航稳定 URL 与当前项标记（READ-01/READ-08）', () => {
  it.each(['/overview', '/strategies', '/trading', '/data', '/research', '/risk'])(
    '%s 上六个入口链接与唯一 aria-current',
    (path) => {
      const result = render(
        <MemoryRouter initialEntries={[path]}>
          <Sidebar mobileOpen onCloseMobile={() => {}} />
        </MemoryRouter>,
      )
      const links = screen.getAllByRole('link')
      expect(links.map((link) => link.getAttribute('href'))).toEqual([
        '/overview',
        '/strategies',
        '/trading',
        '/data',
        '/research',
        '/risk',
      ])
      const currents = links.filter((link) => link.getAttribute('aria-current') === 'page')
      expect(currents).toHaveLength(1)
      expect(currents[0]?.getAttribute('href')).toBe(path)
      // 键盘可达：链接不得被移出焦点顺序，且保留可见焦点样式
      for (const link of links) {
        expect(link.getAttribute('tabindex')).not.toBe('-1')
        expect(link.className).toContain('focus-visible:ring')
        link.blur()
      }
      const nav = screen.getByRole('navigation', { name: '六个一级入口' })
      expect(nav).toBeDefined()
      // 窄屏行为复用现有视觉系统：移动端 backdrop 与断点平移类
      const backdrop = nav.ownerDocument.querySelector('.sidebar-backdrop')
      expect(backdrop?.className).toContain('md:hidden')
      expect(backdrop?.getAttribute('aria-hidden')).toBe('true')
      expect(nav.parentElement?.className).toContain('md:translate-x-0')
      expect(nav.parentElement?.className).toContain('motion-reduce:transition-none')
      result.unmount()
    },
  )
})

describe('运行事实面板：未知与过期不冒充事实（READ-02/READ-05）', () => {
  beforeEach(() => {
    vi.useRealTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('执行环境未知时显示未知且不默认 Demo', () => {
    render(<RuntimeFactsPanel facts={baseFacts()} />)
    expect(screen.queryByText('DEMO')).toBeNull()
    expect(screen.getByText('没有可信证据，不默认 Demo')).toBeDefined()
  })

  it('后端判定 current（含有效租约）时显示截断摘要且不泄露完整哈希', () => {
    // parent-review READ-05-1：current 由后端 status 判定（新鲜 + 有效租约），
    // 前端不再用仅客户端 30s 窗口自行确认；夹具 status 必须为 'current'。
    const facts = baseFacts({
      status: 'current',
      execution: {
        published: true,
        owner: 'exec-owner-1',
        lease_token: 'token-1',
        observed_at: new Date().toISOString(),
        config: {
          strategy_config_sha256: 'a'.repeat(64),
          risk_policy_sha256: 'b'.repeat(64),
        },
        strategy: null,
      },
    })
    render(<RuntimeFactsPanel facts={facts} />)
    expect(screen.getByText('aaaaaaaaaaaa…')).toBeDefined()
    expect(screen.queryByText('a'.repeat(64))).toBeNull()
    expect(screen.queryByText('b'.repeat(64))).toBeNull()
  })

  it('后端 status=stale 优先于前端时钟：新鲜 observed_at 也不冒充当前有效', () => {
    // parent-review READ-05-1 反例：仅客户端时间窗判定被废除；
    // 后端（含租约验证）判定过期时，前端不得用本地时钟重新判新鲜。
    const freshObservedAt = new Date().toISOString()
    const facts = baseFacts({
      status: 'stale',
      checked_at: freshObservedAt,
      execution: {
        published: true,
        owner: 'exec-owner-1',
        lease_token: 'token-1',
        observed_at: freshObservedAt,
        config: {
          strategy_config_sha256: 'a'.repeat(64),
          risk_policy_sha256: 'b'.repeat(64),
        },
        strategy: null,
      },
    })
    render(<RuntimeFactsPanel facts={facts} />)
    expect(screen.getByText(/过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).toBeNull()
  })

  it('过期观察（手算 31 秒前）隐藏摘要并显示过期横幅', () => {
    const staleObservedAt = new Date(Date.now() - 31_000).toISOString()
    const facts = baseFacts({
      checked_at: staleObservedAt,
      execution: {
        published: true,
        owner: 'exec-owner-1',
        lease_token: 'token-1',
        observed_at: staleObservedAt,
        config: {
          strategy_config_sha256: 'a'.repeat(64),
          risk_policy_sha256: 'b'.repeat(64),
        },
        strategy: null,
      },
    })
    render(<RuntimeFactsPanel facts={facts} />)
    expect(screen.getByText(/过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).toBeNull()
  })

  it('已发布但租约 token 缺失时同样不可确认为当前', () => {
    const facts = baseFacts({
      execution: {
        published: true,
        owner: 'exec-owner-1',
        lease_token: null,
        observed_at: new Date().toISOString(),
        config: {
          strategy_config_sha256: 'a'.repeat(64),
          risk_policy_sha256: 'b'.repeat(64),
        },
        strategy: null,
      },
    })
    render(<RuntimeFactsPanel facts={facts} />)
    expect(screen.getByText(/过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
  })

  it('READ-02-2：部署用途与执行环境来自 Execution 发布事实，Control 侧 demo 不暗示 DEMO', () => {
    // parent-review-round3 后统一当前性判定：环境/角色只有 status=current 且观察未过期才展示。
    // 这是 fixture 适配，不断言不变：固定时钟并把 observed_at 放在同一 t0，保持 current。
    const clockStart = Date.parse('2026-11-25T00:00:00.000Z')
    vi.useFakeTimers()
    vi.setSystemTime(clockStart)
    const facts = baseFacts({
      status: 'current',
      deployment_role: 'PRODUCTION',
      execution_environment: 'LIVE',
      checked_at: new Date(clockStart).toISOString(),
      release: { release_id: 'rel-1', commit: 'abc', image_digest: '', environment: 'demo' },
      execution: {
        published: true,
        owner: 'exec-owner-1',
        lease_token: 'token-1',
        observed_at: new Date(clockStart).toISOString(),
        config: {
          strategy_config_sha256: 'a'.repeat(64),
          risk_policy_sha256: 'b'.repeat(64),
        },
        strategy: null,
      },
    })
    render(<RuntimeFactsPanel facts={facts} />)
    expect(screen.getByText('PRODUCTION')).toBeDefined()
    expect(screen.getByText('LIVE')).toBeDefined()
    expect(screen.queryByText('DEMO')).toBeNull()
  })

  it('READ-02-2：未知部署用途经真实 Zod 边界必须被拒绝而非静默接受', async () => {
    // 反例：旧契约仅接受 PREVIEW 字面量；新契约枚举 [PREVIEW, DEMO, LIVE,
    // PRODUCTION, UNKNOWN]，任意其他字符串（STAGING）不得通过 API 边界。
    function Harness() {
      const { facts, factsError } = useConsoleFoundation()
      return (
        <div>
          <div data-testid="facts-state">{facts ? 'facts' : 'none'}</div>
          {factsError ? <div role="alert">{factsError}</div> : null}
        </div>
      )
    }
    const invalid = baseFacts() as unknown as Record<string, unknown>
    invalid.deployment_role = 'STAGING'
    const actual = await vi.importActual<typeof ConsoleFoundationModule>('@/api/consoleFoundation')
    const getSpy = vi
      .spyOn(APIClient.prototype as unknown as { get: (url: string) => Promise<unknown> }, 'get')
      .mockImplementation(() => Promise.resolve(invalid))
    try {
      mockedGetRuntimeFacts.mockImplementation(() => actual.consoleFoundationAPI.getRuntimeFacts())
      renderWithClient(<Harness />)
      await waitFor(
        () => {
          const alerts = screen.getAllByRole('alert')
          expect(alerts.map((alert) => alert.textContent ?? '').join('|')).toContain(
            'Console runtime facts schema mismatch',
          )
        },
        { timeout: 4000 },
      )
      expect(screen.getByTestId('facts-state').textContent).toBe('none')
    } finally {
      getSpy.mockRestore()
      mockedGetRuntimeFacts.mockReset()
    }
  })
})

describe('useConsoleFoundation：401/断网/错误 DTO/合法 503 分别处理（READ-03）', () => {
  function Harness() {
    const { facts, health, factsError, healthError, isLoading } = useConsoleFoundation()
    return (
      <div>
        {isLoading ? <div>loading</div> : null}
        <div data-testid="facts-state">{facts ? `published=${facts.execution.published}` : 'none'}</div>
        {factsError ? <div role="alert">{factsError}</div> : null}
        <HealthReasonsPanel health={health} error={healthError} />
      </div>
    )
  }

  beforeEach(() => {
    mockedGetRuntimeFacts.mockReset()
    mockedApiGet.mockReset()
  })

  it('401 呈现 HTTP_401 错误且不渲染伪造的空事实', async () => {
    mockedGetRuntimeFacts.mockRejectedValue({ code: 'HTTP_401', message: 'Authentication required' })
    renderWithClient(<Harness />)
    await waitFor(
      () => {
        // 轮询而非取首个 alert：facts 与 health 两条查询的错误提示渲染时序不同
        const alerts = screen.getAllByRole('alert')
        expect(alerts.map((alert) => alert.textContent ?? '').join('|')).toContain('HTTP_401')
      },
      { timeout: 4000 },
    )
    expect(screen.getByTestId('facts-state').textContent).toBe('none')
  })

  it('断网呈现 NETWORK_ERROR 且不假空成功', async () => {
    mockedGetRuntimeFacts.mockRejectedValue({
      code: 'NETWORK_ERROR',
      message: 'Unable to reach server. Check your connection.',
    })
    renderWithClient(<Harness />)
    await waitFor(
      () => {
        const alerts = screen.getAllByRole('alert')
        expect(alerts.map((alert) => alert.textContent ?? '').join('|')).toContain('NETWORK_ERROR')
      },
      { timeout: 4000 },
    )
    expect(screen.getByTestId('facts-state').textContent).toBe('none')
  })

  it('错误 DTO（未知执行环境枚举）触发契约异常而非静默接受', async () => {
    // 经真实 API 层（consoleFoundationAPI.getRuntimeFacts 的 Zod 解析分支）产生错误：
    // 通过 APIClient.prototype.get 注入非法 DTO，mock 的 getRuntimeFacts call-through 到真实实现。
    const invalid = baseFacts() as unknown as Record<string, unknown>
    invalid.execution_environment = 'PAPER'
    const actual = await vi.importActual<typeof ConsoleFoundationModule>('@/api/consoleFoundation')
    // 持久实现而非 *Once：facts 查询 retry:1 会在第二次尝试时消耗掉一次性 stub，
    // 使 queryFn 返回 undefined 并以 "data is undefined" 作最终错误，掩盖目标契约错误。
    const getSpy = vi
      .spyOn(APIClient.prototype as unknown as { get: (url: string) => Promise<unknown> }, 'get')
      .mockImplementation(() => Promise.resolve(invalid))
    try {
      mockedGetRuntimeFacts.mockImplementation(() => actual.consoleFoundationAPI.getRuntimeFacts())
      renderWithClient(<Harness />)
      await waitFor(
        () => {
          const alerts = screen.getAllByRole('alert')
          expect(alerts.map((alert) => alert.textContent ?? '').join('|')).toContain(
            'Console runtime facts schema mismatch',
          )
        },
        { timeout: 4000 },
      )
      expect(screen.getByTestId('facts-state').textContent).toBe('none')
    } finally {
      getSpy.mockRestore()
      mockedGetRuntimeFacts.mockReset()
    }
  })

  it('合法 503 DTO 保留 reasons 与发布身份并渲染 BLOCKED', async () => {
    const health: TradingHealth = {
      status: 'blocked',
      ready: false,
      reasons: ['EXECUTION_INSTANCE_UNAVAILABLE'],
      release: { release_id: 'rel-1', commit: 'abc', image_digest: '', environment: '' },
    }
    mockedGetRuntimeFacts.mockResolvedValue(baseFacts())
    // 真实 axios 通过 validateStatus 把合法 503 作为可解析响应返回；
    // 旧夹具直接拒绝并携带 response，实际拦截器不会产生该形状（浏览器检查
    // 复现了 503 被误报为读取失败的缺陷）。这里按真实传输语义实现。
    mockedApiGet.mockImplementation((async (
      _url: string,
      config?: { validateStatus?: (status: number) => boolean },
    ) => {
      if (config?.validateStatus?.(503)) return health
      throw { code: 'HTTP_503', message: 'Request failed with status code 503' }
    }) as never)
    renderWithClient(<Harness />)
    await screen.findByText('EXECUTION_INSTANCE_UNAVAILABLE', {}, { timeout: 4000 })
    expect(screen.getByText('BLOCKED')).toBeDefined()
    expect(screen.getByText(/发布身份：rel-1 \/ abc/)).toBeDefined()
    expect(screen.getByTestId('facts-state').textContent).toBe('published=false')
  })
})

describe('LoginGate：401 清理会话缓存（READ-07）', () => {
  beforeEach(() => {
    mockedMe.mockReset()
  })

  it('401 时 queryClient.clear() 移除预置的 console 缓存', async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    queryClient.setQueryData(consoleFoundationKeys.facts(), { marker: 'session-data' })
    mockedMe.mockRejectedValue({ code: 'HTTP_401', message: 'Authentication required' })
    renderWithClient(<LoginGate><div>console</div></LoginGate>, queryClient)
    await screen.findByLabelText('Password')
    await waitFor(() => {
      expect(queryClient.getQueryData(consoleFoundationKeys.facts())).toBeUndefined()
    })
  })
})

describe('READ-05-1 round5：联合当前性判定与 fake-clock 到期降级', () => {
  const t0 = Date.parse('2026-11-23T00:00:00.000Z')
  const observedAt = new Date(t0).toISOString()

  function currentFacts(observed: string): ConsoleRuntimeFacts {
    return baseFacts({
      status: 'current',
      checked_at: observed,
      execution: {
        published: true,
        owner: 'exec-owner-1',
        lease_token: '7',
        observed_at: observed,
        config: {
          strategy_config_sha256: 'a'.repeat(64),
          risk_policy_sha256: 'b'.repeat(64),
        },
        strategy: null,
      },
    })
  }

  it('current 缓存自然到期且请求挂起：摘要降级为历史，不等待下一次成功响应', () => {
    const facts = currentFacts(observedAt)
    const view = render(<RuntimeFactsPanel facts={facts} now={t0} />)
    expect(screen.getByText('aaaaaaaaaaaa…')).toBeDefined()
    expect(screen.getByText('bbbbbbbbbbbb…')).toBeDefined()

    view.rerender(<RuntimeFactsPanel facts={facts} now={t0 + 31_000} requestActive />)
    expect(screen.getByText(/执行端观察已过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).toBeNull()
  })

  it('current 缓存自然到期且离线刷新失败：不得继续展示当前配置摘要', () => {
    const facts = currentFacts(observedAt)
    const view = render(<RuntimeFactsPanel facts={facts} now={t0} />)
    expect(screen.getByText('aaaaaaaaaaaa…')).toBeDefined()

    view.rerender(<RuntimeFactsPanel facts={facts} now={t0 + 31_000} refreshFailed />)
    expect(screen.getByText(/执行端观察已过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
  })

  it('current + 未来观测时间：客户端不得因服务端 status 直通而标为当前', () => {
    const futureObservedAt = new Date(t0 + 60_000).toISOString()
    const facts = currentFacts(futureObservedAt)
    render(<RuntimeFactsPanel facts={facts} now={t0} />)
    expect(screen.getByText(/执行端观察已过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).toBeNull()
  })

  it('current + 刷新失败：即使尚未自然到期，当前性也必须降级', () => {
    const facts = currentFacts(observedAt)
    render(<RuntimeFactsPanel facts={facts} now={t0} refreshFailed />)
    expect(screen.getByText(/执行端观察已过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).toBeNull()
  })

  it('服务端 status=unknown 时，新鲜 observed_at 不得被客户端升级为 current', () => {
    const facts = baseFacts({
      status: 'unknown',
      checked_at: observedAt,
      execution: currentFacts(observedAt).execution,
    })
    render(<RuntimeFactsPanel facts={facts} now={t0} />)
    expect(screen.getByText(/执行端观察已过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
  })
})

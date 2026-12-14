/**
 * 独立测试员：父级 round3 未解后的真实消费路径反例矩阵。
 *
 * 本文件只使用真实 RuntimeFactsPanel，不改生产代码、契约、既有断言或全局 fixtures：
 * - READ-05-1：不传 now、不 rerender、不改 props、无新网络响应，仅 fake-clock 到期。
 * - READ-02-2：current/LIVE/PRODUCTION + refreshFailed，不提前 mock UNKNOWN。
 * - 修复后完整矩阵：offline/network pause、online/focus/visibilitychange 恢复后重新判定、
 *   future observed_at、server status unknown、卸载 timer 清理、正常后台刷新不闪烁。
 *
 * 期望来源：parent-review-round3.md、parent-round3.test.tsx、
 * docs/QUANT_CONSOLE_REDESIGN_RFC.md §2/§5 与 work-order READ-02/READ-03/READ-05。
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen } from '@testing-library/react'
import { RuntimeFactsPanel } from '@/components/console/RuntimeFactsPanel'
import type { ConsoleRuntimeFacts } from '@/contracts/consoleFoundation'

const clockStart = new Date('2026-11-25T00:00:00.000Z')

function currentFacts(): ConsoleRuntimeFacts {
  return {
    status: 'current',
    deployment_role: 'PRODUCTION',
    execution_environment: 'LIVE',
    account_id: 'post-parent-round3-probe',
    checked_at: clockStart.toISOString(),
    execution: {
      published: true,
      owner: 'owner-current',
      lease_token: '7',
      observed_at: clockStart.toISOString(),
      config: {
        strategy_config_sha256: 'a'.repeat(64),
        risk_policy_sha256: 'b'.repeat(64),
      },
      strategy: null,
    },
    control_admission: {
      policy_source: 'CONTROL_LOCAL_CONFIG',
      policy_sha256: null,
      observed_at: null,
    },
    release: {},
  }
}

function factsAt(observedAt: string, status = 'current'): ConsoleRuntimeFacts {
  const facts = currentFacts()
  return {
    ...facts,
    status,
    checked_at: observedAt,
    execution: { ...facts.execution, observed_at: observedAt },
  }
}

async function fireWindowEvent(type: string) {
  await act(async () => {
    window.dispatchEvent(new Event(type))
  })
}

async function fireDocumentEvent(type: string) {
  await act(async () => {
    document.dispatchEvent(new Event(type))
  })
}

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('父级 round3 反例：真实 RuntimeFactsPanel 当前字节复现', () => {
  it('READ-05-1：没有 prop 更新、没有新响应时，仅时间流逝必须让缓存摘要消失', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(clockStart)

    const facts = currentFacts()
    render(<RuntimeFactsPanel facts={facts} />)

    expect(screen.queryByText('aaaaaaaaaaaa…')).not.toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).not.toBeNull()

    // 唯一外部事件是虚拟时钟推进；不 rerender、不改 props、没有网络响应。
    await act(async () => {
      await vi.advanceTimersByTimeAsync(31_000)
    })

    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).toBeNull()
  })

  it('READ-02-2：刷新失败时缓存的 LIVE/PRODUCTION 不得继续作为当前事实展示', () => {
    vi.useFakeTimers()
    vi.setSystemTime(clockStart)

    // 输入仍是后端判定 current 且环境为 LIVE/PRODUCTION 的真实消费事实；只声明刷新失败。
    const facts = currentFacts()
    render(<RuntimeFactsPanel facts={facts} refreshFailed />)

    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).toBeNull()
    expect(screen.queryByText('LIVE')).toBeNull()
    expect(screen.queryByText('PRODUCTION')).toBeNull()
  })
})

describe('修复后完整矩阵：真实消费路径的暂停、恢复、边界与生命周期', () => {
  it('network pause：挂载时 navigator.onLine=false 与 offline 事件都不能保留当前标签', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(clockStart)
    const original = Object.getOwnPropertyDescriptor(navigator, 'onLine')
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: false })
    try {
      const facts = currentFacts()
      render(<RuntimeFactsPanel facts={facts} />)

      expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
      expect(screen.queryByText('LIVE')).toBeNull()
      expect(screen.queryByText('PRODUCTION')).toBeNull()

      await fireWindowEvent('online')
      expect(screen.queryByText('aaaaaaaaaaaa…')).not.toBeNull()
      expect(screen.queryByText('LIVE')).not.toBeNull()
      expect(screen.queryByText('PRODUCTION')).not.toBeNull()

      await fireWindowEvent('offline')
      expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
      expect(screen.queryByText('LIVE')).toBeNull()
      expect(screen.queryByText('PRODUCTION')).toBeNull()
    } finally {
      if (original) Object.defineProperty(navigator, 'onLine', original)
      else Reflect.deleteProperty(navigator, 'onLine')
    }
  })

  it('offline 期间自然到期后，online 事件不得把过期观察恢复为当前', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(clockStart)
    const facts = currentFacts()
    render(<RuntimeFactsPanel facts={facts} />)
    expect(screen.queryByText('aaaaaaaaaaaa…')).not.toBeNull()

    await fireWindowEvent('offline')
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(31_000)
    })
    await fireWindowEvent('online')

    expect(screen.getByText(/执行端观察已过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).toBeNull()
    expect(screen.queryByText('LIVE')).toBeNull()
    expect(screen.queryByText('PRODUCTION')).toBeNull()
  })

  it('focus/visibilitychange 恢复后重新判定；到期仍由真实 timer 驱动，不靠 rerender', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(clockStart)
    const facts = currentFacts()
    render(<RuntimeFactsPanel facts={facts} />)
    expect(screen.queryByText('aaaaaaaaaaaa…')).not.toBeNull()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000)
    })
    await fireWindowEvent('focus')
    await fireDocumentEvent('visibilitychange')
    expect(screen.queryByText('aaaaaaaaaaaa…')).not.toBeNull()
    expect(screen.queryByText('LIVE')).not.toBeNull()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(11_000)
    })
    expect(screen.getByText(/执行端观察已过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('LIVE')).toBeNull()
    expect(screen.queryByText('PRODUCTION')).toBeNull()
  })

  it('future observed_at：即使 status=current 且 hash 新鲜，未来时间也不得标当前', () => {
    vi.useFakeTimers()
    vi.setSystemTime(clockStart)
    const future = new Date(clockStart.getTime() + 60_000).toISOString()
    render(<RuntimeFactsPanel facts={factsAt(future)} />)

    expect(screen.getByText(/执行端观察已过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).toBeNull()
    expect(screen.queryByText('LIVE')).toBeNull()
    expect(screen.queryByText('PRODUCTION')).toBeNull()
  })

  it('server status=unknown：新鲜 observed_at 也不得被客户端升级为当前', () => {
    vi.useFakeTimers()
    vi.setSystemTime(clockStart)
    const fresh = clockStart.toISOString()
    render(<RuntimeFactsPanel facts={factsAt(fresh, 'unknown')} />)

    expect(screen.getByText(/执行端观察已过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('LIVE')).toBeNull()
    expect(screen.queryByText('PRODUCTION')).toBeNull()
  })

  it('正常后台刷新进行中不等于失联/失败，不得造成当前事实闪烁', () => {
    vi.useFakeTimers()
    vi.setSystemTime(clockStart)
    const facts = currentFacts()
    render(<RuntimeFactsPanel facts={facts} requestActive />)

    expect(screen.queryByText(/执行端观察已过期或租约身份不可确认/)).toBeNull()
    expect(screen.queryByText('aaaaaaaaaaaa…')).not.toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).not.toBeNull()
    expect(screen.queryByText('LIVE')).not.toBeNull()
    expect(screen.queryByText('PRODUCTION')).not.toBeNull()
  })

  it('卸载时清理 observation deadline timer，不留待触发的 setState', () => {
    vi.useFakeTimers()
    vi.setSystemTime(clockStart)
    const before = vi.getTimerCount()
    const view = render(<RuntimeFactsPanel facts={currentFacts()} />)
    expect(vi.getTimerCount()).toBeGreaterThan(before)

    view.unmount()
    expect(vi.getTimerCount()).toBe(before)
  })
})

describe('父级 round4 截止边界：timer 与闭区间语义必须一致', () => {
  it('READ-05-1 边界：30000ms 回调提交后继续流逝，摘要/环境/用途必须失效', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(clockStart)

    const facts = currentFacts()
    render(<RuntimeFactsPanel facts={facts} />)

    expect(screen.queryByText('aaaaaaaaaaaa…')).not.toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).not.toBeNull()
    expect(screen.queryByText('LIVE')).not.toBeNull()
    expect(screen.queryByText('PRODUCTION')).not.toBeNull()

    // 第一个 act 在回调截止时提交一次 React 更新；闭区间下此刻仍为 current。
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000)
    })
    expect(screen.queryByText('aaaaaaaaaaaa…')).not.toBeNull()
    expect(screen.queryByText('LIVE')).not.toBeNull()
    expect(screen.queryByText('PRODUCTION')).not.toBeNull()

    // 唯一变化是时间继续流逝；不得依赖 rerender、props 变化或网络响应才能降级。
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000)
    })
    expect(screen.getByText(/执行端观察已过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('bbbbbbbbbbbb…')).toBeNull()
    expect(screen.queryByText('LIVE')).toBeNull()
    expect(screen.queryByText('PRODUCTION')).toBeNull()
  })

  it('READ-05-1 边界：30000ms 时仍有待触发 timer，卸载必须清理', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(clockStart)
    const before = vi.getTimerCount()

    const view = render(<RuntimeFactsPanel facts={currentFacts()} />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000)
    })

    expect(screen.queryByText('aaaaaaaaaaaa…')).not.toBeNull()
    expect(vi.getTimerCount()).toBeGreaterThan(before)

    view.unmount()
    expect(vi.getTimerCount()).toBe(before)
  })

  it('READ-05-1 边界：新观察重排 deadline，旧 deadline 不得提前失效新观察', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(clockStart)

    const view = render(<RuntimeFactsPanel facts={currentFacts()} />)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000)
    })
    expect(screen.queryByText('aaaaaaaaaaaa…')).not.toBeNull()

    // 这里的 rerender 只用于交付一份新的 observed_at，不用于证明旧观察过期。
    const refreshedAt = new Date(clockStart.getTime() + 30_000).toISOString()
    await act(async () => {
      view.rerender(<RuntimeFactsPanel facts={factsAt(refreshedAt)} />)
    })
    expect(screen.queryByText('aaaaaaaaaaaa…')).not.toBeNull()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000)
    })
    expect(screen.queryByText('aaaaaaaaaaaa…')).not.toBeNull()
    expect(screen.queryByText('LIVE')).not.toBeNull()
    expect(screen.queryByText('PRODUCTION')).not.toBeNull()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_001)
    })
    expect(screen.getByText(/执行端观察已过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.queryByText('LIVE')).toBeNull()
    expect(screen.queryByText('PRODUCTION')).toBeNull()
  })
})

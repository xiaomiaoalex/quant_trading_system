import { describe, expect, it, vi, beforeEach } from 'vitest'
import { apiGet } from '@/api/client'
import { readTradingHealth } from '@/hooks/useConsoleFoundation'

vi.mock('@/api/client', async importOriginal => {
  const actual = (await importOriginal()) as Record<string, unknown>
  return { ...actual, apiGet: vi.fn() }
})

const mockedApiGet = vi.mocked(apiGet)

const blockedHealth = {
  status: 'blocked' as const,
  ready: false,
  reasons: ['EXECUTION_INSTANCE_UNAVAILABLE', 'RECONCILIATION_INCOMPLETE'],
  account_id: 'acct',
  release: {
    release_id: 'rel-1',
    commit: 'abc',
    image_digest: 'sha256:1',
    environment: 'preview',
  },
}

describe('readTradingHealth', () => {
  beforeEach(() => {
    mockedApiGet.mockReset()
  })

  it('把合法 503 业务 DTO 解析为阻断事实，而不是通用网络错误', async () => {
    mockedApiGet.mockResolvedValue(blockedHealth)
    const health = await readTradingHealth()
    expect(health.status).toBe('blocked')
    expect(health.reasons).toEqual([
      'EXECUTION_INSTANCE_UNAVAILABLE',
      'RECONCILIATION_INCOMPLETE',
    ])
    expect(health.release.release_id).toBe('rel-1')
    const config = mockedApiGet.mock.calls[0]?.[1] as {
      validateStatus?: (status: number) => boolean
    }
    expect(config.validateStatus?.(200)).toBe(true)
    expect(config.validateStatus?.(503)).toBe(true)
    expect(config.validateStatus?.(401)).toBe(false)
    expect(config.validateStatus?.(500)).toBe(false)
  })

  it('503 但 DTO 漂移时抛契约错误，不回落为空原因或 READY', async () => {
    mockedApiGet.mockResolvedValue({ ...blockedHealth, reasons: 'not-an-array' })
    await expect(readTradingHealth()).rejects.toThrow(/schema mismatch/)
  })

  it('401/网络错误保持拒绝', async () => {
    mockedApiGet.mockRejectedValue({ code: 'HTTP_401', message: 'Authentication required' })
    try {
      await readTradingHealth()
      throw new Error('expected rejection')
    } catch (error) {
      expect((error as { code?: string }).code).toBe('HTTP_401')
    }
  })
})

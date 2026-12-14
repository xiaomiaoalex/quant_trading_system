import { describe, expect, it } from 'vitest'
import {
  ConsoleRuntimeFactsSchema,
  TradingHealthSchema,
  isExecutionObservationCurrent,
  type ConsoleRuntimeFacts,
} from '@/contracts/consoleFoundation'

function facts(overrides: Partial<ConsoleRuntimeFacts> = {}): ConsoleRuntimeFacts {
  return {
    status: 'unknown',
    deployment_role: 'PREVIEW',
    execution_environment: 'UNKNOWN',
    account_id: 'acct',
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
    ...overrides,
  }
}

describe('console foundation read contracts', () => {
  it('accepts unknown execution facts without inventing demo or ready', () => {
    const parsed = ConsoleRuntimeFactsSchema.safeParse(facts())
    expect(parsed.success).toBe(true)
    if (parsed.success) {
      expect(parsed.data.execution_environment).toBe('UNKNOWN')
      expect(parsed.data.execution.owner).toBeNull()
      expect(parsed.data.execution.config.strategy_config_sha256).toBeNull()
    }
  })

  it('rejects an unknown execution environment instead of treating it as demo', () => {
    const parsed = ConsoleRuntimeFactsSchema.safeParse({
      ...facts(),
      execution_environment: 'PAPER',
    })
    expect(parsed.success).toBe(false)
  })

  it('keeps legal health 503 reasons and release identity separate from runtime facts', () => {
    const parsed = TradingHealthSchema.safeParse({
      status: 'blocked',
      ready: false,
      reasons: ['EXECUTION_INSTANCE_UNAVAILABLE'],
      release: {
        release_id: 'rel-1',
        commit: 'abc',
        image_digest: 'sha256:1',
        environment: '',
      },
    })
    expect(parsed.success).toBe(true)
    if (parsed.success) {
      expect(parsed.data.reasons).toEqual(['EXECUTION_INSTANCE_UNAVAILABLE'])
      expect(parsed.data.release.commit).toBe('abc')
    }
    expect(TradingHealthSchema.safeParse({ status: 'blocked', ready: false }).success).toBe(false)
  })

  it('does not treat an old observation as current', () => {
    expect(
      isExecutionObservationCurrent(
        facts({
          execution: {
            published: true,
            owner: 'owner-1',
            lease_token: 'token-1',
            observed_at: '2020-01-01T00:00:00Z',
            config: { strategy_config_sha256: 's', risk_policy_sha256: 'r' },
            strategy: null,
          },
        }).execution,
      ),
    ).toBe(false)
  })

  it('does not treat an unpublished or partial observation as current', () => {
    expect(isExecutionObservationCurrent(facts().execution)).toBe(false)
    expect(
      isExecutionObservationCurrent({
        ...facts().execution,
        published: true,
        owner: 'owner-1',
        observed_at: new Date().toISOString(),
      }),
    ).toBe(false)
  })
})

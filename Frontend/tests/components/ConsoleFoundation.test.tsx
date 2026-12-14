import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import { Sidebar } from '@/components/layout/Sidebar'
import { RuntimeFactsPanel } from '@/components/console/RuntimeFactsPanel'
import { HealthReasonsPanel } from '@/components/console/HealthReasonsPanel'
import type { ConsoleRuntimeFacts } from '@/contracts/consoleFoundation'

function facts(observedAt: string): ConsoleRuntimeFacts {
  return {
    status: 'current',
    deployment_role: 'PREVIEW',
    execution_environment: 'UNKNOWN',
    account_id: 'acct-1',
    checked_at: observedAt,
    release: { release_id: 'rel-1', commit: 'abc', image_digest: '', environment: '' },
    execution: {
      published: true,
      owner: 'owner-1',
      lease_token: 'token-1',
      observed_at: observedAt,
      config: { strategy_config_sha256: 'a'.repeat(64), risk_policy_sha256: 'b'.repeat(64) },
      strategy: null,
    },
    control_admission: {
      policy_source: 'CONTROL_LOCAL_CONFIG',
      policy_sha256: 'c'.repeat(64),
      observed_at: observedAt,
    },
  }
}

describe('console navigation and truthful facts', () => {
  it('renders six stable top-level destinations', () => {
    render(<MemoryRouter initialEntries={['/overview']}><Sidebar /></MemoryRouter>)
    for (const label of ['运行总览', '策略', '交易与资产', '数据管理', '研究与回测', '风险控制']) {
      expect(screen.getByText(label)).toBeDefined()
    }
  })

  it('does not show config digests when the execution observation is stale', () => {
    const staleFacts = { ...facts('2020-01-01T00:00:00Z'), status: 'stale' }
    render(<RuntimeFactsPanel facts={staleFacts as never} />)
    expect(screen.getByText(/过期或租约身份不可确认/)).toBeDefined()
    expect(screen.queryByText('aaaaaaaaaaaa…')).toBeNull()
    expect(screen.getAllByText('未知').length).toBeGreaterThan(0)
  })

  it('shows structured 503 reasons without turning them into success', () => {
    render(
      <HealthReasonsPanel
        health={{
          status: 'blocked',
          ready: false,
          reasons: ['EXECUTION_INSTANCE_UNAVAILABLE'],
          release: { release_id: 'rel-1', commit: 'abc', image_digest: '', environment: '' },
        }}
        error={null}
      />,
    )
    expect(screen.getByText('EXECUTION_INSTANCE_UNAVAILABLE')).toBeDefined()
    expect(screen.getByText('BLOCKED')).toBeDefined()
  })
})

import { describe, expect, it } from 'vitest'
import { ResearchAPI } from '@/api/research'

/**
 * 第四阶段 CLOSE-02：候选/自动组合/分配写入客户端随端点退休一并删除。
 * 这里用运行时属性检查固定“退休方法不可调用”，不是对源码文本的断言。
 */
class TestResearchAPI extends ResearchAPI {
  calls: Array<{ method: 'GET' | 'POST'; url: string }> = []

  protected override async get<T>(url: string): Promise<T> {
    this.calls.push({ method: 'GET', url })
    return [
      {
        strategy_id: 'strategy-1',
        deployment_id: 'deployment-1',
        book_id: 'book:test',
        target_weight: 0.5,
      },
    ] as unknown as T
  }
}

describe('ResearchAPI retired write surface', () => {
  it('does not expose unmounted candidate/autopilot/allocation write clients', () => {
    const api = new ResearchAPI() as unknown as Record<string, unknown>
    for (const name of [
      'listCandidates',
      'getCandidate',
      'createCandidate',
      'deleteCandidate',
      'debugCandidate',
      'runCandidateBacktest',
      'validateCandidate',
      'promoteCandidateToPaper',
      'upsertAllocation',
      'getAutopilotSnapshot',
      'tickAutopilot',
      'listAutopilotDecisions',
    ]) {
      expect(api[name], `${name} must not be callable after the migration`).toBeUndefined()
    }
  })
})

describe('ResearchAPI read projections', () => {
  it('reads the allocation projection from GET /v1/allocations with the expected call shape', async () => {
    const api = new TestResearchAPI()

    const result = await api.listAllocations()

    expect(api.calls).toEqual([{ method: 'GET', url: '/v1/allocations' }])
    expect(result).toHaveLength(1)
    expect(result[0]?.strategy_id).toBe('strategy-1')
    expect(result[0]?.deployment_id).toBe('deployment-1')
  })
})

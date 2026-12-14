import { z } from 'zod'
import { apiGet } from '@/api/client'

/** 只读策略观察端点：资金簿快照与本部署成交明细。 */
export class StrategyObservationAPI {
  async getBooks(accountId: string): Promise<StrategyBookSnapshot[]> {
    const raw = await apiGet<unknown>('/v1/trading/books', {
      params: { account_id: accountId },
    })
    const parsed = z.array(StrategyBookSnapshotSchema).safeParse(raw)
    if (!parsed.success) {
      throw new Error(`books contract mismatch: ${parsed.error.errors.map((e) => e.message).join(', ')}`)
    }
    return parsed.data
  }

  async getExecutions(accountId: string, deploymentId: string): Promise<DeploymentExecution[]> {
    const raw = await apiGet<unknown>('/v1/executions', {
      params: { account_id: accountId, deployment_id: deploymentId },
    })
    const parsed = z.array(DeploymentExecutionSchema).safeParse(raw)
    if (!parsed.success) {
      throw new Error(`executions contract mismatch: ${parsed.error.errors.map((e) => e.message).join(', ')}`)
    }
    return parsed.data
  }
}

const StringMapSchema = z.record(z.string())

export const StrategyBookSnapshotSchema = z.object({
  book_id: z.string(),
  balances: StringMapSchema,
  positions: StringMapSchema,
  held: StringMapSchema,
  available: StringMapSchema,
  equity: z.string().nullable(),
  valuation_complete: z.boolean(),
  valuations: z.record(z.unknown()),
})

export const DeploymentExecutionSchema = z.object({
  execution_key: z.string(),
  cl_ord_id: z.string(),
  exec_id: z.string(),
  ts_ms: z.number(),
  fill_qty: z.string(),
  fill_price: z.string(),
  fee: z.string().nullable(),
  fee_currency: z.string().nullable(),
})

export type StrategyBookSnapshot = z.infer<typeof StrategyBookSnapshotSchema>
export type DeploymentExecution = z.infer<typeof DeploymentExecutionSchema>

export const strategyObservationAPI = new StrategyObservationAPI()

import { z } from 'zod'
import { APIClient } from './client'
import { tradingAPI } from './trading'
import { CommandReceiptSchema } from '@/contracts/tradingCommands'

export const STRATEGY_ACCOUNT = 'binance_spot_demo'

const identifier = z.string().regex(/\S/)
const count = z.number().int().safe().nonnegative()
const timestamp = count.max(8_640_000_000_000_000)
const decimal = z.string().regex(/^-?\d+(?:\.\d+)?(?:[Ee][+-]?\d+)?$/)
  .refine(value => Number.isFinite(Number(value)))
const optionalDecimal = decimal.nullable()

const performanceSchema = z.object({
  initial_equity: optionalDecimal,
  equity: optionalDecimal,
  pnl: optionalDecimal,
  total_return: optionalDecimal,
  max_drawdown: optionalDecimal,
  sharpe: optionalDecimal,
  information_ratio: optionalDecimal,
  benchmark_return: optionalDecimal,
  samples: count,
  as_of_ms: timestamp.nullable(),
  curve: z.array(z.object({ at_ms: timestamp, equity: decimal })),
})

const itemSchema = z.object({
  strategy_id: identifier,
  name: z.string(),
  version: z.string(),
  code_hash: identifier,
  book_id: identifier,
  status: z.enum(['NOT_LOADED', 'LOADED', 'STARTING', 'RUNNING', 'STOPPED', 'BLOCKED']),
  revision: count,
  deployment_id: z.string().nullable(),
  order_qty: optionalDecimal,
  max_exposure_usdt: optionalDecimal,
  available_usdt: decimal,
  position_btc: decimal,
  exposure_usdt: optionalDecimal,
  started_at_ms: timestamp.nullable(),
  stopped_at_ms: timestamp.nullable(),
  warmup_state: z.string().nullable(),
  warmup_remaining: count.nullable(),
  last_bar_ms: timestamp.nullable(),
  bars: count,
  signals: count,
  orders: count,
  fills: count,
  last_signal: z.string().nullable(),
  last_error: z.string().nullable(),
  pending_command_id: identifier.nullable(),
  performance: performanceSchema,
}).refine(item => item.book_id === 'book:' + item.strategy_id, {
  path: ['book_id'], message: '策略与账簿身份不一致',
})

const snapshotSchema = z.object({
  account_id: z.literal(STRATEGY_ACCOUNT),
  owner: identifier,
  lease_token: identifier,
  observed_at_ms: timestamp,
  ready: z.boolean(),
  reasons: z.array(z.string()),
  unallocated_usdt: decimal,
  mark_price: optionalDecimal,
  items: z.array(itemSchema).refine(items =>
    new Set(items.map(item => item.strategy_id)).size === items.length, '策略标识重复'),
})

export type ManagedStrategy = z.infer<typeof itemSchema>
export type StrategySnapshot = z.infer<typeof snapshotSchema>

export type StrategyTerms =
  | { action: 'LOAD' | 'CONFIGURE'; order_qty: string; max_exposure_usdt: string }
  | { action: 'ALLOCATE'; amount_usdt: string }
  | { action: 'START' | 'STOP' }

export type StrategyCommand = StrategyTerms & Pick<StrategySnapshot, 'account_id' | 'owner' | 'lease_token'> & {
  command_id: string
  code_hash: string
  expected_revision: number
}

const path = '/v1/trading/strategies'

export class StrategyManagerAPI extends APIClient {
  async snapshot(): Promise<StrategySnapshot> {
    const parsed = snapshotSchema.safeParse(await this.get<unknown>(path))
    if (!parsed.success) {
      const issue = parsed.error.issues[0]
      throw new Error('策略快照格式异常：' + (issue?.path.join('.') || '根对象') + ' · ' + issue?.message)
    }
    return parsed.data
  }

  async submit(strategyId: string, request: StrategyCommand) {
    const raw = await this.post<unknown>(path + '/' + encodeURIComponent(strategyId) + '/commands', request, {
      validateStatus: status => status === 202,
    })
    const parsed = CommandReceiptSchema.safeParse(raw)
    if (!parsed.success || parsed.data.kind !== 'STRATEGY' || parsed.data.command_id !== request.command_id) {
      throw new Error('策略回执格式或命令身份不符')
    }
    return parsed.data
  }

  async command(commandId: string) {
    const command = await tradingAPI.getCommand(commandId, STRATEGY_ACCOUNT)
    if (command.kind !== 'STRATEGY' || command.command_id !== commandId) {
      throw new Error('查询结果与策略命令身份不符')
    }
    return command
  }
}

export const strategyManagerAPI = new StrategyManagerAPI()

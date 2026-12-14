import { APIClient } from './client'
import type {
  AccountRiskView,
  CommandReceipt,
  OrderSnapshot,
  PlaceOrderRequest,
  TradingMetrics,
} from '@/types'
import {
  CommandReceiptSchema,
  TradingCommandListSchema,
  TradingCommandSchema,
  type CommandReceiptContract,
  type TradingCommand,
  type TradingCommandList,
} from '@/contracts/tradingCommands'

export interface CancelOrderRequest {
  command_id: string
  account_id: string
}

export type TradingControlAction =
  | 'BLOCK_NEW_RISK'
  | 'RESUME_NEW_RISK'
  | 'CANCEL_ALL'
  | 'RECONNECT'
  | 'RESOLVE'

export interface TradingControlRequest {
  command_id: string
  account_id: string
  action: TradingControlAction
  reason?: string
  code?: string
  evidence?: Record<string, unknown>
}

interface ParseSchema<T> {
  safeParse: (value: unknown) => {
    success: boolean
    data?: T
    error?: { issues: Array<{ path: Array<string | number>; message: string }> }
  }
}

function parseCommand<T>(schema: ParseSchema<T>, payload: unknown, label: string): T {
  const parsed = schema.safeParse(payload)
  if (!parsed.success) {
    const detail = parsed.error?.issues
      .map(issue => `${issue.path.join('.') || '<root>'}: ${issue.message}`)
      .join('; ')
    throw new Error(`${label} schema mismatch: ${detail ?? 'unknown'}`)
  }
  return parsed.data as T
}

export class TradingAPI extends APIClient {
  async placeOrder(request: PlaceOrderRequest): Promise<CommandReceipt> {
    return this.post<CommandReceipt>('/v1/trading/orders', request)
  }

  async cancelOrder(clOrdId: string, request: CancelOrderRequest): Promise<CommandReceipt> {
    return this.post<CommandReceipt>(
      `/v1/trading/orders/${encodeURIComponent(clOrdId)}/cancel`,
      request,
    )
  }

  async getCommand(commandId: string, accountId: string): Promise<TradingCommand> {
    const raw = await this.get<unknown>(`/v1/commands/${encodeURIComponent(commandId)}`, {
      params: { account_id: accountId },
    })
    return parseCommand(TradingCommandSchema, raw, 'Trading command')
  }

  async listCommands(
    accountId: string,
    options: { limit?: number; offset?: number } = {},
  ): Promise<TradingCommandList> {
    const raw = await this.get<unknown>('/v1/commands', {
      params: {
        account_id: accountId,
        limit: options.limit ?? 50,
        offset: options.offset ?? 0,
      },
    })
    return parseCommand(TradingCommandListSchema, raw, 'Trading command list')
  }

  async controlCommand(request: TradingControlRequest): Promise<CommandReceiptContract> {
    const raw = await this.post<unknown>('/v1/trading/control', request)
    return parseCommand(CommandReceiptSchema, raw, 'Trading control receipt')
  }

  async listOrders(accountId: string): Promise<OrderSnapshot[]> {
    return this.get<OrderSnapshot[]>('/v1/trading/orders', {
      params: { account_id: accountId },
    })
  }

  async getOrder(clOrdId: string, accountId: string): Promise<OrderSnapshot> {
    return this.get<OrderSnapshot>(`/v1/trading/orders/${encodeURIComponent(clOrdId)}`, {
      params: { account_id: accountId },
    })
  }

  async getRisk(accountId: string): Promise<AccountRiskView> {
    return this.get<AccountRiskView>(
      `/v1/trading/accounts/${encodeURIComponent(accountId)}/risk`,
    )
  }

  async getMetrics(accountId: string): Promise<TradingMetrics> {
    return this.get<TradingMetrics>('/v1/trading/metrics', {
      params: { account_id: accountId },
    })
  }
}

export const tradingAPI = new TradingAPI()

import { describe, expect, it } from 'vitest'
import { TradingAPI } from '@/api/trading'

class TestTradingAPI extends TradingAPI {
  calls: Array<{ method: 'GET' | 'POST'; url: string; data?: unknown; config?: unknown }> = []

  protected override async get<T>(url: string, config?: unknown): Promise<T> {
    this.calls.push({ method: 'GET', url, config })
    if (url === '/v1/commands') {
      return {
        items: [this.commandRecord()],
        total: 1,
        limit: 10,
        offset: 0,
        has_more: false,
      } as T
    }
    return this.commandRecord() as T
  }

  private commandRecord() {
    return {
      command_id: 'cancel-1',
      cl_ord_id: 'qts-1',
      kind: 'CANCEL',
      status: 'CONFIRMED',
      order_status: 'OPEN',
      error: '',
      actor: 'owner',
      action: 'CANCEL',
      reason: null,
      resolution_code: null,
      evidence: null,
      created_at_ms: 1_700_000_000_000,
      updated_at_ms: 1_700_000_000_000,
      parent_command_id: null,
      children: [],
    }
  }

  protected override async post<T>(url: string, data?: unknown): Promise<T> {
    this.calls.push({ method: 'POST', url, data })
    return {
      command_id: 'cancel-1',
      cl_ord_id: 'qts-1',
      kind: 'CANCEL',
      status: 'CONFIRMED',
      order_status: 'OPEN',
      error: '',
    } as T
  }
}

describe('TradingAPI', () => {
  it('submits cancel as a command receipt instead of claiming cancellation', async () => {
    const api = new TestTradingAPI()
    const receipt = await api.cancelOrder('qts-1', {
      command_id: 'cancel-1',
      account_id: 'acct',
    })

    expect(api.calls).toEqual([
      {
        method: 'POST',
        url: '/v1/trading/orders/qts-1/cancel',
        data: { command_id: 'cancel-1', account_id: 'acct' },
      },
    ])
    expect(receipt.status).toBe('CONFIRMED')
    expect(receipt.order_status).toBe('OPEN')
  })

  it('lists account-scoped commands with a typed envelope', async () => {
    const api = new TestTradingAPI()
    const result = await api.listCommands('acct', { limit: 10, offset: 0 })
    expect(api.calls[0]?.url).toBe('/v1/commands')
    expect(api.calls[0]?.config).toEqual({
      params: { account_id: 'acct', limit: 10, offset: 0 },
    })
    expect(Array.isArray(result.items)).toBe(true)
  })

  it('submits a control action with a stable command id', async () => {
    const api = new TestTradingAPI()
    await api.controlCommand({
      command_id: 'ctl-1',
      account_id: 'acct',
      action: 'BLOCK_NEW_RISK',
      reason: 'maintenance',
    })
    expect(api.calls).toEqual([
      {
        method: 'POST',
        url: '/v1/trading/control',
        data: {
          command_id: 'ctl-1',
          account_id: 'acct',
          action: 'BLOCK_NEW_RISK',
          reason: 'maintenance',
        },
      },
    ])
  })

  it('queries the persistent command state', async () => {
    const api = new TestTradingAPI()
    const command = await api.getCommand('cancel-1', 'acct')

    expect(api.calls).toEqual([
      {
        method: 'GET',
        url: '/v1/commands/cancel-1',
        config: { params: { account_id: 'acct' } },
      },
    ])
    expect(command.actor).toBe('owner')
  })

  it('lists orders and risk views through the unified trading endpoints', async () => {
    const api = new TestTradingAPI()
    await api.listOrders('acct')
    await api.getRisk('acct')
    await api.getMetrics('acct')

    expect(api.calls.map(call => call.url)).toEqual([
      '/v1/trading/orders',
      '/v1/trading/accounts/acct/risk',
      '/v1/trading/metrics',
    ])
  })
})

describe('TradingAPI command contract validation', () => {
  it('rejects a malformed command projection instead of rendering it', async () => {
    class InvalidTradingAPI extends TradingAPI {
      protected override async get<T>(): Promise<T> {
        return { command_id: 'bad' } as T
      }
    }
    const api = new InvalidTradingAPI()
    await expect(api.getCommand('bad', 'acct')).rejects.toThrow(
      /Trading command schema mismatch/,
    )
  })
})


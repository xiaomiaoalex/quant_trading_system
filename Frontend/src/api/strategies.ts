// Target path: Frontend/src/api/strategies.ts
//
// 第四阶段：旧 StrategyRunner 生命周期写客户端（load/unload/start/stop/
// pause/resume/force-resume/params 更新/code 创建与调试）对应 410 或未挂载
// 端点，已随无调用者的 UI 一并退役删除。本文件只保留真实挂载的只读观察。

import { APIClient } from './client'
import type {
  AutoPausedListResponse,
  NAVPoint,
  RegisteredStrategy,
  StrategyRuntimeInfo,
  StrategyParams,
  StrategyEventEnvelope,
  StrategyCodeView,
  TradingPairsResponse,
} from '@/types'

export class StrategiesAPI extends APIClient {
  async getRegistry(): Promise<RegisteredStrategy[]> {
    return this.get<RegisteredStrategy[]>('/v1/strategies/registry')
  }

  async getLoaded(): Promise<StrategyRuntimeInfo[]> {
    return this.get<StrategyRuntimeInfo[]>('/v1/strategies/loaded')
  }

  async getStatus(deploymentId: string): Promise<StrategyRuntimeInfo> {
    return this.get<StrategyRuntimeInfo>(`/v1/deployments/${deploymentId}/status`)
  }

  async getParams(strategyId: string): Promise<StrategyParams> {
    return this.get<StrategyParams>(`/v1/strategies/${strategyId}/params`)
  }

  async getStrategyCodeView(strategyId: string): Promise<StrategyCodeView> {
    return this.get<StrategyCodeView>(`/v1/strategies/${strategyId}/code/view`)
  }

  async getStrategyEvents(
    deploymentId: string,
    eventType?: string,
    limit = 100,
  ): Promise<StrategyEventEnvelope[]> {
    return this.get<StrategyEventEnvelope[]>(
      `/v1/deployments/${deploymentId}/events`,
      { params: { event_type: eventType, limit } },
    )
  }

  async getStrategySignals(
    deploymentId: string,
    limit = 50,
  ): Promise<StrategyEventEnvelope[]> {
    return this.get<StrategyEventEnvelope[]>(
      `/v1/deployments/${deploymentId}/events/signals`,
      { params: { limit } },
    )
  }

  async getStrategyErrors(
    deploymentId: string,
    limit = 50,
  ): Promise<StrategyEventEnvelope[]> {
    return this.get<StrategyEventEnvelope[]>(
      `/v1/deployments/${deploymentId}/events/errors`,
      { params: { limit } },
    )
  }

  async getStrategyFills(
    deploymentId: string,
    limit = 100,
  ): Promise<StrategyEventEnvelope[]> {
    return this.get<StrategyEventEnvelope[]>(
      `/v1/deployments/${deploymentId}/events/fills`,
      { params: { limit } },
    )
  }

  async getTradingPairs(
    statusFilter = 'TRADING',
    quoteAsset = 'USDT',
  ): Promise<TradingPairsResponse> {
    return this.get<TradingPairsResponse>('/v1/exchange/trading-pairs', {
      params: { status_filter: statusFilter, quote_asset: quoteAsset },
    })
  }

  async getDeploymentNav(deploymentId: string, sinceMs?: number, limit?: number): Promise<NAVPoint[]> {
    return this.get<NAVPoint[]>(`/v1/deployments/${deploymentId}/nav`, {
      params: { since_ms: sinceMs, limit },
    })
  }

  // E4: Auto-pause read endpoint
  async listAutoPausedStrategies(): Promise<AutoPausedListResponse> {
    return this.get<AutoPausedListResponse>('/v1/strategies/auto-paused')
  }
}

export const strategiesAPI = new StrategiesAPI()

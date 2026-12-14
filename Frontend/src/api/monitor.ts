import { APIClient } from './client'
import type { KillSwitchState, HealthResponse, HealthDependency } from '@/types'

// 第四阶段：旧 Monitor 写客户端（告警规则/清除/ killswitch 等级）随旧页面退役。
// 风险操作统一走 /v1/trading/control 的持久命令；这里只保留全局状态只读读取。

export class MonitorAPI extends APIClient {
  async getSnapshot(): Promise<unknown> {
    return this.get<unknown>('/v1/monitor/snapshot')
  }

  async getAlerts(): Promise<unknown> {
    return this.get<unknown>('/v1/monitor/alerts')
  }

  async getKillSwitch(): Promise<KillSwitchState> {
    return this.get<KillSwitchState>('/v1/killswitch')
  }

  async getReadiness(): Promise<HealthResponse> {
    return this.get<HealthResponse>('/health/ready')
  }

  async getDependencyHealth(): Promise<HealthDependency[]> {
    return this.get<HealthDependency[]>('/health/dependency')
  }
}

export const monitorAPI = new MonitorAPI()

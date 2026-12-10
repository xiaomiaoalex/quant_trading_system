// Target path: Frontend/src/hooks/useStrategies.ts
//
// 第四阶段：旧策略生命周期写 hooks（load/unload/start/stop/pause/resume/
// force-resume/params 更新/safety-gate 开关）已随 410/未挂载端点退役删除。
// 这里只保留真实可用的只读观察。

import { useQuery } from '@tanstack/react-query'
import { strategiesAPI } from '@/api'
import type { NAVPoint } from '@/types'

export const strategyKeys = {
  all: ['strategies'] as const,
  registry: () => [...strategyKeys.all, 'registry'] as const,
  loaded: () => [...strategyKeys.all, 'loaded'] as const,
  status: (deploymentId: string) => [...strategyKeys.all, 'status', deploymentId] as const,
  params: (strategyId: string) => [...strategyKeys.all, 'params', strategyId] as const,
  codeView: (strategyId: string) => [...strategyKeys.all, 'code-view', strategyId] as const,
  events: (deploymentId: string) => [...strategyKeys.all, 'events', deploymentId] as const,
  signals: (deploymentId: string) => [...strategyKeys.all, 'signals', deploymentId] as const,
  errors: (deploymentId: string) => [...strategyKeys.all, 'errors', deploymentId] as const,
  fills: (deploymentId: string) => [...strategyKeys.all, 'fills', deploymentId] as const,
  tradingPairs: () => [...strategyKeys.all, 'trading-pairs'] as const,
  autoPaused: () => [...strategyKeys.all, 'auto-paused'] as const,
}

export function useStrategyRegistry() {
  return useQuery({
    queryKey: strategyKeys.registry(),
    queryFn: () => strategiesAPI.getRegistry(),
    staleTime: 30_000,
    retry: 2,
    throwOnError: false,
  })
}

export function useLoadedStrategies() {
  return useQuery({
    queryKey: strategyKeys.loaded(),
    queryFn: () => strategiesAPI.getLoaded(),
    staleTime: 5_000,
    refetchInterval: 5_000,
    retry: 2,
    throwOnError: false,
  })
}

export function useStrategyStatus(deploymentId: string) {
  return useQuery({
    queryKey: strategyKeys.status(deploymentId),
    queryFn: () => strategiesAPI.getStatus(deploymentId),
    staleTime: 5_000,
    retry: 2,
    enabled: !!deploymentId,
    throwOnError: false,
  })
}

export function useStrategyParams(strategyId: string) {
  return useQuery({
    queryKey: strategyKeys.params(strategyId),
    queryFn: () => strategiesAPI.getParams(strategyId),
    staleTime: 60_000,
    retry: 2,
    enabled: !!strategyId,
  })
}

export function useStrategyCodeView(strategyId: string) {
  return useQuery({
    queryKey: strategyKeys.codeView(strategyId),
    queryFn: () => strategiesAPI.getStrategyCodeView(strategyId),
    staleTime: 30_000,
    retry: 1,
    enabled: !!strategyId,
    throwOnError: false,
  })
}

// E5: Auto-pause hooks
export function useAutoPausedStrategies() {
  return useQuery({
    queryKey: strategyKeys.autoPaused(),
    queryFn: () => strategiesAPI.listAutoPausedStrategies(),
    staleTime: 5_000,
    refetchInterval: 5_000,
    retry: 1,
    throwOnError: false,
  })
}

export function useStrategyEvents(deploymentId: string, eventType?: string) {
  return useQuery({
    queryKey: [...strategyKeys.events(deploymentId), { eventType }],
    queryFn: () => strategiesAPI.getStrategyEvents(deploymentId, eventType),
    staleTime: 5_000,
    refetchInterval: 5_000,
    retry: 2,
    enabled: !!deploymentId,
    throwOnError: false,
  })
}

export function useStrategySignals(deploymentId: string) {
  return useQuery({
    queryKey: strategyKeys.signals(deploymentId),
    queryFn: () => strategiesAPI.getStrategySignals(deploymentId),
    staleTime: 5_000,
    refetchInterval: 5_000,
    retry: 2,
    enabled: !!deploymentId,
    throwOnError: false,
  })
}

export function useStrategyErrors(deploymentId: string) {
  return useQuery({
    queryKey: strategyKeys.errors(deploymentId),
    queryFn: () => strategiesAPI.getStrategyErrors(deploymentId),
    staleTime: 10_000,
    retry: 2,
    enabled: !!deploymentId,
    throwOnError: false,
  })
}

export function useStrategyFills(deploymentId: string) {
  return useQuery({
    queryKey: strategyKeys.fills(deploymentId),
    queryFn: () => strategiesAPI.getStrategyFills(deploymentId),
    staleTime: 5_000,
    refetchInterval: 5_000,
    retry: 2,
    enabled: !!deploymentId,
    throwOnError: false,
  })
}

export function useTradingPairs(statusFilter = 'TRADING', quoteAsset = 'USDT') {
  return useQuery({
    queryKey: strategyKeys.tradingPairs(),
    queryFn: () => strategiesAPI.getTradingPairs(statusFilter, quoteAsset),
    staleTime: 60_000,
    retry: 2,
    throwOnError: false,
  })
}

export function useDeploymentNAV(deploymentId: string, enabled = true) {
  return useQuery<NAVPoint[]>({
    queryKey: ['nav', deploymentId],
    queryFn: () => strategiesAPI.getDeploymentNav(deploymentId),
    enabled,
    staleTime: 0,
    refetchInterval: false,
  })
}

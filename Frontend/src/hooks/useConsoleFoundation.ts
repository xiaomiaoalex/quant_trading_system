import { useQuery } from '@tanstack/react-query'
import { consoleFoundationAPI } from '@/api/consoleFoundation'
import type { ConsoleRuntimeFacts } from '@/contracts/consoleFoundation'
import { formatAPIError } from '@/api/client'
import { apiGet } from '@/api/client'
import { TradingHealthSchema, type TradingHealth } from '@/contracts/consoleFoundation'

export const consoleFoundationKeys = {
  all: ['console-foundation'] as const,
  facts: () => [...consoleFoundationKeys.all, 'runtime-facts'] as const,
  health: () => [...consoleFoundationKeys.all, 'trading-health'] as const,
  risk: (accountId: string | null) => [...consoleFoundationKeys.all, 'risk', accountId] as const,
  reconcile: (accountId: string | null) => [...consoleFoundationKeys.all, 'reconcile', accountId] as const,
}

/**
 * 合法 503 是带 reasons/release 的业务阻断 DTO，不是网络错误。
 * APIClient 的响应拦截器会把非 2xx 转成不含原始 response 的 APIError，
 * 因此这里用 validateStatus 把 200/503 都作为可解析响应，再按同一 Schema 校验；
 * 401、网络错误和错误 DTO 仍走拒绝路径。
 */
export async function readTradingHealth(): Promise<TradingHealth> {
  const raw = await apiGet<unknown>('/health/trading', {
    validateStatus: status => status === 200 || status === 503,
  })
  const parsed = TradingHealthSchema.safeParse(raw)
  if (!parsed.success) {
    throw new Error(
      `Trading health schema mismatch: ${parsed.error.errors.map((item) => item.message).join(', ')}`,
    )
  }
  return parsed.data
}

export interface ConsoleFoundationView {
  facts: ConsoleRuntimeFacts | null
  health: TradingHealth | null
  isLoading: boolean
  isRefreshing?: boolean
  factsError: string | null
  healthError: string | null
  /** 最近一次成功读取的接收时间（客户端时钟），用于区分事实时间与读取时间。 */
  factsUpdatedAt?: number | null
  healthUpdatedAt?: number | null
  refetch: () => Promise<void>
}

export function useConsoleFoundation(): ConsoleFoundationView {
  const factsQuery = useQuery({
    queryKey: consoleFoundationKeys.facts(),
    queryFn: () => consoleFoundationAPI.getRuntimeFacts(),
    staleTime: 10_000,
    refetchInterval: 15_000,
    retry: 1,
  })
  const healthQuery = useQuery({
    queryKey: consoleFoundationKeys.health(),
    queryFn: readTradingHealth,
    staleTime: 10_000,
    refetchInterval: 15_000,
    retry: 1,
  })

  return {
    facts: factsQuery.data ?? null,
    health: healthQuery.data ?? null,
    isLoading: factsQuery.isLoading && healthQuery.isLoading,
    isRefreshing: factsQuery.isFetching || healthQuery.isFetching,
    factsError: factsQuery.error ? formatAPIError(factsQuery.error) : null,
    healthError: healthQuery.error ? formatAPIError(healthQuery.error) : null,
    factsUpdatedAt: factsQuery.dataUpdatedAt || null,
    healthUpdatedAt: healthQuery.dataUpdatedAt || null,
    refetch: async () => {
      await Promise.all([factsQuery.refetch(), healthQuery.refetch()])
    },
  }
}

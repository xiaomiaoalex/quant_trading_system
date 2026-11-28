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

async function readTradingHealth(): Promise<TradingHealth> {
  try {
    const raw = await apiGet<unknown>('/health/trading')
    const parsed = TradingHealthSchema.safeParse(raw)
    if (!parsed.success) {
      throw new Error(
        `Trading health schema mismatch: ${parsed.error.errors.map((item) => item.message).join(', ')}`,
      )
    }
    return parsed.data
  } catch (error) {
    if (typeof error === 'object' && error !== null && 'response' in error) {
      const response = (error as { response?: { status?: number; data?: unknown } }).response
      if (response?.status === 503) {
        const parsed = TradingHealthSchema.safeParse(response.data)
        if (parsed.success) return parsed.data
      }
    }
    throw error
  }
}

export interface ConsoleFoundationView {
  facts: ConsoleRuntimeFacts | null
  health: TradingHealth | null
  isLoading: boolean
  isRefreshing?: boolean
  factsError: string | null
  healthError: string | null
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
    refetch: async () => {
      await Promise.all([factsQuery.refetch(), healthQuery.refetch()])
    },
  }
}

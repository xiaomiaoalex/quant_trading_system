import { useQuery } from '@tanstack/react-query'
import {
  strategyObservationAPI,
  type StrategyBookSnapshot,
  type DeploymentExecution,
} from '@/api/strategyObservation'

export const strategyObservationKeys = {
  all: ['strategy-observation'] as const,
  books: (accountId: string) => [...strategyObservationKeys.all, 'books', accountId] as const,
  executions: (accountId: string, deploymentId: string) =>
    [...strategyObservationKeys.all, 'executions', accountId, deploymentId] as const,
}

/**
 * 仅在身份明确且可信时查询只读观察；不可信时用 enabled=false，不发任何请求。
 */
export function useStrategyBookObservation(accountId: string | null, enabled: boolean) {
  return useQuery<StrategyBookSnapshot[]>({
    queryKey: strategyObservationKeys.books(accountId ?? ''),
    queryFn: () => strategyObservationAPI.getBooks(accountId as string),
    enabled: enabled && Boolean(accountId),
    staleTime: 5_000,
    retry: 1,
    throwOnError: false,
  })
}

export function useDeploymentExecutionObservation(
  accountId: string | null,
  deploymentId: string | null,
  enabled: boolean,
) {
  return useQuery<DeploymentExecution[]>({
    queryKey: strategyObservationKeys.executions(accountId ?? '', deploymentId ?? ''),
    queryFn: () => strategyObservationAPI.getExecutions(accountId as string, deploymentId as string),
    enabled: enabled && Boolean(accountId) && Boolean(deploymentId),
    staleTime: 5_000,
    retry: 1,
    throwOnError: false,
  })
}

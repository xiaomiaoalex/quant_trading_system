import { useEffect, useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { researchAPI } from '@/api'
import type { HistoryDataset, HistoryJob, HistoryJobCreateRequest } from '@/types'
import { formatAPIError, isAPIError } from '@/api/client'

export const historyKeys = {
  all: ['history'] as const,
  jobs: () => [...historyKeys.all, 'jobs'] as const,
  datasets: () => [...historyKeys.all, 'datasets'] as const,
  dataset: (datasetId: string) => [...historyKeys.all, 'dataset', datasetId] as const,
}

const ACTIVE_STATUSES = new Set(['QUEUED', 'RUNNING'])

export function isActiveJob(job: HistoryJob): boolean {
  return ACTIVE_STATUSES.has(job.status)
}

/**
 * 历史导入任务列表。
 *
 * 有活动任务（QUEUED / RUNNING）时每 2 秒轮询，全部进入终态后停止轮询。
 */
export function useHistoryJobs(options?: { enabled?: boolean; limit?: number }) {
  const queryClient = useQueryClient()
  const limit = options?.limit ?? 100
  const query = useQuery({
    queryKey: [...historyKeys.jobs(), limit],
    queryFn: () => researchAPI.listHistoryJobs({ limit }),
    enabled: options?.enabled ?? true,
    retry: 1,
    refetchInterval: current => {
      const jobs = current.state.data ?? []
      return jobs.some(isActiveJob) ? 2000 : false
    },
  })

  // 有任务成功时刷新数据集缓存
  const seenSucceeded = useRef(false)
  useEffect(() => {
    const jobs = query.data ?? []
    const anySucceeded = jobs.some(job => job.status === 'SUCCEEDED')
    if (anySucceeded && !seenSucceeded.current) {
      seenSucceeded.current = true
      void queryClient.invalidateQueries({ queryKey: historyKeys.datasets() })
    } else if (!anySucceeded) {
      seenSucceeded.current = false
    }
  }, [query.data, queryClient])

  return query
}

/** 已发布 / 可用于回测的历史数据集列表。 */
export function useHistoryDatasets(
  options?: { onlyEligible?: boolean; enabled?: boolean; limit?: number },
) {
  const limit = options?.limit ?? 200
  return useQuery({
    queryKey: [...historyKeys.datasets(), options?.onlyEligible ?? false, limit],
    queryFn: () =>
      researchAPI.listHistoryDatasets(
        options?.onlyEligible
          ? { only_eligible: true, limit }
          : { limit },
      ),
    enabled: options?.enabled ?? true,
    staleTime: 10_000,
    retry: 1,
  })
}

/** 单个数据集详情（用于跳转后重新查询，避免信任 URL 参数）。 */
export function useHistoryDataset(datasetId: string | null | undefined) {
  return useQuery({
    queryKey: historyKeys.dataset(datasetId ?? ''),
    queryFn: () => researchAPI.getHistoryDataset(datasetId as string),
    enabled: !!datasetId,
    staleTime: 10_000,
    retry: 1,
  })
}

export type WriteOutcome<T> =
  | { kind: 'confirmed'; value: T }
  | { kind: 'failed'; error: string }
  | { kind: 'unknown'; error: string }

export const CONFIRMED_WRITE_REJECTION_CODES = new Set([
  'HTTP_400',
  'HTTP_401',
  'HTTP_403',
  'HTTP_404',
  'HTTP_409',
  'HTTP_422',
])

/**
 * Classify a write failure from observable API evidence only.
 *
 * Default to unknown: a stale response, proxy error, network failure, contract
 * parse failure, or unrecognised code cannot prove that the upstream did not
 * accept the write. Only the routed/validated rejection codes above are proven
 * to happen before a write side effect.
 */
export function classifyWriteError(error: unknown): 'failed' | 'unknown' {
  if (!isAPIError(error) || typeof error.code !== 'string') return 'unknown'
  return CONFIRMED_WRITE_REJECTION_CODES.has(error.code) ? 'failed' : 'unknown'
}

interface UseCreateHistoryJobResult {
  create: (request: HistoryJobCreateRequest) => Promise<WriteOutcome<HistoryJob>>
  isPending: boolean
  error: string | null
}

export function useCreateHistoryJob(): UseCreateHistoryJobResult {
  const queryClient = useQueryClient()
  const mutation = useMutation({
    mutationFn: (request: HistoryJobCreateRequest) => researchAPI.createHistoryJob(request),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: historyKeys.jobs() })
    },
  })

  return {
    create: async (request: HistoryJobCreateRequest): Promise<WriteOutcome<HistoryJob>> => {
      try {
        return { kind: 'confirmed', value: await mutation.mutateAsync(request) }
      } catch (error) {
        return { kind: classifyWriteError(error), error: formatAPIError(error) }
      }
    },
    isPending: mutation.isPending,
    error: mutation.error ? formatAPIError(mutation.error) : null,
  }
}

interface UseRetryHistoryJobResult {
  retry: (jobId: string) => Promise<WriteOutcome<HistoryJob>>
  isPending: boolean
  error: string | null
}

export function useRetryHistoryJob(): UseRetryHistoryJobResult {
  const queryClient = useQueryClient()
  const mutation = useMutation({
    mutationFn: (jobId: string) => researchAPI.retryHistoryJob(jobId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: historyKeys.jobs() })
    },
  })

  return {
    retry: async (jobId: string): Promise<WriteOutcome<HistoryJob>> => {
      try {
        return { kind: 'confirmed', value: await mutation.mutateAsync(jobId) }
      } catch (error) {
        return { kind: classifyWriteError(error), error: formatAPIError(error) }
      }
    },
    isPending: mutation.isPending,
    error: mutation.error ? formatAPIError(mutation.error) : null,
  }
}

export type { HistoryDataset, HistoryJob }

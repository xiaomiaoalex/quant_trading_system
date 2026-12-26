import { useCallback, useEffect, useMemo, useReducer } from 'react'
import { onlineManager, useQuery, useQueryClient } from '@tanstack/react-query'
import { formatAPIError } from '@/api/client'
import { STRATEGY_ACCOUNT, strategyManagerAPI, type StrategySnapshot } from '@/api/strategyManager'
import {
  isExecutionObservationCurrent,
  OBSERVATION_MAX_AGE_MS,
  type ConsoleRuntimeFacts,
} from '@/contracts/consoleFoundation'
import type { ConsoleFoundationView } from './useConsoleFoundation'

export const strategyManagerKey = ['strategy-manager', STRATEGY_ACCOUNT] as const

export function hasStrategyManager(facts: ConsoleRuntimeFacts | null) {
  return facts?.account_id === STRATEGY_ACCOUNT && facts.deployment_role === 'DEMO'
    && facts.execution_environment === 'DEMO' && facts.execution.strategy === null
    && 'strategy_manager' in facts.execution && facts.execution.strategy_manager === true
}

export function snapshotBlock(foundation: ConsoleFoundationView, snapshot: StrategySnapshot) {
  const { facts, factsError, health, healthError } = foundation
  if (!onlineManager.isOnline() || navigator.onLine === false || document.visibilityState === 'hidden') {
    return '离线或页面处于后台'
  }
  if (factsError || healthError) return '运行事实或健康状态读取失败'
  if (!facts || !hasStrategyManager(facts) || !isExecutionObservationCurrent(facts.execution, facts.status)) {
    return '执行端观察已过期或不可确认'
  }
  const age = Date.now() - snapshot.observed_at_ms
  if (age < 0 || age > OBSERVATION_MAX_AGE_MS) return '策略快照已过期或时钟异常（有效期 30 秒）'
  if (snapshot.account_id !== facts.account_id || snapshot.owner !== facts.execution.owner
    || snapshot.lease_token !== facts.execution.lease_token
    || (health?.account_id && health.account_id !== snapshot.account_id)
    || (health?.instance_owner && health.instance_owner !== snapshot.owner)
    || (health?.lease_token && health.lease_token !== snapshot.lease_token)) {
    return '账户、执行器或租约身份不一致'
  }
  return ''
}

export function riskBlocked({ health }: ConsoleFoundationView, snapshot: StrategySnapshot) {
  return !snapshot.ready || snapshot.reasons.length > 0
    || !health?.ready || health.status !== 'ok' || health.reasons.length > 0
}

export interface StrategySession {
  snapshot: StrategySnapshot
  foundation: ConsoleFoundationView
  blocked: string
  refresh: () => Promise<StrategySnapshot>
}

export function useStrategyManager(foundation: ConsoleFoundationView) {
  const execution = foundation.facts?.execution
  const client = useQueryClient()
  const queryKey = useMemo(() => [...strategyManagerKey, execution?.owner, execution?.lease_token],
    [execution?.owner, execution?.lease_token])
  const query = useQuery({
    queryKey,
    queryFn: () => strategyManagerAPI.snapshot(),
    retry: false,
    refetchInterval: 5_000,
  })
  const { refetch, data: snapshot } = query
  const refresh = useCallback(async () => {
    const options = { cancelRefetch: false, throwOnError: true }
    if (client.isFetching({ queryKey, exact: true })) await refetch(options)
    const latest = await refetch(options)
    if (!latest.data || latest.isError) throw new Error('未读取到策略快照')
    const blocked = snapshotBlock(foundation, latest.data)
    if (blocked) throw new Error(blocked)
    return latest.data
  }, [client, queryKey, refetch, foundation])
  const [, recheck] = useReducer((tick: number) => tick + 1, 0)
  const executionObservedAt = execution?.observed_at ? Date.parse(execution.observed_at) : Number.NaN
  const observedAt = [executionObservedAt, snapshot?.observed_at_ms ?? Number.NaN]
    .filter(Number.isFinite)
  const deadline = observedAt.length
    ? Math.min(...observedAt) + OBSERVATION_MAX_AGE_MS + 1
    : null

  useEffect(() => {
    if (deadline === null) return
    const delay = deadline - Date.now()
    if (!(delay > 0)) return
    const timer = window.setTimeout(recheck, delay)
    return () => window.clearTimeout(timer)
  }, [deadline])

  useEffect(() => {
    const unsubscribe = onlineManager.subscribe(() => recheck())
    window.addEventListener('focus', recheck)
    document.addEventListener('visibilitychange', recheck)
    return () => {
      unsubscribe()
      window.removeEventListener('focus', recheck)
      document.removeEventListener('visibilitychange', recheck)
    }
  }, [])

  const error = query.isError ? '策略快照读取失败：' + formatAPIError(query.error) : ''
  const session: StrategySession | null = snapshot ? {
    snapshot, foundation, refresh, blocked: error || snapshotBlock(foundation, snapshot),
  } : null
  return { session, error, paused: query.isPaused, refetch }
}

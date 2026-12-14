import { useEffect, useState } from 'react'
import {
  isExecutionObservationCurrent,
  OBSERVATION_MAX_AGE_MS,
  type ConsoleRuntimeFacts,
} from '@/contracts/consoleFoundation'
import { FactCard } from './FactCard'

interface RuntimeFactsPanelProps {
  facts: ConsoleRuntimeFacts | null
  now?: number
  requestActive?: boolean
  refreshFailed?: boolean
}

const SHORT_LIST_LIMIT = 20

function shortHash(value?: string | null) {
  if (!value) return null
  return value.length > SHORT_LIST_LIMIT ? `${value.slice(0, 12)}…` : value
}

export function RuntimeFactsPanel({
  facts,
  now,
  requestActive: _requestActive = false,
  refreshFailed = false,
}: RuntimeFactsPanelProps) {
  const [, forceTick] = useState(0)
  const [networkPaused, setNetworkPaused] = useState(
    () => typeof navigator !== 'undefined' && navigator.onLine === false,
  )
  const [reactivatedAt, setReactivatedAt] = useState(0)
  const execution = facts?.execution
  const observedAt = execution?.observed_at ? Date.parse(execution.observed_at) : Number.NaN
  const observedNow = now ?? Date.now()
  const expiresAt = Number.isFinite(observedAt) ? observedAt + OBSERVATION_MAX_AGE_MS + 1 : null
  const offline = networkPaused || refreshFailed

  useEffect(() => {
    setNetworkPaused(typeof navigator !== 'undefined' && navigator.onLine === false)
    const goOffline = () => setNetworkPaused(true)
    const goOnline = () => {
      setNetworkPaused(false)
      setReactivatedAt(Date.now())
    }
    const onVisible = () => {
      if (document.visibilityState === 'visible') setReactivatedAt(Date.now())
    }
    window.addEventListener('offline', goOffline)
    window.addEventListener('online', goOnline)
    window.addEventListener('focus', onVisible)
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      window.removeEventListener('offline', goOffline)
      window.removeEventListener('online', goOnline)
      window.removeEventListener('focus', onVisible)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [])

  useEffect(() => {
    if (expiresAt === null) return
    const delay = expiresAt - Date.now()
    if (delay <= 0) {
      forceTick((tick) => tick + 1)
      return
    }
    const timer = window.setTimeout(() => forceTick((tick) => tick + 1), delay)
    return () => window.clearTimeout(timer)
  }, [expiresAt, facts])

  const clockNow = Math.max(observedNow, reactivatedAt)
  const current = execution
    ? isExecutionObservationCurrent(execution, facts?.status, {
        now: clockNow,
        requestActive: false,
        refreshFailed: offline,
      })
    : false
  const environment = current ? (facts?.execution_environment ?? 'UNKNOWN') : 'UNKNOWN'
  const deploymentRole = current ? (facts?.deployment_role ?? 'UNKNOWN') : 'UNKNOWN'

  return (
    <section aria-labelledby="runtime-facts-heading" className="space-y-4">
      <div>
        <h2 id="runtime-facts-heading" className="text-base font-semibold text-white">
          运行事实来源
        </h2>
        <p className="mt-1 text-xs text-gray-400">
          Preview 是部署用途；Demo/Live 是交易执行环境。二者不能互相推断。
        </p>
      </div>

      {execution?.published && !current && (
        <div role="status" className="rounded border border-amber-800 bg-amber-950/30 px-3 py-2 text-sm text-amber-300">
          执行端观察已过期或租约身份不可确认，不能标为当前有效配置。
        </div>
      )}

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <FactCard
          label="部署用途"
          value={deploymentRole === 'UNKNOWN' ? null : deploymentRole}
          detail={deploymentRole === 'UNKNOWN' ? '没有当前可信证据' : undefined}
        />
        <FactCard
          label="执行环境"
          value={environment === 'UNKNOWN' ? null : environment}
          detail={environment === 'UNKNOWN' ? '没有可信证据，不默认 Demo' : undefined}
        />
        <FactCard label="账户" value={facts?.account_id ?? null} />
        <FactCard label="执行观察时间" value={facts?.checked_at ?? null} />
        <FactCard label="Execution owner" value={execution?.owner ?? null} />
        <FactCard label="租约 token" value={execution?.lease_token ?? null} />
        <FactCard
          label="策略配置摘要"
          value={current ? shortHash(execution?.config.strategy_config_sha256) : null}
          detail={current ? undefined : '旧端未提供或观察过期'}
        />
        <FactCard
          label="风险配置摘要"
          value={current ? shortHash(execution?.config.risk_policy_sha256) : null}
          detail={current ? undefined : '旧端未提供或观察过期'}
        />
      </div>

      <div className="rounded-lg border border-gray-700 bg-gray-800/30 p-4 text-xs text-gray-400">
        <div>Control 准入配置来源：{facts?.control_admission.policy_source ?? '未知'}</div>
        <div className="mt-1">
          Control 本地摘要：{shortHash(facts?.control_admission.policy_sha256) ?? '未知'}（不代表 Execution 实际采用）
        </div>
        <div className="mt-1">
          已发布身份：{execution?.strategy?.deployment_id ?? '未知'} /{' '}
          {execution?.strategy?.strategy_id ?? '未知'}
        </div>
      </div>
    </section>
  )
}

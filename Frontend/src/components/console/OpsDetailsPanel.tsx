import {
  isExecutionObservationCurrent,
  OBSERVATION_MAX_AGE_MS,
  type ConsoleRuntimeFacts,
  type TradingHealth,
} from '@/contracts/consoleFoundation'

interface OpsDetailsPanelProps {
  health: TradingHealth | null
  facts: ConsoleRuntimeFacts | null
  healthError: string | null
  factsError: string | null
  healthUpdatedAt: number | null
  factsUpdatedAt: number | null
}

function formatTime(ms: number | null): string {
  if (!ms) return '未读取'
  const value = new Date(ms)
  return Number.isNaN(value.getTime()) ? '未知' : value.toISOString()
}

function shortValue(value: string | null | undefined): string {
  if (!value) return '未知'
  return value.length > 20 ? `${value.slice(0, 20)}…` : value
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded border border-gray-700 bg-gray-900/40 p-2">
      <div className="text-xs text-gray-500">{label}</div>
      <div className="mt-1 break-all font-mono text-xs text-gray-200">{value}</div>
    </div>
  )
}

/**
 * 六域运维详情：进程/发布身份、Execution 可达性、租约与观察新鲜度。
 * 所有值都来自真实只读投影；读取失败或新鲜度不足时显式标未知，不以零值/绿色冒充。
 */
export function OpsDetailsPanel({
  health,
  facts,
  healthError,
  factsError,
  healthUpdatedAt,
  factsUpdatedAt,
}: OpsDetailsPanelProps) {
  const execution = facts?.execution
  const observedMs = execution?.observed_at ? Date.parse(execution.observed_at) : Number.NaN
  const ageMs = Number.isFinite(observedMs) ? Date.now() - observedMs : null
  const current = execution
    ? isExecutionObservationCurrent(execution, facts?.status, {
        refreshFailed: Boolean(factsError),
      })
    : false
  const releaseEntries = facts?.release ? Object.entries(facts.release) : []

  return (
    <section aria-labelledby="ops-details-heading" className="space-y-3">
      <div>
        <h2 id="ops-details-heading" className="text-base font-semibold text-white">
          运维详情
        </h2>
        <p className="mt-1 text-xs text-gray-400">
          进程、发布身份与 Execution 观察分别标注来源和读取时间；旧观察不能继续视为当前有效。
        </p>
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        <div className="rounded-lg border border-gray-700 bg-gray-800/40 p-3">
          <h3 className="text-sm font-semibold text-white">Control 进程与发布身份</h3>
          <div className="mt-2 grid gap-2 sm:grid-cols-2">
            <Fact
              label="综合就绪"
              value={
                health
                  ? `${health.ready ? 'READY' : 'BLOCKED'} / ${health.status}`
                  : healthError
                    ? '读取失败（见页面告警）'
                    : '未读取'
              }
            />
            <Fact
              label="服务端读取于"
              value={formatTime(healthUpdatedAt)}
            />
            <Fact label="release_id" value={health?.release.release_id || '未知'} />
            <Fact label="commit" value={health?.release.commit || '未知'} />
            <Fact label="image_digest" value={health?.release.image_digest || '未知'} />
            <Fact label="environment" value={health?.release.environment || '未知'} />
          </div>
          {health && (
            <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-gray-300">
              {(health.reasons.length ? health.reasons : ['无阻断原因']).map(reason => (
                <li key={reason} className="font-mono">
                  {reason}
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="rounded-lg border border-gray-700 bg-gray-800/40 p-3">
          <h3 className="text-sm font-semibold text-white">Execution 可达性与观察新鲜度</h3>
          <div className="mt-2 grid gap-2 sm:grid-cols-2">
            <Fact label="观察已发布" value={execution?.published ? '是' : '否/未知'} />
            <Fact label="Execution owner" value={execution?.owner || '未知'} />
            <Fact label="租约 token" value={shortValue(execution?.lease_token)} />
            <Fact label="观察时间 (UTC)" value={execution?.observed_at || '未知'} />
            <Fact
              label="观察年龄 / 上限"
              value={
                ageMs === null
                  ? '未知'
                  : `${Math.max(0, Math.round(ageMs / 1000))}s / ${Math.round(OBSERVATION_MAX_AGE_MS / 1000)}s`
              }
            />
            <Fact label="当前有效" value={current ? '是（通过租约与新鲜度门禁）' : '否/不可确认'} />
            <Fact
              label="部署用途 / 执行环境"
              value={`${facts?.deployment_role ?? 'UNKNOWN'} / ${facts?.execution_environment ?? 'UNKNOWN'}`}
            />
            <Fact label="账户" value={facts?.account_id || '未知'} />
            <Fact label="运行事实读取于" value={formatTime(factsUpdatedAt)} />
            <Fact label="运行事实状态" value={facts?.status || '未知'} />
          </div>
          {!current && execution?.published && (
            <p className="mt-2 rounded bg-amber-950/20 p-2 text-xs text-amber-300">
              执行端观察已过期、租约身份不可确认或读取失败，不能标为当前有效配置。
            </p>
          )}
          {releaseEntries.length > 0 && (
            <dl className="mt-2 space-y-1 text-xs text-gray-400">
              {releaseEntries.map(([key, value]) => (
                <div key={key}>
                  <dt className="inline text-gray-500">{key}: </dt>
                  <dd className="inline font-mono text-gray-300">{value}</dd>
                </div>
              ))}
            </dl>
          )}
        </div>
      </div>
    </section>
  )
}

import type { TradingHealth } from '@/contracts/consoleFoundation'

interface HealthReasonsPanelProps {
  health: TradingHealth | null
  error: string | null
}

export function HealthReasonsPanel({ health, error }: HealthReasonsPanelProps) {
  if (error) {
    return (
      <div role="alert" className="rounded border border-red-800 bg-red-950/30 px-3 py-2 text-sm text-red-300">
        健康状态读取失败：{error}。网络错误与合法 503 阻断原因分别处理。
      </div>
    )
  }
  if (!health) return null

  return (
    <section aria-labelledby="health-reasons-heading" className="rounded-lg border border-gray-700 bg-gray-800/40 p-4">
      <div className="flex flex-wrap items-center gap-3">
        <h2 id="health-reasons-heading" className="text-base font-semibold text-white">
          交易就绪阻断
        </h2>
        <span className={`rounded px-2 py-1 text-xs ${health.ready ? 'bg-green-900/40 text-green-300' : 'bg-amber-900/40 text-amber-300'}`}>
          {health.ready ? 'READY' : health.status.toUpperCase()}
        </span>
      </div>
      <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-gray-300">
        {(health.reasons.length ? health.reasons : ['无阻断原因']).map((reason) => (
          <li key={reason} className="font-mono">
            {reason}
          </li>
        ))}
      </ul>
      <div className="mt-3 text-xs text-gray-400">
        发布身份：{health.release.release_id || '未知'} / {health.release.commit || '未知'}
      </div>
    </section>
  )
}

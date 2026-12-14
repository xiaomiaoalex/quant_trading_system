import { useCallback, useMemo, useRef, useState } from 'react'
import { clsx } from 'clsx'
import {
  useCreateHistoryJob,
  useHistoryDatasets,
  useHistoryJobs,
  useRetryHistoryJob,
} from '@/hooks'
import { EmptyState, ErrorState, LoadingState } from '@/components/ui'
import { formatAPIError } from '@/api/client'
import type { HistoryDataset, HistoryJob } from '@/types'

const SUPPORTED_SYMBOLS = ['BTCUSDT', 'ETHUSDT']
const DEFAULT_MONTH = '2026-09'
const HISTORY_JOB_LIMIT = 100
const HISTORY_DATASET_LIMIT = 200
const MONTH_PATTERN = /^\d{4}-(0[1-9]|1[0-2])$/

function validateArchiveMonth(value: string, now = new Date()): string | null {
  const trimmed = value.trim()
  if (!MONTH_PATTERN.test(trimmed)) return '月份格式必须是 YYYY-MM'
  const [year = 0, month = 0] = trimmed.split('-').map(Number)
  const currentYear = now.getUTCFullYear()
  const currentMonth = now.getUTCMonth() + 1
  if (year > currentYear || (year === currentYear && month >= currentMonth)) {
    return '月份必须是已结束的完整自然月（UTC）'
  }
  return null
}

const JOB_STATUS_DISPLAY: Record<string, { label: string; bgClass: string; textClass: string }> = {
  QUEUED: { label: '排队中', bgClass: 'bg-gray-700', textClass: 'text-gray-300' },
  RUNNING: { label: '进行中', bgClass: 'bg-blue-950/40', textClass: 'text-blue-300' },
  SUCCEEDED: { label: '成功', bgClass: 'bg-emerald-950/40', textClass: 'text-emerald-300' },
  FAILED: { label: '失败', bgClass: 'bg-red-950/40', textClass: 'text-red-300' },
}

const ERROR_CODE_LABELS: Record<string, string> = {
  ARCHIVE_NOT_FOUND: '归档不存在（该 symbol / 月份没有公开发布的归档）',
  NETWORK_ERROR: '网络错误（下载超时或远端不可达）',
  CHECKSUM_MISMATCH: '校验失败（实际 SHA-256 与官方 CHECKSUM 不一致）',
  QUALITY_ERROR: '数据质量不达标（缺口 / 数值非法 / 覆盖不足）',
  PERSISTENCE_ERROR: '持久化失败（PostgreSQL 写入或校验未通过）',
  SERVICE_INTERRUPTED: '服务中断（上次任务未完成，重启后已标记失败）',
  UNSUPPORTED_REQUEST: '请求不被支持',
  INTERNAL_ERROR: '内部错误',
}

function formatTs(ts?: number | null | string) {
  if (!ts) return '-'
  if (typeof ts === 'string') return new Date(ts).toLocaleString()
  return new Date(ts).toLocaleString()
}

function formatBytes(bytes: number) {
  if (!bytes) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`
}

function coverageLabel(dataset: HistoryDataset) {
  if (!dataset.first_ts_ms || !dataset.last_ts_ms) return '-'
  const start = new Date(dataset.first_ts_ms).toISOString().replace('.000Z', 'Z')
  const end = new Date(dataset.last_ts_ms).toISOString().replace('.000Z', 'Z')
  return `${start} → ${end}`
}

const DATASET_STATUS_LABELS: Record<string, string> = {
  PENDING: '待发布',
  PUBLISHED: '已发布',
  FAILED: '发布失败',
}

function datasetStatusLabel(status: string): string {
  return DATASET_STATUS_LABELS[status] ?? status
}

interface HistoryDataPanelProps {
  onUseForBacktest?: (datasetId: string) => void
  /** 深链接定位的 job_id；不在最近任务中时明确说明，不静默忽略。 */
  selectedJobId?: string | null
}

export function HistoryDataPanel({ onUseForBacktest, selectedJobId = null }: HistoryDataPanelProps) {
  const [symbols, setSymbols] = useState<string[]>(SUPPORTED_SYMBOLS)
  const [month, setMonth] = useState(DEFAULT_MONTH)
  const [formError, setFormError] = useState<string | null>(null)
  const [submittingSymbols, setSubmittingSymbols] = useState<string[]>([])
  const submissionLockRef = useRef(false)
  const lastSubmissionRef = useRef<{ key: string; atMs: number } | null>(null)

  const jobsQuery = useHistoryJobs({ limit: HISTORY_JOB_LIMIT })
  const datasetsQuery = useHistoryDatasets({ limit: HISTORY_DATASET_LIMIT })
  const createJob = useCreateHistoryJob()
  const retryJob = useRetryHistoryJob()

  const jobs = useMemo(() => jobsQuery.data ?? [], [jobsQuery.data])
  const datasets = useMemo(() => datasetsQuery.data ?? [], [datasetsQuery.data])

  const toggleSymbol = (symbol: string) => {
    setSymbols(current =>
      current.includes(symbol)
        ? current.filter(item => item !== symbol)
        : [...current, symbol],
    )
  }

  const submitArchiveJobs = useCallback(
    async (intendedSymbols: string[], intendedMonth: string) => {
      try {
        const confirmed: string[] = []
        const unknown: string[] = []
        const failed: string[] = []
        for (const symbol of intendedSymbols) {
          const outcome = await createJob.create({
            symbol,
            month: intendedMonth,
            source: 'binance_vision',
            market: 'spot',
            interval: '1m',
          })
          if (outcome.kind === 'confirmed') {
            confirmed.push(symbol)
          } else if (outcome.kind === 'unknown') {
            unknown.push(symbol)
          } else {
            failed.push(symbol)
          }
        }
        const summaries = [
          confirmed.length > 0 ? `${confirmed.join('、')} 已确认` : '',
          unknown.length > 0
            ? `${unknown.join('、')} 写入结果未知（未确认受理），请先查询任务列表确认`
            : '',
          failed.length > 0 ? `${failed.join('、')} 已明确拒绝：${failed.map(() => '请求失败').join('、')}` : '',
        ].filter(Boolean)
        if (summaries.length > 0) {
          setFormError(`${summaries.join('；')}。不要重复提交未确认部分。`)
        }
        void jobsQuery.refetch()
      } finally {
        submissionLockRef.current = false
        setSubmittingSymbols([])
      }
    },
    [createJob, jobsQuery],
  )

  const handleDownload = () => {
    if (submissionLockRef.current || submittingSymbols.length > 0) return
    setFormError(null)
    if (symbols.length === 0) {
      setFormError('请至少选择一个币对')
      return
    }
    const monthError = validateArchiveMonth(month)
    if (monthError) {
      setFormError(monthError)
      return
    }
    const intendedSymbols = [...symbols]
    const intendedMonth = month.trim()
    const intentKey = `${intendedMonth}:${intendedSymbols.join(',')}`
    const now = Date.now()
    const previous = lastSubmissionRef.current
    if (previous?.key === intentKey && now - previous.atMs < 1000) return
    lastSubmissionRef.current = { key: intentKey, atMs: now }
    submissionLockRef.current = true
    setSubmittingSymbols(intendedSymbols)
    void submitArchiveJobs(intendedSymbols, intendedMonth)
  }

  const handleRetry = async (job: HistoryJob) => {
    setFormError(null)
    const outcome = await retryJob.retry(job.job_id)
    if (outcome.kind === 'confirmed') {
      void jobsQuery.refetch()
      return
    }
    if (outcome.kind === 'unknown') {
      setFormError(
        `任务 ${job.job_id} 重试结果未知（未确认受理）；请先查询任务列表确认，不要重复重试。`,
      )
      void jobsQuery.refetch()
      return
    }
    setFormError(outcome.error)
  }

  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-gray-700 bg-gray-800/50 p-4">
        <div className="mb-4 flex items-center justify-between gap-3">
          <h2 className="text-base font-semibold text-white">币安现货历史数据</h2>
          <span className="text-xs text-accent-3">
            真实历史数据 · 现货 · 1 分钟 · 公开归档
          </span>
        </div>

        <div className="mb-3 flex flex-wrap items-center gap-4">
          <div className="flex items-center gap-3">
            <span className="text-xs text-gray-400">币对：</span>
            {SUPPORTED_SYMBOLS.map(symbol => (
              <label key={symbol} className="flex items-center gap-1 text-xs text-gray-200">
                <input
                  type="checkbox"
                  checked={symbols.includes(symbol)}
                  onChange={() => toggleSymbol(symbol)}
                  aria-label={`Select ${symbol}`}
                />
                {symbol}
              </label>
            ))}
          </div>
          <div className="flex items-center gap-2">
            <span className="text-xs text-gray-400">月份：</span>
            <input
              type="text"
              value={month}
              onChange={event => setMonth(event.target.value)}
              aria-label="Archive month"
              placeholder="YYYY-MM"
              className="rounded border border-gray-700 bg-gray-900 px-3 py-2 text-sm text-gray-200"
            />
          </div>
          <button
            onClick={handleDownload}
            disabled={createJob.isPending || submittingSymbols.length > 0}
            className="rounded bg-blue-900/40 px-3 py-1.5 text-xs text-blue-200 hover:bg-blue-900/60 disabled:opacity-60"
          >
            {createJob.isPending || submittingSymbols.length > 0 ? '提交中...' : '下载'}
          </button>
        </div>

        {formError && (
          <div className="mb-3 rounded bg-red-950/20 p-2 text-sm text-red-400">{formError}</div>
        )}

        <p className="text-xs text-accent-3">
          下载来源为币安公开归档（data.binance.vision），无需 API Key。多选币对会拆分为多个任务。
        </p>
      </div>

      <div className="rounded-lg border border-gray-700 bg-gray-800/50 overflow-hidden">
        <div className="flex items-center justify-between border-b border-gray-700 px-4 py-3">
          <h2 className="text-sm font-semibold text-white">导入任务</h2>
          {jobsQuery.isFetching && <span className="text-xs text-accent-3">刷新中...</span>}
        </div>
        {selectedJobId && (
          <div className="border-b border-gray-700 px-4 py-2 text-xs">
            {jobs.some(job => job.job_id === selectedJobId) ? (
              <span className="text-cyan-300">
                已定位深链接任务 <span className="font-mono">{selectedJobId}</span>
              </span>
            ) : jobsQuery.isLoading || jobsQuery.isError ? (
              <span className="text-gray-400">
                深链接任务 <span className="font-mono">{selectedJobId}</span> 尚未确认是否在最近任务中
              </span>
            ) : (
              <span className="text-amber-300">
                深链接任务 <span className="font-mono">{selectedJobId}</span>{' '}
                不在最近 {HISTORY_JOB_LIMIT} 条任务中；更早记录需按条件查询。
              </span>
            )}
          </div>
        )}
        {jobsQuery.isLoading ? (
          <div className="p-4">
            <LoadingState message="Loading history jobs..." />
          </div>
        ) : jobsQuery.isError ? (
          <div className="p-4">
            <ErrorState
              title="加载历史任务失败"
              message={formatAPIError(jobsQuery.error)}
              onRetry={() => void jobsQuery.refetch()}
            />
          </div>
        ) : jobs.length === 0 ? (
          <EmptyState title="暂无历史任务" message="选择币对与月份后点击「下载」开始导入。" />
        ) : (
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-gray-700">
              <thead className="bg-gray-800">
                <tr>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">币对</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">月份</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">状态</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">阶段</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">已下载</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">已处理行数</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">错误</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-700">
                {jobs.map(job => {
                  const statusCfg = JOB_STATUS_DISPLAY[job.status] ?? {
                    label: job.status,
                    bgClass: 'bg-gray-700',
                    textClass: 'text-gray-300',
                  }
                  return (
                    <tr
                      key={job.job_id}
                      className={clsx(
                        'table-row-hover',
                        selectedJobId === job.job_id && 'bg-cyan-950/20',
                      )}
                    >
                      <td className="px-4 py-3 text-sm text-gray-300">{job.symbol}</td>
                      <td className="px-4 py-3 text-sm text-gray-300">{job.month}</td>
                      <td className="px-4 py-3">
                        <span className={clsx('rounded px-2 py-1 text-xs font-medium', statusCfg.bgClass, statusCfg.textClass)}>
                          {statusCfg.label}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-xs text-gray-400">{job.stage}</td>
                      <td className="px-4 py-3 text-xs text-gray-400">{formatBytes(job.bytes_downloaded)}</td>
                      <td className="px-4 py-3 text-xs text-gray-400">{job.rows_processed}</td>
                      <td className="px-4 py-3 text-xs text-red-300">
                        {job.error_code ? (
                          <span title={job.error_reason ?? ''}>
                            {ERROR_CODE_LABELS[job.error_code] ?? job.error_code}
                          </span>
                        ) : (
                          '-'
                        )}
                      </td>
                      <td className="px-4 py-3">
                        {job.status === 'FAILED' && (
                          <button
                            onClick={() => void handleRetry(job)}
                            disabled={retryJob.isPending}
                            className="rounded bg-amber-900/40 px-2 py-1 text-xs text-amber-200 hover:bg-amber-900/60 disabled:opacity-60"
                          >
                            重试
                          </button>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
        {jobs.length === HISTORY_JOB_LIMIT && (
          <p className="border-t border-gray-700 px-4 py-2 text-xs text-amber-300">
            当前仅展示最近 {HISTORY_JOB_LIMIT} 条历史任务；更早记录请使用查询过滤条件。
          </p>
        )}
      </div>

      <div className="rounded-lg border border-gray-700 bg-gray-800/50 overflow-hidden">
        <div className="border-b border-gray-700 px-4 py-3">
          <h2 className="text-sm font-semibold text-white">历史数据集</h2>
        </div>
        {datasetsQuery.isLoading ? (
          <div className="p-4">
            <LoadingState message="Loading datasets..." />
          </div>
        ) : datasetsQuery.isError ? (
          <div className="p-4">
            <ErrorState
              title="加载数据集失败"
              message={formatAPIError(datasetsQuery.error)}
              onRetry={() => void datasetsQuery.refetch()}
            />
          </div>
        ) : datasets.length === 0 ? (
          <EmptyState title="暂无数据集" message="完成一次历史数据导入后，数据集会显示在这里。" />
        ) : (
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-gray-700">
              <thead className="bg-gray-800">
                <tr>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">发布状态</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">市场</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">币对</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">周期</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">覆盖范围</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">有效条数</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">缺口</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">持久化</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">可回测</th>
                  <th className="px-4 py-3 text-left text-xs font-medium uppercase text-gray-400">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-700">
                {datasets.map(dataset => (
                  <tr key={dataset.dataset_id} className="table-row-hover">
                    <td className="px-4 py-3 text-xs">
                      <span
                        className={clsx(
                          'rounded px-2 py-1',
                          dataset.status === 'PUBLISHED'
                            ? 'bg-emerald-950/40 text-emerald-300'
                            : dataset.status === 'FAILED'
                              ? 'bg-red-950/40 text-red-300'
                              : 'bg-gray-700 text-gray-300',
                        )}
                      >
                        {datasetStatusLabel(dataset.status)}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-sm text-gray-300">{dataset.market}</td>
                    <td className="px-4 py-3 text-sm text-gray-300">
                      {dataset.symbol}
                      <span className="ml-1 text-xs text-gray-500">{dataset.month}</span>
                    </td>
                    <td className="px-4 py-3 text-sm text-gray-300">{dataset.interval}</td>
                    <td className="px-4 py-3 text-xs text-gray-400">{coverageLabel(dataset)}</td>
                    <td className="px-4 py-3 text-xs text-gray-400">
                      {dataset.row_count} / {dataset.expected_points}
                    </td>
                    <td className="px-4 py-3 text-xs text-gray-400">{dataset.gap_count}</td>
                    <td className="px-4 py-3 text-xs">
                      {dataset.persistence_ok ? (
                        <span className="text-emerald-300">已持久化</span>
                      ) : (
                        <span className="text-gray-400">未持久化</span>
                      )}
                    </td>
                    <td className="px-4 py-3 text-xs">
                      {dataset.backtest_eligible ? (
                        <span className="text-emerald-300">可回测</span>
                      ) : (
                        <span className="text-gray-400">数据未完整</span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      {dataset.backtest_eligible && onUseForBacktest && (
                        <button
                          onClick={() => onUseForBacktest(dataset.dataset_id)}
                          className="rounded bg-cyan-900/40 px-2 py-1 text-xs text-cyan-200 hover:bg-cyan-900/60"
                        >
                          用于回测
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {datasets.length === HISTORY_DATASET_LIMIT && (
          <p className="border-t border-gray-700 px-4 py-2 text-xs text-amber-300">
            当前仅展示最近 {HISTORY_DATASET_LIMIT} 个数据集；更早记录请使用查询过滤条件。
          </p>
        )}
        {datasets.length > 0 && (
          <details className="border-t border-gray-700 px-4 py-3 text-xs text-accent-3">
            <summary className="cursor-pointer">数据集追溯信息</summary>
            <ul className="mt-2 space-y-2">
              {datasets.map(dataset => (
                <li key={`detail-${dataset.dataset_id}`}>
                  <div className="font-mono text-gray-400">{dataset.dataset_id}</div>
                  <div>feature_version: {dataset.feature_version}</div>
                  <div>source_url: {dataset.source_url}</div>
                  <div>
                    official_sha256: {dataset.official_sha256 ?? '-'} / archive_sha256:{' '}
                    {dataset.archive_sha256}
                  </div>
                  <div>published_at: {formatTs(dataset.published_at)}</div>
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
    </div>
  )
}

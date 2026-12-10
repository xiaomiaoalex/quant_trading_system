import { useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { formatAPIError, isAPIError } from '@/api/client'
import type { BalanceDifference } from '@/types'
import type { CommandChild, TradingCommand } from '@/contracts/tradingCommands'
import { EmptyState, ErrorState, LoadingState } from '@/components/ui'
import {
  tradingCommandKeys,
  useSubmitTradingControl,
  useTradingCommand,
  useTradingCommands,
} from '@/hooks/useTradingCommands'
import { consoleFoundationKeys } from '@/hooks/useConsoleFoundation'

type ControlAction = 'BLOCK_NEW_RISK' | 'RESUME_NEW_RISK' | 'CANCEL_ALL' | 'RECONNECT'
type NoticeKind = 'success' | 'warning' | 'error'

interface Notice {
  kind: NoticeKind
  text: string
}

interface ActionDraft {
  action: ControlAction
  commandId: string
  reason: string
}

interface ResolveDraft {
  commandId: string
  code: string
  evidence: Record<string, unknown>
}

interface RiskCommandWorkbenchProps {
  accountId: string | null
  riskReasons: string[]
  balanceDifferences: Record<string, BalanceDifference>
  selectedCommandId: string | null
  onSelectCommand: (commandId: string | null) => void
  /**
   * Current server-side trading readiness, shown in the confirmation dialog.
   * Execution facts and this Control health can disagree; the dialog must not
   * imply that acceptance equals execution.
   */
  executionReachability?: string | null
}

const ACTION_COPY: Record<
  ControlAction,
  { label: string; effect: string; requiresReason: boolean }
> = {
  BLOCK_NEW_RISK: {
    label: '阻断新增风险',
    effect:
      '只阻止新增风险；不会清仓、不会停止策略进程，也不会解除其他阻断。',
    requiresReason: true,
  },
  RESUME_NEW_RISK: {
    label: '恢复新增风险',
    effect:
      '只解除人工新增风险阻断；不会清除其他阻断原因或不可逆升级。',
    requiresReason: true,
  },
  CANCEL_ALL: {
    label: '撤销全部活动订单',
    effect:
      '只撤销受理时捕获的活动订单；不阻止后续新单。父命令状态不等于全部子撤单完成。',
    requiresReason: false,
  },
  RECONNECT: {
    label: '重连交易所',
    effect:
      '请求 Execution 重新连接；不等于恢复交易、解除阻断或完成对账。',
    requiresReason: false,
  },
}

const RESOLVABLE_CODES = new Set([
  'BALANCE_MISMATCH',
  'EXECUTION_KEY_CONFLICT',
  'UNKNOWN_EXECUTION',
  'UNKNOWN_ORDER',
  'BOOK_ATTRIBUTION_UNKNOWN',
])

function newCommandId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `console-${crypto.randomUUID()}`
  }
  return `console-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

function formatTimestamp(ms: number | null): string {
  if (ms === null) return '未知'
  const value = new Date(ms)
  return Number.isNaN(value.getTime()) ? '未知' : value.toISOString()
}

function StatusBadge({ status }: { status: string }) {
  const style =
    status === 'CONFIRMED'
      ? 'bg-emerald-950/40 text-emerald-300'
      : status === 'FAILED'
        ? 'bg-red-950/40 text-red-300'
        : status === 'UNKNOWN'
          ? 'bg-amber-950/40 text-amber-300'
          : 'bg-blue-950/40 text-blue-300'
  return <span className={`rounded px-2 py-1 text-xs font-medium ${style}`}>{status}</span>
}

function ChildRows({ children }: { children: CommandChild[] }) {
  if (children.length === 0) {
    return <div className="text-xs text-gray-500">没有子命令。</div>
  }
  return (
    <div className="overflow-x-auto">
      <table className="min-w-full divide-y divide-gray-700 text-xs">
        <thead>
          <tr className="text-left text-gray-400">
            <th className="py-2 pr-4">子命令</th>
            <th className="py-2 pr-4">订单</th>
            <th className="py-2 pr-4">子撤单状态</th>
            <th className="py-2">订单状态</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-gray-800">
          {children.map(child => (
            <tr key={child.command_id}>
              <td className="py-2 pr-4 font-mono text-gray-300">{child.command_id}</td>
              <td className="py-2 pr-4 font-mono text-gray-300">{child.cl_ord_id || '-'}</td>
              <td className="py-2 pr-4">
                <StatusBadge status={child.status} />
                {child.error && <div className="mt-1 text-red-300">{child.error}</div>}
              </td>
              <td className="py-2 text-gray-300">{child.order_status || '未知'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function CommandDetail({
  command,
  accountId,
  staleMessage,
  onRefresh,
}: {
  command: TradingCommand
  accountId: string | null
  staleMessage: string | null
  onRefresh: () => void
}) {
  const isCancelAll = command.kind === 'CONTROL' && command.action === 'CANCEL_ALL'
  return (
    <section aria-labelledby="command-detail-heading" className="space-y-4 rounded-lg border border-gray-700 bg-gray-800/40 p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 id="command-detail-heading" className="text-sm font-semibold text-white">
            命令详情
          </h3>
          <div className="mt-1 font-mono text-xs text-cyan-300 break-all">{command.command_id}</div>
        </div>
        <button
          type="button"
          onClick={onRefresh}
          className="rounded bg-gray-700 px-2 py-1 text-xs text-gray-200 hover:bg-gray-600"
        >
          刷新同一命令
        </button>
      </div>

      {staleMessage && (
        <div className="rounded bg-yellow-950/20 p-2 text-xs text-yellow-300">
          命令详情刷新失败，展示的是可能已过期的缓存：{staleMessage}
        </div>
      )}

      <div className="rounded border border-gray-700 bg-gray-900/40 p-3">
        <h4 className="mb-2 text-xs font-semibold text-white">受理状态与效果事实分离</h4>
        <dl className="grid gap-2 text-xs text-gray-300 md:grid-cols-2">
          <div>
            受理状态：<StatusBadge status={command.status} />
          </div>
          <div>错误：{command.error || '无'}</div>
          <div>动作：{command.action}</div>
          <div>命令类型：{command.kind}</div>
          <div>会话 actor：{command.actor || '未知'}</div>
          <div>
            订单：
            {command.cl_ord_id ? (
              <Link
                to={`/orders?cl_ord_id=${encodeURIComponent(command.cl_ord_id)}${
                  accountId ? `&account_id=${encodeURIComponent(accountId)}` : ''
                }`}
                className="font-mono text-cyan-300 hover:underline"
              >
                {command.cl_ord_id}
              </Link>
            ) : (
              '无关联订单'
            )}
          </div>
          <div>订单状态：{command.order_status || '未知'}</div>
          <div>原因：{command.reason || '未持久化原因'}</div>
          <div>创建时间：{formatTimestamp(command.created_at_ms)}</div>
          <div>更新时间：{formatTimestamp(command.updated_at_ms)}</div>
          <div>父命令：{command.parent_command_id ?? '无'}</div>
          <div>解除代码：{command.resolution_code ?? '无'}</div>
        </dl>
      </div>

      {command.status === 'UNKNOWN' && (
        <div className="rounded bg-amber-950/20 p-2 text-xs text-amber-300">
          命令结果未知；不会自动重试。请按同一 command_id 刷新查询，确认前不要新建重复操作。
        </div>
      )}

      {isCancelAll && (
        <div className="rounded border border-gray-700 bg-gray-900/40 p-3">
          <h4 className="mb-2 text-xs font-semibold text-white">子撤单效果</h4>
          <p className="mb-2 text-xs text-gray-400">
            父命令状态不等于全部子撤单完成；请按每个子撤单状态判断。
          </p>
          <ChildRows children={command.children} />
        </div>
      )}

      {!isCancelAll && command.children.length > 0 && (
        <div className="rounded border border-gray-700 bg-gray-900/40 p-3">
          <h4 className="mb-2 text-xs font-semibold text-white">关联子命令</h4>
          <ChildRows children={command.children} />
        </div>
      )}

      {command.evidence && (
        <details className="rounded border border-gray-700 bg-gray-900/40 p-3 text-xs text-gray-300">
          <summary className="cursor-pointer text-gray-200">持久化证据</summary>
          <pre className="mt-2 overflow-x-auto whitespace-pre-wrap font-mono text-xs text-gray-400">
            {JSON.stringify(command.evidence, null, 2)}
          </pre>
        </details>
      )}
    </section>
  )
}

export function RiskCommandWorkbench({
  accountId,
  riskReasons,
  balanceDifferences,
  selectedCommandId,
  onSelectCommand,
  executionReachability = null,
}: RiskCommandWorkbenchProps) {
  const queryClient = useQueryClient()
  const commands = useTradingCommands(accountId)
  const detail = useTradingCommand(accountId, selectedCommandId)
  const submit = useSubmitTradingControl(accountId)

  const [draft, setDraft] = useState<ActionDraft | null>(null)
  const [resolveDraft, setResolveDraft] = useState<ResolveDraft | null>(null)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [unknownCommandId, setUnknownCommandId] = useState<string | null>(null)
  const [resolveCode, setResolveCode] = useState('')
  const [evidenceKind, setEvidenceKind] = useState('')
  const [evidenceReference, setEvidenceReference] = useState('')
  const [evidenceReason, setEvidenceReason] = useState('')
  const submissionLockRef = useRef(false)

  const resolvableReasons = useMemo(
    () => Array.from(new Set(riskReasons.filter(reason => RESOLVABLE_CODES.has(reason)))),
    [riskReasons],
  )
  const selectableResolveCodes = resolvableReasons.filter(
    code => code !== 'BOOK_ATTRIBUTION_UNKNOWN',
  )
  const hasBookAttributionGap = resolvableReasons.includes('BOOK_ATTRIBUTION_UNKNOWN')
  const requiresBalanceEvidence = resolveCode === 'BALANCE_MISMATCH'

  const refreshFacts = () => {
    void queryClient.invalidateQueries({ queryKey: tradingCommandKeys.all })
    void queryClient.invalidateQueries({ queryKey: consoleFoundationKeys.all })
  }

  const submitIntent = async (
    request: {
      action: ControlAction | 'RESOLVE'
      commandId: string
      reason?: string
      code?: string
      evidence?: Record<string, unknown>
    },
    closeDraft: () => void,
  ) => {
    if (submissionLockRef.current) return
    submissionLockRef.current = true
    setNotice(null)
    try {
      const outcome = await submit.submit({
        command_id: request.commandId,
        account_id: accountId as string,
        action: request.action,
        ...(request.reason ? { reason: request.reason } : {}),
        ...(request.code ? { code: request.code } : {}),
        ...(request.evidence ? { evidence: request.evidence } : {}),
      })
      if (outcome.kind === 'accepted') {
        closeDraft()
        setUnknownCommandId(null)
        setNotice({ kind: 'success', text: `命令已受理：${outcome.value.command_id}` })
        onSelectCommand(outcome.value.command_id)
        refreshFacts()
      } else if (outcome.kind === 'unknown') {
        closeDraft()
        setUnknownCommandId(request.commandId)
        setNotice({
          kind: 'warning',
          text: `结果未知（未确认受理）：${outcome.error}。已保留 command_id ${request.commandId}；请先刷新同一命令查询，不要重复提交。`,
        })
        onSelectCommand(request.commandId)
        refreshFacts()
      } else {
        setNotice({ kind: 'error', text: `命令被拒绝：${outcome.error}` })
      }
    } finally {
      submissionLockRef.current = false
    }
  }

  const beginAction = (action: ControlAction) => {
    if (!accountId || submit.isPending || unknownCommandId) return
    setNotice(null)
    setDraft({ action, commandId: newCommandId(), reason: '' })
  }

  const confirmAction = () => {
    if (!draft || submissionLockRef.current) return
    const copy = ACTION_COPY[draft.action]
    const reason = draft.reason.trim()
    if (copy.requiresReason && !reason) {
      setNotice({ kind: 'error', text: '请填写操作原因' })
      return
    }
    void submitIntent(
      {
        action: draft.action,
        commandId: draft.commandId,
        ...(reason ? { reason } : {}),
      },
      () => setDraft(null),
    )
  }

  const beginResolve = () => {
    if (!resolveCode || submissionLockRef.current) return
    const kind = evidenceKind.trim()
    const reference = evidenceReference.trim()
    const reason = evidenceReason.trim()
    if (!kind || !reference || !reason) {
      setNotice({ kind: 'error', text: '证据类型、引用和原因均为必填' })
      return
    }
    if (requiresBalanceEvidence && Object.keys(balanceDifferences).length === 0) {
      setNotice({ kind: 'error', text: '当前风险事实没有可核对的余额差异，不能提交解除证据' })
      return
    }
    const evidence: Record<string, unknown> = { kind, reference, reason }
    if (requiresBalanceEvidence) {
      evidence.assets = balanceDifferences
    }
    setNotice(null)
    setResolveDraft({
      commandId: newCommandId(),
      code: resolveCode,
      evidence,
    })
  }

  const confirmResolve = () => {
    if (!resolveDraft || submissionLockRef.current) return
    void submitIntent(
      {
        action: 'RESOLVE',
        commandId: resolveDraft.commandId,
        code: resolveDraft.code,
        evidence: resolveDraft.evidence,
      },
      () => {
        setResolveDraft(null)
        setResolveCode('')
        setEvidenceKind('')
        setEvidenceReference('')
        setEvidenceReason('')
      },
    )
  }

  const actionsDisabled =
    !accountId || submit.isPending || Boolean(unknownCommandId)
  const list = commands.data
  const detailStale =
    detail.isError && detail.data ? formatAPIError(detail.error) : null
  const detailError =
    detail.isError && !detail.data ? formatAPIError(detail.error) : null
  const detailNotFound =
    detail.isError &&
    !detail.data &&
    isAPIError(detail.error) &&
    detail.error.code === 'HTTP_404'
  const listStale =
    commands.isError && list ? formatAPIError(commands.error) : null

  return (
    <section aria-labelledby="risk-command-heading" className="space-y-4">
      <div className="rounded-lg border border-gray-700 bg-gray-800/30 p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 id="risk-command-heading" className="text-base font-semibold text-white">
              风险命令
            </h2>
            <p className="mt-1 text-xs text-gray-400">
              命令由认证会话提交，account 固定为 {accountId ?? '未知'}；确认框描述实际效果，状态与订单/风险效果分列。
            </p>
          </div>
          <button
            type="button"
            onClick={() => void commands.refetch()}
            className="rounded bg-gray-700 px-2 py-1 text-xs text-gray-200 hover:bg-gray-600"
          >
            刷新命令列表
          </button>
        </div>

        {notice && (
          <div
            role={notice.kind === 'error' ? 'alert' : 'status'}
            className={
              notice.kind === 'error'
                ? 'mt-3 rounded bg-red-950/20 p-2 text-xs text-red-300'
                : notice.kind === 'warning'
                  ? 'mt-3 rounded bg-amber-950/20 p-2 text-xs text-amber-300'
                  : 'mt-3 rounded bg-emerald-950/20 p-2 text-xs text-emerald-300'
            }
          >
            {notice.text}
            {unknownCommandId && (
              <button
                type="button"
                onClick={() => {
                  setUnknownCommandId(null)
                  setNotice(null)
                }}
                className="ml-3 rounded bg-gray-700 px-2 py-1 text-gray-200"
              >
                已查询，开始新操作
              </button>
            )}
          </div>
        )}

        <div className="mt-4 grid gap-2 md:grid-cols-2">
          {(Object.keys(ACTION_COPY) as ControlAction[]).map(action => (
            <button
              key={action}
              type="button"
              onClick={() => beginAction(action)}
              disabled={actionsDisabled}
              className="rounded border border-gray-700 bg-gray-900 px-3 py-2 text-left text-sm text-gray-200 hover:bg-gray-800 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <div className="font-medium">{ACTION_COPY[action].label}</div>
              <div className="mt-1 text-xs text-gray-400">{ACTION_COPY[action].effect}</div>
            </button>
          ))}
        </div>

        {draft && (
          <div role="alertdialog" aria-label="确认操作" className="mt-4 rounded border border-amber-800 bg-amber-950/20 p-3 text-sm text-amber-100">
            <h3 className="font-semibold">确认操作：{ACTION_COPY[draft.action].label}</h3>
            <p className="mt-1 text-xs">{ACTION_COPY[draft.action].effect}</p>
            <p className="mt-1 text-xs text-gray-200">账户：{accountId ?? '未知'}</p>
            <p className="mt-1 text-xs text-gray-200">
              执行可达性：{executionReachability ?? '未知（未读取到 Control health）'}
            </p>
            <p className="mt-1 text-xs text-gray-400">
              提交只代表 Control 受理；是否生效以风险、订单与对账事实为准。
            </p>
            <p className="mt-1 font-mono text-xs text-amber-300">command_id：{draft.commandId}</p>
            {ACTION_COPY[draft.action].requiresReason && (
              <label className="mt-3 flex flex-col gap-1 text-xs text-gray-300">
                操作原因（必填）
                <input
                  value={draft.reason}
                  onChange={event =>
                    setDraft(current =>
                      current ? { ...current, reason: event.target.value } : current,
                    )
                  }
                  className="rounded border border-gray-700 bg-gray-900 px-3 py-2 text-sm text-gray-200"
                />
              </label>
            )}
            <div className="mt-3 flex gap-2">
              <button
                type="button"
                onClick={confirmAction}
                disabled={submit.isPending}
                className="rounded bg-red-900/50 px-3 py-1.5 text-xs text-red-100 hover:bg-red-900/70 disabled:opacity-60"
              >
                确认提交
              </button>
              <button
                type="button"
                onClick={() => setDraft(null)}
                className="rounded bg-gray-700 px-3 py-1.5 text-xs text-gray-200"
              >
                取消
              </button>
            </div>
          </div>
        )}

        <div className="mt-4 rounded border border-gray-700 bg-gray-900/40 p-3">
          <h3 className="text-sm font-semibold text-white">证据解除</h3>
          <p className="mt-1 text-xs text-gray-400">
            只允许风险事实中真实出现的可人工解除 code；证据必须与后端事实一致，不提供任意 JSON 解锁。
          </p>
          {resolvableReasons.length === 0 ? (
            <p className="mt-2 text-xs text-gray-500">当前没有可人工解除的差异码。</p>
          ) : (
            <div className="mt-3 grid gap-2 md:grid-cols-2">
              <label className="flex flex-col gap-1 text-xs text-gray-400">
                解除代码
                <select
                  aria-label="解除代码"
                  value={resolveCode}
                  onChange={event => setResolveCode(event.target.value)}
                  className="rounded border border-gray-700 bg-gray-900 px-3 py-2 text-sm text-gray-200"
                >
                  <option value="">请选择 code</option>
                  {selectableResolveCodes.map(code => (
                    <option key={code} value={code}>
                      {code}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex flex-col gap-1 text-xs text-gray-400">
                证据类型
                <input
                  aria-label="证据类型"
                  value={evidenceKind}
                  onChange={event => setEvidenceKind(event.target.value)}
                  className="rounded border border-gray-700 bg-gray-900 px-3 py-2 text-sm text-gray-200"
                />
              </label>
              <label className="flex flex-col gap-1 text-xs text-gray-400">
                证据引用
                <input
                  aria-label="证据引用"
                  value={evidenceReference}
                  onChange={event => setEvidenceReference(event.target.value)}
                  className="rounded border border-gray-700 bg-gray-900 px-3 py-2 text-sm text-gray-200"
                />
              </label>
              <label className="flex flex-col gap-1 text-xs text-gray-400">
                证据原因
                <input
                  aria-label="证据原因"
                  value={evidenceReason}
                  onChange={event => setEvidenceReason(event.target.value)}
                  className="rounded border border-gray-700 bg-gray-900 px-3 py-2 text-sm text-gray-200"
                />
              </label>
            </div>
          )}
          {requiresBalanceEvidence && (
            <p className="mt-2 text-xs text-gray-400">
              将提交当前风险事实中的全部余额差异（{Object.keys(balanceDifferences).join('、') || '无'}），金额不匹配会被服务端拒绝。
            </p>
          )}
          {hasBookAttributionGap && (
            <p className="mt-2 text-xs text-amber-300">
              BOOK_ATTRIBUTION_UNKNOWN 需要逐单归属证据；当前工作台不提供任意 JSON 解锁，请走受控运维流程。
            </p>
          )}
          {resolvableReasons.length > 0 && (
            <button
              type="button"
              onClick={beginResolve}
              disabled={actionsDisabled || !resolveCode}
              className="mt-3 rounded bg-cyan-900/40 px-3 py-1.5 text-xs text-cyan-100 hover:bg-cyan-900/60 disabled:cursor-not-allowed disabled:opacity-50"
            >
              提交证据解除
            </button>
          )}
        </div>

        {resolveDraft && (
          <div role="alertdialog" aria-label="确认证据解除" className="mt-4 rounded border border-amber-800 bg-amber-950/20 p-3 text-sm text-amber-100">
            <h3 className="font-semibold">确认证据解除：{resolveDraft.code}</h3>
            <p className="mt-1 text-xs">只解除该 code 对应的人工风险阻断；是否生效以刷新后的风险事实为准。</p>
            <p className="mt-1 text-xs text-gray-200">账户：{accountId ?? '未知'}</p>
            <p className="mt-1 text-xs text-gray-200">
              执行可达性：{executionReachability ?? '未知（未读取到 Control health）'}
            </p>
            <p className="mt-1 text-xs text-amber-300">
              证据会按原样持久化并在命令详情中显示；请勿粘贴系统凭据、密钥或令牌。
            </p>
            <p className="mt-1 font-mono text-xs text-amber-300">command_id：{resolveDraft.commandId}</p>
            <div className="mt-3 flex gap-2">
              <button
                type="button"
                onClick={confirmResolve}
                disabled={submit.isPending}
                className="rounded bg-red-900/50 px-3 py-1.5 text-xs text-red-100 hover:bg-red-900/70 disabled:opacity-60"
              >
                确认提交解除
              </button>
              <button
                type="button"
                onClick={() => setResolveDraft(null)}
                className="rounded bg-gray-700 px-3 py-1.5 text-xs text-gray-200"
              >
                取消
              </button>
            </div>
          </div>
        )}
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        <div className="rounded-lg border border-gray-700 bg-gray-800/40 p-4">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-white">最近命令</h3>
            <span className="text-xs text-gray-500">
              {list ? `共 ${list.total} 条，显示 ${list.items.length} 条` : '尚未加载'}
            </span>
          </div>
          {listStale && (
            <div className="mt-2 rounded bg-yellow-950/20 p-2 text-xs text-yellow-300">
              命令列表刷新失败，展示可能过期的缓存：{listStale}
            </div>
          )}
          {commands.isLoading ? (
            <div className="mt-3">
              <LoadingState message="Loading trading commands..." />
            </div>
          ) : commands.isError && !list ? (
            <div className="mt-3">
              <ErrorState
                title="命令列表读取失败"
                message={formatAPIError(commands.error)}
                onRetry={() => void commands.refetch()}
              />
            </div>
          ) : list && list.items.length === 0 ? (
            <EmptyState title="暂无交易命令" message="提交风险操作后，持久命令会显示在这里。" />
          ) : list ? (
            <div className="mt-3 overflow-x-auto">
              <table className="min-w-full divide-y divide-gray-700 text-xs">
                <thead>
                  <tr className="text-left text-gray-400">
                    <th className="py-2 pr-3">动作</th>
                    <th className="py-2 pr-3">受理状态</th>
                    <th className="py-2 pr-3">actor / 原因</th>
                    <th className="py-2">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-800">
                  {list.items.map(command => (
                    <tr key={command.command_id}>
                      <td className="py-2 pr-3">
                        <div className="text-gray-200">{command.action}</div>
                        <div className="font-mono text-gray-500 break-all">{command.command_id}</div>
                      </td>
                      <td className="py-2 pr-3">
                        <StatusBadge status={command.status} />
                      </td>
                      <td className="py-2 pr-3 text-gray-300">
                        <div>{command.actor || '未知'}</div>
                        <div className="text-gray-500">{command.reason || '未持久化原因'}</div>
                      </td>
                      <td className="py-2">
                        <button
                          type="button"
                          onClick={() => onSelectCommand(command.command_id)}
                          className="rounded bg-cyan-900/40 px-2 py-1 text-cyan-200 hover:bg-cyan-900/60"
                        >
                          查看
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {list.has_more && (
                <p className="mt-2 text-xs text-amber-300">
                  仅显示最近 {list.limit} 条，共 {list.total} 条；更早命令未显示。
                </p>
              )}
            </div>
          ) : null}
        </div>

        <div className="rounded-lg border border-gray-700 bg-gray-800/40 p-4">
          {!selectedCommandId ? (
            <EmptyState title="未选择命令" message="从最近命令中选择一条查看持久状态与效果。" />
          ) : detail.isLoading && !detail.data ? (
            <LoadingState message="Loading command detail..." />
          ) : detailNotFound ? (
            <ErrorState
              title="命令不存在或不属于该账户"
              message={detailError ?? 'HTTP_404'}
              onRetry={() => void detail.refetch()}
            />
          ) : detail.isError && !detail.data ? (
            <ErrorState
              title="命令详情读取失败"
              message={detailError ?? '请求失败'}
              onRetry={() => void detail.refetch()}
            />
          ) : detail.data ? (
            <CommandDetail
              command={detail.data}
              accountId={accountId}
              staleMessage={detailStale}
              onRefresh={() => void detail.refetch()}
            />
          ) : null}
        </div>
      </div>
    </section>
  )
}

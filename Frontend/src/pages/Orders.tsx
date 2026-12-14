import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { PageHeader } from '@/components/layout'
import { ConfirmDialog, EmptyState, ErrorState, LoadingState } from '@/components/ui'
import { formatAPIError } from '@/api/client'
import { isExecutionObservationCurrent, OBSERVATION_MAX_AGE_MS } from '@/contracts/consoleFoundation'
import {
  CancelNotSentError,
  useCancelOrder,
  useCommandStatus,
  useOrders,
  useTradingRisk,
} from '@/hooks/useTrading'
import { useConsoleFoundation } from '@/hooks/useConsoleFoundation'
import type { OrderSnapshot } from '@/types'
import { describeCommand, isActiveOrder } from '@/utils/tradingStatus'

function newCommandId(prefix: string): string {
  const suffix =
    typeof crypto !== 'undefined' && 'randomUUID' in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`
  return `${prefix}-${suffix}`
}

interface PendingCancel {
  clOrdId: string
  commandId: string
  accountId: string
}

interface PendingCancelPanelProps {
  pending: PendingCancel
  order: OrderSnapshot | null
  currentAccountId: string
  onFailed: (entry: PendingCancel) => void
}

function PendingCancelPanel({ pending, order, currentAccountId, onFailed }: PendingCancelPanelProps) {
  const command = useCommandStatus(pending.accountId, pending.commandId)
  const verified = command.data?.command_id === pending.commandId ? command.data : null
  const display = describeCommand(verified, order)

  useEffect(() => {
    if (verified?.status === 'FAILED') onFailed(pending)
  }, [verified?.status, onFailed, pending])

  return (
    <div
      className="rounded-lg border border-gray-700 bg-gray-800 p-4"
      role="status"
      data-tone={display.tone}
    >
      <p className="text-sm font-medium text-gray-100">{display.label}</p>
      <p className="mt-1 text-xs text-gray-400">{display.detail}</p>
      <p className="mt-2 font-mono text-xs text-gray-500">
        command {pending.commandId} · order {pending.clOrdId}
      </p>
      {pending.accountId !== currentAccountId && (
        <p className="mt-1 text-xs text-amber-300">
          原账户 {pending.accountId} 的撤单仍在查询中；不切换到当前账户查询，也不生成新命令。
        </p>
      )}
      {verified && (
        <p className="mt-1 text-xs text-gray-400">
          command status: {verified.status}
          {order ? ` · order status: ${order.status}` : ''}
        </p>
      )}
      {command.isError && (
        <p className="mt-1 text-xs text-orange-300">
          Unable to read command state; refresh before retrying.
        </p>
      )}
      {!order && (
        <p className="mt-1 text-xs text-gray-400">
          订单读取失败时仍保留原命令；最终以订单事实为准。
        </p>
      )}
    </div>
  )
}

export function Orders() {
  const [searchParams] = useSearchParams()
  const selectedOrderId = searchParams.get('cl_ord_id')
  const linkedAccountId = searchParams.get('account_id')
  const [pendings, setPendings] = useState<PendingCancel[]>([])
  const [notSent, setNotSent] = useState<Record<string, string>>({})
  const [confirming, setConfirming] = useState<{ clOrdId: string; accountId: string } | null>(null)
  const confirmingRef = useRef<{ clOrdId: string; accountId: string } | null>(null)
  const {
    facts, health, factsError, healthError, factsUpdatedAt, healthUpdatedAt, isRefreshing, refetch,
  } = useConsoleFoundation()
  const [onlineSince, setOnlineSince] = useState<number | null>(() => navigator.onLine === false ? null : 0)
  const [, checkExpiry] = useState(0)

  const factsAccountId = facts?.account_id ?? null
  const healthAccountId = health?.account_id ?? null
  const cachedAccountRef = useRef<string | null>(null)
  if (factsAccountId || healthAccountId) {
    cachedAccountRef.current = factsAccountId ?? healthAccountId
  }
  const cachedAccountId = cachedAccountRef.current

  const accountNotes: string[] = []
  if (factsError) accountNotes.push(`运行事实刷新失败：${factsError}`)
  if (healthError) accountNotes.push(`交易健康刷新失败：${healthError}`)
  if (facts && facts.status !== 'current') accountNotes.push(`运行事实状态为 ${facts.status}`)
  if (facts && healthAccountId && factsAccountId && factsAccountId !== healthAccountId) {
    accountNotes.push(`运行事实账户 ${factsAccountId} 与交易健康账户 ${healthAccountId} 不一致`)
  }

  const readAccountId =
    (!accountNotes.length ? factsAccountId : null) ??
    (healthAccountId && !facts ? healthAccountId : null) ??
    cachedAccountId ??
    linkedAccountId ??
    ''
  const orders = useOrders(readAccountId)
  const risk = useTradingRisk(readAccountId)
  const cancel = useCancelOrder(readAccountId)
  const writeAccountId = facts ? factsAccountId : healthAccountId
  const receivedAt = (facts ? factsUpdatedAt : healthUpdatedAt) ?? 0
  const observedAt = facts ? Date.parse(facts.execution.observed_at ?? '') : receivedAt
  const oldest = Math.min(observedAt, orders.dataUpdatedAt)

  const notSentKey = (accountId: string, clOrdId: string) => `${accountId}:${clOrdId}`
  const pendingFor = (accountId: string, clOrdId: string) =>
    pendings.find(entry => entry.accountId === accountId && entry.clOrdId === clOrdId)

  const removeFailedPending = useCallback((failed: PendingCancel) => {
    setPendings(current => current.filter(entry =>
      entry.commandId !== failed.commandId ||
      entry.accountId !== failed.accountId ||
      entry.clOrdId !== failed.clOrdId,
    ))
  }, [])

  useEffect(() => {
    const clearConfirming = () => {
      confirmingRef.current = null
      setConfirming(null)
    }
    const offline = () => {
      setOnlineSince(null)
      clearConfirming()
    }
    const online = () => {
      setOnlineSince(Date.now())
      clearConfirming()
    }
    const refreshTime = () => checkExpiry(value => value + 1)
    window.addEventListener('offline', offline)
    window.addEventListener('online', online)
    window.addEventListener('focus', refreshTime)
    document.addEventListener('visibilitychange', refreshTime)
    return () => {
      window.removeEventListener('offline', offline)
      window.removeEventListener('online', online)
      window.removeEventListener('focus', refreshTime)
      document.removeEventListener('visibilitychange', refreshTime)
    }
  }, [])

  useEffect(() => {
    if (!Number.isFinite(oldest) || oldest <= 0) return
    const delay = oldest + OBSERVATION_MAX_AGE_MS + 1 - Date.now()
    const timer = window.setTimeout(() => checkExpiry(value => value + 1), Math.max(0, delay))
    return () => window.clearTimeout(timer)
  }, [oldest])

  const cancellationBlock = () => {
    if (accountNotes.length) return accountNotes[0]
    if (!readAccountId) return '没有明确账户来源，禁止撤单。'
    if (linkedAccountId && linkedAccountId !== readAccountId) {
      return `深链接账户 ${linkedAccountId} 与当前账户 ${readAccountId} 不一致，禁止撤单。`
    }
    if (!writeAccountId || writeAccountId !== readAccountId) return '账户来源不是当前运行时事实，禁止撤单。'
    if (onlineSince === null || navigator.onLine === false) return '当前离线，禁止撤单。'
    if (receivedAt <= onlineSince || orders.dataUpdatedAt <= onlineSince) {
      return '请刷新账户事实和订单后再确认撤单。'
    }
    const now = Date.now()
    if (!Number.isFinite(oldest) || oldest > now || now - oldest > OBSERVATION_MAX_AGE_MS ||
        (facts && !isExecutionObservationCurrent(facts.execution, facts.status, { now }))) {
      return '账户或订单快照已过期，请刷新后再确认撤单。'
    }
    return null
  }
  const writeBlockReason = cancellationBlock()
  const canConfirm = Boolean(confirming && !writeBlockReason && !orders.isError &&
    confirming.accountId === writeAccountId &&
    orders.data?.some(order => order.cl_ord_id === confirming.clOrdId && isActiveOrder(order)))
  const [confirmationExpired, setConfirmationExpired] = useState(false)
  useEffect(() => {
    if (confirming && !canConfirm) {
      confirmingRef.current = null
      setConfirming(null)
      setConfirmationExpired(true)
    }
  }, [confirming, canConfirm])

  const requestCancelFor = (clOrdId: string) => {
    if (!writeAccountId || cancellationBlock()) return
    if (pendingFor(writeAccountId, clOrdId)) return
    setConfirmationExpired(false)
    setNotSent(current => {
      const key = notSentKey(writeAccountId, clOrdId)
      if (!(key in current)) return current
      const next = { ...current }
      delete next[key]
      return next
    })
    confirmingRef.current = { clOrdId, accountId: writeAccountId }
    setConfirming(confirmingRef.current)
  }

  const pendingPanels = pendings.map(entry => (
    <PendingCancelPanel
      key={entry.commandId}
      pending={entry}
      order={entry.accountId === readAccountId
        ? orders.data?.find(order => order.cl_ord_id === entry.clOrdId) ?? null
        : null}
      currentAccountId={readAccountId}
      onFailed={removeFailedPending}
    />
  ))
  const notSentPanels = Object.entries(notSent).map(([key, message]) => (
    <div key={key} role="alert" className="rounded-lg border border-red-900/50 bg-red-950/20 p-4 text-sm text-red-300">
      {message}
    </div>
  ))

  if (orders.isLoading) {
    return (
      <div className="p-6">
        {pendingPanels}
        {notSentPanels}
        <LoadingState message="Loading orders..." />
      </div>
    )
  }
  if (orders.isError) {
    return (
      <div className="p-6">
        {pendingPanels}
        {notSentPanels}
        <ErrorState
          title="Failed to load orders"
          message={formatAPIError(orders.error)}
          onRetry={() => orders.refetch()}
        />
      </div>
    )
  }

  const reasonList = risk.data?.reasons ?? []
  const refreshOrders = async () => {
    await refetch()
    await orders.refetch()
  }

  return (
    <div className="min-h-screen bg-gray-900">
      <PageHeader title="订单与撤单">
        <Link
          to="/trading"
          className="rounded-md bg-gray-800 px-3 py-1.5 text-sm font-medium text-gray-300 hover:bg-gray-700"
        >
          返回交易与资产
        </Link>
        <span className="rounded border border-gray-700 bg-gray-900 px-3 py-2 text-sm text-gray-200">
          账户：{readAccountId || '未知'}
        </span>
        <button
          onClick={() => void refreshOrders()}
          disabled={isRefreshing}
          className="rounded-md bg-gray-800 px-3 py-1.5 text-sm font-medium text-gray-300 hover:bg-gray-700 disabled:opacity-50"
        >
          Refresh
        </button>
      </PageHeader>

      <div className="space-y-4 p-6">
        {(writeBlockReason || confirmationExpired) && (
          <div role="alert" className="rounded-lg border border-red-900/50 bg-red-950/20 p-4 text-sm text-red-300">
            {writeBlockReason ?? '账户或订单状态已变化，原撤单确认已失效。'}
          </div>
        )}
        {accountNotes.length > 0 && (
          <div role="status" className="rounded-lg border border-amber-900/50 bg-amber-950/20 p-4 text-sm text-amber-300">
            {accountNotes.join('；')}。仅展示有明确来源的只读历史；刷新恢复后再确认撤单。
          </div>
        )}
        {notSentPanels}

        {selectedOrderId && (
          <div className="rounded border border-cyan-900/50 bg-cyan-950/20 px-3 py-2 text-xs text-cyan-200">
            {orders.data?.some(order => order.cl_ord_id === selectedOrderId) ? (
              <>
                已定位深链接订单 <span className="font-mono">{selectedOrderId}</span>
              </>
            ) : (
              <>
                深链接订单 <span className="font-mono">{selectedOrderId}</span>{' '}
                不在该来源账户当前订单列表中。
              </>
            )}
          </div>
        )}
        {risk.data && risk.data.status !== 'READY' && (
          <div className="rounded-lg border border-orange-900/50 bg-orange-950/20 p-4">
            <p className="text-sm font-medium text-orange-300">
              New risk is blocked: {risk.data.status}
            </p>
            <p className="mt-1 text-xs text-orange-200/80">
              {reasonList.length ? reasonList.join(', ') : 'Reconciliation is not ready.'}
              同一安全账户的撤单仍可按既有确认流程请求。
            </p>
          </div>
        )}

        {pendingPanels}

        {cancel.isError && (
          <div className="rounded-lg border border-red-900/50 bg-red-950/20 p-4 text-sm text-red-300">
            {formatAPIError(cancel.error)}
          </div>
        )}

        {!orders.data?.length ? (
          <EmptyState
            title="No orders"
            message="No orders are recorded for this account source."
          />
        ) : (
          <div className="overflow-hidden rounded-lg border border-gray-700">
            <table className="min-w-full divide-y divide-gray-800 text-sm">
              <thead className="bg-gray-800/60 text-xs uppercase text-gray-400">
                <tr>
                  <th className="px-4 py-3 text-left">Order</th>
                  <th className="px-4 py-3 text-left">Symbol</th>
                  <th className="px-4 py-3 text-left">Side</th>
                  <th className="px-4 py-3 text-right">Qty</th>
                  <th className="px-4 py-3 text-right">Booked</th>
                  <th className="px-4 py-3 text-right">Remaining</th>
                  <th className="px-4 py-3 text-left">Status</th>
                  <th className="px-4 py-3 text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-800">
                {orders.data.map(order => (
                  <tr
                    key={order.cl_ord_id}
                    className={
                      selectedOrderId === order.cl_ord_id
                        ? 'bg-cyan-950/20'
                        : 'bg-gray-900/40'
                    }
                  >
                    <td className="px-4 py-3 font-mono text-xs text-gray-300">{order.cl_ord_id}</td>
                    <td className="px-4 py-3 text-gray-200">{order.symbol}</td>
                    <td className="px-4 py-3 text-gray-200">{order.side}</td>
                    <td className="px-4 py-3 text-right text-gray-200">{order.qty}</td>
                    <td className="px-4 py-3 text-right text-gray-200">{order.booked_qty}</td>
                    <td className="px-4 py-3 text-right text-gray-200">{order.remaining_qty}</td>
                    <td className="px-4 py-3 text-gray-200">{order.status}</td>
                    <td className="px-4 py-3 text-right">
                      {isActiveOrder(order) ? (
                        <button
                          onClick={() => requestCancelFor(order.cl_ord_id)}
                          disabled={Boolean(writeBlockReason) || cancel.isPending ||
                            Boolean(pendingFor(writeAccountId ?? '', order.cl_ord_id))}
                          className="rounded border border-orange-800 px-3 py-1 text-xs text-orange-300 hover:bg-orange-900/30 disabled:opacity-50"
                        >
                          Request cancel
                        </button>
                      ) : (
                        <span className="text-xs text-gray-500">—</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <ConfirmDialog
        isOpen={canConfirm}
        title="Request order cancellation?"
        message={
          confirming
            ? `账户 ${confirming.accountId} · 订单 ${confirming.clOrdId}。场所必须确认撤单；在收到终态观察前订单仍可能有效。`
            : ''
        }
        confirmLabel="Request cancel"
        isLoading={cancel.isPending}
        onCancel={() => {
          confirmingRef.current = null
          setConfirming(null)
        }}
        onConfirm={async () => {
          const current = confirmingRef.current
          if (!current) return
          const allowed = canConfirm && !cancellationBlock() &&
            !pendingFor(current.accountId, current.clOrdId) &&
            current.accountId === writeAccountId &&
            orders.data?.some(order => order.cl_ord_id === current.clOrdId && isActiveOrder(order))
          confirmingRef.current = null
          setConfirming(null)
          if (!allowed) {
            setConfirmationExpired(true)
            return
          }
          const { clOrdId, accountId } = current
          const commandId = newCommandId('cancel')
          setPendings(currentPendings =>
            currentPendings.some(entry =>
              entry.accountId === accountId && entry.clOrdId === clOrdId,
            )
              ? currentPendings
              : [...currentPendings, { clOrdId, commandId, accountId }],
          )
          try {
            await cancel.mutateAsync({ clOrdId, commandId })
          } catch (error) {
            if (error instanceof CancelNotSentError) {
              setPendings(current => current.filter(entry => entry.commandId !== commandId))
              setNotSent(current => ({
                ...current,
                [notSentKey(accountId, clOrdId)]: error.message,
              }))
            }
          }
        }}
      />
    </div>
  )
}

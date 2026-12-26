import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { formatAPIError } from '@/api/client'
import {
  strategyManagerAPI,
  type ManagedStrategy,
  type StrategyCommand,
  type StrategySnapshot,
  type StrategyTerms,
} from '@/api/strategyManager'
import { OBSERVATION_MAX_AGE_MS } from '@/contracts/consoleFoundation'
import { riskBlocked, snapshotBlock, type StrategySession } from './useStrategyManager'
import { classifyTradingCommandError } from './useTradingCommands'

type Action = StrategyTerms['action']
type Draft = { request: StrategyCommand; at: number; book: string; status: ManagedStrategy['status'] }

export const actionLabels = {
  LOAD: '加载', CONFIGURE: '调整仓位', ALLOCATE: '划拨资金', START: '启动', STOP: '停止',
}

export function strategyActions(status: ManagedStrategy['status']): Action[] {
  switch (status) {
    case 'NOT_LOADED': return ['LOAD']
    case 'LOADED':
    case 'STOPPED': return ['CONFIGURE', 'ALLOCATE', 'START']
    case 'STARTING':
    case 'RUNNING':
    case 'BLOCKED': return ['STOP']
  }
}

function cents(value: string) {
  if (Number(value) <= 0) return 0n
  const [base = '', exponent = '0'] = value.toLowerCase().split('e')
  const fraction = base.split('.')[1] ?? ''
  const digits = BigInt(base.replace('.', ''))
  const scale = BigInt(Number(exponent) + 2 - fraction.length)
  return scale >= 0 ? digits * 10n ** scale : digits / 10n ** -scale
}

function termsError(terms: StrategyTerms, snapshot: StrategySnapshot) {
  const usdt = /^\d{1,10}(?:\.\d{1,2})?$/
  if ('order_qty' in terms) {
    if (!/^\d{1,10}(?:\.\d{1,5})?$/.test(terms.order_qty) || !/[1-9]/.test(terms.order_qty)) {
      return '单笔数量必须大于 0，整数部分最多 10 位，最多 5 位小数。'
    }
    if (!usdt.test(terms.max_exposure_usdt) || !/[1-9]/.test(terms.max_exposure_usdt)) {
      return '最大敞口必须大于 0，整数部分最多 10 位，最多 2 位小数。'
    }
  }
  if (terms.action === 'ALLOCATE') {
    if (!usdt.test(terms.amount_usdt) || !/[1-9]/.test(terms.amount_usdt)) {
      return '划拨金额必须大于 0，整数部分最多 10 位，最多 2 位小数。'
    }
    if (cents(terms.amount_usdt) > cents(snapshot.unallocated_usdt)) return '未分配余额不足。'
  }
  return ''
}

function actionBlock(action: Action, item: ManagedStrategy, session: StrategySession) {
  const { snapshot, foundation, blocked } = session
  if (blocked || snapshotBlock(foundation, snapshot)) return '策略快照不可用'
  if (!strategyActions(item.status).includes(action) || item.pending_command_id) return '策略状态不允许此操作'
  if (action !== 'STOP' && riskBlocked(foundation, snapshot)) return '账户未就绪'
  if (action === 'START' && Number(item.available_usdt) <= 0) return '策略无可用资金，请先划拨'
  if (action === 'ALLOCATE' && cents(snapshot.unallocated_usdt) === 0n) return '未分配余额不足'
  return ''
}

function validDraft(draft: Draft, item: ManagedStrategy, session: StrategySession) {
  const { request, at, book, status } = draft
  const age = Date.now() - at
  return age >= 0 && age <= OBSERVATION_MAX_AGE_MS
    && request.owner === session.snapshot.owner && request.lease_token === session.snapshot.lease_token
    && request.code_hash === item.code_hash && request.expected_revision === item.revision
    && book === item.book_id && status === item.status
    && !actionBlock(request.action, item, session) && !termsError(request, session.snapshot)
}

function readPending(key: string) {
  try {
    return localStorage.getItem(key)
  } catch {
    return undefined
  }
}

export function useStrategyCommand(item: ManagedStrategy, session: StrategySession) {
  const { snapshot, refresh, blocked } = session
  const { strategy_id: strategyId, pending_command_id: serverId } = item
  const key = 'qts:strategy:' + snapshot.account_id + ':' + strategyId
  const [storedId, setStoredId] = useState(() => readPending(key))
  const [notice, setNotice] = useState('')
  const [sending, setSending] = useState(false)
  const [draft, setDraft] = useState<Draft | null>(null)
  const active = useRef<Draft | null>(null)
  const busy = useRef(false)
  const pending = storedId || serverId
  const unavailable = storedId === undefined ? '无法读取未决命令，已暂停操作。'
    : !navigator.locks?.request || !globalThis.crypto?.randomUUID ? '浏览器不支持安全锁或命令 ID，当前只读。' : ''

  function cancel() {
    active.current = null
    setDraft(null)
  }

  useLayoutEffect(() => () => { active.current = null }, [])
  useLayoutEffect(() => {
    if (draft && (pending || unavailable || !validDraft(draft, item, session))) {
      cancel()
      setNotice('预览已失效，请核对最新状态。')
    }
  }, [draft, pending, unavailable, item, session])

  useEffect(() => {
    if (!draft) return
    const timer = window.setTimeout(() => {
      cancel()
      setNotice('预览已过期，请重新预览。')
    }, draft.at + OBSERVATION_MAX_AGE_MS + 1 - Date.now())
    return () => window.clearTimeout(timer)
  }, [draft])

  useEffect(() => {
    const sync = (event: StorageEvent) => {
      if (event.key !== key && event.key !== null) return
      cancel()
      setStoredId(readPending(key))
    }
    window.addEventListener('storage', sync)
    return () => window.removeEventListener('storage', sync)
  }, [key])

  useEffect(() => {
    if (!serverId || storedId !== null) return
    try {
      if (!localStorage.getItem(key)) localStorage.setItem(key, serverId)
      setStoredId(readPending(key))
    } catch {
      setStoredId(undefined)
    }
  }, [key, serverId, storedId])

  const command = useQuery({
    queryKey: ['strategy-command', snapshot.account_id, pending],
    queryFn: () => strategyManagerAPI.command(pending!),
    enabled: Boolean(pending) && !sending,
    retry: false,
    refetchInterval: query => {
      const status = query.state.data?.status
      return status === 'CONFIRMED' || status === 'FAILED' ? false : 2_000
    },
  })
  const result = command.isError ? undefined : command.data
  const terminal = result?.status === 'FAILED' || result?.status === 'CONFIRMED' ? result : null

  useEffect(() => {
    if (!terminal || blocked || sending || serverId === terminal.command_id) return
    let disposed = false
    void refresh().then(latest => {
      const current = latest.items.find(entry => entry.strategy_id === strategyId)
      if (disposed || !current || current.pending_command_id === terminal.command_id) return
      if (localStorage.getItem(key) === terminal.command_id) localStorage.removeItem(key)
      setStoredId(readPending(key))
      const outcome = terminal.status === 'FAILED' ? '命令失败' : '命令已确认，效果以策略快照为准'
      setNotice([outcome, terminal.error, terminal.command_id].filter(Boolean).join(' · '))
    }).catch(error => {
      if (!disposed) setNotice('未能核对命令后的状态：' + formatAPIError(error))
    })
    return () => { disposed = true }
  }, [terminal, blocked, sending, serverId, refresh, key, strategyId])

  function disabledReason(action: Action) {
    if (unavailable || pending || sending) return '当前不可提交'
    return actionBlock(action, item, session)
  }

  function preview(terms: StrategyTerms) {
    if (active.current || busy.current || disabledReason(terms.action)) return
    const problem = termsError(terms, snapshot)
    if (problem) {
      setNotice(problem)
      return
    }
    setNotice('')
    active.current = {
      at: Date.now(), book: item.book_id, status: item.status,
      request: {
        command_id: 'strategy-ui-' + crypto.randomUUID(),
        account_id: snapshot.account_id, owner: snapshot.owner, lease_token: snapshot.lease_token,
        code_hash: item.code_hash, expected_revision: item.revision, ...terms,
      },
    }
    setDraft(active.current)
  }

  async function confirm() {
    if (!draft || active.current !== draft || busy.current || pending) return
    const { request } = draft
    busy.current = true
    setSending(true)
    let submitted = false
    try {
      if (!validDraft(draft, item, session)) throw new Error('预览已失效')
      const latest = await refresh()
      const current = latest.items.find(entry => entry.strategy_id === strategyId)
      await navigator.locks.request(key, { ifAvailable: true }, async lock => {
        if (!lock || localStorage.getItem(key)) {
          setStoredId(readPending(key))
          throw new Error('其他窗口正在处理命令')
        }
        if (active.current !== draft || !current || !validDraft(draft, current, { ...session, snapshot: latest })) {
          throw new Error('策略状态、租约或余额已变化，请重新预览')
        }
        localStorage.setItem(key, request.command_id)
        setStoredId(request.command_id)
        cancel()
        submitted = true
        const receipt = await strategyManagerAPI.submit(strategyId, request)
        setNotice(['已收到回执，不代表操作已生效', receipt.status, receipt.error].filter(Boolean).join(' · '))
      })
    } catch (error) {
      const detail = formatAPIError(error)
      if (!submitted) {
        setNotice('复核失败，未发送：' + detail)
      } else if (classifyTradingCommandError(error) === 'failed') {
        if (readPending(key) === request.command_id) localStorage.removeItem(key)
        setStoredId(readPending(key))
        setNotice('命令未受理：' + detail)
      } else {
        setNotice('提交结果未知，只追踪原命令，不会重发：' + detail)
      }
    } finally {
      cancel()
      busy.current = false
      setSending(false)
    }
  }

  return {
    pending, result, sending, draft, unavailable, notice, setNotice, disabledReason, preview, confirm, cancel,
    lookupError: command.isError ? formatAPIError(command.error) : '',
  }
}

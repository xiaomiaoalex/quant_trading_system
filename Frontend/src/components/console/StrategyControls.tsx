import { useState } from 'react'
import { createPortal } from 'react-dom'
import type { ManagedStrategy, StrategyCommand, StrategyTerms } from '@/api/strategyManager'
import { ConfirmDialog } from '@/components/ui'
import { actionLabels, strategyActions, useStrategyCommand } from '@/hooks/useStrategyCommand'
import type { StrategySession } from '@/hooks/useStrategyManager'

type Action = StrategyTerms['action']
type Editor = Exclude<Action, 'START' | 'STOP'>

const button = 'min-h-11 rounded-lg px-3 py-2 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300 disabled:cursor-not-allowed disabled:opacity-45 '
const primary = button + 'bg-cyan-300 text-slate-950 enabled:hover:bg-cyan-200'
const secondary = button + 'border border-slate-600 text-slate-100 enabled:hover:bg-slate-700'
const stop = button + 'border border-rose-400/50 bg-rose-950/50 text-rose-200 enabled:hover:bg-rose-900'
const input = 'mt-1 block min-h-11 w-full rounded-md border-slate-600 bg-slate-950 text-base text-slate-100 focus:border-cyan-400 focus:ring-cyan-400'

function StrategyInputs({ item, action, disabled, onPreview, onCancel }: {
  item: ManagedStrategy
  action: Editor
  disabled: boolean
  onPreview: (terms: StrategyTerms) => void
  onCancel: () => void
}) {
  const [quantity, setQuantity] = useState(item.order_qty ?? '')
  const [cap, setCap] = useState(item.max_exposure_usdt ?? '')
  const [amount, setAmount] = useState('')
  return (
    <form className="space-y-3 rounded-lg bg-slate-950/60 p-3 text-sm text-slate-300" onSubmit={event => {
      event.preventDefault()
      if (action === 'ALLOCATE') onPreview({ action, amount_usdt: amount })
      else onPreview({ action, order_qty: quantity, max_exposure_usdt: cap })
    }}>
      {action === 'ALLOCATE' ? (
        <>
          <p className="break-all text-amber-200">单向划拨 · UNALLOCATED → {item.book_id}</p>
          <label className="block">划拨金额（USDT）
            <input className={input} inputMode="decimal" autoComplete="off" value={amount}
              placeholder="最多 2 位小数" onChange={event => setAmount(event.target.value)} />
          </label>
        </>
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-2">
            <label>单笔数量（BTC）
              <input className={input} inputMode="decimal" autoComplete="off" value={quantity}
                placeholder="最多 5 位小数" onChange={event => setQuantity(event.target.value)} />
            </label>
            <label>最大敞口（USDT）
              <input className={input} inputMode="decimal" autoComplete="off" value={cap}
                placeholder="最多 2 位小数" onChange={event => setCap(event.target.value)} />
            </label>
          </div>
          <p className="text-xs text-slate-400">仅设置本策略的下单数量与敞口上限，不自动划拨资金。</p>
        </>
      )}
      <div className="flex gap-2">
        <button type="submit" disabled={disabled} className={primary}>预览{actionLabels[action]}</button>
        <button type="button" className={secondary} onClick={onCancel}>取消</button>
      </div>
    </form>
  )
}

function Preview({ request, item }: { request: StrategyCommand; item: ManagedStrategy }) {
  return (
    <div className="space-y-2 break-words text-slate-200 [overflow-wrap:anywhere]">
      <p>{request.account_id} · {item.strategy_id} · 修订 {request.expected_revision}</p>
      <p>策略账簿：{item.book_id} · 可用 {item.available_usdt} USDT</p>
      {request.action === 'ALLOCATE' ? (
        <p className="text-amber-200">从 UNALLOCATED 单向划入 {request.amount_usdt} USDT，不能在此转回。</p>
      ) : (
        <p>单笔 {'order_qty' in request ? request.order_qty : item.order_qty ?? '—'} BTC · 最大敞口{' '}
          {'max_exposure_usdt' in request ? request.max_exposure_usdt : item.max_exposure_usdt ?? '—'} USDT</p>
      )}
      {request.action === 'LOAD' && <p>加载后需另行划拨和启动。</p>}
      {request.action === 'START' && <p className="text-amber-200">启动后策略可根据已收盘行情自动提交 Demo 订单。</p>}
      {request.action === 'STOP' && <p className="text-amber-200">停止不会自动平仓或撤单。现有持仓与挂单仍需单独处理。</p>}
      <p className="font-mono text-xs text-slate-400">{request.command_id}</p>
    </div>
  )
}

export function StrategyControls({ item, session }: { item: ManagedStrategy; session: StrategySession }) {
  const [editor, setEditor] = useState<Editor | null>(null)
  const command = useStrategyCommand(item, session)
  const { draft, pending, result, sending, disabledReason, preview } = command
  const actions = strategyActions(item.status)

  function select(action: Action) {
    command.setNotice('')
    if (action === 'START' || action === 'STOP') preview({ action })
    else setEditor(action)
  }

  return (
    <div className="mt-auto space-y-3 border-t border-slate-700/60 p-4 text-sm [overflow-wrap:anywhere]">
      {command.unavailable && <p className="text-amber-200">{command.unavailable}</p>}
      {command.notice && <p role="status" className="text-amber-200">{command.notice}</p>}
      {pending ? (
        <div role="status" className="space-y-1 text-slate-300">
          <p className="font-mono text-xs text-cyan-200">{pending} · {sending ? '提交中' : result?.status ?? '待查询'}</p>
          {item.pending_command_id && pending !== item.pending_command_id && (
            <p>服务端另有待决命令：{item.pending_command_id}</p>
          )}
          {result?.error && <p className="text-rose-300">{result.error}</p>}
          {command.lookupError && <p className="text-amber-200">查询失败：{command.lookupError}</p>}
          <p className="text-xs">仅查询原命令，不自动重发。以最新策略快照核实效果。</p>
        </div>
      ) : (
        <>
          {actions.includes('START') && Number(item.available_usdt) <= 0 && (
            <p className="text-xs text-amber-200">策略无可用资金，请先划拨再启动。</p>
          )}
          {actions.includes('ALLOCATE') && disabledReason('ALLOCATE') === '未分配余额不足' && (
            <p className="text-xs text-amber-200">未分配余额不足，暂不可划拨。</p>
          )}
          {editor && actions.includes(editor) ? (
            <StrategyInputs key={[editor, item.revision, item.code_hash, item.book_id].join(':')}
              item={item} action={editor} onPreview={preview} disabled={Boolean(disabledReason(editor))}
              onCancel={() => { setEditor(null); command.setNotice('') }} />
          ) : (
            <div className="flex flex-wrap gap-2">
              {actions.map(action => (
                <button key={action} type="button" disabled={Boolean(disabledReason(action))}
                  className={(action === 'STOP' ? stop : action === 'START' || action === 'LOAD' ? primary : secondary) + ' grow'}
                  onClick={() => select(action)}>
                  {actionLabels[action]}
                </button>
              ))}
            </div>
          )}
        </>
      )}
      {draft && createPortal(
        <div className="[&_.dialog-panel]:max-h-[90dvh] [&_.dialog-panel]:w-[calc(100%-1.5rem)] [&_.dialog-panel]:overflow-y-auto">
          <ConfirmDialog isOpen title={'确认' + actionLabels[draft.request.action] + ' · ' + (item.name || item.strategy_id)}
            message={<Preview request={draft.request} item={item} />}
            confirmLabel={'确认' + actionLabels[draft.request.action]} cancelLabel="返回核对"
            variant={draft.request.action === 'STOP' ? 'danger' : 'warning'} isLoading={sending}
            onCancel={() => { if (!sending) command.cancel() }}
            onConfirm={async () => { await command.confirm(); setEditor(null) }} />
        </div>, document.body,
      )}
    </div>
  )
}

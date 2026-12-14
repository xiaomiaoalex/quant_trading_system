import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { tradingAPI, type TradingControlRequest } from '@/api/trading'
import { formatAPIError, isAPIError } from '@/api/client'
import type { CommandReceiptContract, TradingCommand, TradingCommandList } from '@/contracts/tradingCommands'
import { consoleFoundationKeys } from '@/hooks/useConsoleFoundation'

export type TradingWriteOutcome<T> =
  | { kind: 'accepted'; value: T }
  | { kind: 'failed'; error: string }
  | { kind: 'unknown'; error: string }

const CONFIRMED_PRE_WRITE_REJECTIONS = new Set([
  'HTTP_400',
  'HTTP_401',
  'HTTP_403',
  'HTTP_404',
  'HTTP_409',
  'HTTP_422',
])

export function classifyTradingCommandError(error: unknown): 'failed' | 'unknown' {
  if (!isAPIError(error) || typeof error.code !== 'string') return 'unknown'
  return CONFIRMED_PRE_WRITE_REJECTIONS.has(error.code) ? 'failed' : 'unknown'
}

export const tradingCommandKeys = {
  all: ['trading-commands'] as const,
  list: (accountId: string, limit: number, offset: number) =>
    [...tradingCommandKeys.all, 'list', accountId, limit, offset] as const,
  detail: (accountId: string, commandId: string) =>
    [...tradingCommandKeys.all, 'detail', accountId, commandId] as const,
}

function isActiveCommand(command: Pick<TradingCommand, 'status'>): boolean {
  return ['QUEUED', 'SENDING', 'UNKNOWN'].includes(command.status)
}

export function useTradingCommands(
  accountId: string | null,
  options: { limit?: number; offset?: number } = {},
) {
  const limit = options.limit ?? 50
  const offset = options.offset ?? 0
  return useQuery<TradingCommandList>({
    queryKey: tradingCommandKeys.list(accountId ?? '', limit, offset),
    queryFn: () => tradingAPI.listCommands(accountId as string, { limit, offset }),
    enabled: Boolean(accountId),
    staleTime: 5_000,
    retry: 1,
  })
}

export function useTradingCommand(accountId: string | null, commandId: string | null) {
  return useQuery<TradingCommand>({
    queryKey: tradingCommandKeys.detail(accountId ?? '', commandId ?? ''),
    queryFn: () => tradingAPI.getCommand(commandId as string, accountId as string),
    enabled: Boolean(accountId && commandId),
    staleTime: 2_000,
    retry: 1,
    refetchInterval: current => {
      const command = current.state.data
      return command && isActiveCommand(command) ? 2_000 : false
    },
  })
}

export function useSubmitTradingControl(accountId: string | null) {
  const queryClient = useQueryClient()
  const mutation = useMutation<CommandReceiptContract, unknown, TradingControlRequest>({
    mutationFn: request => tradingAPI.controlCommand(request),
    retry: false,
    onSuccess: receipt => {
      queryClient.setQueryData(
        tradingCommandKeys.detail(accountId ?? '', receipt.command_id),
        undefined,
      )
      void queryClient.invalidateQueries({ queryKey: tradingCommandKeys.all })
      void queryClient.invalidateQueries({ queryKey: consoleFoundationKeys.all })
    },
  })

  return {
    submit: async (request: TradingControlRequest): Promise<TradingWriteOutcome<CommandReceiptContract>> => {
      try {
        return { kind: 'accepted', value: await mutation.mutateAsync(request) }
      } catch (error) {
        return { kind: classifyTradingCommandError(error), error: formatAPIError(error) }
      }
    },
    isPending: mutation.isPending,
    error: mutation.error ? formatAPIError(mutation.error) : null,
  }
}

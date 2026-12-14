import { z } from 'zod'

export const TradingCommandStatusSchema = z.enum([
  'QUEUED',
  'SENDING',
  'UNKNOWN',
  'CONFIRMED',
  'FAILED',
])

export const CommandChildSchema = z.object({
  command_id: z.string(),
  cl_ord_id: z.string(),
  status: z.string(),
  error: z.string(),
  order_status: z.string(),
})

export const TradingCommandSchema = z.object({
  command_id: z.string(),
  cl_ord_id: z.string(),
  kind: z.string(),
  action: z.string(),
  status: TradingCommandStatusSchema,
  error: z.string(),
  actor: z.string(),
  order_status: z.string(),
  reason: z.string().nullable(),
  resolution_code: z.string().nullable(),
  evidence: z.record(z.unknown()).nullable(),
  created_at_ms: z.number().int().nonnegative().nullable(),
  updated_at_ms: z.number().int().nonnegative().nullable(),
  parent_command_id: z.string().nullable(),
  children: z.array(CommandChildSchema),
})

export const TradingCommandListSchema = z.object({
  items: z.array(TradingCommandSchema),
  total: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
  has_more: z.boolean(),
})

export const CommandReceiptSchema = z.object({
  command_id: z.string(),
  cl_ord_id: z.string(),
  kind: z.string(),
  status: TradingCommandStatusSchema,
  order_status: z.string(),
  error: z.string(),
})

export type TradingCommand = z.infer<typeof TradingCommandSchema>
export type CommandChild = z.infer<typeof CommandChildSchema>
export type TradingCommandList = z.infer<typeof TradingCommandListSchema>
export type CommandReceiptContract = z.infer<typeof CommandReceiptSchema>

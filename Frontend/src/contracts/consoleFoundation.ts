import { z } from 'zod'

export const ExecutionConfigSummarySchema = z.object({
  strategy_config_sha256: z.string().nullable(),
  risk_policy_sha256: z.string().nullable(),
})

export const ExecutionStrategyIdentitySchema = z.object({
  deployment_id: z.string(),
  strategy_id: z.string(),
  book_id: z.string(),
  version: z.string(),
  symbols: z.array(z.string()),
  warmup_state: z.string().nullable(),
  strategy_ready: z.boolean().nullable(),
})

export const RuntimeObservationSchema = z.object({
  published: z.boolean(),
  owner: z.string().nullable(),
  lease_token: z.string().nullable(),
  observed_at: z.string().nullable(),
  config: ExecutionConfigSummarySchema,
  strategy: ExecutionStrategyIdentitySchema.nullable(),
  strategy_manager: z.boolean().optional(),
  managed_active: z.boolean().optional(),
})

export const ControlAdmissionSchema = z.object({
  policy_source: z.literal('CONTROL_LOCAL_CONFIG'),
  policy_sha256: z.string().nullable(),
  observed_at: z.string().nullable(),
})

export const ConsoleRuntimeFactsSchema = z.object({
  status: z.string(),
  deployment_role: z.enum(['PREVIEW', 'DEMO', 'LIVE', 'PRODUCTION', 'UNKNOWN']),
  execution_environment: z.union([
    z.literal('DEMO'),
    z.literal('LIVE'),
    z.literal('UNKNOWN'),
  ]),
  account_id: z.string().nullable(),
  checked_at: z.string().nullable(),
  execution: RuntimeObservationSchema,
  control_admission: ControlAdmissionSchema,
  release: z.record(z.string()),
})

export const TradingHealthSchema = z.object({
  status: z.enum(['ok', 'blocked', 'unavailable']),
  ready: z.boolean(),
  reasons: z.array(z.string()),
  account_id: z.string().nullable().optional(),
  instance_owner: z.string().optional(),
  lease_token: z.string().optional(),
  release: z.object({
    release_id: z.string(),
    commit: z.string(),
    image_digest: z.string(),
    environment: z.string(),
  }),
})

export const AssetRiskViewSchema = z.object({
  total: z.string(),
  external_locked: z.string(),
  held: z.string(),
  available: z.string(),
})

export const BalanceDifferenceSchema = z.object({
  internal: z.string(),
  venue: z.string(),
  difference: z.string(),
})

export const AccountRiskViewSchema = z.object({
  account_id: z.string(),
  status: z.string(),
  account_version: z.number(),
  generation: z.number(),
  checked_at_ms: z.number().nullable(),
  reasons: z.array(z.string()),
  assets: z.record(AssetRiskViewSchema),
  positions: z.record(z.string()),
  valuation_complete: z.boolean(),
  venue_balances: z.record(z.string()).optional(),
  balance_differences: z.record(BalanceDifferenceSchema).optional(),
})

export type ConsoleRuntimeFacts = z.infer<typeof ConsoleRuntimeFactsSchema>
export type AccountRiskViewContract = z.infer<typeof AccountRiskViewSchema>
export type TradingHealth = z.infer<typeof TradingHealthSchema>
export type RuntimeObservation = z.infer<typeof RuntimeObservationSchema>
export type ExecutionStrategyIdentity = z.infer<typeof ExecutionStrategyIdentitySchema>

export const OBSERVATION_MAX_AGE_MS = 30_000

export function isExecutionObservationCurrent(
  observation: RuntimeObservation,
  status?: string,
  options: { now?: number; requestActive?: boolean; refreshFailed?: boolean } = {},
): boolean {
  if (status !== 'current') return false
  if (options.requestActive || options.refreshFailed) return false
  if (!observation.published || !observation.owner || !observation.lease_token || !observation.observed_at) {
    return false
  }
  const observedAt = Date.parse(observation.observed_at)
  const age = (options.now ?? Date.now()) - observedAt
  return Number.isFinite(observedAt) && age >= 0 && age <= OBSERVATION_MAX_AGE_MS
}

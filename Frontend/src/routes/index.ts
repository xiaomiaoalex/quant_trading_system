export { LegacyRedirect } from './LegacyRedirect'
export { NotFoundPage } from './NotFoundPage'
export {
  CANONICAL_ROUTES,
  LEGACY_ROUTE_RULES,
  RETAINED_DETAIL_ROUTES,
  buildMigrationTarget,
  findRedirectLoop,
  legacyRuleFor,
} from './routeMigration'
export type { LegacyRouteRule, LegacyRouteDecision } from './routeMigration'
export type { LegacyRedirectState } from './LegacyRedirect'

import { Navigate, useLocation } from 'react-router-dom'
import { buildMigrationTarget, type LegacyRouteRule } from './routeMigration'

export interface LegacyRedirectState {
  migratedFrom: string
  migrationReason: string
}

interface LegacyRedirectProps {
  rule: LegacyRouteRule
}

/**
 * 旧 URL 迁移：保留规则声明的查询参数与 hash，经 replace 跳转。
 * 迁移说明放在 location.state，刷新后失效，但目标页仍可独立深链访问。
 */
export function LegacyRedirect({ rule }: LegacyRedirectProps) {
  const location = useLocation()
  const target = buildMigrationTarget(rule, location.search, location.hash)
  const state: LegacyRedirectState = {
    migratedFrom: location.pathname,
    migrationReason: rule.reason,
  }
  return <Navigate to={target} replace state={state} />
}

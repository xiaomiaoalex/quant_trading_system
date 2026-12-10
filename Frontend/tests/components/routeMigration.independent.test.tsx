/**
 * 第四阶段 CLOSE-01 独立测试：旧 URL 迁移规则、深链接参数保留、未知路径落点。
 *
 * 期望值来源：work-order CLOSE-01、docs/QUANT_CONSOLE_REDESIGN_RFC.md §5、
 * 后端挂载与退役端点（trader/api/routes/control_views.py）以及本阶段
 * Frontend/frontend_docs/ROUTE_MIGRATION.md。测试不读取实现生成的期望值。
 */
import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import {
  CANONICAL_ROUTES,
  LEGACY_ROUTE_RULES,
  RETAINED_DETAIL_ROUTES,
  buildMigrationTarget,
  findRedirectLoop,
  legacyRuleFor,
} from '@/routes/routeMigration'
import { LegacyRedirect } from '@/routes/LegacyRedirect'
import { NotFoundPage } from '@/routes/NotFoundPage'

function LocationProbe() {
  const location = useLocation()
  return (
    <div>
      <div data-testid="pathname">{location.pathname}</div>
      <div data-testid="search">{location.search}</div>
      <div data-testid="hash">{location.hash}</div>
    </div>
  )
}

function renderRule(path: string, entry: string) {
  const rule = legacyRuleFor(path)
  if (!rule) throw new Error(`missing rule for ${path}`)
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path={rule.from} element={<LegacyRedirect rule={rule} />} />
        <Route path="*" element={<LocationProbe />} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('旧 URL 迁移规则表', () => {
  it('覆盖所有已退役旧路径且没有重定向环', () => {
    expect(findRedirectLoop()).toBeNull()
    const expected = [
      '/monitor',
      '/research/data',
      '/research/backtests',
      '/backtests',
      '/reports',
      '/portfolio-allocation',
      '/portfolio-autopilot',
      '/replay',
    ]
    expect(LEGACY_ROUTE_RULES.map(rule => rule.from).sort()).toEqual(expected.sort())
  })

  it('目标只落在六域或保留详情页，不回到旧路径', () => {
    const allowed = new Set<string>([...CANONICAL_ROUTES, ...RETAINED_DETAIL_ROUTES])
    for (const rule of LEGACY_ROUTE_RULES) {
      expect(allowed.has(rule.to), `${rule.from} -> ${rule.to}`).toBe(true)
      expect(rule.decision).toBe('redirect')
      expect(rule.reason.length).toBeGreaterThan(10)
    }
  })

  it('每条规则显式声明保留参数并保留 hash', () => {
    const byFrom = new Map(LEGACY_ROUTE_RULES.map(rule => [rule.from, rule]))
    expect(byFrom.get('/research/data')?.preserveQuery).toEqual([
      'dataset_id',
      'run_id',
      'job_id',
    ])
    expect(byFrom.get('/research/backtests')?.preserveQuery).toEqual(['dataset_id', 'run_id'])
    expect(byFrom.get('/backtests')?.preserveQuery).toEqual(['dataset_id', 'run_id'])
    expect(byFrom.get('/reports')?.preserveQuery).toEqual(['run_id'])
    expect(byFrom.get('/portfolio-allocation')?.preserveQuery).toEqual(['deployment_id'])
    expect(byFrom.get('/portfolio-autopilot')?.preserveQuery).toEqual(['deployment_id'])
    expect(byFrom.get('/replay')?.preserveQuery).toEqual(['job_id', 'command_id'])
    expect(byFrom.get('/monitor')?.preserveQuery).toEqual([])
    for (const rule of LEGACY_ROUTE_RULES) expect(rule.keepHash).toBe(true)
  })

  it('buildMigrationTarget 丢弃未声明参数并保留声明的重复值', () => {
    const rule = legacyRuleFor('/research/data')
    if (!rule) throw new Error('rule missing')
    expect(
      buildMigrationTarget(
        rule,
        '?dataset_id=ds1&dataset_id=ds2&job_id=job1&unrelated=x',
        '#details',
      ),
    ).toBe('/data?dataset_id=ds1&dataset_id=ds2&job_id=job1#details')
  })
})

describe('LegacyRedirect 运行行为', () => {
  it('把 /research/data 深链迁移到 /data 并保留 dataset_id 与 hash', () => {
    renderRule('/research/data', '/research/data?dataset_id=ds_deep&unrelated=1#gap')
    expect(screen.getByTestId('pathname').textContent).toBe('/data')
    expect(screen.getByTestId('search').textContent).toBe('?dataset_id=ds_deep')
    expect(screen.getByTestId('hash').textContent).toBe('#gap')
  })

  it('反例：/research/data 保留全部三个声明身份并丢弃未声明参数', () => {
    renderRule(
      '/research/data',
      '/research/data?dataset_id=ds_deep&run_id=r1&job_id=j1&unrelated=x#gap',
    )
    expect(screen.getByTestId('pathname').textContent).toBe('/data')
    expect(screen.getByTestId('search').textContent).toBe(
      '?dataset_id=ds_deep&run_id=r1&job_id=j1',
    )
    expect(screen.getByTestId('hash').textContent).toBe('#gap')
  })

  it('反例：/monitor 丢弃查询参数但保留 hash', () => {
    renderRule('/monitor', '/monitor?tab=alerts#top')
    expect(screen.getByTestId('pathname').textContent).toBe('/overview')
    expect(screen.getByTestId('search').textContent).toBe('')
    expect(screen.getByTestId('hash').textContent).toBe('#top')
  })

  it('把 /reports?run_id 迁移到 /research 并保留 run_id', () => {
    renderRule('/reports', '/reports?run_id=bt_1')
    expect(screen.getByTestId('pathname').textContent).toBe('/research')
    expect(screen.getByTestId('search').textContent).toBe('?run_id=bt_1')
  })

  it('把 /replay 迁移到 /trading 并保留 command_id', () => {
    renderRule('/replay', '/replay?command_id=cmd_9')
    expect(screen.getByTestId('pathname').textContent).toBe('/trading')
    expect(screen.getByTestId('search').textContent).toBe('?command_id=cmd_9')
  })

  it('把 /monitor 迁移到 /overview，不携带旧查询参数', () => {
    renderRule('/monitor', '/monitor?tab=alerts')
    expect(screen.getByTestId('pathname').textContent).toBe('/overview')
    expect(screen.getByTestId('search').textContent).toBe('')
  })
})

describe('未知路径落点', () => {
  it('渲染六域可恢复入口并显示原路径', () => {
    render(
      <MemoryRouter initialEntries={['/legacy/unknown']}>
        <Routes>
          <Route path="*" element={<NotFoundPage />} />
        </Routes>
      </MemoryRouter>,
    )
    expect(screen.getByRole('alert').textContent).toContain('/legacy/unknown')
    const navigation = screen.getByRole('navigation', { name: '可恢复入口' })
    const links = navigation.querySelectorAll('a')
    expect(links).toHaveLength(6)
    const hrefs = Array.from(links).map(link => link.getAttribute('href'))
    expect(hrefs.sort()).toEqual([...CANONICAL_ROUTES].sort())
  })
})

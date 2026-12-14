/**
 * 第四阶段 CLOSE-02 独立测试：退休写端点不得再被可达 UI 调用。
 *
 * 以源码静态检查固定迁移结果：App 路由、API 客户端与 hooks 中不得再出现
 * 410/未挂载写端点。真实运行时由浏览器与组件测试补充。
 */
import { describe, expect, it } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, resolve } from 'node:path'
import * as pages from '@/pages'

const SRC = resolve(process.cwd(), 'src')

function read(path: string): string {
  return readFileSync(join(SRC, path), 'utf8')
}

function walk(dir: string, files: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) walk(full, files)
    else if (/\.(ts|tsx)$/.test(entry)) files.push(full)
  }
  return files
}

describe('退休写客户端静态清理', () => {
  it('App 只挂载六域、保留详情页和显式迁移规则', () => {
    const app = read('App.tsx')
    for (const retired of [
      'element={<Monitor',
      'element={<Replay',
      'element={<Backtests',
      'element={<Reports',
      'element={<Portfolio',
      'element={<Research',
    ]) {
      expect(app, `App.tsx must not render ${retired}`).not.toContain(retired)
    }
    expect(app).toContain('LEGACY_ROUTE_RULES.map')
    expect(app).toContain('NotFoundPage')
  })

  it('策略 API 不再暴露生命周期与参数写入端点', () => {
    const api = read('api/strategies.ts')
    for (const fragment of [
      'loadStrategy(',
      'unloadStrategy(',
      'startStrategy(',
      'stopStrategy(',
      'pauseStrategy(',
      'resumeStrategy(',
      'forceResumeStrategy(',
      'updateParams(',
      'createStrategyCode(',
      'debugStrategyCode(',
      'setSafetyGateEnabled(',
    ]) {
      expect(api, `strategies API must not contain ${fragment}`).not.toContain(fragment)
    }
  })

  it('研究 API 不再暴露候选/自动组合/分配写入端点', () => {
    const api = read('api/research.ts')
    for (const fragment of [
      '/v1/strategy-candidates',
      '/v1/portfolio-autopilot',
      'promoteCandidateToPaper(',
      'upsertAllocation(',
      'createCandidate(',
      'getAutopilotSnapshot(',
    ]) {
      expect(api, `research API must not contain ${fragment}`).not.toContain(fragment)
    }
  })

  it('监控 API 不再暴露告警/等级写端点', () => {
    const api = read('api/monitor.ts')
    for (const fragment of [
      '/v1/monitor/rules',
      'clear-all',
      'clearAlert(',
      'clearAllAlerts(',
      'setKillSwitch',
      'createAlertRule',
      'deleteAlertRule',
    ]) {
      expect(api, `monitor API must not contain ${fragment}`).not.toContain(fragment)
    }
    const hooks = read('hooks/useMonitorSnapshot.ts')
    for (const fragment of ['useClearAlert', 'useClearAllAlerts', 'useSetKillSwitch', 'useSafetyGate']) {
      expect(hooks, `monitor hooks must not contain ${fragment}`).not.toContain(fragment)
    }
  })

  it('pages 模块不导出退休页面组件（运行时模块检查）', () => {
    const barrel = pages as unknown as Record<string, unknown>
    for (const name of [
      'Monitor',
      'Replay',
      'Backtests',
      'Reports',
      'PortfolioAllocation',
      'PortfolioAutopilot',
      'Research',
    ]) {
      expect(barrel[name], `${name} must not be exported from @/pages`).toBeUndefined()
    }
    for (const name of [
      'ConsoleOverview',
      'ConsoleStrategies',
      'ConsoleTrading',
      'ConsoleData',
      'ConsoleResearch',
      'ConsoleRisk',
      'Reconcile',
      'Chat',
      'Audit',
      'CryptoRiskOps',
      'Orders',
    ]) {
      expect(typeof barrel[name], `${name} must stay mounted and exported`).toBe('function')
    }
  })

  it('源码中不存在已删除客户端的导入', () => {
    const files = walk(SRC)
    for (const file of files) {
      const content = readFileSync(file, 'utf8')
      expect(content, `${file} imports deleted backtests client`).not.toMatch(
        /from ['"]@\/api\/backtests['"]/,
      )
      expect(content, `${file} imports deleted replay client`).not.toMatch(
        /from ['"]@\/api\/replay['"]/,
      )
      expect(content, `${file} imports deleted replay hook`).not.toMatch(
        /from ['"]@\/hooks\/useReplay['"]/,
      )
    }
  })
})

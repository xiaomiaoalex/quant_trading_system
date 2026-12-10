// 第四阶段：只导出已挂载的六域页面与保留详情页。
// 未挂载的旧页面（Data/ResearchData/ResearchBacktests/Strategies）不再从 barrel
// 导出，避免被 App 的导入链打包；其既有测试直接引用文件路径。
export * from './ConsoleOverview'
export * from './ConsoleStrategies'
export * from './ConsoleTrading'
export * from './ConsoleData'
export * from './ConsoleResearch'
export * from './ConsoleRisk'
export * from './Reconcile'
export * from './Chat'
export * from './Audit'
export * from './CryptoRiskOps'
export * from './Orders'

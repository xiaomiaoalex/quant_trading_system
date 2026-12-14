"""
API Models - Pydantic schemas for the Systematic Trader Control Plane API
===========================================================================
Based on OpenAPI 3.0.3 specification v0.2.0

This module defines all request/response models for the API endpoints.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, TypeAlias

from pydantic import BaseModel, Field, field_validator

# ==================== Common Models ====================


class ActionResult(BaseModel):
    """通用操作结果"""

    ok: bool
    message: Optional[str] = None


# ==================== Strategy Models ====================


class Strategy(BaseModel):
    """策略元数据"""

    strategy_id: str
    name: str
    description: Optional[str] = None
    entrypoint: str
    language: str = "python"
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class StrategyRegisterRequest(BaseModel):
    """注册策略请求"""

    strategy_id: str
    name: str
    description: Optional[str] = None
    entrypoint: str = Field(
        ..., json_schema_extra={"example": "strategies.mean_reversion:Strategy"}
    )
    language: str = "python"


class StrategyCodeVersion(BaseModel):
    """策略代码版本"""

    strategy_id: str
    code_version: int
    code: str
    checksum: str
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    notes: Optional[str] = None


class StrategyCodeView(BaseModel):
    """策略源码视图。

    saved_code 表示 Strategy Lab 保存的版本；module_entrypoint 表示后端包内
    trader.* 模块源码。该视图只用于研究/运维查看，不改变部署入口语义。
    """

    strategy_id: str
    source_type: Literal["saved_code", "module_entrypoint"]
    code: str
    code_version: Optional[int] = None
    checksum: Optional[str] = None
    module_path: Optional[str] = None
    entrypoint: Optional[str] = None
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    notes: Optional[str] = None


class StrategyCodeCreateRequest(BaseModel):
    """策略代码新建/保存请求"""

    strategy_id: str
    code: str = Field(..., min_length=1)
    name: Optional[str] = None
    description: Optional[str] = None
    created_by: str = "console_user"
    notes: Optional[str] = None
    register_if_missing: bool = True


class StrategyCodeDebugRequest(BaseModel):
    """策略代码调试请求"""

    strategy_id: Optional[str] = None
    code: str = Field(..., min_length=1)
    config: Dict[str, Any] = Field(default_factory=dict)
    sample_market_data: Optional[List[Dict[str, Any]]] = None


class StrategyCodeDebugResponse(BaseModel):
    """策略代码调试响应"""

    ok: bool
    syntax_ok: bool
    protocol_ok: bool
    validation_status: Optional[str] = None
    checksum: Optional[str] = None
    signals: List[Dict[str, Any]] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class StrategyVersion(BaseModel):
    """策略版本"""

    strategy_id: str
    version: int
    code_ref: str = Field(..., json_schema_extra={"example": "git:abcd1234"})
    requirements: Optional[Dict[str, Any]] = None
    param_schema: Optional[Dict[str, Any]] = None
    created_at: Optional[str] = None
    created_by: Optional[str] = None


class StrategyVersionCreateRequest(BaseModel):
    """创建策略版本请求"""

    version: int
    code_ref: str
    requirements: Optional[Dict[str, Any]] = None
    param_schema: Optional[Dict[str, Any]] = None
    created_by: Optional[str] = None


class VersionedConfig(BaseModel):
    """版本化配置"""

    scope: str = Field(..., json_schema_extra={"example": "GLOBAL"})
    version: int
    config: Dict[str, Any]
    created_at: Optional[str] = None
    created_by: Optional[str] = None


class VersionedConfigUpsertRequest(BaseModel):
    """版本化配置更新请求"""

    scope: str
    config: Dict[str, Any]
    created_by: str


class RiskEventIngestRequest(BaseModel):
    """风险事件上报请求"""

    dedup_key: str
    severity: Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
    reason: str
    metrics: Dict[str, Any] = Field(default_factory=dict)
    recommended_level: int = Field(..., ge=0, le=3)
    scope: str = Field(..., json_schema_extra={"example": "GLOBAL"})
    ts_ms: int
    adapter_name: Optional[str] = None
    venue: Optional[str] = None
    account_id: Optional[str] = None


class CryptoRiskBudgetSchema(BaseModel):
    """数字货币独立风控预算视图。"""

    symbol_notional_caps: Dict[str, str] = Field(default_factory=dict)
    symbol_clusters: Dict[str, str] = Field(default_factory=dict)
    cluster_notional_caps: Dict[str, str] = Field(default_factory=dict)
    total_notional_cap: str = "0"
    max_margin_ratio: str = "0.80"
    min_liquidation_buffer_ratio: str = "0"
    max_abs_funding_rate_z_score: str = "0"
    max_abs_open_interest_change_rate: str = "0"
    funding_history_window: int = 20
    oi_history_window: int = 20
    funding_min_periods: int = 10
    oi_min_periods: int = 10
    max_data_age_seconds: int = Field(default=24 * 3600)


class CryptoRiskRuntimeStatus(BaseModel):
    """数字货币独立风控运行时状态。"""

    enabled: bool
    wired: bool
    fail_closed: bool
    execution_env: Literal["demo", "testnet"] = "demo"
    futures_base_url: Optional[str] = None
    base_symbols: List[str] = Field(default_factory=list)
    risk_budget: CryptoRiskBudgetSchema = Field(default_factory=CryptoRiskBudgetSchema)
    last_error: Optional[str] = None
    updated_at: Optional[str] = None
    updated_by: Optional[str] = None


class CryptoRiskProbeCheckSchema(BaseModel):
    """数字货币独立风控只读联通性检查项。"""

    status: Literal["passed", "failed"]
    latency_ms: float
    message: str
    details: Dict[str, Any] = Field(default_factory=dict)


class CryptoRiskProbeRequest(BaseModel):
    """数字货币独立风控只读 readiness probe 请求。"""

    symbols: List[str] = Field(default_factory=list, max_length=20)
    requested_by: str = Field(..., min_length=1)


class CryptoRiskProbeResponse(BaseModel):
    """数字货币独立风控只读 readiness probe 响应。"""

    ok: bool
    read_only: bool
    mode: Literal["demo", "live", "custom"]
    execution_env: Literal["demo", "testnet"] = "demo"
    futures_base_url: Optional[str] = None
    symbols: List[str] = Field(default_factory=list)
    requested_by: str
    started_at: str
    finished_at: str
    duration_ms: float
    checks: Dict[str, CryptoRiskProbeCheckSchema] = Field(default_factory=dict)


class CryptoRiskBudgetUpdateRequest(BaseModel):
    """数字货币独立风控预算热更新请求。"""

    symbol_notional_caps: Optional[Dict[str, str]] = None
    symbol_clusters: Optional[Dict[str, str]] = None
    cluster_notional_caps: Optional[Dict[str, str]] = None
    total_notional_cap: Optional[str] = None
    max_margin_ratio: Optional[str] = None
    min_liquidation_buffer_ratio: Optional[str] = None
    max_abs_funding_rate_z_score: Optional[str] = None
    max_abs_open_interest_change_rate: Optional[str] = None
    funding_history_window: Optional[int] = None
    oi_history_window: Optional[int] = None
    funding_min_periods: Optional[int] = None
    oi_min_periods: Optional[int] = None
    max_data_age_seconds: Optional[int] = None
    updated_by: str = Field(..., min_length=1)


class TimeWindowSlotSchema(BaseModel):
    """时间窗口时段槽"""

    period: Literal["PRIME", "OFF_PEAK", "RESTRICTED"]
    start_hour: int = Field(..., ge=0, le=23)
    start_minute: int = Field(..., ge=0, le=59)
    end_hour: int = Field(..., ge=0, le=23)
    end_minute: int = Field(..., ge=0, le=59)
    position_coefficient: float = Field(default=1.0, ge=0.0, le=1.0)
    allow_new_position: bool = Field(default=True)


class TimeWindowConfigSchema(BaseModel):
    """时间窗口配置"""

    slots: List[TimeWindowSlotSchema] = Field(default_factory=list)
    default_coefficient: float = Field(default=1.0, ge=0.0, le=1.0)


class TimeWindowConfigUpdateRequest(BaseModel):
    """时间窗口配置更新请求"""

    slots: List[TimeWindowSlotSchema]
    default_coefficient: float = Field(default=1.0, ge=0.0, le=1.0)
    updated_by: str = Field(..., min_length=1)


# ==================== Deployment Models ====================

DeploymentMode = Literal["paper", "demo", "live", "shadow"]


class Deployment(BaseModel):
    """部署实例"""

    deployment_id: str
    strategy_id: str
    version: str
    account_id: str
    venue: str = Field(..., json_schema_extra={"example": "BINANCE"})
    symbols: List[str]
    mode: DeploymentMode = "demo"
    module_path: Optional[str] = None
    config: Dict[str, Any] = Field(default_factory=dict)
    status: str = Field(..., json_schema_extra={"example": "STOPPED"})
    params_version: Optional[int] = None
    risk_profile_id: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

    @field_validator("version", mode="before")
    @classmethod
    def _coerce_version(cls, value: Any) -> str:
        return str(value)


class DeploymentCreateRequest(BaseModel):
    """创建部署请求"""

    deployment_id: Optional[str] = None
    strategy_id: str
    version: str = "v1"
    account_id: str
    venue: str = Field(..., json_schema_extra={"example": "BINANCE"})
    symbols: List[str]
    mode: DeploymentMode = "demo"
    module_path: Optional[str] = None
    config: Dict[str, Any] = Field(default_factory=dict)
    params_version: Optional[int] = None
    risk_profile_id: Optional[str] = None
    created_by: str

    @field_validator("version", mode="before")
    @classmethod
    def _coerce_version(cls, value: Any) -> str:
        return str(value)


class DeploymentRuntime(BaseModel):
    """运行中 deployment 视图。"""

    deployment_id: str
    strategy_id: str
    version: str
    status: Literal["loaded", "running", "paused", "stopped", "error"]
    symbols: List[str] = Field(default_factory=list)
    account_id: str
    venue: str
    mode: DeploymentMode
    loaded_at: Optional[str] = None
    started_at: Optional[str] = None
    last_tick_at: Optional[str] = None
    tick_count: int = 0
    signal_count: int = 0
    error_count: int = 0
    last_error: Optional[str] = None
    stop_reason: Optional[str] = None
    blocked_reason: Optional[str] = None
    config: Dict[str, Any] = Field(default_factory=dict)


# ==================== Backtest Models ====================


BacktestEngine: TypeAlias = Literal["strategy_runner", "vectorbt"]
BacktestRiskMode: TypeAlias = Literal["raw_only", "risk_adjusted", "event_replay"]


class BacktestRequest(BaseModel):
    """回测请求"""

    strategy_id: str
    version: int
    engine: BacktestEngine = "strategy_runner"
    params: Optional[Dict[str, Any]] = None
    symbols: List[str]
    start_ts_ms: Optional[int] = Field(
        default=None,
        description=(
            "Start timestamp in milliseconds. Optional when dataset_id is provided: "
            "the dataset's full month range is used by default."
        ),
    )
    end_ts_ms: Optional[int] = Field(
        default=None,
        description=(
            "End timestamp in milliseconds (inclusive, last bar open time). "
            "Optional when dataset_id is provided."
        ),
    )
    venue: str = Field(..., json_schema_extra={"example": "BINANCE"})
    requested_by: str
    strategy_code_version: Optional[int] = None
    feature_version: str = Field(default="dev_smoke")
    initial_capital: float = Field(default=100000.0, ge=0.0)
    fee_bps: float = Field(default=10.0, ge=0.0)
    slippage_bps: float = Field(default=5.0, ge=0.0)
    benchmark: Optional[str] = None
    data_mode: Literal["real_feature_store", "dev_smoke"] = "dev_smoke"
    candidate_id: Optional[str] = Field(
        default=None, description="关联的 strategy candidate ID，用于自动状态流转"
    )
    risk_mode: BacktestRiskMode = Field(
        default="risk_adjusted", description="回测风控模式: raw_only | risk_adjusted | event_replay"
    )
    dataset_id: Optional[str] = Field(
        default=None,
        description=(
            "已发布历史数据集 ID。提供后 symbol / interval / feature_version / "
            "data_mode / engine 由数据集推导，显式冲突会被拒绝。"
        ),
    )
    interval: Optional[str] = Field(
        default=None,
        description="K 线周期。历史数据集固定为 1m。",
    )


class BacktestRun(BaseModel):
    """回测运行"""

    run_id: str
    status: str = Field(..., json_schema_extra={"example": "RUNNING"})
    strategy_id: str
    version: int
    engine: BacktestEngine = "strategy_runner"
    symbols: List[str]
    start_ts_ms: int
    end_ts_ms: int
    strategy_code_version: Optional[int] = None
    metrics: Optional[Dict[str, Any]] = None
    artifact_ref: Optional[str] = None
    created_at: Optional[str] = None
    # 进度追踪字段 (Task 9.4)
    progress: Optional[float] = Field(default=0.0, ge=0.0, le=1.0, description="完成进度 0.0-1.0")
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    error: Optional[str] = None
    tearsheet_ref: Optional[str] = None


class BacktestReport(BaseModel):
    """回测报告详情 (Task 9.5)"""

    run_id: str
    status: str
    strategy_id: str
    version: int
    engine: BacktestEngine = "strategy_runner"
    symbols: List[str]
    start_ts_ms: int
    end_ts_ms: int
    created_at: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    error: Optional[str] = None
    # 报告详情
    returns: Optional[Dict[str, Any]] = None
    risk: Optional[Dict[str, Any]] = None
    trades: Optional[List[Dict[str, Any]]] = None
    equity_curve: Optional[List[Dict[str, Any]]] = None
    metrics: Optional[Dict[str, Any]] = None
    artifact_ref: Optional[str] = None
    tearsheet_ref: Optional[str] = None


StrategyCandidateStatus = Literal[
    "DRAFT",
    "DEBUG_PASSED",
    "BACKTEST_RUNNING",
    "BACKTEST_PASSED",
    "VALIDATION_PASSED",
    "APPROVED_FOR_PAPER",
    "PAPER_RUNNING",
    "PAUSED_BY_RISK",
    "STOPPED",
    "REJECTED",
]


class BacktestDatasetSpec(BaseModel):
    """研究回测数据集选择。"""

    symbols: List[str] = Field(default_factory=lambda: ["BTCUSDT"])
    start_ts_ms: Optional[int] = Field(
        default=None,
        description="Start timestamp in milliseconds (optional when dataset_id is provided)",
    )
    end_ts_ms: Optional[int] = Field(
        default=None,
        description="End timestamp in milliseconds (optional when dataset_id is provided)",
    )
    feature_version: str = "dev_smoke"
    venue: str = "BINANCE"
    initial_capital: float = Field(default=100000.0, ge=0.0)
    fee_bps: float = Field(default=10.0, ge=0.0)
    slippage_bps: float = Field(default=5.0, ge=0.0)
    benchmark: Optional[str] = None
    data_mode: Literal["real_feature_store", "dev_smoke"] = "dev_smoke"
    risk_mode: BacktestRiskMode = "risk_adjusted"
    dataset_id: Optional[str] = Field(
        default=None,
        description="已发布历史数据集 ID。提供后其余字段由数据集推导。",
    )
    interval: Optional[str] = Field(
        default=None,
        description="K 线周期。历史数据集固定为 1m。",
    )


class BacktestGateResult(BaseModel):
    """策略准入门禁结果。"""

    passed: bool = False
    failed_rules: List[str] = Field(default_factory=list)
    metrics: Dict[str, Any] = Field(default_factory=dict)
    evidence_refs: Dict[str, str] = Field(default_factory=dict)


# ==================== History Data Models ====================

HistoryJobStatus = Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED"]
HistoryDatasetStatus = Literal["PENDING", "PUBLISHED", "FAILED"]


class HistoryJobCreateRequest(BaseModel):
    """创建历史归档导入任务。"""

    symbol: str = Field(..., description="Symbol to download, e.g. BTCUSDT")
    month: str = Field(..., description="Archive month in YYYY-MM format (must have ended)")
    source: Literal["binance_vision"] = "binance_vision"
    market: Literal["spot"] = "spot"
    interval: Literal["1m"] = "1m"
    # 兼容旧客户端字段；服务端忽略该值并从认证会话读取真实 actor。
    requested_by: str = "console_user"


class HistoryJobResponse(BaseModel):
    """历史归档导入任务。"""

    job_id: str
    source: str
    market: str
    symbol: str
    interval: str
    month: str
    status: HistoryJobStatus
    stage: str
    dataset_id: Optional[str] = None
    feature_version: Optional[str] = None
    research_dataset_id: Optional[str] = None
    rows_processed: int = 0
    bytes_downloaded: int = 0
    error_code: Optional[str] = None
    error_reason: Optional[str] = None
    requested_by: str = "console_user"
    attempt: int = 1
    created_at: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    updated_at: Optional[str] = None


class HistoryDatasetResponse(BaseModel):
    """历史数据集（元数据 + 质量 + 回测资格）。"""

    dataset_id: str
    source: str
    market: str
    symbol: str
    interval: str
    month: str
    version: int = 1
    feature_version: str
    archive_sha256: str
    official_sha256: Optional[str] = None
    source_url: str
    checksum_url: str
    row_count: int = 0
    expected_points: int = 0
    gap_count: int = 0
    first_ts_ms: Optional[int] = None
    last_ts_ms: Optional[int] = None
    quality: Dict[str, Any] = Field(default_factory=dict)
    status: HistoryDatasetStatus = "PENDING"
    persistence_ok: bool = False
    backtest_eligible: bool = False
    research_dataset_id: Optional[str] = None
    created_at: Optional[str] = None
    published_at: Optional[str] = None


class StrategyCandidateCreateRequest(BaseModel):
    """创建策略研究候选。"""

    strategy_id: str
    name: Optional[str] = None
    description: Optional[str] = None
    code: Optional[str] = None
    code_version: Optional[int] = Field(default=None, ge=1)
    config: Dict[str, Any] = Field(default_factory=dict)
    dataset: Optional[BacktestDatasetSpec] = None
    created_by: str = "console_user"


class StrategyCandidate(BaseModel):
    """策略研究到部署生命周期实体。"""

    candidate_id: str
    strategy_id: str
    status: StrategyCandidateStatus = "DRAFT"
    name: Optional[str] = None
    description: Optional[str] = None
    code: Optional[str] = None
    code_version: Optional[int] = None
    config: Dict[str, Any] = Field(default_factory=dict)
    dataset: Optional[BacktestDatasetSpec] = None
    feature_version: str = "dev_smoke"
    backtest_run_id: Optional[str] = None
    deployment_id: Optional[str] = None
    validation: Optional[BacktestGateResult] = None
    events: List[Dict[str, Any]] = Field(default_factory=list)
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class StrategyCandidateDebugRequest(BaseModel):
    code: Optional[str] = None
    config: Dict[str, Any] = Field(default_factory=dict)


class StrategyCandidateDebugResponse(BaseModel):
    """候选策略调试响应：包含 debug 结果和更新后的候选策略"""

    ok: bool
    syntax_ok: bool
    protocol_ok: bool
    validation_status: Optional[str] = None
    checksum: Optional[str] = None
    signals: List[Dict[str, Any]] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    candidate: Optional[StrategyCandidate] = None


class StrategyCandidateBacktestRequest(BaseModel):
    dataset: BacktestDatasetSpec
    requested_by: str = "console_user"


class StrategyCandidatePromoteRequest(BaseModel):
    deployment_id: Optional[str] = None
    symbols: List[str] = Field(default_factory=lambda: ["BTCUSDT"])
    account_id: str = "binance_demo"
    venue: str = "BINANCE"
    mode: DeploymentMode = "paper"
    version: str = "v1"
    config: Dict[str, Any] = Field(default_factory=dict)


class PromotePaperResponse(BaseModel):
    """promote-paper 成功响应。"""

    candidate_id: str
    strategy_id: str
    deployment_id: str
    code_version: Optional[int] = None
    status: Literal["APPROVED_FOR_PAPER"]
    promoted_at: str


class PromotePaperError(BaseModel):
    """promote-paper 失败响应体（嵌入 HTTPException.detail）。"""

    error_code: Literal["INVALID_STATE", "PROMOTE_LOAD_FAILED", "PROMOTE_CONFLICT"]
    current_state: Optional[str] = None
    required_state: Optional[str] = None
    detail: str
    candidate_id: str


class StrategyAllocationProfileUpdateRequest(BaseModel):
    strategy_id: str
    max_notional: Optional[float] = Field(default=None, ge=0.0)
    max_symbol_exposure: float = Field(..., ge=0.0)
    max_portfolio_weight: float = Field(..., ge=0.0, le=1.0)
    allocation_mode: Literal["ABSOLUTE_NOTIONAL", "PERCENT_OF_NAV"] = "ABSOLUTE_NOTIONAL"
    target_weight: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    hard_cap_notional: Optional[float] = Field(default=None, ge=0.0)
    nav_source: Literal["account_equity", "paper_nav", "manual"] = "account_equity"
    manual_nav: Optional[float] = Field(default=None, gt=0.0)
    min_confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    allow_short: bool = False
    priority: int = Field(default=100, ge=0)
    enabled: bool = True
    updated_by: Optional[str] = None


class StrategyAllocationProfile(BaseModel):
    deployment_id: str
    strategy_id: str
    max_notional: float
    max_symbol_exposure: float
    max_portfolio_weight: float
    allocation_mode: Literal["ABSOLUTE_NOTIONAL", "PERCENT_OF_NAV"] = "ABSOLUTE_NOTIONAL"
    target_weight: Optional[float] = None
    hard_cap_notional: Optional[float] = None
    nav_source: Literal["account_equity", "paper_nav", "manual"] = "account_equity"
    manual_nav: Optional[float] = None
    basis_nav: Optional[float] = None
    configured_notional: float = 0.0
    effective_max_notional: float = 0.0
    min_confidence: float = 0.5
    allow_short: bool = False
    priority: int = 100
    enabled: bool = True
    current_notional: float = 0.0
    remaining_notional: float = 0.0
    updated_at: Optional[str] = None


class AllocationTraceCreateRequest(BaseModel):
    strategy_id: str
    symbol: str
    raw_requested_size: float
    risk_sized_qty: float
    allocated_qty: float
    final_order_qty: float
    allocation_decision: Literal["approved", "clipped", "rejected"]
    reject_or_clip_reason: Optional[str] = None


class AllocationTrace(BaseModel):
    trace_id: str
    deployment_id: str
    strategy_id: str
    symbol: str
    raw_requested_size: float
    risk_sized_qty: float
    allocated_qty: float
    final_order_qty: float
    allocation_decision: Literal["approved", "clipped", "rejected"]
    reject_or_clip_reason: Optional[str] = None
    created_at: Optional[str] = None


PortfolioAutopilotAction = Literal[
    "START",
    "PAUSE",
    "RESUME",
    "STOP",
    "REDUCE_ALLOCATION",
    "DISABLE_ALLOCATION",
]


class PortfolioAutopilotDecision(BaseModel):
    decision_id: str
    action: PortfolioAutopilotAction
    deployment_id: Optional[str] = None
    reason: str
    input_snapshot: Dict[str, Any] = Field(default_factory=dict)
    created_at: Optional[str] = None
    mode: Literal["paper", "shadow", "live"] = "paper"


class PortfolioAutopilotTickRequest(BaseModel):
    kill_switch_level: int = Field(default=0, ge=0, le=3)
    data_stale: bool = False
    portfolio_exposure: float = Field(default=0.0, ge=0.0)
    max_portfolio_exposure: float = Field(default=0.0, ge=0.0)
    deployment_errors: Dict[str, int] = Field(default_factory=dict)


class PortfolioAutopilotSnapshot(BaseModel):
    ts_ms: int
    kill_switch_level: int = 0
    portfolio_exposure: float = 0.0
    max_portfolio_exposure: float = 0.0
    data_stale: bool = False
    profiles: List[StrategyAllocationProfile] = Field(default_factory=list)
    decisions: List[PortfolioAutopilotDecision] = Field(default_factory=list)


class DataSourceStatus(BaseModel):
    source: str
    status: Literal["available", "stub", "missing"]
    symbols: List[str] = Field(default_factory=list)
    latest_ts_ms: Optional[int] = None
    first_ts_ms: Optional[int] = None
    feature_version: str = "dev_smoke"
    quality_score: float = Field(default=0.0, ge=0.0, le=1.0)
    total_points: Optional[int] = None
    expected_points: Optional[int] = None
    coverage_percent: Optional[float] = None
    interval: Optional[str] = None
    notes: Optional[str] = None


class DataCatalogResponse(BaseModel):
    feature_version: str
    sources: List[DataSourceStatus]


class OHLCVBarInput(BaseModel):
    ts_ms: int = Field(..., ge=0)
    open: float = Field(..., gt=0.0)
    high: float = Field(..., gt=0.0)
    low: float = Field(..., gt=0.0)
    close: float = Field(..., gt=0.0)
    volume: float = Field(..., ge=0.0)


class OHLCVImportRequest(BaseModel):
    symbol: str
    feature_version: str
    bars: List[OHLCVBarInput] = Field(default_factory=list)
    interval: str = "1h"
    source: str = "manual_import"
    requested_by: Optional[str] = None


class OHLCVImportResponse(BaseModel):
    symbol: str
    feature_version: str
    interval: str
    imported: int
    duplicates: int
    first_ts_ms: Optional[int] = None
    latest_ts_ms: Optional[int] = None
    total_points: int = 0


class BinanceOHLCVIngestionRequest(BaseModel):
    symbols: List[str] = Field(default_factory=lambda: ["BTCUSDT", "ETHUSDT"])
    feature_version: str = "binance_ohlcv_v1"
    interval: str = "1h"
    start_ts_ms: Optional[int] = None
    end_ts_ms: Optional[int] = None
    lookback_hours: float = Field(default=24.0, gt=0.0)
    poll_interval_seconds: float = Field(default=300.0, gt=0.0)
    limit: int = Field(default=1000, ge=1, le=1000)
    requested_by: Optional[str] = None


class BinanceOHLCVSymbolIngestionResult(BaseModel):
    symbol: str
    imported: int = 0
    duplicates: int = 0
    conflicts: int = 0
    first_ts_ms: Optional[int] = None
    latest_ts_ms: Optional[int] = None
    error: Optional[str] = None


class BinanceOHLCVIngestionResult(BaseModel):
    running: bool = False
    feature_version: str
    interval: str
    symbols: List[str] = Field(default_factory=list)
    started_at: str
    finished_at: str
    total_imported: int = 0
    total_duplicates: int = 0
    total_conflicts: int = 0
    last_error: Optional[str] = None
    symbol_results: List[BinanceOHLCVSymbolIngestionResult] = Field(default_factory=list)


class BinanceOHLCVWorkerStatus(BaseModel):
    running: bool = False
    feature_version: Optional[str] = None
    interval: Optional[str] = None
    symbols: List[str] = Field(default_factory=list)
    poll_interval_seconds: Optional[float] = None
    last_started_at: Optional[str] = None
    last_finished_at: Optional[str] = None
    last_error: Optional[str] = None
    total_imported: int = 0
    total_duplicates: int = 0
    total_conflicts: int = 0
    last_result: Optional[BinanceOHLCVIngestionResult] = None


# ==================== Order & Execution Models ====================


class OrderView(BaseModel):
    """订单视图"""

    cl_ord_id: str
    trace_id: Optional[str] = None
    account_id: str
    strategy_id: str
    deployment_id: Optional[str] = None
    venue: str
    instrument: str
    side: str
    order_type: str
    qty: str
    limit_price: Optional[str] = None
    tif: str
    status: str
    broker_order_id: Optional[str] = None
    filled_qty: str = "0"
    avg_price: Optional[str] = None
    created_ts_ms: Optional[int] = None
    updated_ts_ms: Optional[int] = None
    reject_code: Optional[str] = None
    reject_msg: Optional[str] = None


class ExecutionView(BaseModel):
    """成交视图"""

    cl_ord_id: str
    exec_id: str
    ts_ms: int
    fill_qty: str
    fill_price: str
    fee: Optional[str] = None
    fee_currency: Optional[str] = None


# ==================== Portfolio Models ====================


class PositionView(BaseModel):
    """持仓视图"""

    account_id: str
    venue: str
    instrument: str
    qty: str
    avg_cost: Optional[str] = None
    mark_price: Optional[str] = None
    unrealized_pnl: Optional[str] = None
    realized_pnl: Optional[str] = None
    updated_ts_ms: Optional[int] = None


class PositionDetail(BaseModel):
    """Monitor 页面使用的详细持仓信息"""

    symbol: str = Field(description="交易对，如 BTCUSDT")
    quantity: str = Field(description="持仓数量")
    avg_cost: Optional[str] = Field(default=None, description="平均成本价")
    current_price: Optional[str] = Field(default=None, description="当前价格（标记价）")
    unrealized_pnl: Optional[str] = Field(default=None, description="未实现盈亏")
    exposure: Optional[str] = Field(default=None, description="敞口价值（数量 * 当前价格）")


class PnlView(BaseModel):
    """盈亏视图"""

    account_id: str
    venue: str
    realized_pnl: str
    unrealized_pnl: str
    total_pnl: str
    updated_ts_ms: Optional[int] = None


# ==================== Event & Snapshot Models ====================


class EventEnvelope(BaseModel):
    """事件包装"""

    event_id: Optional[int] = None
    stream_key: str
    event_type: str
    schema_version: int = 1
    trace_id: Optional[str] = None
    ts_ms: int
    payload: Dict[str, Any]


class SnapshotEnvelope(BaseModel):
    """快照包装"""

    snapshot_id: Optional[int] = None
    stream_key: str
    snapshot_type: str
    ts_ms: int
    payload: Dict[str, Any]
    created_at: Optional[str] = None


class ReplayRequest(BaseModel):
    """重放请求"""

    stream_key: str
    from_ts_ms: Optional[int] = None
    to_ts_ms: Optional[int] = None
    requested_by: str


class ReplayJob(BaseModel):
    """Replay 任务状态 (Task 9.7)"""

    job_id: str
    stream_key: str
    status: str = Field(..., description="PENDING/RUNNING/COMPLETED/FAILED")
    requested_by: str
    requested_at: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    result_summary: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


# ==================== KillSwitch Models ====================


class KillSwitchState(BaseModel):
    """熔断状态"""

    scope: str = Field(..., json_schema_extra={"example": "GLOBAL"})
    level: int = Field(..., ge=0, le=3)
    reason: Optional[str] = None
    updated_at: Optional[str] = None
    updated_by: Optional[str] = None


class KillSwitchSetRequest(BaseModel):
    """设置熔断请求"""

    scope: str = Field(..., json_schema_extra={"example": "GLOBAL"})
    level: int = Field(..., ge=0, le=3)
    reason: Optional[str] = None
    updated_by: str


# ==================== Broker Models ====================


class BrokerAccount(BaseModel):
    """券商账户"""

    account_id: str
    venue: str
    broker_type: str = Field(..., json_schema_extra={"example": "BINANCE"})
    status: str = Field(..., json_schema_extra={"example": "READY"})
    capabilities: Optional[Dict[str, Any]] = None


class BrokerStatus(BaseModel):
    """券商状态"""

    account_id: str
    connected: bool
    last_heartbeat_ts_ms: Optional[int] = None
    last_error: Optional[str] = None


# ==================== Health Models ====================


def _utc_time() -> str:
    """Get current UTC time in ISO format (RFC3339 compliant)"""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class HealthResponse(BaseModel):
    """健康检查响应"""

    status: str = "ok"
    time: str = Field(default_factory=_utc_time)


class ComponentHealth(BaseModel):
    """组件健康状态"""

    status: str = "healthy"
    message: Optional[str] = None
    details: Optional[Dict[str, Any]] = None


class DependencyStatus(BaseModel):
    """依赖项状态"""

    postgresql: ComponentHealth
    storage: ComponentHealth


class HealthCheckResponse(BaseModel):
    """三级健康检查响应"""

    status: str = "ok"
    time: str = Field(default_factory=_utc_time)
    checks: Dict[str, ComponentHealth] = Field(default_factory=dict)
    dependencies: Optional[DependencyStatus] = None
    # Stable machine-readable blockers. Liveness never carries reasons; a
    # ready/trading 503 always does.
    reasons: List[str] = Field(default_factory=list)


# ==================== Monitor Models ====================

AlertSeverity = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]


class AlertRule(BaseModel):
    """告警规则"""

    rule_name: str
    metric_key: str
    threshold: float
    comparison: Literal["gt", "lt", "gte", "lte", "eq"] = Field(
        ..., description="Comparison operator"
    )
    severity: AlertSeverity
    cooldown_seconds: int = Field(default=60, description="告警冷却时间（秒）")


class Alert(BaseModel):
    """告警实例"""

    alert_id: str
    rule_name: str
    severity: AlertSeverity
    message: str
    metric_key: str
    metric_value: float
    threshold: float
    triggered_at: str


class AdapterHealthStatus(BaseModel):
    """适配器健康状态"""

    adapter_name: str
    status: str = Field(..., description="HEALTHY, DEGRADED, DOWN")
    last_heartbeat_ts_ms: Optional[int] = None
    error_count: int = 0
    message: Optional[str] = None


class MonitorSnapshot(BaseModel):
    """系统监控快照"""

    timestamp: str = Field(default_factory=_utc_time)

    # 持仓信息
    total_positions: int = 0
    total_exposure: str = "0"
    positions: List["PositionDetail"] = Field(default_factory=list, description="详细持仓列表")

    # 订单信息
    open_orders_count: int = 0
    pending_orders_count: int = 0

    # PnL信息
    daily_pnl: str = "0"
    daily_pnl_pct: str = "0"
    realized_pnl: str = "0"
    unrealized_pnl: str = "0"

    # KillSwitch状态
    killswitch_level: int = 0
    killswitch_scope: str = "GLOBAL"

    # 适配器状态
    adapters: Dict[str, AdapterHealthStatus] = Field(default_factory=dict)

    # 告警信息
    active_alerts: List[Alert] = Field(default_factory=list)
    alert_count_by_severity: Dict[str, int] = Field(default_factory=dict)

    # Task 19: 运行时可观测性指标
    tick_rate: Optional[float] = Field(default=None, description="每秒Tick数")
    tick_lag_ms: Optional[float] = Field(default=None, description="Tick处理延迟（毫秒）")
    order_submit_ok: int = Field(default=0, description="成功提交订单数")
    order_submit_reject: int = Field(default=0, description="被拒绝订单数")
    order_submit_error: int = Field(default=0, description="错误订单数")
    reject_reason_counts: Dict[str, int] = Field(
        default_factory=dict, description="按原因统计的拒单数"
    )
    fill_latency_ms_avg: Optional[float] = Field(default=None, description="平均成交延迟（毫秒）")
    fill_latency_count: int = Field(default=0, description="成交次数")
    ws_reconnect_count: int = Field(default=0, description="WebSocket重连次数")
    cl_ord_id_dedup_hits: int = Field(default=0, description="cl_ord_id重复去重次数")
    exec_dedup_hits: int = Field(default=0, description="exec_id重复去重次数")

    # 元信息 (Task 9.2 - 真聚合化)
    snapshot_source: Optional[str] = Field(
        default="aggregated", description="数据来源: aggregated/query"
    )
    freshness: Optional[str] = Field(default=None, description="数据新鲜度时间戳")


class MonitorAlertsResponse(BaseModel):
    """告警列表响应包装器"""

    alerts: List[Alert] = Field(default_factory=list)
    total_count: int = Field(default=0, description="告警总数")


# ==================== Heartbeat Models ====================


class ProcessHeartbeatSchema(BaseModel):
    """进程心跳"""

    event_loop_lag_ms: float
    last_event_loop_check_ts_ms: int
    active_tasks: int
    uptime_seconds: float
    memory_usage_mb: Optional[float] = None
    is_healthy: bool = True


class ExchangeConnectivitySchema(BaseModel):
    """交易所连接状态"""

    public_stream_state: str
    private_stream_state: str
    last_pong_ts_ms: Optional[int] = None
    last_rest_success_ts_ms: Optional[int] = None
    overall: str = Field(description="HEALTHY/DEGRADED/UNHEALTHY")


class FrontendConnectionSchema(BaseModel):
    """前端连接状态"""

    active_sessions: int = 0
    last_seen_ts_ms: Optional[int] = None
    status: str = Field(description="IDLE/HEALTHY/DEGRADED")


class HeartbeatResponse(BaseModel):
    """三层心跳响应"""

    timestamp: str = Field(default_factory=_utc_time)
    process: ProcessHeartbeatSchema
    exchange: ExchangeConnectivitySchema
    frontend: FrontendConnectionSchema


# ==================== Audit Models (Task 9.6) ====================


class AuditEntry(BaseModel):
    """AI 审计条目"""

    entry_id: str
    strategy_id: str
    strategy_name: Optional[str] = None
    version: Optional[str] = None
    event_type: str
    status: str
    prompt: Optional[str] = None
    generated_code: Optional[str] = None
    code_hash: Optional[str] = None
    llm_backend: Optional[str] = None
    llm_model: Optional[str] = None
    execution_result: Optional[Dict[str, Any]] = None
    approver: Optional[str] = None
    approval_comment: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


# ==================== Position Tracking Models（Batch 1 新增） ====================


class StrategyPositionView(BaseModel):
    """策略级持仓视图"""

    strategy_id: str = Field(description="策略ID")
    symbol: str = Field(description="交易对")
    qty: str = Field(description="持仓数量")
    avg_cost: str = Field(description="平均成本价")
    realized_pnl: str = Field(description="已实现盈亏")
    unrealized_pnl: str = Field(description="未实现盈亏")
    total_cost: Optional[str] = Field(default=None, description="总成本 = qty * avg_cost")
    status: str = Field(description="持仓状态: ACTIVE / CLOSED / HISTORICAL")
    lot_count: int = Field(default=0, description="当前 open lot 数量")
    cost_basis_method: str = Field(default="average_cost", description="成本计算方法")
    updated_at: Optional[str] = None


class LotView(BaseModel):
    """批次（Lot）视图"""

    lot_id: str = Field(description="批次ID")
    strategy_id: str = Field(description="策略ID")
    symbol: str = Field(description="交易对")
    original_qty: str = Field(description="原始成交数量")
    remaining_qty: str = Field(description="剩余可平仓数量")
    fill_price: str = Field(description="成交价格")
    fee_qty: Optional[str] = Field(default=None, description="手续费数量（base asset）")
    fee_asset: Optional[str] = Field(default=None, description="手续费币种")
    realized_pnl: str = Field(default="0", description="该批次已实现盈亏")
    is_closed: bool = Field(default=False, description="是否已完全平仓")
    filled_at: str = Field(description="成交时间")


class PositionBreakdown(BaseModel):
    """持仓分解视图（单个标的的三层展示）"""

    symbol: str = Field(description="交易对")
    account_qty: str = Field(description="账户总持仓（Broker API）")
    account_avg_cost: Optional[str] = Field(default=None, description="账户平均成本（Broker 提供）")
    strategy_positions: List[StrategyPositionView] = Field(
        default_factory=list, description="策略级持仓列表"
    )
    historical: Optional[Dict[str, Any]] = Field(default=None, description="历史持仓信息（若有）")
    is_reconciled: bool = Field(default=True, description="对账是否一致")
    difference: Optional[str] = Field(default=None, description="账户 vs OMS 差异数量")
    tolerance: str = Field(default="0.001", description="对账容忍度（相对比例）")


class ReconciliationLogEntry(BaseModel):
    """对账日志条目"""

    id: int
    symbol: str = Field(description="交易对")
    broker_qty: str = Field(description="Broker 持仓数量")
    oms_total_qty: str = Field(description="OMS 策略持仓合计")
    historical_qty: str = Field(default="0", description="历史持仓数量")
    difference: str = Field(description="差异 = broker - oms - historical")
    tolerance: str = Field(description="容忍度")
    status: str = Field(description="CONSISTENT / DISCREPANCY / HISTORICAL_GAP")
    resolution: Optional[str] = Field(
        default=None, description="处理方式: NONE / AUTO_ALIGNED / ALERTED / KILLSWITCH_L1"
    )
    details: Dict[str, Any] = Field(default_factory=dict, description="附加详情")
    created_at: str = Field(description="对账时间")


class CryptoRiskAuditSummaryItem(BaseModel):
    """单个聚合分组的统计项。"""

    key: str = Field(
        ..., description="聚合键值，如 rejection reason、symbol、strategy_id、risk_level"
    )
    count: int = Field(..., ge=0, description="该键值出现的事件总数")
    latest_ts_ms: int = Field(..., description="该键值最新事件的 Unix 毫秒时间戳")
    sample_event_id: Optional[str] = Field(None, description="该键值最新事件的 event_id 样例")


class CryptoRiskAuditSummaryResponse(BaseModel):
    """数字货币风控审计聚合统计响应。"""

    items: list[CryptoRiskAuditSummaryItem] = Field(default_factory=list)
    total: int = Field(0, ge=0, description="符合过滤条件的事件总数（分组前）")
    since_ts_ms: int = Field(description="查询起始时间戳（Unix ms）")


class ReconciliationResult(BaseModel):
    """手动触发对账的返回结果"""

    symbol: str
    broker_qty: str
    oms_total_qty: str
    historical_qty: str = "0"
    difference: str
    tolerance: str
    status: str  # CONSISTENT / DISCREPANCY / HISTORICAL_GAP
    action_taken: Optional[str] = None  # NONE / AUTO_ALIGNED / ALERTED / KILLSWITCH_L1


# ==================== NAV Models (Stage 6) ====================


class NAVPointSchema(BaseModel):
    """单次 NAV（净资产价值）快照，由 nav_service 在每次成交后写入。"""

    deployment_id: str
    strategy_id: str
    timestamp_ms: int
    equity: float
    cash: float
    unrealized_pnl: float
    realized_pnl: float
    total_pnl: float

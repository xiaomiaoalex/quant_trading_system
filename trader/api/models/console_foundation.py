"""只读管理工作台的运行事实 DTO。

字段只允许安全的身份、摘要与时间；原始环境变量、交易凭据和任意配置值不得进入此模型。
Execution 未发布观察时，所有运行事实保持 ``None``，由调用方显示 unknown。
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field

from trader.trading.strategy_management import managed_active


def _iso_from_ms(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        millis = int(value)
    except (TypeError, ValueError):
        return None
    if millis <= 0:
        return None
    return datetime.fromtimestamp(millis / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


class ExecutionConfigSummary(BaseModel):
    strategy_config_sha256: Optional[str] = None
    risk_policy_sha256: Optional[str] = None


class ExecutionStrategyIdentity(BaseModel):
    deployment_id: str = ""
    strategy_id: str = ""
    book_id: str = ""
    version: str = ""
    symbols: list[str] = Field(default_factory=list)
    warmup_state: Optional[str] = None
    strategy_ready: Optional[bool] = None


class RuntimeObservation(BaseModel):
    published: bool = False
    owner: Optional[str] = None
    lease_token: Optional[str] = None
    observed_at: Optional[str] = None
    config: ExecutionConfigSummary = Field(default_factory=ExecutionConfigSummary)
    strategy: Optional[ExecutionStrategyIdentity] = None
    strategy_manager: bool = False
    managed_active: bool = False


OBSERVATION_MAX_AGE_MS = 30_000


class ControlAdmission(BaseModel):
    policy_source: str = "CONTROL_LOCAL_CONFIG"
    policy_sha256: Optional[str] = None
    observed_at: Optional[str] = None


def _observation_status(
    execution: RuntimeObservation,
    *,
    now_ms: int | None = None,
    lease: Any | None = None,
) -> str:
    """Current requires a fresh observation and an independently valid matching lease."""
    if not (
        execution.published and execution.owner and execution.lease_token and execution.observed_at
    ):
        return "unknown"
    lease_map = lease if isinstance(lease, dict) else {}
    if (
        lease_map.get("valid") is not True
        or str(lease_map.get("owner") or "") != execution.owner
        or str(lease_map.get("token") or "") != execution.lease_token
    ):
        return "unknown"
    try:
        observed = datetime.fromisoformat(execution.observed_at.replace("Z", "+00:00"))
        observed_ms = int(observed.timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        return "unknown"
    current = int(time.time() * 1000) if now_ms is None else now_ms
    age = current - observed_ms
    if age < 0 or age > OBSERVATION_MAX_AGE_MS:
        return "stale"
    return "current"


class ConsoleRuntimeFactsResponse(BaseModel):
    status: str
    deployment_role: str = "UNKNOWN"
    execution_environment: str = "UNKNOWN"
    account_id: Optional[str] = None
    checked_at: Optional[str] = None
    execution: RuntimeObservation = Field(default_factory=RuntimeObservation)
    control_admission: ControlAdmission = Field(default_factory=ControlAdmission)
    release: dict[str, str] = Field(default_factory=dict)


def from_published_runtime(
    state: Any,
    *,
    account_id: str | None,
    release: dict[str, str],
    lease: Any | None = None,
) -> ConsoleRuntimeFactsResponse:
    """Build an unknown-preserving DTO from the authoritative account aggregate."""
    control = getattr(state, "control", {}) or {}
    runtime = control.get("runtime") or {}
    published = isinstance(runtime, dict) and bool(runtime)
    strategy_raw = runtime.get("strategy") if published else None
    strategy = None
    if isinstance(strategy_raw, dict):
        strategy = ExecutionStrategyIdentity(
            deployment_id=str(strategy_raw.get("deployment_id") or ""),
            strategy_id=str(strategy_raw.get("strategy_id") or ""),
            book_id=str(strategy_raw.get("book_id") or ""),
            version=str(strategy_raw.get("version") or ""),
            symbols=[str(symbol) for symbol in strategy_raw.get("symbols", []) or []],
            warmup_state=(
                str(strategy_raw["warmup_state"])
                if strategy_raw.get("warmup_state") is not None
                else None
            ),
            strategy_ready=strategy_raw.get("strategy_ready")
            if isinstance(strategy_raw.get("strategy_ready"), bool)
            else None,
        )
    config_raw = runtime.get("config") if published else None
    config = config_raw if isinstance(config_raw, dict) else {}
    observed_ms = runtime.get("observed_at_ms")
    if observed_ms is None:
        observed_ms = runtime.get("at_ms")
    observed_at = _iso_from_ms(observed_ms)
    execution = RuntimeObservation(
        published=published,
        owner=str(runtime.get("owner")) if runtime.get("owner") else None,
        lease_token=str(runtime.get("token")) if runtime.get("token") else None,
        observed_at=observed_at,
        config=ExecutionConfigSummary(
            strategy_config_sha256=(
                str(config["strategy_config_sha256"])
                if config.get("strategy_config_sha256")
                else None
            ),
            risk_policy_sha256=(
                str(config["risk_policy_sha256"]) if config.get("risk_policy_sha256") else None
            ),
        ),
        strategy=strategy,
        strategy_manager=bool(runtime.get("strategy_manager")),
        managed_active=bool(runtime.get("strategy_manager")) and managed_active(state),
    )
    status = _observation_status(execution, lease=lease)
    raw_environment = str(runtime.get("execution_environment") or "").strip().lower()
    raw_role = str(runtime.get("deployment_role") or "").strip().upper()
    if status == "current":
        execution_environment = (
            raw_environment.upper() if raw_environment in {"demo", "live"} else "UNKNOWN"
        )
        deployment_role = (
            raw_role if raw_role in {"PREVIEW", "DEMO", "LIVE", "PRODUCTION"} else "UNKNOWN"
        )
    else:
        # Historical/unverified declarations are not current facts.
        execution_environment = "UNKNOWN"
        deployment_role = "UNKNOWN"
    control_admission = ControlAdmission()
    return ConsoleRuntimeFactsResponse(
        status=status,
        deployment_role=deployment_role,
        execution_environment=execution_environment,
        account_id=account_id,
        checked_at=observed_at,
        execution=execution,
        control_admission=control_admission,
        release=dict(release or {}),
    )

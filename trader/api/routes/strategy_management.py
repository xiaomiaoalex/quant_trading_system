"""Owner-only strategy commands for the separate Binance Spot Demo worker."""

from __future__ import annotations

import os
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from trader.api.models.console_foundation import from_published_runtime
from trader.api.routes.console_foundation import _lease_reader, _release_identity
from trader.api.routes.trading import _handle, _receipt, _service
from trader.trading.models import AccountState, NotReady
from trader.trading.strategy_management import ACCOUNT, enqueue, strategy_view

router = APIRouter(prefix="/v1/trading/strategies", tags=["DemoStrategies"])


class StrategyCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    command_id: str = Field(pattern=r"^strategy-ui-[a-zA-Z0-9_-]{1,100}$")
    account_id: Literal["binance_spot_demo"]
    owner: str = Field(min_length=1, max_length=256)
    lease_token: str = Field(pattern=r"^[1-9][0-9]{0,18}$")
    code_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_revision: int = Field(ge=0)
    action: Literal["LOAD", "CONFIGURE", "ALLOCATE", "START", "STOP"]
    order_qty: str | None = Field(default=None, max_length=16)
    max_exposure_usdt: str | None = Field(default=None, max_length=13)
    amount_usdt: str | None = Field(default=None, max_length=13)

    @model_validator(mode="after")
    def validate_fields(self) -> StrategyCommand:
        options = {"order_qty", "max_exposure_usdt", "amount_usdt"}
        expected = set()
        if self.action in {"LOAD", "CONFIGURE"}:
            expected = {"order_qty", "max_exposure_usdt"}
        elif self.action == "ALLOCATE":
            expected = {"amount_usdt"}
        if self.model_fields_set & options != expected or any(
            not getattr(self, key) for key in expected
        ):
            raise ValueError("INVALID_STRATEGY_PARAMETERS")
        return self


async def _current(request: Request) -> AccountState:
    settings = request.app.state.auth_settings
    release = _release_identity()
    if (
        not settings.enabled
        or request.state.actor != settings.username
        or os.getenv("QTS_DEMO_STRATEGY_MANAGER") != "1"
        or release["environment"] != "demo"
        or request.app.state.account_id != ACCOUNT
    ):
        raise HTTPException(403, "DEMO_STRATEGY_DISABLED")
    service = _service(request)
    reader = _lease_reader(request)
    if reader is None or not service.defer_send:
        raise NotReady("STRATEGY_CONTROL_REQUIRED")
    state = await service.store.read(ACCOUNT)
    facts = from_published_runtime(
        state, account_id=ACCOUNT, release=release, lease=await reader(f"trading:{ACCOUNT}")
    )
    if (
        facts.status != "current"
        or facts.deployment_role != "DEMO"
        or facts.execution_environment != "DEMO"
        or not facts.execution.strategy_manager
        or facts.execution.strategy is not None
    ):
        raise NotReady("STRATEGY_EXECUTION_NOT_CURRENT")
    return state


@router.get("")
async def strategies(request: Request) -> dict:
    try:
        state = await _current(request)
        service = _service(request)
        view = strategy_view(state, service.clock(), service.policy)
        check = await request.app.state.readiness_provider.check()
        if (
            check.get("instance_owner") != view["owner"]
            or check.get("lease_token") != view["lease_token"]
        ):
            raise NotReady("EXECUTION_OWNER_NOT_ALIGNED")
        return {**view, "ready": check["ready"], "reasons": check["reasons"]}
    except HTTPException:
        raise
    except Exception as exc:
        raise _handle(exc) from exc


@router.post("/{strategy_id}/commands", status_code=202)
async def strategy_command(strategy_id: str, payload: StrategyCommand, request: Request) -> dict:
    try:
        await _current(request)
        if payload.action != "STOP":
            check = await request.app.state.readiness_provider.check()
            if not check["ready"]:
                raise NotReady("STRATEGY_ACCOUNT_BLOCKED")
        data = {**payload.model_dump(exclude_none=True), "strategy_id": strategy_id}
        return _receipt(await enqueue(_service(request), data, actor=request.state.actor))
    except HTTPException:
        raise
    except Exception as exc:
        raise _handle(exc) from exc

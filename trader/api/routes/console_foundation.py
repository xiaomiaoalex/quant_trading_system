"""Authenticated read-only projection of Execution-published runtime facts."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from trader.api.models.console_foundation import from_published_runtime

router = APIRouter(tags=["ConsoleFoundation"])


def _lease_reader(request: Request):
    """Read the current lease without renewing ownership."""
    return getattr(request.app.state, "console_lease_reader", None) or getattr(
        request.app.state, "lease_reader", None
    )


def _release_identity() -> dict[str, str]:
    # Imported lazily to keep this module independent of health-route globals.
    from trader.api.routes.health import _release_identity as read_release_identity

    return read_release_identity()


@router.get("/v1/console/runtime-facts")
async def get_runtime_facts(request: Request):
    service = getattr(request.app.state, "trading_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Trading runtime unavailable")
    configured_account = getattr(request.app.state, "account_id", None)
    account_id = str(configured_account) if configured_account else None
    try:
        state = await service.store.read(account_id or "")
        lease = None
        reader = _lease_reader(request)
        if reader is not None and account_id:
            lease = await reader(f"trading:{account_id}")
    except Exception:
        raise HTTPException(status_code=503, detail="STORAGE_UNAVAILABLE") from None
    return from_published_runtime(
        state,
        account_id=account_id,
        release=_release_identity(),
        lease=lease,
    )

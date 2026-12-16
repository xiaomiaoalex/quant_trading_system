"""Fail-closed validation of a runtime release binding and of its window.

A release binding is only trustworthy when the facts it carries are
internally consistent.  A binding that merely *declares* five boolean checks
proves nothing: the inspected containers must be running and healthy, their
image digest and release labels must match the requested release, the
collector must not have recorded an error, the timestamp must be a real
timestamp, and every observation sample must have been served by the same
runtime identity.

The module is pure: it validates data structures, it never collects anything.
``scripts/collect_runtime_release_binding.py`` produces the binding,
``scripts/summarize_observation.py`` uses the validators below to gate a
strict observation window.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

LABEL_RELEASE_ID = "com.qts.release.id"
LABEL_RELEASE_COMMIT = "com.qts.release.commit"
LABEL_ENVIRONMENT = "com.qts.environment"
APP_SERVICES = ("control", "execution", "research", "history", "backup")
EXPECTED_SERVICES = ("postgres", "alert-sink", *APP_SERVICES)
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
WEB_MODULE_RE = re.compile(r"/assets/[A-Za-z0-9_-]+\.js")

# The release-bearing containers a Demo observation window is about.
RUNTIME_SERVICES = ("control", "execution")
REQUIRED_CHECKS = (
    "all_running",
    "all_healthy",
    "labels_match",
    "image_digest_match",
    "trading_ready",
)
IDENTITY_FIELDS = ("release_id", "commit", "image_digest", "environment")

# A binding is collected on the Demo host around the observation window.  It
# may not predate the window (that would be a binding of an earlier release)
# and it may not be far in the future (that would be an unrelated window).
MAX_BINDING_WINDOW_LAG_MS = 3_600_000
MAX_BINDING_CLOCK_SKEW_MS = 60_000
# The identity a sample carries is observed by the same request that produced
# the sample, so it may not drift far from the sample timestamp.
MAX_SAMPLE_IDENTITY_SKEW_MS = 120_000


def normalise_digest(value: object) -> str:
    text = str(value or "").strip()
    return text.rsplit("@", 1)[-1] if "@" in text else text


def pinned_digest(image: str) -> str:
    repository, _, digest = image.partition("@")
    return digest if repository and DIGEST_RE.fullmatch(digest) else ""


def valid_ui_digest(value: object, runtime_digest: str) -> bool:
    return isinstance(value, str) and bool(DIGEST_RE.fullmatch(value)) and value != runtime_digest


def _mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _trading_errors(
    trading: dict[str, Any], expected: dict[str, str], allow_blocked: bool, prefix: str
) -> list[str]:
    body = _mapping(trading.get("body"))
    reasons = body.get("reasons", [])
    ready = trading.get("status") == 200 and body.get("ready") is True and reasons == []
    blocked = (
        allow_blocked
        and trading.get("status") == 503
        and body.get("ready") is False
        and reasons == ["NEW_RISK_BLOCKED"]
    )
    errors = [] if ready or blocked else [f"{prefix}HEALTH_TRADING_NOT_READY"]
    release = _mapping(body.get("release"))
    for field, target in expected.items():
        value = release.get(field)
        if field == "commit" and isinstance(value, str):
            value = value.lower()
        if not target.strip() or value != target:
            errors.append(f"{prefix}RUNTIME_IDENTITY_MISMATCH:{field}")
    return errors


def validate_console_page(web: dict[str, Any] | None) -> list[str]:
    """Check the built SPA and same-origin liveness independently of trading."""
    if not isinstance(web, dict) or not web:
        return ["WEB_HEALTH_MISSING"]
    errors: list[str] = []
    root = _mapping(web.get("root"))
    if not (
        root.get("status") == 200
        and root.get("content_type") == "text/html"
        and root.get("console_title") is True
        and root.get("root_element") is True
        and WEB_MODULE_RE.fullmatch(str(root.get("module_src") or ""))
    ):
        errors.append("WEB_SPA_INVALID")
    live = _mapping(web.get("live"))
    if not (
        live.get("status") == 200
        and live.get("content_type") == "application/json"
        and _mapping(live.get("body")).get("status") == "ok"
    ):
        errors.append("WEB_HEALTH_LIVE_INVALID")
    return errors


def validate_web_health(
    web: dict[str, Any] | None,
    *,
    expected_release_id: str,
    expected_commit: str,
    expected_digest: str,
    allow_blocked: bool = False,
    control_health: dict[str, Any] | None = None,
) -> list[str]:
    """Check the built SPA and the runtime served through its own origin."""
    errors = validate_console_page(web)
    if not isinstance(web, dict) or not web:
        return errors
    trading = _mapping(web.get("trading"))
    if trading.get("content_type") != "application/json":
        errors.append("WEB_HEALTH_TRADING_INVALID")
    expected = {
        "release_id": expected_release_id,
        "commit": expected_commit.lower(),
        "image_digest": expected_digest,
        "environment": "demo",
    }
    errors.extend(_trading_errors(trading, expected, allow_blocked, "WEB_"))
    if control_health is not None:
        direct = _mapping(control_health.get("trading"))
        errors.extend(_trading_errors(direct, expected, allow_blocked, "CONTROL_"))
        if direct.get("status") != trading.get("status"):
            errors.append("WEB_CONTROL_STATUS_MISMATCH")
    return errors


def parse_timestamp_ms(value: object) -> int | None:
    """Parse an ISO-8601 timestamp with an explicit offset into epoch ms."""
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return int(parsed.timestamp() * 1000)


def validate_binding(
    payload: dict[str, Any],
    *,
    expected_release_id: str = "",
    expected_commit: str = "",
    expected_digest: str = "",
    expected_ui_digest: str | None = None,
    expected_environment: str = "demo",
) -> list[str]:
    """Validate the actual facts carried by a release binding."""
    blockers: list[str] = []
    if payload.get("runtime_inspected") is not True:
        blockers.append("RELEASE_RUNTIME_BINDING_MISSING")

    if "errors" not in payload:
        # A binding without the collector's error list is not proof that the
        # collection was clean; it is an incomplete binding.
        blockers.append("RELEASE_RUNTIME_ERRORS_MISSING")
    elif not isinstance(payload.get("errors"), list):
        blockers.append("RELEASE_RUNTIME_ERRORS_INVALID")
    else:
        for code in [str(item) for item in payload["errors"] if str(item).strip()][:5]:
            blockers.append(f"RELEASE_RUNTIME_ERROR_PRESENT:{code}")

    checks = payload.get("checks")
    containers = _mapping(payload.get("containers"))
    with_web = (
        expected_ui_digest is not None
        or payload.get("schema_version", 1) != 1
        or "ui_image_digest" in payload
        or "web" in payload
        or "web" in containers
        or "web_ready" in _mapping(checks)
    )
    if not isinstance(checks, dict):
        blockers.append("RELEASE_RUNTIME_CHECKS_MISSING")
    else:
        required = (*REQUIRED_CHECKS, "web_ready") if with_web else REQUIRED_CHECKS
        for key in required:
            if checks.get(key) is not True:
                blockers.append(f"RELEASE_RUNTIME_CHECK_FAILED:{key}")

    generated_at_ms = parse_timestamp_ms(payload.get("generated_at"))
    if generated_at_ms is None:
        blockers.append("RELEASE_RUNTIME_GENERATED_AT_INVALID")

    release_id = str(payload.get("release_id") or "").strip()
    commit = str(payload.get("commit") or "").strip().lower()
    digest = normalise_digest(payload.get("image_digest"))
    environment = str(payload.get("environment") or "").strip().lower()

    services: tuple[str, ...] = RUNTIME_SERVICES
    ui_digest = payload.get("ui_image_digest")
    if with_web:
        services = (*EXPECTED_SERVICES, "web")
        if payload.get("schema_version") != 2:
            blockers.append("RELEASE_RUNTIME_WEB_SCHEMA_INVALID")
        if not valid_ui_digest(ui_digest, digest) or (
            expected_ui_digest is not None and ui_digest != expected_ui_digest
        ):
            blockers.append("RELEASE_RUNTIME_UI_DIGEST_MISMATCH")
        expected_release_id = expected_release_id or release_id
        expected_commit = expected_commit.strip().lower() or commit
        expected_digest = normalise_digest(expected_digest) or digest
        if (
            release_id != expected_release_id
            or commit != expected_commit
            or digest != expected_digest
            or not DIGEST_RE.fullmatch(digest)
            or environment != "demo"
            or expected_environment != "demo"
        ):
            blockers.append("RELEASE_RUNTIME_WEB_RELEASE_MISMATCH")
        for error in validate_web_health(
            payload.get("web"),
            expected_release_id=expected_release_id,
            expected_commit=expected_commit,
            expected_digest=expected_digest,
            control_health=_mapping(payload.get("health")),
        ):
            blockers.append(f"RELEASE_RUNTIME_{error}")

    if not set(services) <= set(containers):
        blockers.append("RELEASE_RUNTIME_CONTAINERS_MISSING")
    else:
        for service in services:
            item = containers.get(service)
            if not isinstance(item, dict):
                blockers.append(f"RELEASE_RUNTIME_CONTAINER_MISSING:{service}")
                continue
            if item.get("present") is not True:
                blockers.append(f"RELEASE_RUNTIME_CONTAINER_NOT_PRESENT:{service}")
            if item.get("running") is not True:
                blockers.append(f"RELEASE_RUNTIME_CONTAINER_NOT_RUNNING:{service}")
            if item.get("health") != "healthy":
                blockers.append(
                    f"RELEASE_RUNTIME_CONTAINER_UNHEALTHY:{service}:{item.get('health')}"
                )
            if service not in APP_SERVICES and service not in {"web", "alert-sink"}:
                continue
            target = ui_digest if service == "web" else normalise_digest(expected_digest)
            image = str(item.get("image") or "")
            actual = pinned_digest(image) if with_web else normalise_digest(image)
            if target and actual != target:
                blockers.append(f"RELEASE_RUNTIME_CONTAINER_IMAGE_MISMATCH:{service}")
            raw_labels = item.get("labels")
            labels: dict[str, Any] = raw_labels if isinstance(raw_labels, dict) else {}
            if expected_release_id and labels.get(LABEL_RELEASE_ID) != expected_release_id:
                blockers.append(f"RELEASE_RUNTIME_LABEL_MISMATCH:{service}:release_id")
            if expected_commit and str(labels.get(LABEL_RELEASE_COMMIT) or "").lower() != (
                expected_commit.strip().lower()
            ):
                blockers.append(f"RELEASE_RUNTIME_LABEL_MISMATCH:{service}:commit")
            if expected_environment and str(labels.get(LABEL_ENVIRONMENT) or "").lower() != (
                expected_environment.strip().lower()
            ):
                blockers.append(f"RELEASE_RUNTIME_LABEL_MISMATCH:{service}:environment")

    health = payload.get("health")
    if not isinstance(health, dict) or not health:
        blockers.append("RELEASE_RUNTIME_HEALTH_MISSING")
    else:
        if _mapping(health.get("live")).get("status") != 200:
            blockers.append("RELEASE_RUNTIME_HEALTH_NOT_READY:live")
        if _mapping(health.get("ready")).get("status") != 200:
            blockers.append("RELEASE_RUNTIME_HEALTH_NOT_READY:ready")
        trading = _mapping(health.get("trading"))
        if trading.get("status") != 200 or _mapping(trading.get("body")).get("ready") is not True:
            blockers.append("RELEASE_RUNTIME_HEALTH_NOT_READY:trading")

    runtime = payload.get("runtime")
    if not isinstance(runtime, dict) or not runtime:
        blockers.append("RELEASE_RUNTIME_IDENTITY_MISSING")
    else:
        expected_identity = {
            "release_id": expected_release_id or release_id,
            "commit": expected_commit.strip().lower() or commit,
            "image_digest": normalise_digest(expected_digest) or digest,
            "environment": expected_environment.strip().lower() or environment,
        }
        for field in IDENTITY_FIELDS:
            value = str(runtime.get(field) or "").strip()
            if not value:
                blockers.append(f"RELEASE_RUNTIME_IDENTITY_MISSING:{field}")
                continue
            if field == "commit":
                value = value.lower()
            if field == "image_digest":
                value = normalise_digest(value)
            if expected_identity.get(field) and value != expected_identity[field]:
                blockers.append(f"RELEASE_RUNTIME_IDENTITY_MISMATCH:{field}")
        if not str(runtime.get("instance_owner") or "").strip():
            blockers.append("RELEASE_RUNTIME_OWNER_MISSING")
    return blockers


def validate_sample_identity(
    sample: dict[str, Any],
    *,
    binding_runtime: dict[str, Any] | None,
) -> list[str]:
    """Validate that a sample was served by the bound runtime."""
    blockers: list[str] = []
    runtime = sample.get("runtime")
    if not isinstance(runtime, dict) or not runtime:
        return ["SAMPLE_RUNTIME_IDENTITY_MISSING"]
    reference = binding_runtime if isinstance(binding_runtime, dict) else {}
    for field in IDENTITY_FIELDS:
        value = str(runtime.get(field) or "").strip()
        if field == "commit":
            value = value.lower()
        if field == "image_digest":
            value = normalise_digest(value)
        if not value:
            blockers.append(f"SAMPLE_RUNTIME_IDENTITY_MISSING:{field}")
            continue
        expected = str(reference.get(field) or "").strip()
        if field == "commit":
            expected = expected.lower()
        if field == "image_digest":
            expected = normalise_digest(expected)
        if expected and value != expected:
            blockers.append(f"SAMPLE_RUNTIME_IDENTITY_MISMATCH:{field}")
    observed = runtime.get("observed_at_ms")
    ts_ms = sample.get("ts_ms")
    if not isinstance(observed, int) or isinstance(observed, bool):
        blockers.append("SAMPLE_RUNTIME_TIMESTAMP_MISSING")
    elif not isinstance(ts_ms, int) or isinstance(ts_ms, bool):
        blockers.append("SAMPLE_RUNTIME_TIMESTAMP_MISSING")
    elif abs(observed - ts_ms) > MAX_SAMPLE_IDENTITY_SKEW_MS:
        blockers.append("SAMPLE_RUNTIME_TIMESTAMP_MISMATCH")
    return blockers


def validate_window_anchor(
    *,
    generated_at_ms: int | None,
    first_sample_ts_ms: int,
    last_sample_ts_ms: int,
) -> list[str]:
    """The binding must describe the same window the samples were taken in."""
    if generated_at_ms is None:
        return []
    if generated_at_ms + MAX_BINDING_CLOCK_SKEW_MS < first_sample_ts_ms:
        return ["RELEASE_BINDING_WINDOW_MISMATCH"]
    if generated_at_ms > last_sample_ts_ms + MAX_BINDING_WINDOW_LAG_MS:
        return ["RELEASE_BINDING_WINDOW_MISMATCH"]
    return []

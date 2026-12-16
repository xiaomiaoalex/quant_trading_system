"""Collect runtime evidence that binds an observation window to the deployed release.

Strict Demo evidence must not trust a hand-written ``release-binding.json``.
This script runs on the Demo host, inspects the actual Compose containers and
the Control health endpoints, and writes a binding with
``runtime_inspected=true`` plus container/image/label/health facts.

It never reads or writes secret values.  Expected values are compared with
container labels and image references; only non-secret identifiers are emitted.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.release_binding import (  # noqa: E402
    APP_SERVICES,
    DIGEST_RE,
    EXPECTED_SERVICES,
    LABEL_ENVIRONMENT,
    LABEL_RELEASE_COMMIT,
    LABEL_RELEASE_ID,
    WEB_MODULE_RE,
    normalise_digest,
    pinned_digest,
    valid_ui_digest,
    validate_web_health,
)

DEFAULT_WEB_URL = "http://127.0.0.1:18091"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class _ConsolePage(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_title = False
        self.console_title = False
        self.root_element = False
        self.module_src = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "title":
            self.in_title = True
        elif tag == "div" and attributes.get("id") == "root":
            self.root_element = True
        elif tag == "script" and attributes.get("type") == "module":
            source = attributes.get("src") or ""
            if WEB_MODULE_RE.fullmatch(source):
                self.module_src = source

    def handle_data(self, data: str) -> None:
        if self.in_title and data.strip() == "Quant Trading Console":
            self.console_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False


def _web_origin(web_url: str) -> str:
    parsed = urlsplit(web_url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or not parsed.port
        or parsed.username is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Expected an HTTP loopback origin with a port")
    return web_url.rstrip("/")


def validate_release_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if not DIGEST_RE.fullmatch(args.expected_digest):
        parser.error("--expected-digest must be sha256:<64 hex>")
    if not valid_ui_digest(args.expected_ui_digest, args.expected_digest):
        parser.error("--expected-ui-digest must be a distinct sha256:<64 hex>")
    try:
        origin = _web_origin(args.web_url)
    except ValueError:
        parser.error("--web-url must be an HTTP loopback origin with a port")
    if origin == args.control_url.rstrip("/"):
        parser.error("--web-url must not be the Control endpoint")


def _run(argv: list[str], *, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)


def _http(
    url: str, *, attempts: int = 5, timeout: float = 5.0, spa: bool = False
) -> dict[str, Any]:
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    last_error = ""
    for attempt in range(1, attempts + 1):
        try:
            try:
                response = opener.open(url, timeout=timeout)
            except HTTPError as exc:
                response = exc
            with response:
                mime = (response.headers or {}).get("Content-Type", "").split(";")[0]
                content_type = mime.strip().lower()
                result = {"status": int(response.status), "content_type": content_type}
                if spa:
                    page = _ConsolePage()
                    if response.status == 200 and content_type == "text/html":
                        page.feed(response.read().decode("utf-8"))
                        page.close()
                    return dict(
                        result,
                        console_title=page.console_title,
                        root_element=page.root_element,
                        module_src=page.module_src,
                    )
                payload = json.load(response) if content_type == "application/json" else {}
                return dict(result, body=payload if isinstance(payload, dict) else {})
        except ValueError:
            return {"status": 0, "body": {"error": "INVALID_RESPONSE"}}
        except (URLError, ConnectionError, TimeoutError) as exc:
            last_error = type(exc).__name__
            if attempt < attempts:
                time.sleep(0.5)
    return {"status": 0, "body": {"error": last_error or "HTTP_UNAVAILABLE"}}


def collect_web_health(web_url: str) -> dict[str, Any]:
    """Probe one origin without redirects, retaining SPA facts rather than HTML."""
    origin = _web_origin(web_url)
    return {
        "root": _http(origin + "/", spa=True),
        "live": _http(origin + "/health/live"),
        "trading": _http(origin + "/health/trading"),
    }


def _docker_inspect(name: str) -> dict[str, Any] | None:
    result = _run(["docker", "inspect", name])
    if result.returncode != 0:
        return None
    payload = json.loads(result.stdout)
    return payload[0] if payload else None


def collect_containers(project: str) -> dict[str, dict[str, Any]]:
    result = _run(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--format",
            '{{.Names}}\t{{.Label "com.docker.compose.service"}}',
        ]
    )
    if result.returncode:
        raise RuntimeError("CONTAINER_INVENTORY_FAILED")
    containers: dict[str, dict[str, Any]] = {}
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 2 or not all(parts) or parts[1] in containers:
            raise RuntimeError("CONTAINER_INVENTORY_AMBIGUOUS")
        name, service = parts
        payload = _docker_inspect(name)
        if payload is None:
            containers[service] = {
                "name": name,
                "present": False,
                "running": False,
                "health": "missing",
                "image": "",
                "image_id": "",
                "labels": {},
            }
            continue
        state = payload.get("State") or {}
        health = (state.get("Health") or {}).get("Status") or "none"
        config = payload.get("Config") or {}
        containers[service] = {
            "name": name,
            "present": True,
            "running": bool(state.get("Running")),
            "health": health,
            "image": str(config.get("Image") or ""),
            "image_id": str(payload.get("Image") or ""),
            "labels": {
                key: value
                for key, value in (config.get("Labels") or {}).items()
                if key.startswith("com.qts.")
            },
        }
    return containers


def validate_release_images(
    containers: dict[str, dict[str, Any]],
    *,
    expected_release_id: str,
    expected_commit: str,
    expected_digest: str,
    expected_ui_digest: str | None,
    expected_environment: str = "demo",
    app_services: tuple[str, ...] | None = None,
) -> list[str]:
    errors: list[str] = []
    if app_services is None:
        app_services = (
            (*APP_SERVICES, "alert-sink") if expected_ui_digest is not None else APP_SERVICES
        )
    services: tuple[str, ...] = (
        (*app_services, "web") if expected_ui_digest is not None else app_services
    )
    for service in services:
        item = containers.get(service) or {}
        labels = item.get("labels") or {}
        if labels.get(LABEL_RELEASE_ID) != expected_release_id:
            errors.append(f"LABEL_RELEASE_ID_MISMATCH:{service}")
        if str(labels.get(LABEL_RELEASE_COMMIT) or "").lower() != expected_commit.lower():
            errors.append(f"LABEL_RELEASE_COMMIT_MISMATCH:{service}")
        if labels.get(LABEL_ENVIRONMENT) != expected_environment:
            errors.append(f"LABEL_ENVIRONMENT_MISMATCH:{service}")
        target = expected_ui_digest if service == "web" else expected_digest
        if not target or pinned_digest(str(item.get("image") or "")) != target:
            errors.append(f"IMAGE_DIGEST_MISMATCH:{service}")
    if expected_ui_digest is not None and not valid_ui_digest(expected_ui_digest, expected_digest):
        errors.append("IMAGE_DIGEST_INVALID:web")
    return errors


def runtime_identity_from_health(health: dict[str, Any]) -> dict[str, Any]:
    """Read the runtime identity the Control runtime reported.

    The identity is produced by the process that answered the health request,
    so it ties the collected facts to the release that was actually running.
    """
    trading_body = (health.get("trading") or {}).get("body") or {}
    trading: dict[str, Any] = trading_body if isinstance(trading_body, dict) else {}
    raw_release = trading.get("release")
    release: dict[str, Any] = raw_release if isinstance(raw_release, dict) else {}
    return {
        "release_id": str(release.get("release_id") or ""),
        "commit": str(release.get("commit") or "").lower(),
        "image_digest": str(release.get("image_digest") or ""),
        "environment": str(release.get("environment") or "").lower(),
        "instance_owner": str(trading.get("instance_owner") or ""),
        "lease_token": str(trading.get("lease_token") or ""),
    }


def build_binding(
    *,
    project: str,
    containers: dict[str, dict[str, Any]],
    health: dict[str, Any],
    expected_release_id: str,
    expected_commit: str,
    expected_digest: str,
    expected_environment: str = "demo",
    runtime: dict[str, Any] | None = None,
    expected_ui_digest: str | None = None,
    web: dict[str, Any] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    with_web = expected_ui_digest is not None or web is not None
    services = (*EXPECTED_SERVICES, "web") if with_web else EXPECTED_SERVICES
    for service in services:
        if service not in containers:
            errors.append(f"CONTAINER_MISSING:{service}")
    for service, item in sorted(containers.items()):
        if not item.get("present") or not item.get("running"):
            errors.append(f"CONTAINER_NOT_RUNNING:{service}")
        if item.get("health") != "healthy":
            errors.append(f"CONTAINER_NOT_HEALTHY:{service}:{item.get('health')}")
    errors.extend(
        validate_release_images(
            containers,
            expected_release_id=expected_release_id,
            expected_commit=expected_commit,
            expected_digest=expected_digest,
            expected_ui_digest=expected_ui_digest,
            expected_environment=expected_environment,
        )
    )
    web_errors = []
    if with_web:
        if expected_ui_digest is None:
            errors.append("IMAGE_DIGEST_INVALID:web")
        if expected_environment != "demo":
            errors.append("WEB_ENVIRONMENT_NOT_DEMO")
        web_errors = validate_web_health(
            web,
            expected_release_id=expected_release_id,
            expected_commit=expected_commit,
            expected_digest=expected_digest,
            control_health=health,
        )
        errors.extend(web_errors)

    identity = runtime if isinstance(runtime, dict) else {}
    if not identity:
        errors.append("RUNTIME_IDENTITY_MISSING")
    else:
        if identity.get("release_id") != expected_release_id:
            errors.append("RUNTIME_IDENTITY_MISMATCH:release_id")
        if str(identity.get("commit") or "").lower() != expected_commit.lower():
            errors.append("RUNTIME_IDENTITY_MISMATCH:commit")
        if normalise_digest(identity.get("image_digest")) != normalise_digest(expected_digest):
            errors.append("RUNTIME_IDENTITY_MISMATCH:image_digest")
        if str(identity.get("environment") or "").lower() != expected_environment.lower():
            errors.append("RUNTIME_IDENTITY_MISMATCH:environment")
        if not str(identity.get("instance_owner") or "").strip():
            errors.append("RUNTIME_IDENTITY_MISSING:instance_owner")

    live = health.get("live") or {}
    ready = health.get("ready") or {}
    trading = health.get("trading") or {}
    if live.get("status") != 200:
        errors.append("HEALTH_LIVE_NOT_200")
    if ready.get("status") != 200:
        errors.append("HEALTH_READY_NOT_200")
    trading_ready = (
        trading.get("status") == 200 and (trading.get("body") or {}).get("ready") is True
    )
    if not trading_ready:
        errors.append("HEALTH_TRADING_NOT_READY")

    return {
        "schema_version": 2 if with_web else 1,
        "runtime_inspected": True,
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "compose_project": project,
        "environment": expected_environment,
        "release_id": expected_release_id,
        "commit": expected_commit.lower(),
        "image_digest": expected_digest,
        **({"ui_image_digest": expected_ui_digest, "web": web} if with_web else {}),
        "containers": containers,
        "health": health,
        "runtime": identity,
        "owner_evidence": {
            "source": "health_endpoint",
            "owner": None,
            "fencing_token": None,
            "reason": "the Control health response does not expose lease owner/fencing token",
        },
        "errors": errors,
        "checks": {
            "all_running": not any(
                e.startswith(("CONTAINER_NOT_RUNNING", "CONTAINER_MISSING")) for e in errors
            ),
            "all_healthy": not any(
                e.startswith(("CONTAINER_NOT_HEALTHY", "CONTAINER_MISSING")) for e in errors
            ),
            "labels_match": not any(e.startswith("LABEL_") for e in errors),
            "image_digest_match": not any(e.startswith("IMAGE_DIGEST") for e in errors),
            "trading_ready": trading_ready,
            **({"web_ready": not web_errors} if with_web else {}),
        },
    }


def collect(
    *,
    project: str,
    control_url: str,
    expected_release_id: str,
    expected_commit: str,
    expected_digest: str,
    expected_environment: str = "demo",
    expected_ui_digest: str | None = None,
    web_url: str | None = None,
) -> dict[str, Any]:
    containers = collect_containers(project)
    health = {
        "live": _http(control_url.rstrip("/") + "/health/live"),
        "ready": _http(control_url.rstrip("/") + "/health/ready"),
        "trading": _http(control_url.rstrip("/") + "/health/trading"),
    }
    return build_binding(
        project=project,
        containers=containers,
        health=health,
        expected_release_id=expected_release_id,
        expected_commit=expected_commit,
        expected_digest=expected_digest,
        expected_environment=expected_environment,
        runtime=runtime_identity_from_health(health),
        expected_ui_digest=expected_ui_digest,
        web=(
            collect_web_health(web_url if web_url is not None else DEFAULT_WEB_URL)
            if expected_ui_digest is not None or web_url is not None
            else None
        ),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--control-url", default="http://127.0.0.1:18090")
    parser.add_argument("--web-url", default=DEFAULT_WEB_URL)
    parser.add_argument("--expected-release-id", required=True)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-digest", required=True)
    parser.add_argument("--expected-ui-digest", required=True)
    parser.add_argument("--expected-environment", choices=("demo",), default="demo")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    validate_release_args(parser, args)
    binding = collect(
        project=args.project,
        control_url=args.control_url,
        expected_release_id=args.expected_release_id,
        expected_commit=args.expected_commit,
        expected_digest=args.expected_digest,
        expected_environment=args.expected_environment,
        expected_ui_digest=args.expected_ui_digest,
        web_url=args.web_url,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(binding, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"ok": not binding["errors"], "errors": binding["errors"]}, sort_keys=True))
    return 0 if not binding["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

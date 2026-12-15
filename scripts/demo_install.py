"""Protected first installation: empty project -> blocked console -> gated activation."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
from http.client import HTTPConnection
from pathlib import Path
from typing import Any, Mapping

from scripts.collect_runtime_release_binding import (
    collect_containers,
    collect_web_health,
    validate_release_images,
)
from scripts.deploy_preflight import evaluate
from scripts.release_binding import validate_console_page

COMPOSE = ("compose", "-f", "compose.yml", "-f", "deploy/compose.demo.yml")
FIRST = ("postgres", "alert-sink", "control", "web")
REMAINING = ("backup", "research", "history", "execution")
START = (
    "up",
    "-d",
    "--no-build",
    "--no-deps",
    "--pull",
    "never",
    "--wait",
    "--wait-timeout",
    "180",
)


class Refused(RuntimeError):
    pass


def docker(*args: str) -> str:
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=600)
    if result.returncode:
        raise Refused(f"DOCKER_{args[0].upper()}_FAILED")
    return result.stdout.strip()


def require_empty(project: str) -> None:
    label = f"label=com.docker.compose.project={project}"
    for command in (("ps", "-a"), ("volume", "ls"), ("network", "ls")):
        if docker(*command, "--filter", label, "-q"):
            raise Refused("PROJECT_NOT_EMPTY")
        if docker(*command, "--filter", f"name=^{project}[_-]", "-q"):
            raise Refused("PROJECT_NOT_EMPTY")


def account(mode: str) -> dict[str, Any]:
    output = docker(
        *COMPOSE,
        "run",
        "--rm",
        "--no-deps",
        "-T",
        "--pull",
        "never",
        "control",
        "python",
        "-m",
        "scripts.bootstrap_demo_account",
        "--mode",
        mode,
    )
    result = json.loads(output)
    if (
        result.get("ok") is not True
        or result.get("mode") != mode
        or result.get("new_risk_blocked") is not True
        or result.get("status") != "QUEUED"
        or result.get("command_id") != "demo-bootstrap-block-v1"
        or result.get("account_id") != "binance_spot_demo"
    ):
        raise Refused("ACCOUNT_BLOCK_NOT_VERIFIED")
    return result


def blocked(trading: dict[str, Any], identity: dict[str, str], mode: str) -> bool:
    expected = {"ACCOUNT_NOT_RECONCILED", "EXECUTION_INSTANCE_UNAVAILABLE", "NEW_RISK_BLOCKED"}
    if mode == "bootstrap":
        expected.add("DR_EVIDENCE_MISSING")
    body = trading.get("body") or {}
    return (
        trading.get("status") == 503
        and trading.get("content_type") == "application/json"
        and body.get("ready") is False
        and body.get("db_available") is True
        and body.get("instance_owner") == ""
        and body.get("lease_token") == ""
        and body.get("account_id") == "binance_spot_demo"
        and body.get("release") == identity
        and set(body.get("reasons") or []) == expected
    )


def check_origin() -> None:
    for origin, status in (("http://127.0.0.1:18091", 422), ("https://invalid.example", 403)):
        connection = HTTPConnection("127.0.0.1", 18091, timeout=5)
        try:
            connection.request(
                "POST",
                "/v1/auth/login",
                body=b"{}",
                headers={"Origin": origin, "Content-Type": "application/json"},
            )
            with connection.getresponse() as response:
                if response.status != status or response.getheader("Set-Cookie"):
                    raise Refused("WEB_LOGIN_ORIGIN_MISMATCH")
        finally:
            connection.close()


def verify_stack(env: Mapping[str, str]) -> None:
    containers = collect_containers(env["QTS_COMPOSE_PROJECT"])
    if set(containers) != set(FIRST):
        raise Refused("BOOTSTRAP_SERVICE_SET_MISMATCH")
    for service, item in containers.items():
        if not (item.get("present") and item.get("running") and item.get("health") == "healthy"):
            raise Refused(f"BOOTSTRAP_UNHEALTHY:{service}")
    if containers["postgres"]["image"] != env["QTS_POSTGRES_IMAGE"]:
        raise Refused("POSTGRES_IMAGE_MISMATCH")
    identity = {
        "release_id": env["QTS_RELEASE_ID"],
        "commit": env["QTS_RELEASE_COMMIT"],
        "image_digest": env["QTS_RUNTIME_DIGEST"],
        "environment": "demo",
    }
    errors = validate_release_images(
        containers,
        app_services=("control", "alert-sink"),
        expected_release_id=identity["release_id"],
        expected_commit=identity["commit"],
        expected_digest=identity["image_digest"],
        expected_ui_digest=env["QTS_UI_DIGEST"],
    )
    if errors:
        raise Refused(errors[0])
    web = collect_web_health(env["QTS_ORIGIN"])
    if validate_console_page(web) or not blocked(web["trading"], identity, env["QTS_DEPLOY_MODE"]):
        raise Refused("BLOCKED_CONSOLE_UNVERIFIED")
    check_origin()


def check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.time() > deadline:
        raise Refused("APPROVAL_EXPIRED")


def install(
    env: Mapping[str, str], *, manifest: dict | None = None, deadline: float | None = None
) -> dict[str, Any]:
    project = env["QTS_COMPOSE_PROJECT"]
    if not re.fullmatch(r"qts_demo(?:_[a-z0-9][a-z0-9_-]{0,40})?", project):
        raise Refused("PROJECT_INVALID")
    mode = env["QTS_DEPLOY_MODE"]
    if mode == "bootstrap":
        require_empty(project)
        docker(*COMPOSE, "pull", *FIRST)
        require_empty(project)
        check_deadline(deadline)
        docker(*COMPOSE, *START, "postgres")
        account("seed")
        docker(*COMPOSE, *START, *FIRST[1:])
        verify_stack(env)
        return account("verify")
    if mode != "activate":
        raise Refused("INSTALL_MODE_INVALID")
    verify_stack(env)
    docker(*COMPOSE, "pull", *REMAINING)
    verify_stack(env)
    if not manifest or not evaluate(env, release_manifest=manifest).ok:
        raise Refused("HOST_PREFLIGHT_EXPIRED")
    check_deadline(deadline)
    docker(*COMPOSE, "stop", "web", "control")
    result = account("verify")
    docker(*COMPOSE, *START, "backup", "research", "history")
    account("verify")
    if not evaluate(env, release_manifest=manifest).ok:
        raise Refused("HOST_PREFLIGHT_EXPIRED")
    check_deadline(deadline)
    docker(*COMPOSE, *START, "execution")
    docker(*COMPOSE, *START, "control", "web")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report: dict[str, Any] = {
        "ok": False,
        "mode": os.getenv("QTS_DEPLOY_MODE"),
        "trading_approved": False,
    }
    try:
        if os.getenv("GITHUB_ACTIONS") != "true" or os.getenv("GITHUB_REF") != "refs/heads/main":
            raise Refused("USE_PROTECTED_WORKFLOW_OR_OWNER_PULL")
        path = Path(os.environ["RELEASE_EVIDENCE_DIR"]) / "release-manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if not evaluate(os.environ, release_manifest=manifest).ok:
            raise Refused("HOST_PREFLIGHT_REQUIRED")
        if os.environ.get("QTS_UI_DIGEST") != manifest["ui_image_digest"]:
            raise Refused("UI_BINDING_REQUIRED")
        report["initial_block"] = install(os.environ, manifest=manifest)
        report["ok"] = True
    except Refused as exc:
        report["error"] = str(exc)
    except Exception as exc:
        report["error"] = type(exc).__name__
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(main())

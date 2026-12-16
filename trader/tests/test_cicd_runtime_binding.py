"""Runtime release-binding collector counterexamples (parent F-P2).

A strict observation window must be bound to facts inspected on the actual
Demo host, not to a hand-written JSON that merely repeats operator inputs.
"""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler

import httpx
import pytest
from fastapi import FastAPI

from scripts import collect_runtime_release_binding as collector
from scripts import deploy_gate, release_binding, summarize_observation
from scripts.collect_runtime_release_binding import build_binding, runtime_identity_from_health
from scripts.release_binding import validate_binding
from trader.api.routes import health as health_routes
from trader.api.routes.health import _release_identity

DIGEST = "sha256:" + "a" * 64
UI_DIGEST = "sha256:" + "d" * 64
WEB_URL = "http://127.0.0.1:18091"
SPA = (
    "<html><head><title>Quant Trading Console</title>"
    '<script type="module" crossorigin src="/assets/index-Demo1234.js"></script>'
    '</head><body><div id="root"></div><!-- private marker --></body></html>'
)
COMMIT = "c6fe450260eeb59d46c9caee591fb1625510b443"
RELEASE_ID = "rel-1"


def _containers():
    services = ("postgres", "alert-sink", "control", "execution", "research", "history", "backup")
    containers = {}
    for service in services:
        app = service not in {"postgres", "alert-sink"}
        containers[service] = {
            "name": f"qts-{service}-1",
            "present": True,
            "running": True,
            "health": "healthy",
            "image": (f"ghcr.io/example/qts@{DIGEST}" if app else "postgres:16@sha256:" + "b" * 64),
            "image_id": "sha256:" + "c" * 64,
            "labels": (
                {
                    "com.qts.release.id": RELEASE_ID,
                    "com.qts.release.commit": COMMIT,
                    "com.qts.environment": "demo",
                }
                if app
                else {}
            ),
        }
    return containers


def _health():
    return {
        "live": {"status": 200, "body": {"status": "ok"}},
        "ready": {"status": 200, "body": {"status": "ok"}},
        "trading": {"status": 200, "body": {"ready": True, "reasons": []}},
    }


def _runtime():
    return {
        "release_id": RELEASE_ID,
        "commit": COMMIT,
        "image_digest": DIGEST,
        "environment": "demo",
        "instance_owner": "exec-1",
        "lease_token": "7",
    }


def _build(**overrides):
    return build_binding(
        project="qts_demo",
        containers=overrides.pop("containers", _containers()),
        health=overrides.pop("health", _health()),
        expected_release_id=overrides.pop("release_id", RELEASE_ID),
        expected_commit=overrides.pop("commit", COMMIT),
        expected_digest=overrides.pop("digest", DIGEST),
        runtime=overrides.pop("runtime", _runtime()),
    )


def test_complete_runtime_binding_is_accepted():
    binding = _build()
    assert binding["errors"] == []
    assert binding["runtime_inspected"] is True
    assert all(binding["checks"].values())
    assert binding["containers"]["control"]["labels"]["com.qts.release.id"] == RELEASE_ID


def test_missing_container_and_unhealthy_container_are_rejected():
    containers = _containers()
    containers.pop("execution")
    containers["control"]["health"] = "starting"
    binding = _build(containers=containers)
    assert "CONTAINER_MISSING:execution" in binding["errors"]
    assert "CONTAINER_NOT_HEALTHY:control:starting" in binding["errors"]
    assert binding["checks"]["all_healthy"] is False


def test_label_and_digest_mismatches_are_rejected():
    containers = _containers()
    containers["control"]["labels"]["com.qts.release.commit"] = "0" * 40
    containers["execution"]["image"] = "ghcr.io/example/qts@sha256:" + "d" * 64
    binding = _build(containers=containers)
    assert "LABEL_RELEASE_COMMIT_MISMATCH:control" in binding["errors"]
    assert "IMAGE_DIGEST_MISMATCH:execution" in binding["errors"]
    assert binding["checks"]["labels_match"] is False
    assert binding["checks"]["image_digest_match"] is False


def test_trading_not_ready_is_rejected():
    health = _health()
    health["trading"] = {
        "status": 503,
        "body": {"ready": False, "reasons": ["DR_EVIDENCE_MISSING"]},
    }
    binding = _build(health=health)
    assert "HEALTH_TRADING_NOT_READY" in binding["errors"]
    assert binding["checks"]["trading_ready"] is False


def test_missing_runtime_identity_is_rejected():
    binding = _build(runtime={})
    assert "RUNTIME_IDENTITY_MISSING" in binding["errors"]


def test_runtime_identity_of_another_release_is_rejected():
    runtime = dict(_runtime(), image_digest="sha256:" + "d" * 64)
    binding = _build(runtime=runtime)
    assert "RUNTIME_IDENTITY_MISMATCH:image_digest" in binding["errors"]


def test_runtime_identity_without_owner_is_rejected():
    runtime = dict(_runtime(), instance_owner="")
    binding = _build(runtime=runtime)
    assert "RUNTIME_IDENTITY_MISSING:instance_owner" in binding["errors"]


def test_runtime_identity_is_read_from_the_health_response():
    health = _health()
    health["trading"]["body"] = {
        "ready": True,
        "release": {
            "release_id": RELEASE_ID,
            "commit": COMMIT,
            "image_digest": DIGEST,
            "environment": "demo",
        },
        "instance_owner": "exec-1",
        "lease_token": "7",
    }
    identity = runtime_identity_from_health(health)
    assert identity["release_id"] == RELEASE_ID
    assert identity["commit"] == COMMIT
    assert identity["image_digest"] == DIGEST
    assert identity["environment"] == "demo"
    assert identity["instance_owner"] == "exec-1"
    assert identity["lease_token"] == "7"


def test_health_release_identity_comes_from_the_process_environment(monkeypatch):
    monkeypatch.setenv("QTS_RELEASE_ID", RELEASE_ID)
    monkeypatch.setenv("QTS_RELEASE_COMMIT", COMMIT.upper())
    monkeypatch.setenv("QTS_RELEASE_IMAGE", "ghcr.io/example/qts@" + DIGEST)
    monkeypatch.setenv("BINANCE_ENV", "DEMO")
    assert _release_identity() == {
        "release_id": RELEASE_ID,
        "commit": COMMIT,
        "image_digest": DIGEST,
        "environment": "demo",
    }


def _web_containers():
    containers = _containers()
    containers["alert-sink"] = dict(deepcopy(containers["control"]), name="qts-alert-sink-1")
    containers["web"] = deepcopy(containers["control"])
    containers["web"].update(name="qts-web-1", image=f"ghcr.io/example/ui@{UI_DIGEST}")
    return containers


def _proxy_responses(monkeypatch, *, root=SPA, blocked=False):
    health = _health()
    health["trading"]["body"].update(release=_runtime(), instance_owner="exec-1")
    if blocked:
        health["trading"]["status"] = 503
        health["trading"]["body"].update(ready=False, reasons=["NEW_RISK_BLOCKED"])
    responses = {WEB_URL + "/": (200, "text/html; charset=UTF-8", root)}
    for endpoint, response in health.items():
        for origin in (WEB_URL, "http://127.0.0.1:18090"):
            responses[origin + "/health/" + endpoint] = (
                response["status"],
                "application/json; charset=utf-8",
                json.dumps(response["body"]),
            )
    requested = []

    class OfflineOpener:
        def open(self, url, timeout):
            requested.append(url)
            status, content_type, body = responses[url]
            response = BytesIO(body.encode())
            response.status = status
            response.headers = {"Content-Type": content_type}
            if status != 200:
                raise HTTPError(url, status, "", response.headers, response)
            return response

    def opener(*handlers):
        assert any(
            isinstance(handler, HTTPRedirectHandler)
            and handler.redirect_request(None, None, 302, "", {}, "http://other/") is None
            for handler in handlers
        )
        return OfflineOpener()

    monkeypatch.setattr(collector, "build_opener", opener)
    monkeypatch.setattr(collector, "collect_containers", lambda project: _web_containers())
    return responses, requested


def _collect(**overrides):
    return collector.collect(
        project="demo",
        control_url="http://127.0.0.1:18090",
        web_url=WEB_URL,
        expected_release_id=RELEASE_ID,
        expected_commit=COMMIT,
        expected_digest=DIGEST,
        expected_ui_digest=overrides.get("ui_digest", UI_DIGEST),
    )


def test_web_binding_inspects_same_origin_and_keeps_html_out_of_evidence(monkeypatch):
    _, requested = _proxy_responses(monkeypatch)
    binding = _collect()
    assert binding["errors"] == []
    assert binding["schema_version"] == 2
    assert binding["ui_image_digest"] == UI_DIGEST
    assert binding["web"]["root"]["module_src"] == "/assets/index-Demo1234.js"
    assert "private marker" not in json.dumps(binding)
    assert sorted(url for url in requested if url.startswith(WEB_URL)) == [
        WEB_URL + "/",
        WEB_URL + "/health/live",
        WEB_URL + "/health/trading",
    ]
    assert collector.APP_SERVICES == ("control", "execution", "research", "history", "backup")
    assert validate_binding(binding, expected_ui_digest=UI_DIGEST) == []
    assert validate_binding(binding, expected_ui_digest="sha256:" + "f" * 64)
    assert validate_binding(_build()) == []
    assert validate_binding(_build(), expected_ui_digest=UI_DIGEST)


@pytest.mark.parametrize(
    "root",
    [
        "<h1>Welcome to nginx!</h1>",
        SPA.replace("Quant Trading Console", "Other"),
        SPA.replace('id="root"', 'id="other"'),
        SPA.replace("/assets/index-Demo1234.js", "https://other/app.js"),
        "<!--" + SPA + "-->",
    ],
)
def test_web_binding_rejects_other_pages_without_emitting_html(monkeypatch, root):
    _proxy_responses(monkeypatch, root=root)
    binding = _collect()
    assert "WEB_SPA_INVALID" in binding["errors"]
    assert root not in json.dumps(binding)


@pytest.mark.parametrize("path", ["/health/live", "/health/trading"])
@pytest.mark.parametrize(
    "response",
    [(200, "text/html", SPA), (200, "application/json", SPA), (302, "text/html", SPA)],
)
def test_web_binding_rejects_html_fallback_and_redirect(monkeypatch, path, response):
    responses, _ = _proxy_responses(monkeypatch)
    responses[WEB_URL + path] = response
    binding = _collect()
    assert binding["errors"]
    assert "private marker" not in json.dumps(binding)


def test_bootstrap_accepts_only_intentional_block_but_binding_requires_ready(monkeypatch):
    _proxy_responses(monkeypatch, blocked=True)
    web = collector.collect_web_health(WEB_URL + "/")
    expected = dict(expected_release_id=RELEASE_ID, expected_commit=COMMIT, expected_digest=DIGEST)
    assert collector.validate_web_health(web, **expected, allow_blocked=True) == []
    assert "WEB_HEALTH_TRADING_NOT_READY" in collector.validate_web_health(web, **expected)
    assert "WEB_HEALTH_TRADING_NOT_READY" in _collect()["errors"]


@pytest.mark.asyncio
async def test_install_page_check_uses_actual_liveness_json_without_trading(monkeypatch):
    stamp = "2026-12-15T00:00:00Z"
    monkeypatch.setattr(health_routes, "_get_utc_time", lambda: stamp)
    app = FastAPI()
    app.include_router(health_routes.router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://control", trust_env=False
    ) as client:
        response = await client.get("/health/live")
    assert response.json() == {"status": "ok", "time": stamp}
    responses, _ = _proxy_responses(monkeypatch)
    responses[WEB_URL + "/health/live"] = (
        response.status_code,
        response.headers["content-type"],
        response.text,
    )
    web = collector.collect_web_health(WEB_URL)
    web.pop("trading")
    assert release_binding.validate_console_page(web) == []
    web["live"]["body"] = {"ready": True}
    assert release_binding.validate_console_page(web) == ["WEB_HEALTH_LIVE_INVALID"]


def test_install_image_check_scopes_runtime_to_control_but_still_binds_web():
    containers = {key: _web_containers()[key] for key in ("control", "web")}
    expected = dict(
        expected_release_id=RELEASE_ID,
        expected_commit=COMMIT,
        expected_digest=DIGEST,
        expected_ui_digest=UI_DIGEST,
    )
    assert (
        collector.validate_release_images(containers, app_services=("control",), **expected) == []
    )
    assert collector.validate_release_images(containers, **expected)
    containers["web"]["image"] = "ui:latest"
    assert collector.validate_release_images(containers, app_services=("control",), **expected) == [
        "IMAGE_DIGEST_MISMATCH:web"
    ]


@pytest.mark.parametrize("field", ["release_id", "commit", "image_digest", "environment"])
def test_proxy_release_must_match_runtime_not_ui(monkeypatch, field):
    responses, _ = _proxy_responses(monkeypatch)
    url = WEB_URL + "/health/trading"
    status, content_type, raw = responses[url]
    body = json.loads(raw)
    body["release"][field] = UI_DIGEST
    responses[url] = (status, content_type, json.dumps(body))
    assert f"WEB_RUNTIME_IDENTITY_MISMATCH:{field}" in _collect()["errors"]


def test_web_binding_rejects_wrong_labels_and_mutable_images(monkeypatch):
    _proxy_responses(monkeypatch)
    containers = _web_containers()
    containers["web"].update(image="ui:latest", labels={})
    monkeypatch.setattr(collector, "collect_containers", lambda project: containers)
    binding = _collect()
    assert "IMAGE_DIGEST_MISMATCH:web" in binding["errors"]
    assert "LABEL_RELEASE_COMMIT_MISMATCH:web" in binding["errors"]
    assert binding["checks"]["image_digest_match"] is False
    assert binding["checks"]["labels_match"] is False


@pytest.mark.parametrize(
    "mutate",
    [
        lambda binding: binding.pop("web"),
        lambda binding: binding.pop("ui_image_digest"),
        lambda binding: binding.update(ui_image_digest=DIGEST),
        lambda binding: binding["containers"].pop("web"),
        lambda binding: binding["containers"]["web"].update(image=UI_DIGEST),
        lambda binding: binding["containers"]["web"].update(health="starting"),
        lambda binding: binding["containers"]["web"].update(labels={}),
        lambda binding: binding["containers"]["backup"].update(image="backup:latest"),
        lambda binding: binding["web"]["root"].update(console_title=False),
        lambda binding: binding["web"]["live"].update(content_type="text/html"),
        lambda binding: binding["web"]["trading"].update(body="not json"),
        lambda binding: binding["web"]["trading"]["body"]["release"].update(commit="stale"),
        lambda binding: binding["health"]["trading"]["body"].pop("release"),
    ],
)
def test_strict_rechecks_web_facts_even_with_clean_checks(monkeypatch, mutate):
    _proxy_responses(monkeypatch)
    binding = _collect()
    mutate(binding)
    assert not binding["errors"] and all(binding["checks"].values())
    assert validate_binding(binding)


@pytest.mark.parametrize("module", [collector, deploy_gate])
@pytest.mark.parametrize("ui_digest", [None, "", "latest", "sha256:" + "c" * 63, DIGEST])
def test_formal_cli_never_falls_back_to_seven_services(monkeypatch, module, ui_digest):
    argv = [
        module.__name__,
        "--project",
        "demo",
        "--expected-release-id",
        RELEASE_ID,
        "--expected-commit",
        COMMIT,
        "--expected-digest",
        DIGEST,
        "--output",
        "unused.json",
    ]
    if module is deploy_gate:
        argv.extend(["--mode", "post", "--account-id", "example"])
    if ui_digest is not None:
        argv.extend(["--expected-ui-digest", ui_digest])
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(module, "collect", lambda **kwargs: pytest.fail("must not collect"))
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 2

"""Regression tests for the isolated Compose smoke gate.

The original smoke script reported ``passed`` without checking that every
started container actually became healthy, and without proving that the
task-owned containers and volumes were cleaned up.  A container stuck in
``starting`` and a leaked volume could therefore coexist with a green result.
These tests pin the contract used by the release workflow.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import compose_smoke
from scripts.compose_smoke import compose_argv, evaluate_evidence, resource_identity

IMAGE = "ghcr.io/example/qts@sha256:" + "a" * 64
UI_IMAGE = "ghcr.io/example/qts-ui@sha256:" + "b" * 64
COMMIT = "c" * 40
RUNTIME_ID = "sha256:" + "d" * 64
UI_ID = "sha256:" + "e" * 64
ORIGIN = "http://127.0.0.1:18080"
OVERLAY = "deploy/compose.smoke.yml"


def _evidence(**overrides):
    evidence = {
        "health": {"postgres": "healthy", "control": "healthy", "alert-sink": "healthy"},
        "started_containers_expected": ["postgres", "control", "alert-sink"],
        "health_semantics_ok": True,
        "control_credential_violations": [],
        "execution_credential_reference": ["BINANCE_API_KEY_FILE", "BINANCE_SECRET_KEY_FILE"],
        "credential_refusal": {"exit_code": 2, "reason_code_present": True},
        "non_demo_refusal": {"exit_code": 2, "reason_code_present": True},
        "alert_delivery_ok": True,
        "existing_resources_untouched": True,
        "cleanup_exit_code": 0,
        "remaining_containers": {},
        "remaining_volumes": {},
        "image_digest_ok": True,
    }
    evidence.update(overrides)
    return evidence


def test_all_started_containers_must_be_healthy():
    reasons = evaluate_evidence(_evidence(health={"postgres": "healthy", "control": "starting"}))
    assert "CONTAINER_NOT_HEALTHY:control:starting" in reasons
    # A container that was started but has no health observation cannot pass.
    assert "CONTAINER_MISSING_HEALTH:alert-sink" in reasons
    assert "CONTAINER_MISSING_HEALTH:postgres" not in reasons


def test_container_without_a_healthcheck_cannot_pass():
    reasons = evaluate_evidence(
        _evidence(
            health={"postgres": "healthy", "control": "healthy", "alert-sink": "none"},
        )
    )
    assert "CONTAINER_NOT_HEALTHY:alert-sink:none" in reasons


def test_cleanup_failure_and_leaked_resources_fail_the_drill():
    reasons = evaluate_evidence(
        _evidence(
            cleanup_exit_code=1,
            remaining_containers={"control": "qts_p5_deadbeef-control-1"},
            remaining_volumes={"qts_p5_deadbeef_qts_pgdata": "vol-1"},
        )
    )
    assert "CLEANUP_FAILED:1" in reasons
    assert "CONTAINERS_LEAKED:control" in reasons
    assert "VOLUMES_LEAKED:qts_p5_deadbeef_qts_pgdata" in reasons


def test_untouched_existing_resources_must_match_exactly():
    reasons = evaluate_evidence(_evidence(existing_resources_untouched=False))
    assert "EXISTING_RESOURCES_CHANGED" in reasons


def test_fixed_image_must_carry_a_verified_digest():
    reasons = evaluate_evidence(_evidence(image_digest_ok=False))
    assert "IMAGE_DIGEST_INVALID" in reasons


def test_non_demo_execution_refusal_is_required():
    reasons = evaluate_evidence(
        _evidence(non_demo_refusal={"exit_code": 2, "reason_code_present": False})
    )
    assert "NON_DEMO_REFUSAL_FAILED" in reasons


def test_clean_evidence_has_no_reasons():
    assert evaluate_evidence(_evidence()) == []


def test_compose_argv_keeps_every_overlay_in_order():
    argv = compose_argv(
        ["compose.yml", "deploy/compose.demo.yml"], "qts_demo_test", "config", "--quiet"
    )
    assert argv == [
        "docker",
        "compose",
        "-f",
        "compose.yml",
        "-f",
        "deploy/compose.demo.yml",
        "-p",
        "qts_demo_test",
        "config",
        "--quiet",
    ]


def test_resource_identity_records_absence_instead_of_skipping(monkeypatch):
    calls: list[list[str]] = []

    def fake_run(argv, *, env, cwd=None, timeout=600):
        calls.append(argv)

        class Result:
            returncode = 1
            stdout = ""
            stderr = "not found"

        return Result()

    monkeypatch.setattr(compose_smoke, "_run", fake_run)
    identity = resource_identity({}, "qts_test_project")
    assert identity["container"] == {"present": False}
    assert identity["volume"] == {"present": False}
    assert identity["compose_volumes"] == {}
    assert any("qts-postgres" in " ".join(argv) for argv in calls)


@pytest.mark.parametrize(
    "image,ui_image,commit",
    [
        (IMAGE, UI_IMAGE, None),
        (IMAGE, UI_IMAGE, "c" * 39),
        (IMAGE, UI_IMAGE, "z" * 40),
        ("", UI_IMAGE, COMMIT),
        ("ghcr.io/example/qts:latest", UI_IMAGE, COMMIT),
        (IMAGE, "ghcr.io/example/qts-ui:latest", COMMIT),
        (IMAGE, UI_IMAGE.replace("example", "foreign"), COMMIT),
        (IMAGE, UI_IMAGE.replace("b" * 64, "a" * 64), COMMIT),
    ],
)
def test_dual_smoke_rejects_unbound_inputs_before_docker(
    monkeypatch, capsys, image, ui_image, commit
):
    argv = ["smoke", "--image", image, "--ui-image", ui_image]
    if commit is not None:
        argv.extend(["--commit", commit])
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(compose_smoke, "_run", lambda *args, **kwargs: pytest.fail("Docker called"))
    with pytest.raises(SystemExit) as error:
        compose_smoke.main()
    assert error.value.code == 2
    assert "unrecognized arguments" not in capsys.readouterr().err


def test_smoke_overlay_preserves_the_image_entrypoint_and_limits_publication():
    overlay = (compose_smoke.ROOT / OVERLAY).read_text(encoding="utf-8")
    services = yaml.safe_load(overlay)["services"]
    assert set(services) == {"control", "web"}
    web = services["web"]
    assert not {"build", "entrypoint", "command", "volumes", "secrets", "env_file"} & web.keys()
    assert web["image"].startswith("${QTS_PREVIEW_UI_IMAGE:?")
    assert web["user"] == "101:101"
    assert web["ports"][0].startswith("127.0.0.1:${QTS_PREVIEW_HTTP_PORT:?")
    assert len(web["ports"]) == 1 and web["ports"][0].endswith(":8080")
    assert "control" in web["depends_on"]
    assert "http://127.0.0.1:8080/" in " ".join(web["healthcheck"]["test"])
    assert set(web["environment"]) == {
        "QTS_PREVIEW_ID",
        "QTS_PREVIEW_COMMIT",
        "QTS_PREVIEW_RUNTIME_IMAGE_ID",
    }
    for name, value in web["environment"].items():
        assert value.startswith("${" + name + ":?")
    control = services["control"]["environment"]
    assert control["QTS_RELEASE_COMMIT"].startswith("${QTS_PREVIEW_COMMIT:?")
    assert control["QTS_RELEASE_IMAGE"].startswith("${QTS_PREVIEW_RUNTIME_IMAGE_ID:?")


@pytest.fixture
def drill(monkeypatch):
    services = [*compose_smoke.STARTED_SERVICES, "web"]
    calls = []
    release = {
        "release_id": COMMIT,
        "commit": COMMIT,
        "image_digest": IMAGE.split("@")[1],
        "environment": "",
    }
    trading = {"ready": False, "reasons": ["DR_EVIDENCE_MISSING"], "release": release}
    live = {"status": "ok", "time": "2026-12-15T04:00:00Z"}
    state = SimpleNamespace(
        services=services,
        calls=calls,
        revisions={IMAGE: COMMIT, UI_IMAGE: COMMIT},
        stopped=set(),
        images={
            service: (UI_IMAGE, UI_ID) if service == "web" else (IMAGE, RUNTIME_ID)
            for service in ("control", "research", "history", "web")
        },
        responses={
            "/": (
                200,
                "text/html",
                '<script type="module" crossorigin src="/assets/index-123.js"></script>'
                '<div id="root"></div>',
            ),
            "/health/live": (200, "application/json", json.dumps(live)),
            "/health/trading": (503, "application/json", json.dumps(trading)),
            ORIGIN: (422, "application/json", '{"detail":[{"type":"missing"}]}'),
            "foreign": (403, "application/json", '{"detail":"Origin not allowed"}'),
        },
    )

    def docker(argv, *, env, **kwargs):
        calls.append((argv, env))
        output, code = "", 0
        if argv[1:3] == ["image", "inspect"]:
            assert argv[-1] in {IMAGE, UI_IMAGE}
            assert "{{.Id}}" in argv[-2]
            output = UI_ID if argv[-1] == UI_IMAGE else RUNTIME_ID
            if "org.opencontainers.image.revision" in argv[-2]:
                output += "\t" + state.revisions[argv[-1]]
        elif argv[1:3] == ["container", "inspect"]:
            assert argv[-2] == "{{.Config.Image}}\t{{.Image}}\t{{.State.Running}}"
            service = argv[-1].removeprefix("test-")
            reference, image_id = state.images[service]
            running = "false" if service in state.stopped else "true"
            output = f"{reference}\t{image_id}\t{running}"
        elif "run" in argv:
            if "--entrypoint" in argv:
                output = '["BINANCE_API_KEY_FILE","BINANCE_SECRET_KEY_FILE"]'
            elif "BINANCE_ENV=production" in argv:
                code, output = 2, "BINANCE_ENV_NOT_SANDBOX"
            else:
                code, output = 2, "BINANCE_CREDENTIALS_MISSING"
        elif argv[1] != "compose":
            pytest.fail(f"unexpected command: {argv}")
        return subprocess.CompletedProcess(argv, code, output, "")

    def direct_http(url):
        return {
            "http://127.0.0.1:18090/health/live": (200, live),
            "http://127.0.0.1:18090/health/ready": (200, {"status": "ok"}),
            "http://127.0.0.1:18090/health/trading": (503, trading),
            "http://127.0.0.1:18085/status": (
                200,
                {"heartbeats_received": 1, "events_received": 1, "codes": ["EXECUTION_LEASE_LOST"]},
            ),
        }[url]

    class Gateway:
        def __init__(self, host, port, timeout):
            assert (host, port) == ("127.0.0.1", 18080)

        def request(self, method, path, body=None, headers=None):
            if method == "POST":
                assert path == "/v1/auth/login" and json.loads(body) == {}
                assert set(headers) == {"Origin", "Content-Type"}
                self.key = ORIGIN if headers["Origin"] == ORIGIN else "foreign"
            else:
                assert method == "GET"
                self.key = path

        def getresponse(self):
            status, media_type, content = state.responses[self.key]
            return SimpleNamespace(
                status=status,
                headers=SimpleNamespace(get_content_type=lambda: media_type),
                read=lambda *args: content.encode(),
            )

        def close(self):
            pass

    files = {}

    def execute(*args):
        monkeypatch.setattr(sys, "argv", ["smoke", *args])
        with pytest.raises(SystemExit) as exit_info:
            compose_smoke.main()
        report = json.loads(files["compose-smoke.json"])
        assert exit_info.value.code == (0 if report["passed"] else 1)
        assert any(
            "down" in argv and "-v" in argv and "--remove-orphans" in argv for argv, _ in calls
        )
        return report

    state.execute = execute
    state.env = {}
    monkeypatch.setattr(compose_smoke, "os", SimpleNamespace(environ=state.env))
    monkeypatch.setattr(
        compose_smoke, "tempfile", SimpleNamespace(mkdtemp=lambda **kwargs: "empty")
    )
    monkeypatch.setattr(
        compose_smoke, "shutil", SimpleNamespace(rmtree=lambda *args, **kwargs: None)
    )
    monkeypatch.setattr(Path, "mkdir", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        Path, "write_text", lambda path, data, **kwargs: files.update({path.name: data})
    )
    monkeypatch.setattr(compose_smoke, "_run", docker)
    monkeypatch.setattr(
        compose_smoke, "_free_ports", lambda count: [15432, 18090, 18085, 18080][:count]
    )
    monkeypatch.setattr(compose_smoke, "resource_identity", lambda *args: {})
    monkeypatch.setattr(compose_smoke, "_compose_volume_names", lambda *args: {})
    monkeypatch.setattr(
        compose_smoke,
        "_container_names",
        lambda *args: {} if "down" in calls[-1][0] else {name: f"test-{name}" for name in services},
    )
    monkeypatch.setattr(compose_smoke, "_wait_health", lambda *args, **kwargs: "healthy")
    monkeypatch.setattr(compose_smoke, "_env_keys", lambda *args: [])
    monkeypatch.setattr(compose_smoke, "_http", direct_http)
    monkeypatch.setattr(compose_smoke, "HTTPConnection", Gateway, raising=False)
    return state


RELEASE_ARGS = ("--image", IMAGE, "--ui-image", UI_IMAGE, "--commit", COMMIT)


def test_dual_smoke_verifies_both_running_images_and_real_gateway(drill):
    drill.env["QTS_ORIGIN"] = drill.env["QTS_ALERT_WEBHOOK_URL"] = "https://unrelated.invalid"
    report = drill.execute(*RELEASE_ARGS, "--require-digest")
    assert report["passed"], report
    assert report["ui_image"] == UI_IMAGE and report["image"] == IMAGE
    assert report["image_digest_ok"] is report["ui_image_digest_ok"] is report["web_ok"] is True
    assert report["commit"] == COMMIT
    assert report["image_bindings"]["ui"]["containers"]["web"]["image_id"] == UI_ID
    assert report["image_bindings"]["runtime"]["containers"]["control"]["image_id"] == RUNTIME_ID
    assert report["health"]["web"] == "healthy"
    assert report["compose_files"] == ["compose.yml", OVERLAY]
    for argv, env in drill.calls:
        if argv[1] == "compose" and "version" not in argv:
            assert OVERLAY in argv and "build" not in argv
            assert env["QTS_PREVIEW_UI_IMAGE"] == UI_IMAGE
            assert env["QTS_PREVIEW_ID"] == env["QTS_PREVIEW_COMMIT"] == COMMIT
            assert env["QTS_PREVIEW_RUNTIME_IMAGE_ID"] == IMAGE.split("@")[1]
            assert env["QTS_PREVIEW_HTTP_PORT"] == "18080"
            assert env["QTS_ORIGIN"] == ORIGIN
            assert env["COMPOSE_DISABLE_ENV_FILE"] == "1"
            assert "QTS_ALERT_WEBHOOK_URL" not in env
    up = next(argv for argv, _ in drill.calls if "up" in argv)
    assert "--no-build" in up and "web" in up and "execution" not in up


@pytest.mark.parametrize("service", ["web", "control", "research", "history"])
def test_dual_smoke_rejects_container_id_drift_even_with_correct_reference(drill, service):
    drill.images[service] = (drill.images[service][0], "sha256:" + "f" * 64)
    report = drill.execute(*RELEASE_ARGS)
    assert not report["passed"]
    assert not report["ui_image_digest_ok" if service == "web" else "image_digest_ok"]


def test_dual_smoke_rejects_wrong_container_reference_even_with_matching_id(drill):
    drill.images["web"] = ("ghcr.io/example/qts-ui:latest", UI_ID)
    report = drill.execute(*RELEASE_ARGS)
    assert "UI_IMAGE_DIGEST_INVALID" in report["reasons"]


@pytest.mark.parametrize("reference", [IMAGE, UI_IMAGE])
@pytest.mark.parametrize("revision", ["", "f" * 40])
def test_release_images_must_be_built_from_the_reported_commit(drill, reference, revision):
    drill.revisions[reference] = revision
    report = drill.execute(*RELEASE_ARGS)
    assert not report["passed"]
    assert not report["ui_image_digest_ok" if reference == UI_IMAGE else "image_digest_ok"]


def test_stopped_gateway_cannot_reuse_a_previous_health_result(drill):
    drill.stopped.add("web")
    report = drill.execute(*RELEASE_ARGS)
    assert not report["passed"] and not report["ui_image_digest_ok"]


def test_missing_web_cannot_disappear_from_health_gate(drill):
    drill.services.remove("web")
    report = drill.execute(*RELEASE_ARGS)
    assert "CONTAINER_MISSING_HEALTH:web" in report["reasons"]
    assert not report["ui_image_digest_ok"]


@pytest.mark.parametrize(
    "key,response",
    [
        ("/", (200, "text/html", "<html>Welcome to nginx!</html>")),
        ("/health/live", (200, "text/html", '<div id="root"></div>')),
        ("/health/live", (200, "application/json", '{"status":"ok"}')),
        ("/health/trading", (503, "application/json", '{"release":{"commit":"wrong"}}')),
        (ORIGIN, (403, "application/json", '{"detail":"Origin not allowed"}')),
        ("foreign", (422, "application/json", '{"detail":[]}')),
    ],
)
def test_fake_spa_proxy_or_origin_cannot_pass(drill, key, response):
    drill.responses[key] = response
    report = drill.execute(*RELEASE_ARGS)
    assert not report["passed"] and not report["web_ok"]
    assert "WEB_SMOKE_FAILED" in report["reasons"]


def test_gateway_must_forward_the_expected_control_release(drill):
    status, media_type, body = drill.responses["/health/trading"]
    payload = json.loads(body)
    payload["release"]["image_digest"] = UI_IMAGE.split("@")[1]
    drill.responses["/health/trading"] = (status, media_type, json.dumps(payload))
    report = drill.execute(*RELEASE_ARGS)
    assert not report["web_checks"]["control_release"] and not report["passed"]


@pytest.mark.parametrize("args", [(), ("--image", IMAGE, "--require-digest")])
def test_without_ui_keeps_original_smoke_and_build_behavior(drill, args):
    drill.services.remove("web")
    report = drill.execute(*args)
    assert report["passed"], report
    assert report["compose_files"] == ["compose.yml"]
    assert "web" not in report["ports"] and "ui_image" not in report
    assert any("build" in argv for argv, _ in drill.calls) == (not args)

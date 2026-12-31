"""Fail-closed Demo release preflight (C4).

Every check is expressed as a reason code plus the configuration key name.
Secret values are never included in the report; tests assert that directly.
"""

from __future__ import annotations

import json

import pytest

from scripts.deploy_preflight import evaluate

NOW_MS = 1_800_000_000_000
RELEASE_DIGEST = "sha256:" + "a" * 64
PREVIOUS_DIGEST = "sha256:" + "b" * 64
POSTGRES_PIN = "postgres:16@sha256:5db6dac2ef5dcff512f4f00a009c3c332b9f2f28f24277175bf3e4a3d02ef83a"
ECR_POSTGRES_IMAGE = f"public.ecr.aws/docker/library/{POSTGRES_PIN}"
COMMIT = "c6fe450260eeb59d46c9caee591fb1625510b443"
SECRET_MARKER = "SUPER-SECRET-VALUE-MUST-NOT-LEAK"


def _dr_evidence() -> dict:
    return {
        "schema_version": 1,
        "backup": {
            "completed_at_ms": NOW_MS - 60_000,
            "cadence_seconds": 300,
            "sha256": "c" * 64,
            "object_key": "qts/backups/demo.dump",
            "target": {
                "kind": "s3_compatible",
                "endpoint_host": "backup.example.internal",
                "bucket": "qts-backups",
                "off_host": True,
                "identity_verified": True,
                "attested_by": "operator",
            },
        },
        "restore": {
            "completed_at_ms": NOW_MS - 3_600_000,
            "rto_seconds": 600,
            "backup_sha256": "c" * 64,
            "verified": True,
            "source_database": {"host": "db-a", "database": "trading"},
            "target_database": {"host": "db-b", "database": "qts_restore_drill"},
            "checks": {"facts_match": True, "invariants_ok": True},
        },
    }


@pytest.fixture
def evidence_files(tmp_path):
    dr = tmp_path / "dr.json"
    dr.write_text(json.dumps(_dr_evidence()), encoding="utf-8")
    schema = tmp_path / "schema.json"
    schema.write_text(
        json.dumps(
            {
                "schema_version": 3,
                "expand_only": True,
                "old_runtime_compatible": True,
                "checksum": "d" * 64,
            }
        ),
        encoding="utf-8",
    )
    rollback = tmp_path / "rollback.json"
    rollback.write_text(
        json.dumps(
            {
                "previous_image_digest": PREVIOUS_DIGEST,
                "release_image_digest": RELEASE_DIGEST,
                "schema_version": 3,
                "compatible": True,
                "verified": True,
            }
        ),
        encoding="utf-8",
    )
    return {"dr": dr, "schema": schema, "rollback": rollback}


def _env(files) -> dict[str, str]:
    return {
        "BINANCE_ENV": "demo",
        "POSTGRES_PASSWORD": SECRET_MARKER + "-pg",
        "QTS_ALERT_SIGNING_SECRET": SECRET_MARKER + "-alert",
        "QTS_AUTH_REQUIRED": "1",
        "QTS_PASSWORD_HASH": SECRET_MARKER + "-hash",
        "QTS_ACCOUNT_ID": "binance_spot_demo",
        "QTS_SYMBOLS": "BTCUSDT,ETHUSDT",
        "QTS_INSTRUMENTS": '{"BTCUSDT":["BTC","USDT"],"ETHUSDT":["ETH","USDT"]}',
        "QTS_STRATEGY_MODULE": "trader.strategies.momentum",
        "QTS_STRATEGY_WARMUP_EVENTS": "200",
        "QTS_EXTERNAL_ALERT_WEBHOOK_URL": "https://alerts.example.com/qts",
        "QTS_EXTERNAL_ALERT_HEARTBEAT_URL": "https://alerts.example.com/qts/heartbeat",
        "QTS_DR_REQUIRED": "1",
        "QTS_DR_EVIDENCE_PATH": str(files["dr"]),
        "QTS_BACKUP_RPO_SECONDS": "300",
        "QTS_BACKUP_OFF_HOST_ATTESTED": "1",
        "QTS_BACKUP_ATTESTED_BY": "operator",
        "QTS_RELEASE_ID": "rel-2026-11-04-1",
        "QTS_RELEASE_COMMIT": COMMIT,
        "QTS_RELEASE_IMAGE": "ghcr.io/example/qts@" + RELEASE_DIGEST,
        "QTS_EXPECTED_DIGEST": RELEASE_DIGEST,
        "QTS_PREVIOUS_IMAGE_DIGEST": PREVIOUS_DIGEST,
        "QTS_SCHEMA_VERSION": "3",
        "QTS_SCHEMA_COMPAT_EVIDENCE_PATH": str(files["schema"]),
        "QTS_ROLLBACK_COMPAT_EVIDENCE_PATH": str(files["rollback"]),
    }


def _codes(report):
    return {issue.code for issue in report.errors}


def test_complete_demo_configuration_passes(evidence_files):
    report = evaluate(_env(evidence_files), now_ms=NOW_MS)
    assert report.ok is True
    assert report.errors == []
    assert report.release_digest == RELEASE_DIGEST


def test_managed_strategy_demo_configuration_passes_without_legacy_plugin(evidence_files):
    env = _env(evidence_files) | {
        "QTS_DEMO_STRATEGY_MANAGER": "1",
        "QTS_SYMBOLS": "BTCUSDT",
        "QTS_INSTRUMENTS": '{"BTCUSDT":["BTC","USDT"]}',
        "QTS_STRATEGY_MODULE": "",
        "QTS_STRATEGY_WARMUP_EVENTS": "0",
        "QTS_DEPLOYMENT_ID": "",
    }
    report = evaluate(env, now_ms=NOW_MS)
    assert report.ok is True
    assert report.errors == []


def test_managed_strategy_demo_rejects_legacy_plugin_configuration(evidence_files):
    env = _env(evidence_files) | {
        "QTS_DEMO_STRATEGY_MANAGER": "1",
        "QTS_SYMBOLS": "BTCUSDT",
        "QTS_INSTRUMENTS": '{"BTCUSDT":["BTC","USDT"]}',
        "QTS_STRATEGY_MODULE": "trader.strategies.momentum",
        "QTS_STRATEGY_WARMUP_EVENTS": "200",
        "QTS_DEPLOYMENT_ID": "",
    }
    report = evaluate(env, now_ms=NOW_MS)
    assert "STRATEGY_MODULE_INCOMPATIBLE" in _codes(report)


def test_remote_preflight_defers_host_evidence(evidence_files):
    env = _env(evidence_files)
    evidence_files["dr"].unlink()
    evidence_files["schema"].unlink()
    evidence_files["rollback"].unlink()
    report = evaluate(env, now_ms=NOW_MS, host_evidence=False)
    assert report.ok is True
    assert report.host_evidence_evaluated is False
    deferred = {issue.key for issue in report.warnings if issue.code == "HOST_EVIDENCE_DEFERRED"}
    assert {
        "QTS_DR_EVIDENCE_PATH",
        "QTS_SCHEMA_COMPAT_EVIDENCE_PATH",
        "QTS_ROLLBACK_COMPAT_EVIDENCE_PATH",
    } <= deferred


def test_non_demo_environment_is_rejected(evidence_files):
    env = _env(evidence_files) | {"BINANCE_ENV": "testnet"}
    report = evaluate(env, now_ms=NOW_MS)
    assert "BINANCE_ENV_NOT_DEMO" in _codes(report)


def test_default_or_missing_credentials_are_rejected(evidence_files):
    env = _env(evidence_files) | {
        "POSTGRES_PASSWORD": "trader_pwd",
        "QTS_ALERT_SIGNING_SECRET": "",
        "QTS_AUTH_REQUIRED": "0",
        "QTS_PASSWORD_HASH": "",
    }
    report = evaluate(env, now_ms=NOW_MS)
    codes = _codes(report)
    assert "POSTGRES_PASSWORD_DEFAULT_OR_MISSING" in codes
    assert "ALERT_SIGNING_SECRET_MISSING" in codes
    assert "AUTH_REQUIRED_NOT_ENABLED" in codes
    assert "CONTROL_PASSWORD_HASH_MISSING" in codes


def test_missing_demo_allowlist_and_warmup_are_rejected(evidence_files):
    env = _env(evidence_files) | {
        "QTS_ACCOUNT_ID": "",
        "QTS_SYMBOLS": "",
        "QTS_INSTRUMENTS": "",
        "QTS_STRATEGY_MODULE": "",
        "QTS_STRATEGY_WARMUP_EVENTS": "0",
    }
    report = evaluate(env, now_ms=NOW_MS)
    codes = _codes(report)
    assert "ACCOUNT_ID_MISSING" in codes
    assert "SYMBOLS_MISSING" in codes
    assert "INSTRUMENTS_MISSING" in codes
    assert "STRATEGY_MODULE_MISSING" in codes
    assert "STRATEGY_WARMUP_MISSING" in codes


def test_placeholder_operational_values_are_rejected(evidence_files):
    env = _env(evidence_files) | {
        "QTS_ACCOUNT_ID": "REPLACE_WITH_ACCOUNT",
        "QTS_STRATEGY_MODULE": "REPLACE_WITH_APPROVED_STRATEGY_MODULE",
        "QTS_BACKUP_ATTESTED_BY": "REPLACE_WITH_OPERATOR_NAME",
    }
    report = evaluate(env, now_ms=NOW_MS)
    codes = _codes(report)
    assert "ACCOUNT_ID_MISSING" in codes
    assert "STRATEGY_MODULE_MISSING" in codes
    assert "OFF_HOST_BACKUP_NOT_ATTESTED" in codes


def test_symbol_without_instrument_mapping_is_rejected(evidence_files):
    env = _env(evidence_files) | {"QTS_INSTRUMENTS": '{"BTCUSDT":["BTC","USDT"]}'}
    report = evaluate(env, now_ms=NOW_MS)
    assert "INSTRUMENT_SYMBOL_MISMATCH" in _codes(report)


def test_missing_external_alert_is_rejected(evidence_files):
    env = _env(evidence_files) | {
        "QTS_EXTERNAL_ALERT_WEBHOOK_URL": "http://alert-sink:8085",
        "QTS_EXTERNAL_ALERT_HEARTBEAT_URL": "http://alert-sink:8085/heartbeat",
    }
    report = evaluate(env, now_ms=NOW_MS)
    codes = _codes(report)
    assert "EXTERNAL_ALERT_MISSING" in codes
    assert "EXTERNAL_ALERT_HEARTBEAT_MISSING" in codes


def test_invalid_or_stale_dr_evidence_is_rejected(evidence_files):
    env = _env(evidence_files) | {
        "QTS_DR_REQUIRED": "0",
        "QTS_DR_EVIDENCE_PATH": str(evidence_files["dr"]),
        "QTS_BACKUP_RPO_SECONDS": "900",
        "QTS_BACKUP_OFF_HOST_ATTESTED": "0",
    }
    report = evaluate(env, now_ms=NOW_MS)
    codes = _codes(report)
    assert "DR_REQUIRED_NOT_ENABLED" in codes
    assert "BACKUP_RPO_EXCEEDED" in codes
    assert "OFF_HOST_BACKUP_NOT_ATTESTED" in codes


def test_wrong_or_mismatched_release_digest_is_rejected(evidence_files):
    env = _env(evidence_files) | {
        "QTS_RELEASE_IMAGE": "ghcr.io/example/qts:latest",
        "QTS_EXPECTED_DIGEST": "sha256:" + "e" * 64,
        "QTS_RELEASE_COMMIT": "not-a-commit",
    }
    report = evaluate(env, now_ms=NOW_MS)
    codes = _codes(report)
    assert "RELEASE_IMAGE_DIGEST_MISSING" in codes
    assert "RELEASE_IMAGE_DIGEST_MISMATCH" in codes
    assert "RELEASE_COMMIT_INVALID" in codes


def test_missing_schema_and_rollback_evidence_is_rejected(evidence_files):
    env = _env(evidence_files) | {
        "QTS_SCHEMA_COMPAT_EVIDENCE_PATH": str(evidence_files["schema"]),
        "QTS_ROLLBACK_COMPAT_EVIDENCE_PATH": str(evidence_files["rollback"]),
    }
    evidence_files["schema"].unlink()
    evidence_files["rollback"].unlink()
    report = evaluate(env, now_ms=NOW_MS)
    codes = _codes(report)
    assert "SCHEMA_COMPAT_EVIDENCE_MISSING" in codes
    assert "ROLLBACK_COMPAT_EVIDENCE_MISSING" in codes


def test_rollback_digest_mismatch_is_rejected(evidence_files):
    rollback = json.loads(evidence_files["rollback"].read_text(encoding="utf-8"))
    rollback["previous_image_digest"] = "sha256:" + "f" * 64
    evidence_files["rollback"].write_text(json.dumps(rollback), encoding="utf-8")
    report = evaluate(_env(evidence_files), now_ms=NOW_MS)
    assert "ROLLBACK_DIGEST_MISMATCH" in _codes(report)


def test_report_never_contains_secret_values(evidence_files):
    env = _env(evidence_files) | {"POSTGRES_PASSWORD": SECRET_MARKER}
    report = evaluate(env, now_ms=NOW_MS)
    assert SECRET_MARKER not in json.dumps(report.to_dict())
    assert all(issue.key for issue in report.errors) is True


def _release_manifest():
    present = {"present": True, "sha256": "a" * 64}
    return {
        "release_id": "rel-2026-11-04-1",
        "commit": COMMIT,
        "image_digest": RELEASE_DIGEST,
        "environment": "demo",
        "dependencies": {"ci_constraints": present, "runtime_constraints": present},
        "evidence": {
            "junit": [present],
            "coverage": present,
            "frontend": present,
            "sbom": present,
            "scan": present,
            "startup_smoke": present,
        },
        "startup_smoke_summary": {
            "passed": True,
            "image_digest_ok": True,
            "image": "ghcr.io/example/qts@" + RELEASE_DIGEST,
        },
    }


def _console_release(files, mode="bootstrap"):
    ui_digest = "sha256:" + "e" * 64
    ui_image = "ghcr.io/example/qts-ui@" + ui_digest
    manifest = _release_manifest()
    manifest.update(
        schema_version=2,
        schema_version_applied=3,
        ui_image=ui_image,
        ui_image_digest=ui_digest,
        image=manifest["startup_smoke_summary"]["image"],
    )
    manifest["startup_smoke_summary"].update(
        ui_image=ui_image, ui_image_digest_ok=True, web_ok=True
    )
    for key in ("ui_sbom", "ui_scan"):
        manifest["evidence"][key] = {"present": True, "sha256": "e" * 64}
    env = _env(files)
    env.update(
        QTS_DEPLOY_MODE=mode,
        QTS_COMPOSE_PROJECT="qts_demo",
        QTS_USERNAME="owner",
        QTS_PASSWORD_HASH="scrypt$" + "a" * 32 + "$" + "b" * 128,
        QTS_RUNTIME_DIGEST=RELEASE_DIGEST,
        QTS_DEMO_UI_IMAGE=ui_image,
        QTS_ORIGIN="http://127.0.0.1:18091",
        QTS_DEMO_WEB_PORT="18091",
        QTS_DEMO_CONTROL_PORT="18090",
        QTS_DR_EVIDENCE_DIR="/srv/qts-demo/dr-evidence",
        QTS_DR_EVIDENCE_PATH="/srv/qts-demo/dr-evidence/dr-evidence.json",
        QTS_POSTGRES_IMAGE="postgres:16@" + PREVIOUS_DIGEST,
    )
    if mode == "bootstrap":
        for key in (
            "QTS_STRATEGY_MODULE",
            "QTS_STRATEGY_WARMUP_EVENTS",
            "QTS_BACKUP_OFF_HOST_ATTESTED",
            "QTS_BACKUP_ATTESTED_BY",
        ):
            env.pop(key)
    else:
        env.update(
            QTS_DEPLOYMENT_ID="approved-demo",
            BINANCE_API_KEY_FILE_PATH="/srv/qts-demo/secrets/api",
            BINANCE_SECRET_KEY_FILE_PATH="/srv/qts-demo/secrets/secret",
            QTS_S3_ENDPOINT_URL="https://storage.example.com",
            QTS_S3_BUCKET="demo",
            QTS_S3_PREFIX="quant-trading/",
            QTS_S3_ACCESS_KEY=SECRET_MARKER,
            QTS_S3_SECRET_KEY=SECRET_MARKER,
        )
    if mode != "upgrade":
        env.pop("QTS_PREVIOUS_IMAGE_DIGEST")
    return env, manifest


@pytest.mark.parametrize("mode", ["bootstrap", "activate", "upgrade"])
def test_protected_postgres_accepts_exact_ecr_pin_without_relaxing_gates(mode, evidence_files):
    env, manifest = _console_release(evidence_files, mode)
    env["QTS_POSTGRES_IMAGE"] = ECR_POSTGRES_IMAGE
    report = evaluate(env, release_manifest=manifest, host_evidence=False)
    assert report.ok, report.errors
    env.update(QTS_DR_REQUIRED="0", QTS_EXTERNAL_ALERT_WEBHOOK_URL="")
    blocked = evaluate(env, release_manifest=manifest, host_evidence=False)
    assert {"DR_REQUIRED_NOT_ENABLED", "EXTERNAL_ALERT_MISSING"} <= _codes(blocked)


@pytest.mark.parametrize(
    "image",
    [
        "public.ecr.aws/docker/library/postgres:16",
        "public.ecr.aws/docker/library/postgres:16@" + PREVIOUS_DIGEST,
        ECR_POSTGRES_IMAGE.replace(":16@", ":latest@"),
        ECR_POSTGRES_IMAGE.replace("docker/library/", "library/"),
        f"public-ecr-aws/docker/library/{POSTGRES_PIN}",
        f"public.ecr.aws.example.org/docker/library/{POSTGRES_PIN}",
        f"mirror.example.org/{POSTGRES_PIN}",
        ECR_POSTGRES_IMAGE + "0",
        " " + ECR_POSTGRES_IMAGE,
        POSTGRES_PIN[:-1],
        POSTGRES_PIN + "0",
        "postgres:16@sha256:" + "A" * 64,
        "postgres:17@" + PREVIOUS_DIGEST,
    ],
)
def test_protected_postgres_rejects_unapproved_references(image, evidence_files):
    env, manifest = _console_release(evidence_files)
    env["QTS_POSTGRES_IMAGE"] = image
    report = evaluate(env, release_manifest=manifest, host_evidence=False)
    assert [(issue.key, issue.code) for issue in report.errors] == [
        ("QTS_POSTGRES_IMAGE", "DEMO_SETTING_INVALID")
    ]


def test_bootstrap_keeps_dr_enabled_but_never_assembles_execution(evidence_files):
    env, manifest = _console_release(evidence_files)
    report = evaluate(env, release_manifest=manifest, host_evidence=False)
    assert report.ok, report.errors
    assert report.to_dict()["deploy_mode"] == "bootstrap"
    assert "BOOTSTRAP_NOT_TRADING_READY" in {issue.code for issue in report.warnings}
    for key, value in (
        ("QTS_DEPLOY_MODE", "unknown"),
        ("QTS_COMPOSE_PROJECT", "qts-preview"),
        ("QTS_ACCOUNT_ID", "other"),
        ("QTS_DR_REQUIRED", "0"),
        ("QTS_PREVIOUS_IMAGE_DIGEST", PREVIOUS_DIGEST),
        ("QTS_STRATEGY_MODULE", "trader.strategies.momentum"),
        ("QTS_DEMO_STRATEGY_MANAGER", "1"),
        ("BINANCE_API_KEY_FILE_PATH", "/keys"),
        ("QTS_PASSWORD_HASH", "not-scrypt"),
        ("QTS_DEMO_UI_IMAGE", env["QTS_RELEASE_IMAGE"]),
        ("QTS_DEMO_WEB_PORT", "18080"),
        ("QTS_ORIGIN", "http://127.0.0.1:5173"),
        ("QTS_RUNTIME_DIGEST", PREVIOUS_DIGEST),
        ("QTS_POSTGRES_IMAGE", "postgres:16"),
        ("QTS_ACCOUNT_ID", "binance_spot"),
    ):
        failed = evaluate(env | {key: value}, release_manifest=manifest, host_evidence=False)
        assert not failed.ok, key
        assert SECRET_MARKER not in json.dumps(failed.to_dict())
    assert not evaluate(env, release_manifest=_release_manifest(), host_evidence=False).ok
    manifest["startup_smoke_summary"]["web_ok"] = False
    assert not evaluate(env, release_manifest=manifest, host_evidence=False).ok


@pytest.mark.parametrize("mode", ["activate", "upgrade"])
def test_protected_manager_requires_exact_standalone_configuration(mode, evidence_files):
    env, manifest = _console_release(evidence_files, mode)
    env.update(
        QTS_DEMO_STRATEGY_MANAGER="1",
        QTS_SYMBOLS="BTCUSDT",
        QTS_INSTRUMENTS='{"BTCUSDT":["BTC","USDT"]}',
        QTS_STRATEGY_MODULE="",
        QTS_STRATEGY_CONFIG="{}",
        QTS_DEPLOYMENT_ID="",
        QTS_STRATEGY_WARMUP_EVENTS="0",
    )
    dry = evaluate(env, release_manifest=manifest, host_evidence=False)
    assert dry.ok, dry.errors
    assert not evaluate(env, release_manifest=manifest, host_evidence=True).ok
    covered = env | {
        "QTS_SYMBOLS": "BTCUSDT,ETHUSDT,USDCUSDT",
        "QTS_INSTRUMENTS": '{"BTCUSDT":["BTC","USDT"],"ETHUSDT":["ETH","USDT"],"USDCUSDT":["USDC","USDT"]}',
    }
    assert evaluate(covered, release_manifest=manifest, host_evidence=False).ok
    for key, value in (
        ("QTS_DEPLOYMENT_ID", "old-plugin"),
        ("QTS_STRATEGY_MODULE", "trader.strategies.ema_cross_btc"),
        ("QTS_STRATEGY_CONFIG", '{"order_size":"1"}'),
        ("QTS_STRATEGY_WARMUP_EVENTS", "not-a-count"),
        ("QTS_DEMO_STRATEGY_MANAGER", " 1"),
        ("QTS_SYMBOLS", "BTCUSDT,ETHUSDT"),
        ("QTS_SYMBOLS", "BTCUSDT,BTCUSDT"),
        ("QTS_INSTRUMENTS", '{"BTCUSDT":["BTC","BUSD"]}'),
        ("BINANCE_API_KEY_FILE_PATH", ""),
        ("QTS_BACKUP_OFF_HOST_ATTESTED", ""),
        ("QTS_S3_SECRET_KEY", ""),
    ):
        failed = evaluate(env | {key: value}, release_manifest=manifest, host_evidence=False)
        assert not failed.ok, key


@pytest.mark.parametrize("mode", ["activate", "upgrade"])
def test_execution_always_needs_approved_strategy_and_host_dr(mode, evidence_files):
    env, manifest = _console_release(evidence_files, mode)
    dry = evaluate(env, release_manifest=manifest, host_evidence=False)
    assert dry.ok, dry.errors
    assert not evaluate(env, release_manifest=manifest, host_evidence=True, now_ms=NOW_MS).ok
    for key in (
        "QTS_DEPLOYMENT_ID",
        "QTS_STRATEGY_MODULE",
        "BINANCE_API_KEY_FILE_PATH",
        "QTS_S3_SECRET_KEY",
        "QTS_S3_PREFIX",
        "QTS_BACKUP_OFF_HOST_ATTESTED",
    ):
        assert not evaluate(env | {key: ""}, release_manifest=manifest, host_evidence=False).ok, key
    if mode == "upgrade":
        assert not evaluate(
            env | {"QTS_PREVIOUS_IMAGE_DIGEST": ""}, release_manifest=manifest, host_evidence=False
        ).ok


def test_release_manifest_evidence_is_required(evidence_files):
    report = evaluate(_env(evidence_files), now_ms=NOW_MS, release_manifest=_release_manifest())
    assert report.ok is True

    missing = _release_manifest()
    missing["evidence"]["startup_smoke"] = {"present": False}
    report = evaluate(_env(evidence_files), now_ms=NOW_MS, release_manifest=missing)
    assert "RELEASE_MANIFEST_EVIDENCE_MISSING:startup_smoke" in _codes(report)

    failed = _release_manifest()
    failed["startup_smoke_summary"]["passed"] = False
    report = evaluate(_env(evidence_files), now_ms=NOW_MS, release_manifest=failed)
    assert "RELEASE_MANIFEST_STARTUP_SMOKE_FAILED" in _codes(report)

    no_junit = _release_manifest()
    no_junit["evidence"]["junit"] = []
    report = evaluate(_env(evidence_files), now_ms=NOW_MS, release_manifest=no_junit)
    assert "RELEASE_MANIFEST_EVIDENCE_MISSING:junit" in _codes(report)


def test_manifest_omitted_is_reported_as_a_warning(evidence_files):
    report = evaluate(_env(evidence_files), now_ms=NOW_MS)
    assert any(issue.code == "RELEASE_MANIFEST_NOT_PROVIDED" for issue in report.warnings)


def _demo_page(collection, *items):
    return {"total_count": len(items), collection: list(items)}


@pytest.fixture
def demo_infrastructure(monkeypatch, tmp_path, capsys):
    import re
    import subprocess
    from pathlib import Path

    from scripts import check_demo_infrastructure as tool

    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/deploy-demo.yml"
    source = workflow.read_text(encoding="utf-8")
    variables = set(re.findall(r"\bvars\.(\w+)", source))
    secrets = set(re.findall(r"\bsecrets\.(\w+)", source)) - {"GITHUB_TOKEN"}
    assert tool.REQUIRED_VARIABLES == variables
    assert tool.REQUIRED_SECRETS == secrets
    responses = {
        "": {"full_name": "owner/repo", "private": True, "visibility": "private"},
        "/environments/demo": {
            "name": "demo",
            "deployment_branch_policy": {
                "custom_branch_policies": True,
                "protected_branches": False,
            },
            "protection_rules": [
                {
                    "type": "required_reviewers",
                    "prevent_self_review": True,
                    "reviewers": [{"type": "Team", "reviewer": {"id": 42, "name": SECRET_MARKER}}],
                }
            ],
        },
        "/environments/demo/deployment-branch-policies": _demo_page(
            "branch_policies", {"type": "branch", "name": "main"}
        ),
        "/environments/demo/variables": _demo_page(
            "variables", *({"name": name, "value": SECRET_MARKER} for name in variables)
        ),
        "/environments/demo/secrets": _demo_page("secrets", *({"name": name} for name in secrets)),
        "/actions/runners": _demo_page(
            "runners",
            {
                "name": SECRET_MARKER,
                "os": "linux",
                "status": "online",
                "labels": [{"name": name} for name in ("self-hosted", "Linux", "X64", "qts-demo")],
            },
        ),
    }

    def fake_run(command, *, capture_output, timeout, check):
        assert command[:4] == ["gh", "api", "--method", "GET"]
        assert capture_output and timeout > 0 and not check
        assert command[4].startswith("repos/owner/repo")
        endpoint = command[4].removeprefix("repos/owner/repo").removesuffix("?per_page=100")
        if endpoint.endswith(("/variables", "/secrets")):
            assert command[5] == "--jq" and "{name}" in command[6] and "value" not in command[6]
        response = responses[endpoint]
        if isinstance(response, Exception):
            raise response
        if isinstance(response, int):
            return subprocess.CompletedProcess(
                command,
                1,
                SECRET_MARKER.encode(),
                f"gh: {SECRET_MARKER} (HTTP {response})".encode(),
            )
        payload = response if isinstance(response, bytes) else json.dumps(response).encode()
        return subprocess.CompletedProcess(command, 0, payload, b"")

    monkeypatch.setattr(subprocess, "run", fake_run)

    def run(*errors, repository="owner/repo"):
        output = tmp_path / "report.json"
        exit_code = tool.main(["--repository", repository, "--json-out", str(output)])
        captured = capsys.readouterr()
        content = output.read_text(encoding="utf-8")
        assert not captured.err
        assert SECRET_MARKER not in content + captured.out
        report = json.loads(content)
        assert json.loads(captured.out) == report
        assert report["errors"] == list(errors)
        assert report["ok"] is (not errors)
        assert exit_code == int(bool(errors))
        return report

    return responses, run


def test_demo_infrastructure_private_pass_does_not_authorize_public_runner(demo_infrastructure):
    responses, run = demo_infrastructure
    assert run()["missing"] == {"variables": [], "secrets": []}
    responses[""].update(private=False, visibility="public")
    responses["/actions/runners"]["runners"][0]["labels"].append({"name": "isolated"})
    run("PUBLIC_RUNNER_ISOLATION_MANUAL_CONFIRMATION_REQUIRED")


def test_personal_pull_requires_exact_owner_and_no_attached_demo_runner(demo_infrastructure):
    from scripts import check_demo_infrastructure as tool

    responses, _ = demo_infrastructure
    owner = {"login": "owner", "type": "User", "id": 123}
    responses[""].update(private=False, visibility="public", owner=owner, default_branch="main")
    rule = responses["/environments/demo"]["protection_rules"][0]
    rule.update(prevent_self_review=False, reviewers=[{"type": "User", "reviewer": dict(owner)}])
    report = tool.evaluate("owner/repo", personal_pull=True)
    assert report["errors"] == ["PUBLIC_DEMO_RUNNER_FORBIDDEN"]
    responses["/actions/runners"] = _demo_page("runners")
    report = tool.evaluate("owner/repo", personal_pull=True)
    assert (
        report["ok"] and not report["deployment_approved"] and not report["host_evidence_evaluated"]
    )
    for change in ({"id": 124}, {"login": "different"}):
        rule["reviewers"][0]["reviewer"] = owner | change
        assert not tool.evaluate("owner/repo", personal_pull=True)["ok"]
    rule["reviewers"] = []
    assert not tool.evaluate("owner/repo", personal_pull=True)["ok"]


def test_demo_infrastructure_rejects_untrusted_repository(demo_infrastructure):
    responses, run = demo_infrastructure
    run("REPOSITORY_INVALID", repository=f"owner/repo?token={SECRET_MARKER}")
    del responses[""]["visibility"]
    run("REPOSITORY_VISIBILITY_UNVERIFIED")
    responses[""] = {"full_name": "another/repo", "visibility": "private", "private": True}
    run("REPOSITORY_UNVERIFIED")


@pytest.mark.parametrize(
    ("endpoint", "response", "reason"),
    [
        ("/environments/demo", 404, "ENVIRONMENT_HTTP_404"),
        ("/environments/demo/secrets", 403, "ENVIRONMENT_SECRETS_HTTP_403"),
        (
            "/environments/demo/variables",
            {"variables": []},
            "ENVIRONMENT_VARIABLES_INVALID_RESPONSE",
        ),
        ("", FileNotFoundError(SECRET_MARKER), "REPOSITORY_GH_UNAVAILABLE"),
        ("/actions/runners", 500, "RUNNERS_GH_API_FAILED"),
        ("/actions/runners", SECRET_MARKER.encode(), "RUNNERS_INVALID_JSON"),
        ("/actions/runners", {"total_count": 1, "runners": []}, "RUNNERS_INCOMPLETE_LIST"),
    ],
)
def test_demo_infrastructure_unverified_api(demo_infrastructure, endpoint, response, reason):
    responses, run = demo_infrastructure
    responses[endpoint] = response
    run(reason)


def test_demo_infrastructure_requires_environment_keys_only(demo_infrastructure):
    responses, run = demo_infrastructure
    expected = {"variables": ["QTS_DEMO_ACCOUNT_ID"], "secrets": ["DEMO_POSTGRES_PASSWORD"]}
    for collection, missing in expected.items():
        for item in responses[f"/environments/demo/{collection}"][collection]:
            if item["name"] in missing:
                item["name"] = SECRET_MARKER
    report = run("ENVIRONMENT_VARIABLES_MISSING", "ENVIRONMENT_SECRETS_MISSING")
    assert report["missing"] == expected


@pytest.mark.parametrize("managed", [True, False])
def test_demo_infrastructure_accepts_only_complete_strategy_inputs(demo_infrastructure, managed):
    responses, run = demo_infrastructure
    manager = {"QTS_DEMO_STRATEGY_MANAGER"}
    legacy = {
        "QTS_DEMO_DEPLOYMENT_ID",
        "QTS_DEMO_STRATEGY_MODULE",
        "QTS_DEMO_STRATEGY_WARMUP_EVENTS",
    }
    page = responses["/environments/demo/variables"]
    excluded = legacy if managed else manager
    variables = [item for item in page["variables"] if item["name"] not in excluded]
    page.update(_demo_page("variables", *variables))
    assert run()["missing"]["variables"] == []
    absent = "QTS_DEMO_STRATEGY_MANAGER" if managed else "QTS_DEMO_DEPLOYMENT_ID"
    page.update(_demo_page("variables", *(item for item in variables if item["name"] != absent)))
    run("ENVIRONMENT_VARIABLES_MISSING")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"name": "production"}, "DEMO_ENVIRONMENT_UNVERIFIED"),
        (
            {"deployment_branch_policy": {"protected_branches": True}},
            "CUSTOM_BRANCH_POLICIES_REQUIRED",
        ),
        ({"protection_rules": []}, "REQUIRED_REVIEWERS_UNVERIFIED"),
        ({"protection_rules": None}, "PROTECTION_RULES_INVALID"),
    ],
)
def test_demo_infrastructure_rejects_weak_environment(demo_infrastructure, change, reason):
    responses, run = demo_infrastructure
    responses["/environments/demo"].update(change)
    run(reason)


def test_demo_infrastructure_self_review_and_empty_reviewer_are_not_approval(demo_infrastructure):
    responses, run = demo_infrastructure
    rule = responses["/environments/demo"]["protection_rules"][0]
    rule.update(reviewers=[], prevent_self_review="true")
    run("REQUIRED_REVIEWERS_UNVERIFIED", "PREVENT_SELF_REVIEW_REQUIRED")
    rule.update(reviewers=[{"type": "User", "reviewer": {}}])
    del rule["prevent_self_review"]
    run("REQUIRED_REVIEWERS_UNVERIFIED", "PREVENT_SELF_REVIEW_REQUIRED")


@pytest.mark.parametrize(
    "policies",
    [
        [],
        [{"name": "main"}],
        [{"name": "main", "type": "tag"}],
        [{"name": "main*", "type": "branch"}],
        [{"name": "main", "type": "branch"}, {"name": "main", "type": "tag"}],
    ],
)
def test_demo_infrastructure_only_exact_main_branch(demo_infrastructure, policies):
    responses, run = demo_infrastructure
    responses["/environments/demo/deployment-branch-policies"] = _demo_page(
        "branch_policies", *policies
    )
    run("MAIN_BRANCH_ONLY_REQUIRED")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"status": "offline"}, "RUNNERS_NO_ONLINE_DEMO_RUNNER"),
        ({"status": None}, "RUNNERS_STATUS_UNKNOWN"),
        ({"os": "windows"}, "RUNNERS_PLATFORM_UNVERIFIED"),
        ({"labels": [{"name": "qts-demo"}]}, "RUNNERS_NO_ONLINE_DEMO_RUNNER"),
        ({"labels": None}, "RUNNERS_INVALID_NAMES"),
    ],
)
def test_demo_infrastructure_runner_must_qualify(demo_infrastructure, change, reason):
    responses, run = demo_infrastructure
    responses["/actions/runners"]["runners"][0].update(change)
    run(reason)


def test_demo_infrastructure_incompatible_runner_can_also_pick_up_job(demo_infrastructure):
    responses, run = demo_infrastructure
    runner = responses["/actions/runners"]["runners"][0]
    arm_labels = [{"name": name} for name in ("self-hosted", "linux", "arm64", "qts-demo")]
    responses["/actions/runners"] = _demo_page("runners", runner, runner | {"labels": arm_labels})
    run("RUNNERS_PLATFORM_UNVERIFIED")

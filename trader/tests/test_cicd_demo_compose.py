"""Demo Compose overlay contract (C4).

The overlay must reference an immutable digest, must never rebuild on the
target host, must hard-code ``BINANCE_ENV=demo`` and must keep its project,
ports and volumes separate from the shared local stack.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
OVERLAY = ROOT / "deploy" / "compose.demo.yml"
ENV_EXAMPLE = ROOT / "deploy" / "demo.env.example"
PROJECT = "qts_demo_contract_test"
SECRET_KEYS = (
    "POSTGRES_PASSWORD",
    "QTS_ALERT_SIGNING_SECRET",
    "QTS_PASSWORD_HASH",
)


def _overlay_text() -> str:
    return OVERLAY.read_text(encoding="utf-8")


def test_overlay_hardcodes_demo_and_immutable_image():
    text = _overlay_text()
    assert "BINANCE_ENV: demo" in text
    assert "BINANCE_ENV: ${" not in text
    assert "QTS_RELEASE_IMAGE:?" in text
    assert "build: !reset null" in text
    assert ":latest" not in text
    assert "name: ${QTS_COMPOSE_PROJECT:?" in text


def test_env_example_contains_no_real_secret_values():
    values = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip()
    for key in SECRET_KEYS:
        assert "REPLACE_WITH" in values[key], key
    assert values["BINANCE_ENV"] == "demo"
    assert "REPLACE_WITH" in values["QTS_RELEASE_IMAGE"]
    assert values["QTS_DR_REQUIRED"] == "1"
    assert values["QTS_SCHEMA_VERSION"] == "3"
    assert values["QTS_EXTERNAL_ALERT_WEBHOOK_URL"].startswith("https://")
    assert values["QTS_EXTERNAL_ALERT_HEARTBEAT_URL"].startswith("https://")


def _service_blocks() -> dict[str, list[str]]:
    """Split the overlay's ``services:`` section into per-service line blocks."""
    text = _overlay_text()
    services = text.split("\nservices:\n", 1)[1]
    blocks: dict[str, list[str]] = {}
    current: str | None = None
    for line in services.splitlines():
        header = re.match(r"^  ([a-z0-9-]+):\s*$", line)
        if header:
            current = header.group(1)
            blocks[current] = []
        elif current is not None:
            blocks[current].append(line)
    return blocks


def test_every_service_inheriting_the_demo_anchor_resets_build_literally():
    """A ``!reset`` that arrives only through ``<<:`` is ignored by Compose v2.

    The GitHub runner ships Compose 2.38.2. There, ``build: !reset null``
    declared solely in the ``x-demo-app`` anchor leaves the base ``build:``
    block in the merged config, so the target host could rebuild the release
    image. Each anchored service must therefore declare the reset itself.
    """
    blocks = _service_blocks()
    anchored = {
        name
        for name, body in blocks.items()
        if any(line.strip() == "<<: *demo-app" for line in body)
    }
    assert anchored == {"control", "execution", "research", "history", "backup"}
    for name in sorted(anchored):
        assert any(line.strip() == "build: !reset null" for line in blocks[name]), (
            f"{name} inherits '<<: *demo-app' but never declares 'build: !reset null' literally; "
            "Compose v2 ignores a reset inherited through the merge key, leaving the base build "
            "block in place"
        )


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not installed")
def test_merged_config_is_isolated_and_never_builds():
    config = _demo_config()
    assert config["name"] == PROJECT
    services = config["services"]
    execution = services["execution"]
    assert execution["environment"]["BINANCE_ENV"] == "demo"
    for name, service in services.items():
        assert "build" not in service, name
        assert service.get("image"), name
        assert "@sha256:" in service["image"], name
    control_env = services["control"]["environment"]
    execution_env = services["execution"]["environment"]
    web = services["web"]
    assert web["image"] != services["control"]["image"]
    assert web["user"] == "101:101" and web["read_only"] is True
    assert not web.get("secrets") and not web.get("volumes")
    assert web["ports"][0]["host_ip"] == "127.0.0.1"
    assert web["ports"][0]["published"] == "18091"
    assert web["labels"] == services["control"]["labels"]
    assert services["alert-sink"]["image"] == services["control"]["image"]
    assert not any(mount["type"] == "bind" for mount in services["alert-sink"]["volumes"])
    assert execution_env["QTS_DEPLOYMENT_ROLE"] == "DEMO"
    assert (
        control_env["QTS_DEMO_STRATEGY_MANAGER"]
        == execution_env["QTS_DEMO_STRATEGY_MANAGER"]
        == "1"
    )
    assert execution_env["QTS_SYMBOLS"] == "BTCUSDT"
    assert execution_env["QTS_INSTRUMENTS"] == '{"BTCUSDT":["BTC","USDT"]}'
    assert execution_env["QTS_STRATEGY_MODULE"] == ""
    assert execution_env["QTS_DEPLOYMENT_ID"] == ""
    assert execution_env["QTS_STRATEGY_CONFIG"] == "{}"
    assert execution_env["QTS_STRATEGY_WARMUP_EVENTS"] == "0"
    assert execution_env["QTS_RECONCILE_INTERVAL_SECONDS"] == "20"
    assert "index.html" in " ".join(web["healthcheck"]["test"])
    assert control_env["QTS_ORIGIN"] == "http://127.0.0.1:18091"
    assert control_env["BINANCE_ENV"] == "demo"
    assert control_env["QTS_ACCOUNT_ID"] == execution_env["QTS_ACCOUNT_ID"] == "binance_spot_demo"
    for env in (control_env, execution_env):
        assert env["QTS_ALERT_WEBHOOK_URL"] == "https://alerts.example.com/qts"
        assert env["QTS_ALERT_HEARTBEAT_URL"] == "https://alerts.example.com/qts/heartbeat"
        assert "alert-sink" not in env["QTS_ALERT_WEBHOOK_URL"]
        assert "alert-sink" not in env["QTS_ALERT_HEARTBEAT_URL"]
    assert services["control"]["ports"][0]["published"] == "18090"
    assert services["postgres"]["ports"][0]["published"] == "65432"
    assert services["alert-sink"]["ports"][0]["published"] == "18095"
    for volume in config["volumes"].values():
        assert volume["name"].startswith(f"{PROJECT}_")
    labels = services["control"]["labels"]
    assert labels["com.qts.environment"] == "demo"
    assert labels["com.qts.release.id"] == "REPLACE_WITH_RELEASE_ID"

    settings = {
        "QTS_DEMO_STRATEGY_MANAGER": "0",
        "QTS_SYMBOLS": "BTCUSDT,ETHUSDT",
        "QTS_INSTRUMENTS": '{"BTCUSDT":["BTC","USDT"],"ETHUSDT":["ETH","USDT"]}',
        "QTS_STRATEGY_MODULE": "trader.strategies.ema_cross_btc",
        "QTS_STRATEGY_WARMUP_EVENTS": "100",
        "QTS_STRATEGY_CONFIG": '{"order_size":"0.0001"}',
        "QTS_DEPLOYMENT_ID": "demo-review",
    }
    legacy = _demo_config(**settings)["services"]
    assert legacy["control"]["environment"]["QTS_DEMO_STRATEGY_MANAGER"] == "0"
    for key, value in settings.items():
        assert legacy["execution"]["environment"][key] == value, key


def _demo_config(**settings):
    env = dict(os.environ)
    env["QTS_COMPOSE_PROJECT"] = PROJECT
    env.update(settings)
    # The release values come from the checked-in non-secret example file.
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            "compose.yml",
            "-f",
            "deploy/compose.demo.yml",
            "--env-file",
            "deploy/demo.env.example",
            "-p",
            PROJECT,
            "config",
            "--format",
            "json",
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_first_install_is_empty_only_and_seeds_before_publishing(monkeypatch):
    from scripts import demo_install

    calls = []
    project = "qts_demo"
    monkeypatch.setattr(demo_install, "docker", lambda *args: calls.append(args) or "")
    monkeypatch.setattr(demo_install, "verify_stack", lambda env: calls.append(("verified",)))
    monkeypatch.setattr(demo_install, "account", lambda mode: calls.append((mode,)))
    demo_install.install({"QTS_COMPOSE_PROJECT": project, "QTS_DEPLOY_MODE": "bootstrap"})
    assert calls.index(("seed",)) < calls.index(("verified",))
    starts = [args for args in calls if "up" in args]
    assert len(starts) == 2
    assert starts[0][-1] == "postgres"
    assert set(starts[1][-3:]) == {"alert-sink", "control", "web"}
    assert calls.index(starts[0]) < calls.index(("seed",)) < calls.index(starts[1])
    for args in starts:
        assert "--no-build" in args and "--no-deps" in args and "--wait" in args
    assert not {"execution", "backup", "down", "prune"}.intersection(
        arg for args in calls for arg in args
    )


@pytest.mark.parametrize("resource", ["ps", "volume", "network"])
def test_first_install_refuses_stopped_stack_or_orphaned_state(monkeypatch, resource):
    from scripts import demo_install

    def docker(*args):
        assert "up" not in args and "run" not in args
        if args[0] == "ps":
            assert "-a" in args
        return "qts_demo_old" if args[0] == resource else ""

    monkeypatch.setattr(demo_install, "docker", docker)
    with pytest.raises(demo_install.Refused, match="PROJECT_NOT_EMPTY"):
        demo_install.install({"QTS_COMPOSE_PROJECT": "qts_demo", "QTS_DEPLOY_MODE": "bootstrap"})


def test_activation_never_seeds_or_starts_on_a_failed_verification(monkeypatch):
    from scripts import demo_install

    def verify(env):
        raise demo_install.Refused("FOREIGN_STACK")

    calls = []
    monkeypatch.setattr(demo_install, "verify_stack", verify)
    monkeypatch.setattr(demo_install, "docker", lambda *args: calls.append(args) or "")
    with pytest.raises(demo_install.Refused, match="FOREIGN_STACK"):
        demo_install.install({"QTS_COMPOSE_PROJECT": "qts_demo", "QTS_DEPLOY_MODE": "activate"})
    assert all("up" not in args and "seed" not in args for args in calls)


def test_bootstrap_status_is_exact_not_an_arbitrary_503():
    from scripts import demo_install

    identity = {
        "release_id": "release",
        "commit": "a" * 40,
        "image_digest": "sha256:" + "b" * 64,
        "environment": "demo",
    }
    reasons = ["ACCOUNT_NOT_RECONCILED", "EXECUTION_INSTANCE_UNAVAILABLE", "NEW_RISK_BLOCKED"]
    body = {
        "ready": False,
        "account_id": "binance_spot_demo",
        "db_available": True,
        "instance_owner": "",
        "lease_token": "",
        "reasons": reasons,
        "release": identity,
    }
    trading = {"content_type": "application/json", "status": 503, "body": body}
    assert demo_install.blocked(trading, identity, "activate")
    assert not demo_install.blocked(trading, identity, "bootstrap")
    no_dr = body | {"reasons": [*reasons, "DR_EVIDENCE_MISSING"]}
    assert demo_install.blocked(trading | {"body": no_dr}, identity, "bootstrap")
    for change in (
        no_dr,
        {"ready": True},
        {"instance_owner": "owner"},
        {"db_available": False},
        {"account_id": "other"},
        {"release": {}},
        {"reasons": reasons[:-1]},
        {"reasons": [*reasons, "UNKNOWN_COMMAND_PENDING"]},
    ):
        assert not demo_install.blocked(trading | {"body": body | change}, identity, "activate")


def test_public_approval_is_bound_to_owner_release_mode_and_main():
    from scripts import apply_demo_pull as pull

    owner = {"id": 42, "login": "owner", "type": "User"}
    repo = {
        "full_name": "owner/repo",
        "visibility": "public",
        "owner": owner,
        "default_branch": "main",
        "private": False,
    }
    environment = {
        "id": 123,
        "name": "demo",
        "deployment_branch_policy": {"custom_branch_policies": True, "protected_branches": False},
        "protection_rules": [
            {
                "type": "required_reviewers",
                "prevent_self_review": False,
                "reviewers": [{"type": "User", "reviewer": owner}],
            }
        ],
    }
    commit = "a" * 40
    digest = "d" * 64
    run = {
        "id": 789,
        "path": ".github/workflows/deploy-demo.yml",
        "event": "workflow_dispatch",
        "status": "completed",
        "conclusion": "success",
        "head_sha": commit,
        "head_branch": "main",
        "actor": owner,
        "repository": repo,
        "head_repository": repo,
        "run_attempt": 1,
    }
    job = {
        "name": f"Demo pull bootstrap {digest}",
        "run_id": 789,
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "success",
        "completed_at": "2026-01-01T00:00:00Z",
    }
    approval = {"state": "approved", "user": owner, "environments": [{"name": "demo", "id": 123}]}
    args = dict(
        repository="owner/repo",
        run_id=789,
        mode="bootstrap",
        commit=commit,
        manifest_sha=digest,
        now=1767225601,
        repo=repo,
        environment=environment,
        policies=[{"name": "main", "type": "branch"}],
        run=run,
        jobs=[job],
        reviews=[approval],
    )
    pull.check_approval(**args)
    for bad in (
        {"mode": "activate"},
        {"commit": "c" * 40},
        {"manifest_sha": "e" * 64},
        {"now": 1767229600},
        {"now": 1767225599},
        {"jobs": []},
        {"jobs": [job | {"conclusion": "skipped"}]},
        {"run": run | {"run_attempt": 2}},
        {"run": run | {"head_branch": "feature"}},
        {"run": run | {"event": "push"}},
        {"run": run | {"actor": {"login": "owner", "id": 99}}},
        {"reviews": []},
        {"reviews": [approval | {"state": "rejected"}]},
        {"reviews": [approval | {"user": {"id": 12}}]},
        {"reviews": [approval | {"environments": []}]},
        {"policies": [{"name": "main", "type": "tag"}]},
        {"environment": environment | {"id": 124}},
    ):
        with pytest.raises(pull.Refused):
            pull.check_approval(**(args | bad))


def test_personal_approval_expiring_during_pull_cannot_start_postgres(monkeypatch):
    from scripts import demo_install

    calls = []
    monkeypatch.setattr(demo_install, "docker", lambda *args: calls.append(args) or "")
    monkeypatch.setattr(demo_install.time, "time", lambda: 101)
    with pytest.raises(demo_install.Refused, match="APPROVAL_EXPIRED"):
        demo_install.install(
            {"QTS_COMPOSE_PROJECT": "qts_demo", "QTS_DEPLOY_MODE": "bootstrap"}, deadline=100
        )
    assert any("pull" in args for args in calls)
    assert not any("up" in args for args in calls)


def test_personal_workflow_keeps_public_repo_off_self_hosted_runners():
    import yaml

    workflows = ROOT / ".github/workflows"
    deploy = yaml.safe_load((workflows / "deploy-demo.yml").read_text(encoding="utf-8"))
    jobs = deploy["jobs"]
    assert deploy[True]["workflow_dispatch"]["inputs"]["deploy_mode"]["default"] == "bootstrap"
    assert jobs["personal-release"]["runs-on"] == "ubuntu-latest"
    assert "github.actor == github.repository_owner" in jobs["personal-release"]["if"]
    assert "github.ref == 'refs/heads/main'" in jobs["personal-release"]["if"]
    assert "sha256sum" in jobs["personal-release"]["steps"][-1]["run"]
    assert jobs["approve-pull"]["runs-on"] == "ubuntu-latest"
    assert jobs["approve-pull"]["environment"] == "demo"
    assert jobs["approve-pull"]["needs"] == ["personal-release"]
    assert "needs.personal-release.outputs.manifest_sha" in jobs["approve-pull"]["name"]
    assert "!inputs.dry_run && inputs.confirm_deploy" in jobs["approve-pull"]["if"]
    evidence = yaml.safe_load((workflows / "demo-evidence.yml").read_text(encoding="utf-8"))
    for job in (jobs["deploy"], evidence["jobs"]["collect"]):
        assert "github.event.repository.private" in job["if"]
        assert "github.ref == 'refs/heads/main'" in job["if"]
    commands = [step.get("run", "") for step in jobs["deploy"]["steps"]]
    assert sum("--expected-ui-digest" in text for text in commands) == 2
    settings = [
        step["env"] for step in jobs["deploy"]["steps"] if "QTS_SYMBOLS" in step.get("env", {})
    ]
    assert settings
    assert all(
        env["QTS_DEMO_STRATEGY_MANAGER"]
        == "${{ inputs.deploy_mode != 'bootstrap' && vars.QTS_DEMO_STRATEGY_MANAGER || '0' }}"
        for env in settings
    )


def test_personal_pull_checks_only_the_current_main_commit_ref(monkeypatch):
    from scripts import apply_demo_pull as pull

    commit = "a" * 40
    reference = {"ref": "refs/heads/main", "object": {"type": "commit", "sha": commit}}

    def api(repository, path):
        assert repository == "owner/repo"
        assert path == "/git/ref/heads/main"
        return reference

    monkeypatch.setattr(pull, "_api", api)
    assert pull._current_main("owner/repo") == commit
    for invalid in (
        {"ref": "refs/tags/main"},
        {"object": {"type": "tag", "sha": commit}},
        {"object": {"type": "commit", "sha": commit[:7]}},
        {"object": {}},
    ):
        with monkeypatch.context() as patch:
            patch.setattr(pull, "_api", lambda *_, invalid=invalid: reference | invalid)
            with pytest.raises(pull.Refused, match="CLEAN_CURRENT_MAIN_REQUIRED"):
                pull._current_main("owner/repo")

    def local_git(command, **kwargs):
        if command == ["git", "rev-parse", "HEAD"]:
            return "b" * 40
        assert command == ["git", "status", "--porcelain"]
        return b""

    monkeypatch.setattr(pull.subprocess, "check_output", local_git)
    with pytest.raises(pull.Refused, match="CLEAN_CURRENT_MAIN_REQUIRED"):
        pull.verify("owner/repo", 42, "bootstrap", b"{}")

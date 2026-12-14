"""Contract tests for the cross-platform CI check entry point.

The runner must never turn a failed check, an unavailable platform, a timeout,
or missing evidence into a green result.  The tests use a fake checker only to
control exit codes; the real checker semantics stay in the existing scripts.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CI_GATE = ROOT / ".github" / "workflows" / "ci-gate.yml"
MANIFEST_PATH = ROOT / "ci" / "test_manifest.json"
sys.path.insert(0, str(ROOT))

from scripts import run_ci_checks  # noqa: E402


def _job_block(text: str, job: str) -> str:
    match = re.search(rf"^  {re.escape(job)}:\s*$", text, re.MULTILINE)
    assert match is not None, job
    rest = text[match.end() :]
    following = re.search(r"^  [A-Za-z0-9_-]+:\s*$", rest, re.MULTILINE)
    return rest[: following.start()] if following else rest


def test_scopes_cover_the_existing_ci_groups_without_new_selection_logic():
    assert run_ci_checks.SCOPES["p0"]["group"] == "p0"
    assert run_ci_checks.SCOPES["offline"]["group"] == "p0,offline"
    assert run_ci_checks.SCOPES["loopback"]["network"] == "loopback"
    assert run_ci_checks.SCOPES["postgres"]["network"] == "loopback"
    assert run_ci_checks.SCOPES["research-ai"]["subset"] == "research_ai"
    assert run_ci_checks.SCOPES["control"]["subset"] == "control"
    assert run_ci_checks.SCOPES["control"]["network"] == "offline"
    assert run_ci_checks.SCOPES["control"]["junit"] == "reports/junit-control.xml"
    assert run_ci_checks.SCOPES["windows-guard"]["platforms"] == ("windows",)
    assert run_ci_checks.SCOPES["linux-docker"]["platforms"] == ("linux",)


def test_control_manifest_job_and_subset_are_required_and_complete():
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert manifest["ci_jobs"]["control-gate"] == {"subset": "control", "required": True}
    assert set(manifest["ci_subsets"]["control"]) == {
        "test_binance_degraded_cascade.py",
        "test_hard_properties.py",
        "test_trading_api.py",
        "test_trading_service.py",
    }
    classified = {name for entries in manifest["groups"].values() for name in entries}
    for name in manifest["ci_subsets"]["control"]:
        assert name in classified
        assert (ROOT / "trader" / "tests" / name).is_file()


def test_control_gate_runs_the_complete_audited_subset():
    block = _job_block(CI_GATE.read_text(encoding="utf-8"), "control-gate")
    assert "name: Control Gate" in block
    assert "QTS_TEST_SUBSET: control" in block
    assert "QTS_TEST_GROUP: p0" not in block
    assert "python scripts/run_ci_checks.py --scope control --reports-dir reports" in block
    assert "trader/tests/test_" not in block
    assert re.search(r"(?<!\S)-k(?!\S)", block) is None
    assert "needs: [manifest-gate]" in block


def test_ci_required_depends_on_control_gate():
    block = _job_block(CI_GATE.read_text(encoding="utf-8"), "ci-required")
    assert re.search(r"^\s*-\s*control-gate\s*$", block, re.MULTILINE)


def test_reports_dir_must_stay_inside_the_workspace():
    with pytest.raises(ValueError):
        run_ci_checks._resolve_workspace(Path("..") / "outside-reports")


def test_unsupported_platform_checks_are_required_failures():
    record = {
        "checks": [{"argv": ["require-platform:linux"], "exit_code": 2}],
        "evidence": {},
    }
    path = (
        ROOT
        / "artifacts"
        / "cicd"
        / "cross-platform-20261118"
        / "reports"
        / "platform-contract.json"
    )
    assert run_ci_checks._finalize(record, path) == 1
    assert json.loads(path.read_text(encoding="utf-8"))["ok"] is False


def test_check_record_is_fail_closed_on_nonzero_exit(tmp_path):
    record = {
        "checks": [{"argv": ["fake", "check"], "exit_code": 1, "stderr": "boom"}],
        "evidence": {},
    }
    path = tmp_path / "record.json"
    assert run_ci_checks._finalize(record, path) == 1
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["ok"] is False
    assert any("CHECK_FAILED" in item for item in saved["failures"])


def test_missing_evidence_is_a_failure_even_when_checks_exit_zero(tmp_path):
    record = {
        "checks": [{"argv": ["fake", "check"], "exit_code": 0}],
        "evidence": {"reports/junit-offline.xml": {"present": False, "required": True}},
    }
    path = tmp_path / "record.json"
    assert run_ci_checks._finalize(record, path) == 1
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert any("EVIDENCE_MISSING" in item for item in saved["failures"])


def test_timeout_is_recorded_with_exit_code_124(monkeypatch):
    def raise_timeout(*args, **kwargs):
        raise __import__("subprocess").TimeoutExpired(["fake"], 0.1, output="partial")

    monkeypatch.setattr(run_ci_checks.subprocess, "run", raise_timeout)
    record: dict[str, object] = {"checks": []}
    run_ci_checks._run(
        ["fake", "check"],
        env={},
        cwd=ROOT,
        timeout=0.1,
        record=record,
    )
    check = record["checks"][0]
    assert check["exit_code"] == 124
    assert check["timed_out"] is True


@pytest.mark.parametrize(
    ("stdout", "stderr"),
    [("partial", None), (None, "partial"), (None, None), (b"bytes", b"output")],
)
def test_timeout_preserves_text_or_empty_output(monkeypatch, stdout, stderr):
    def raise_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(["fake"], 0.1, output=stdout, stderr=stderr)

    monkeypatch.setattr(run_ci_checks.subprocess, "run", raise_timeout)
    record: dict[str, object] = {"checks": []}
    run_ci_checks._run(["fake"], env={}, cwd=ROOT, timeout=0.1, record=record)
    check = record["checks"][0]
    expected_stdout = "bytes" if isinstance(stdout, bytes) else stdout or ""
    expected_stderr = "output" if isinstance(stderr, bytes) else stderr or ""
    assert check["stdout"] == expected_stdout
    assert check["stderr"] == expected_stderr + "\nCI_CHECK_TIMEOUT: 0.1s"


def test_unsupported_platform_is_not_a_success(monkeypatch):
    monkeypatch.setattr(run_ci_checks, "_platform", lambda: "windows")
    reports = ROOT / "artifacts/cicd/cross-platform-20261118/reports/platform-contract"
    code = run_ci_checks.main(["--scope", "linux-docker", "--reports-dir", str(reports)])
    assert code == 1
    record = json.loads((reports / "run-ci-checks-linux-docker.json").read_text(encoding="utf-8"))
    assert record["platform"] == "windows"
    assert record["ok"] is False
    assert record["checks"][0]["exit_code"] == 2
    assert "CI_CHECK_PLATFORM_UNSUPPORTED" in record["checks"][0]["stderr"]


def test_unsupported_platform_checks_are_required_failures():
    record = {
        "checks": [{"argv": ["require-platform:linux"], "exit_code": 2}],
        "evidence": {},
    }
    path = ROOT / "artifacts/cicd/cross-platform-20261118/reports/platform-contract-record.json"
    assert run_ci_checks._finalize(record, path) == 1
    assert json.loads(path.read_text(encoding="utf-8"))["ok"] is False


def test_manifest_scope_runs_the_real_checker():
    reports = ROOT / "artifacts/cicd/cross-platform-20261118/reports/contract-manifest"
    code = run_ci_checks.main(
        ["--scope", "manifest", "--reports-dir", str(reports), "--python", sys.executable]
    )
    assert code == 0
    record = json.loads((reports / "run-ci-checks-manifest.json").read_text(encoding="utf-8"))
    assert record["ok"] is True
    assert record["checks"][0]["exit_code"] == 0
    assert record["source"]["head"]


def test_required_junit_evidence_is_declared_for_all_test_scopes():
    for scope in (
        "p0",
        "offline",
        "loopback",
        "postgres",
        "research-ai",
        "control",
        "windows-guard",
    ):
        assert run_ci_checks.SCOPES[scope]["junit"].endswith(".xml")
        assert "junit" in run_ci_checks.SCOPES[scope]["checks"]
    assert "coverage" in run_ci_checks.SCOPES["offline"]["checks"]


def test_offline_pytest_generates_every_required_coverage_artifact():
    source = (ROOT / "scripts/run_ci_checks.py").read_text(encoding="utf-8")
    assert "--cov-report=xml:{scope['coverage']}" in source
    assert "--cov-report=json:{reports_dir / 'coverage.json'}" in source


def test_unsupported_platform_scope_has_no_silent_success():
    for scope, spec in run_ci_checks.SCOPES.items():
        assert spec["platforms"], scope
        assert spec["checks"], scope


def test_default_python_executable_is_resolved():
    assert run_ci_checks._resolve_executable("python") == "python"
    assert run_ci_checks._resolve_executable(str(Path(sys.executable))) == str(Path(sys.executable))
    with pytest.raises(ValueError):
        run_ci_checks._resolve_executable("../outside/python")


@pytest.mark.parametrize("scope", ["p0", "offline", "loopback", "postgres"])
def test_general_scopes_are_allowed_on_both_development_platforms(scope):
    assert set(run_ci_checks.SCOPES[scope]["platforms"]) == {"linux", "windows"}

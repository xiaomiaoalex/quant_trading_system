"""Contract tests for the PR preview browser smoke entry point."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts import preview_browser_smoke as smoke  # noqa: E402


def test_required_browser_checks_cover_login_and_read_only_state():
    assert smoke.REQUIRED_CHECKS == (
        "unauthenticated_deep_link_rejected",
        "wrong_password_rejected",
        "login_succeeded",
        "identity_visible",
        "protected_readonly_accessible",
        "blocked_state_visible",
    )


def test_non_loopback_origin_fails_closed(tmp_path):
    password = tmp_path / "password.txt"
    password.write_text("synthetic-password", encoding="utf-8")
    evidence = tmp_path / "browser.json"
    code = smoke.main(
        [
            "--origin",
            "https://example.com",
            "--password-file",
            str(password),
            "--evidence",
            str(evidence),
        ]
    )
    assert code == 1
    report = json.loads(evidence.read_text(encoding="utf-8"))
    assert report["ok"] is False
    assert "ORIGIN_NOT_LOOPBACK" in report["problems"]
    assert "synthetic-password" not in evidence.read_text(encoding="utf-8")


def test_missing_browser_runtime_fails_closed_without_fake_success(tmp_path, monkeypatch):
    monkeypatch.setattr(
        smoke,
        "browser_available",
        lambda: (False, "PLAYWRIGHT_UNAVAILABLE: synthetic test"),
    )
    password = tmp_path / "password.txt"
    password.write_text("synthetic-password", encoding="utf-8")
    evidence = tmp_path / "browser.json"
    code = smoke.main(
        [
            "--origin",
            "http://127.0.0.1:18080",
            "--password-file",
            str(password),
            "--evidence",
            str(evidence),
        ]
    )
    assert code == 1
    report = json.loads(evidence.read_text(encoding="utf-8"))
    assert report["ok"] is False
    assert any("PLAYWRIGHT_UNAVAILABLE" in item for item in report["problems"])
    assert report["checks"] == {}


def test_safe_origin_accepts_only_loopback_http():
    assert smoke._safe_origin("http://127.0.0.1:18080") == "http://127.0.0.1:18080"
    assert smoke._safe_origin("http://localhost:18080") == "http://localhost:18080"
    assert smoke._safe_origin("http://user:pass@127.0.0.1:18080") is None
    assert smoke._safe_origin("http://127.0.0.1:18080/path") is None
    assert smoke._safe_origin("http://0.0.0.0:18080") is None
    assert smoke._safe_origin("https://127.0.0.1:18080") is None


def _frontend(relative: str) -> str:
    return (ROOT / "Frontend" / relative).read_text(encoding="utf-8")


def _route_constants(source: str, name: str) -> set[str]:
    match = re.search(name + r"\s*=\s*\[(.*?)\]\s*as const", source, re.DOTALL)
    assert match is not None, f"missing {name} in routeMigration.ts"
    return set(re.findall(r"'([^']+)'", match.group(1)))


def _parse_legacy_rule(source: str, path: str) -> tuple[str, list[str], bool]:
    match = re.search(
        r"\{\s*from:\s*'" + re.escape(path) + r"',(.*?)\n  \},",
        source,
        re.DOTALL,
    )
    assert match is not None, f"missing legacy route rule for {path}"
    block = match.group(1)
    to_match = re.search(r"to:\s*'([^']+)'", block)
    query_match = re.search(r"preserveQuery:\s*\[([^\]]*)\]", block)
    hash_match = re.search(r"keepHash:\s*(true|false)", block)
    assert to_match is not None and query_match is not None and hash_match is not None
    preserve = re.findall(r"'([^']+)'", query_match.group(1))
    return to_match.group(1), preserve, hash_match.group(1) == "true"


def test_default_browser_paths_match_the_current_frontend_routes():
    """The smoke defaults must use the real migration contract, not old page paths.

    Runtime counterexamples for query/hash preservation live in
    Frontend/tests/components/routeMigration.independent.test.tsx; this test
    binds the Python smoke defaults to the same rule table and constants.
    """
    app = _frontend("src/App.tsx")
    rules = _frontend("src/routes/routeMigration.ts")

    # App renders the explicit migration table instead of re-declaring retired paths.
    assert "LEGACY_ROUTE_RULES.map" in app
    assert "<LegacyRedirect rule={rule} />" in app
    for path in _route_constants(rules, "CANONICAL_ROUTES"):
        assert f'path="{path}"' in app

    # Real rule contract for the paths formerly used as smoke defaults.
    assert _parse_legacy_rule(rules, "/research/data") == (
        "/data",
        ["dataset_id", "run_id", "job_id"],
        True,
    )
    assert _parse_legacy_rule(rules, "/monitor") == ("/overview", [], True)

    # Every legacy target stays inside the six domains or retained details.
    allowed = _route_constants(rules, "CANONICAL_ROUTES") | _route_constants(
        rules, "RETAINED_DETAIL_ROUTES"
    )
    for path in re.findall(r"from:\s*'([^']+)'", rules):
        assert _parse_legacy_rule(rules, path)[0] in allowed

    smoke_source = (ROOT / "scripts" / "preview_browser_smoke.py").read_text(encoding="utf-8")
    assert 'parser.add_argument("--deep-link", default="/data")' in smoke_source
    assert 'parser.add_argument("--profile-path", default="/overview")' in smoke_source
    assert 'parser.add_argument("--readonly-path", default="/health/trading")' in smoke_source
    assert 'parser.add_argument("--trading-path", default="/health/trading")' in smoke_source
    assert 'default="/research/data"' not in smoke_source
    assert 'default="/monitor"' not in smoke_source
    assert smoke.PROTECTED_READONLY_STATUSES == frozenset({200, 503})


def test_browser_smoke_waits_for_async_authentication_state():
    source = (ROOT / "scripts" / "preview_browser_smoke.py").read_text(encoding="utf-8")
    assert 'password_input = page.get_by_label("Password")' in source
    assert 'sign_in = page.get_by_role("button", name="Sign in")' in source
    assert "password_input.is_visible() and sign_in.is_visible()" in source
    assert 'sign_out = page.get_by_role("button", name=f"Sign out ({username})")' in source
    assert source.count("sign_out.wait_for(timeout=30_000)") == 2

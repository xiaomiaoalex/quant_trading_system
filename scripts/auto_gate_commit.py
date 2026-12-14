#!/usr/bin/env python3
"""Automated final gate for a foundation phase.

The gate replaces manual evidence review by the parent agent. It refuses to commit
unless the test report, review report, issue ledger and git state all pass. It never
pushes, merges or deploys.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def run(args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, check=check)


_ROOT_ARG: str | None = None


def repo_root(root: str | None = None) -> Path:
    if root:
        return Path(root).resolve()
    result = run(["git", "rev-parse", "--show-toplevel"], check=False)
    if result.returncode != 0:
        raise RuntimeError("git rev-parse --show-toplevel failed")
    return Path(result.stdout.strip())


def emit(
    node: str, status: str, phase: int, duration_ms: int, reason: str = "", root: str | None = None
) -> None:
    root = root or _ROOT_ARG
    script = repo_root(root) / "scripts" / "workflow_metrics.py"
    cmd = [
        sys.executable,
        str(script),
        "event",
        "--node",
        node,
        "--status",
        status,
        "--phase",
        str(phase),
        "--duration-ms",
        str(duration_ms),
        "--role",
        "parent-agent",
        "--note",
        "auto gate",
    ]
    if root:
        cmd += ["--root", root]
    if reason:
        cmd += ["--failure-reason", reason]
    run(cmd, check=False)


def fail(phase: int, started: float, node: str, reason: str, root: str | None = None) -> None:
    emit(node, "fail", phase, int((time.monotonic() - started) * 1000), reason, root or _ROOT_ARG)
    print(json.dumps({"ok": False, "reason": reason}, ensure_ascii=False))
    sys.exit(2)


def load_report(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read report {path}: {exc}") from exc


def check_report(path: Path, role: str, phase: int) -> dict[str, Any]:
    report = load_report(path)
    if report.get("workflow_version") != 4 and report.get("workflow_version") != 3:
        raise RuntimeError(f"{path.name}: unexpected workflow_version")
    if report.get("phase") != phase:
        raise RuntimeError(f"{path.name}: phase mismatch")
    if report.get("role") != role:
        raise RuntimeError(f"{path.name}: role mismatch, expected {role}")
    if report.get("overall") != "pass":
        raise RuntimeError(f"{path.name}: overall={report.get('overall')}")
    if report.get("blocking_findings"):
        raise RuntimeError(f"{path.name}: blocking findings present")
    for check in report.get("checks", []):
        if check.get("required") and (
            check.get("failed", 0) or check.get("skipped", 0) or check.get("xfailed", 0)
        ):
            raise RuntimeError(f"{path.name}: required check not clean: {check.get('command')}")
    return report


def check_assertions(phase: int, root: Path) -> None:
    """Block the gate when test assertions were deleted, skip-marked, or tests removed."""
    script = root / "scripts" / "assert_guard.py"
    if not script.exists():
        raise RuntimeError("assert_guard.py missing from scripts/")
    result = run(
        [sys.executable, str(script), "--phase", str(phase), "--root", str(root)],
        check=False,
    )
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"assert_guard returned invalid JSON: {exc}") from exc
    if report.get("error"):
        raise RuntimeError(f"assert_guard error: {report['error']}")
    if not report.get("ok", False):
        counts = report.get("counts", {})
        packet = report.get("packet_path", "see assert_guard --packet")
        details = [
            f"{item.get('key')} ({item.get('rule')})"
            for item in report.get("findings", [])
            if item.get("disposition") in {"review", "block"}
        ]
        raise RuntimeError(
            f"assertion guard unresolved: auto={counts.get('auto', 0)} "
            f"review={counts.get('review', 0)} block={counts.get('block', 0)}; "
            f"packet={packet}; items={'; '.join(details)}"
        )


def main() -> None:
    global _ROOT_ARG
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", type=int, required=True)
    parser.add_argument("--root", help="repository root; defaults to git root of cwd")
    parser.add_argument("--tester-report", type=Path)
    parser.add_argument("--reviewer-report", type=Path)
    args = parser.parse_args()
    _ROOT_ARG = args.root

    started = time.monotonic()
    node = "auto_gate_commit"
    root = repo_root(args.root)
    phase_dir = root / "artifacts" / "foundation" / f"phase{args.phase}"

    try:
        tester = args.tester_report or next(phase_dir.glob("*test*report*.json"))
        reviewer = args.reviewer_report or next(phase_dir.glob("*review*report*.json"))
    except StopIteration:
        fail(args.phase, started, node, "missing tester or reviewer report")

    try:
        test_report = check_report(tester, "tester", args.phase)
        review_report = check_report(reviewer, "reviewer", args.phase)
    except RuntimeError as exc:
        fail(args.phase, started, node, str(exc))

    digest = review_report.get("source_digest") or test_report.get("source_digest")
    if not digest:
        fail(args.phase, started, node, "no source_digest in reports")
    if test_report.get("source_digest") and test_report["source_digest"] != digest:
        fail(args.phase, started, node, "tester/reviewer source_digest mismatch")

    try:
        check_assertions(args.phase, root)
    except RuntimeError as exc:
        fail(args.phase, started, node, str(exc))

    ledger = phase_dir / "engineer-issue-ledger.json"
    if ledger.exists():
        data = load_report(ledger)
        findings = data if isinstance(data, list) else data.get("findings", [])
        for finding in findings:
            status = str(finding.get("status", "")).lower()
            if (
                status not in {"resolved", "closed", "fixed"}
                and int(finding.get("attempt", 0)) >= 3
            ):
                fail(
                    args.phase,
                    started,
                    node,
                    f"finding {finding.get('finding_id')} reached 3 unresolved attempts",
                )

    staged = run(
        ["git", "add", "-A", "--", ".", ":(exclude)artifacts/**", ":(exclude).workbuddy/**"],
        check=False,
    )
    if staged.returncode != 0:
        fail(args.phase, started, node, staged.stderr.strip() or "git add failed")

    names = run(["git", "diff", "--cached", "--name-only"], check=False)
    if names.returncode != 0:
        fail(args.phase, started, node, "git diff --cached failed")
    if not names.stdout.strip():
        fail(args.phase, started, node, "no staged changes to commit")

    message = f"foundation(phase{args.phase}): auto gate pass"
    committed = run(["git", "commit", "-m", message], check=False)
    if committed.returncode != 0:
        fail(args.phase, started, node, committed.stderr.strip() or "git commit failed")

    head = run(["git", "rev-parse", "HEAD"], check=False).stdout.strip()
    status = run(["git", "status", "--porcelain"], check=False).stdout.strip()
    if status:
        fail(args.phase, started, node, "working tree not clean after commit")

    duration = int((time.monotonic() - started) * 1000)
    emit(node, "pass", args.phase, duration, "")
    print(
        json.dumps(
            {
                "ok": True,
                "commit": head,
                "message": message,
                "source_digest": digest,
                "duration_ms": duration,
                "pushed": False,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - CLI should report structured errors
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)

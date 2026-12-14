#!/usr/bin/env python3
"""Classify test assertion changes and let the commit gate act on the result.

Anthropic's Messages API migration found 100+ assertions silently loosened while the
suite stayed green: 98% test pass produced about 24% production input match. This script
diffs test files against HEAD, then routes each change into one of three dispositions:

  auto   - normalized text is identical, so the assertion only moved or was reformatted
  review - expression changed, or a skip/test change needs human judgment
  block  - hard violation: undocumented skip/xfail, test removed, net assertion drop

A verdict file can resolve 'review' items into legitimate or weakened. It is discovered
automatically at artifacts/foundation/phase<N>/assert-guard-verdict.json when --phase is
given, or passed with --verdict. A minimal review packet is written to the same directory
so reviewers get only the relevant hunks instead of the whole project context.

The script only reads the repository; it never edits source or test files.

Exit codes: 0 = no block and no unresolved review, 2 = unresolved items with --enforce,
1 = error.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ASSERT_STARTS = ("assert ", "assert(", "self.assert", "assert_")
SKIP_MARKERS = (
    "pytest.mark.skip",
    "pytest.mark.xfail",
    "pytest.skip(",
    "pytest.xfail(",
    "@unittest.skip",
    "skipif(",
    "xfail(",
    "importorskip(",
)
REASON_MARKERS = ("reason=", "reason =", "#", "issue", "GH-", "TODO")


def run(
    args: list[str], cwd: Path | None = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, capture_output=True, text=True, check=check, cwd=str(cwd) if cwd else None
    )


def repo_root(root: str | None = None) -> Path:
    if root:
        return Path(root).resolve()
    result = run(["git", "rev-parse", "--show-toplevel"], check=False)
    if result.returncode != 0:
        raise RuntimeError("git rev-parse --show-toplevel failed")
    return Path(result.stdout.strip())


def resolve_base(root: Path, explicit: str | None) -> str:
    """Resolve the comparison base from git history. No hand-maintained SHA needed.

    The guard runs inside the pre-commit gate, so HEAD is always the boundary of the
    previous round. Each commit checks only its own delta; chained together they cover
    the whole history. Explicit --base is reserved for one-off retrospective scans.
    """
    if explicit:
        verified = run(["git", "rev-parse", "--verify", explicit], cwd=root, check=False)
        if verified.returncode != 0:
            raise RuntimeError(f"--base is not a valid git ref: {explicit}")
        return verified.stdout.strip()
    return run(["git", "rev-parse", "HEAD"], cwd=root).stdout.strip()


def normalize_assert(text: str) -> str:
    """Normalize whitespace and quotes for conservative equivalence checks."""
    value = text.strip().replace(" ", "").replace('"', "'")
    return value


def load_verdicts(path: Path | None) -> dict[str, dict[str, str]]:
    """Load reviewer decisions keyed by finding key."""
    if path is None or not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("findings", data) if isinstance(data, dict) else data
    out: dict[str, dict[str, str]] = {}
    if isinstance(entries, dict):
        for key, value in entries.items():
            if isinstance(value, dict):
                out[key] = {
                    "decision": str(value.get("decision", "")).lower(),
                    "rationale": str(value.get("rationale", "")),
                    "evidence": str(value.get("evidence", "")),
                }
    return out


def finding(
    kind: str,
    file: str,
    line: int,
    detail: str,
    disposition: str,
    rule: str,
    hunk: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "key": f"{file}:{line}:{kind}",
        "kind": kind,
        "disposition": disposition,
        "rule": rule,
        "severity": "high" if disposition == "block" else "medium",
        "file": file,
        "line": line,
        "detail": detail[:300],
        "hunk": hunk or [],
        "verdict": None,
    }


def scan(
    base: str,
    root: Path,
    test_paths: list[str],
    verdicts: dict[str, dict[str, str]],
) -> dict[str, Any]:
    existing = [p for p in test_paths if (root / p).exists()]
    if not existing:
        raise RuntimeError(f"no test path found among: {test_paths}")

    result = run(["git", "diff", "--unified=2", base, "--", *existing], cwd=root, check=False)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "git diff failed")

    hunks: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for raw in result.stdout.splitlines():
        if raw.startswith("diff --git "):
            current = None
        elif raw.startswith("@@"):
            current = {"lines": []}
            hunks.append(current)
        elif current is not None and raw.startswith(("+", "-", " ")):
            if not raw.startswith(("+++", "---")):
                current["lines"].append(raw[:400])

    # Parse once into structured rows so additions are visible before classification.
    rows: list[dict[str, Any]] = []
    file = ""
    line = 0
    hunk_index = -1
    for raw in result.stdout.splitlines():
        if raw.startswith("diff --git "):
            file = raw.split(" b/", 1)[-1]
            continue
        if raw.startswith("@@"):
            match = re.search(r"\+(\d+)", raw)
            line = int(match.group(1)) if match else 0
            hunk_index += 1
            continue
        if raw.startswith(("---", "+++")):
            continue
        if raw.startswith(("+", "-")):
            rows.append(
                {
                    "sign": raw[0],
                    "text": raw[1:].strip(),
                    "file": file,
                    "line": line,
                    "hunk": hunks[hunk_index]["lines"][:12] if 0 <= hunk_index < len(hunks) else [],
                }
            )
            if raw.startswith("+"):
                line += 1

    # Collect all added assertions first: unified diff lists deletions before additions.
    added_texts = [
        r["text"] for r in rows if r["sign"] == "+" and r["text"].startswith(ASSERT_STARTS)
    ]
    deleted_texts = [
        r["text"] for r in rows if r["sign"] == "-" and r["text"].startswith(ASSERT_STARTS)
    ]

    findings: list[dict[str, Any]] = []
    for row in rows:
        text = row["text"]
        if row["sign"] == "-":
            if text.startswith(ASSERT_STARTS):
                found = any(normalize_assert(text) == normalize_assert(a) for a in added_texts)
                disposition = "auto" if found else "review"
                rule = "normalized_equal" if found else "expression_changed"
                findings.append(
                    finding(
                        "assertion_deleted",
                        row["file"],
                        row["line"],
                        text,
                        disposition,
                        rule,
                        row["hunk"],
                    )
                )
            elif text.startswith("def test_"):
                findings.append(
                    finding(
                        "test_removed",
                        row["file"],
                        row["line"],
                        text,
                        "block",
                        "test_removed",
                        row["hunk"],
                    )
                )
        elif any(marker in text for marker in SKIP_MARKERS):
            documented = any(marker in text for marker in REASON_MARKERS)
            disposition = "review" if documented else "block"
            rule = "documented_skip" if documented else "undocumented_skip"
            findings.append(
                finding(
                    "skip_added", row["file"], row["line"], text, disposition, rule, row["hunk"]
                )
            )

    if len(added_texts) < len(deleted_texts):
        findings.append(
            finding(
                "assert_count_drop",
                "<summary>",
                0,
                f"deleted={len(deleted_texts)} added={len(added_texts)}",
                "block",
                "net_assertion_drop",
            )
        )

    for item in findings:
        verdict = verdicts.get(item["key"])
        if not verdict:
            continue
        decision = verdict["decision"]
        if decision == "legitimate":
            item["disposition"] = "auto"
        elif decision == "weakened":
            item["disposition"] = "block"
        else:
            continue
        item["verdict"] = verdict

    blocked = [f for f in findings if f["disposition"] == "block"]
    review = [f for f in findings if f["disposition"] == "review"]
    auto = [f for f in findings if f["disposition"] == "auto"]
    head = run(["git", "rev-parse", "HEAD"], cwd=root).stdout.strip()

    return {
        "ok": not blocked and not review,
        "base": base,
        "head": head,
        "test_paths": existing,
        "counts": {
            "auto": len(auto),
            "review": len(review),
            "block": len(blocked),
        },
        "assertions_deleted": len(deleted_texts),
        "assertions_added": len(added_texts),
        "findings": findings,
        "verdicts_applied": len(verdicts),
    }


def write_packet(report: dict[str, Any], path: Path) -> None:
    """Write a minimal review packet containing only unresolved findings and hunks."""
    items = [f for f in report["findings"] if f["disposition"] != "auto"]
    lines = [
        "# 断言改动审核包",
        "",
        f"base: {report['base']}",
        f"head: {report['head']}",
        "",
        f"待判定 {len(items)} 项。对每项给出 legitimate 或 weakened，并附证据。",
        "结论写入 assert-guard-verdict.json 后门禁会自动重跑。",
        "",
    ]
    for item in items:
        lines += [
            f"## {item['key']}",
            "",
            f"- kind: {item['kind']}",
            f"- rule: {item['rule']}",
            f"- disposition: {item['disposition']}",
            f"- detail: {item['detail']}",
        ]
        if item["hunk"]:
            lines += ["", "```diff", *item["hunk"], "```"]
        lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def emit(root: Path, status: str, phase: int, duration_ms: int, reason: str) -> None:
    script = root / "scripts" / "workflow_metrics.py"
    if not script.exists():
        return
    cmd = [
        sys.executable,
        str(script),
        "event",
        "--node",
        "assert_guard",
        "--status",
        status,
        "--phase",
        str(phase),
        "--duration-ms",
        str(duration_ms),
        "--role",
        "gate",
        "--note",
        "assertion integrity",
    ]
    if reason:
        cmd += ["--failure-reason", reason]
    run(cmd, cwd=root, check=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", type=int)
    parser.add_argument("--base", help="base commit; defaults to HEAD (one-off retro only)")
    parser.add_argument("--root", help="repository root; defaults to git root of cwd")
    parser.add_argument("--test-path", action="append", default=None, help="test path, repeatable")
    parser.add_argument("--verdict", type=Path, help="reviewer verdict JSON")
    parser.add_argument("--packet", type=Path, help="write minimal review packet here")
    parser.add_argument("--out", type=Path, help="write structured report here")
    parser.add_argument("--enforce", action="store_true", help="exit 2 when unresolved items exist")
    args = parser.parse_args()

    started = time.monotonic()
    root = repo_root(args.root)
    base = resolve_base(root, args.base)
    test_paths = args.test_path or ["trader/tests"]
    phase_dir = root / "artifacts" / "foundation" / f"phase{args.phase}" if args.phase else None

    verdict_path = args.verdict
    if verdict_path is None and phase_dir:
        candidate = phase_dir / "assert-guard-verdict.json"
        verdict_path = candidate if candidate.exists() else None
    verdicts = load_verdicts(verdict_path)

    report = scan(base, root, test_paths, verdicts)
    report["phase"] = args.phase
    duration = int((time.monotonic() - started) * 1000)
    report["duration_ms"] = duration

    packet_path = args.packet
    if packet_path is None and phase_dir and report["counts"]["review"] + report["counts"]["block"]:
        packet_path = phase_dir / "assert-guard-packet.md"
    if packet_path:
        write_packet(report, packet_path)
        report["packet_path"] = str(packet_path)

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    if args.phase:
        reason = (
            ""
            if report["ok"]
            else f"auto={report['counts']['auto']} review={report['counts']['review']} block={report['counts']['block']}"
        )
        emit(root, "pass" if report["ok"] else "fail", args.phase, duration, reason)

    print(json.dumps(report, ensure_ascii=False))
    if args.enforce and not report["ok"]:
        sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - CLI reports structured errors
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)

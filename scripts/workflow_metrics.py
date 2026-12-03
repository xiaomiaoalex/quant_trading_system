#!/usr/bin/env python3
"""Append workflow events and build a summary for the foundation agent workflow.

Events live in artifacts/workflow-metrics/events.jsonl. Smart Session covers
session-level context and plan usage; this script covers workflow-node metrics:
status, success rate, failure reason, duration and human interventions.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def repo_root(root: str | None = None) -> Path:
    if root:
        return Path(root).resolve()
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    return Path(result.stdout.strip()) if result.returncode == 0 else Path.cwd()


def metrics_dir(root: str | None = None) -> Path:
    return repo_root(root) / "artifacts" / "workflow-metrics"


def events_path(root: str | None = None) -> Path:
    return metrics_dir(root) / "events.jsonl"


def summary_path(root: str | None = None) -> Path:
    return metrics_dir(root) / "summary.json"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def append_event(args: argparse.Namespace) -> None:
    event: dict[str, Any] = {
        "ts": now_iso(),
        "workflow_version": 4,
        "phase": args.phase,
        "node": args.node,
        "role": args.role or "",
        "agent_id": args.agent_id or "",
        "status": args.status,
        "duration_ms": args.duration_ms,
        "failure_reason": args.failure_reason or "",
        "finding_id": args.finding_id or "",
        "attempt": args.attempt,
        "commit": args.commit or "",
        "source_digest": args.source_digest or "",
        "human_intervention": 1 if args.status == "human_intervention" else 0,
        "note": args.note or "",
    }
    path = events_path(args.root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
    print(json.dumps({"ok": True, "event": event}, ensure_ascii=False))


def percentile(values: list[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * pct)))
    return ordered[index]


def build_summary(args: argparse.Namespace) -> None:
    path = events_path(args.root)
    records: list[dict[str, Any]] = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    per_node: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "starts": 0,
            "pass": 0,
            "fail": 0,
            "blocked": 0,
            "human_interventions": 0,
            "durations_ms": [],
        }
    )
    failure_reasons: Counter[str] = Counter()
    total_pass = total_fail = total_human = 0

    for record in records:
        node = record.get("node", "unknown")
        status = record.get("status", "")
        bucket = per_node[node]
        if status == "start":
            bucket["starts"] += 1
        elif status in ("pass", "fail", "blocked", "human_intervention"):
            bucket[status] += 1
        if status == "human_intervention":
            total_human += 1
        duration = record.get("duration_ms")
        if isinstance(duration, (int, float)) and duration >= 0:
            bucket["durations_ms"].append(int(duration))
        reason = record.get("failure_reason")
        if status in ("fail", "blocked") and reason:
            failure_reasons[str(reason)] += 1
        if status == "pass":
            total_pass += 1
        elif status == "fail":
            total_fail += 1

    nodes: dict[str, Any] = {}
    for node, bucket in per_node.items():
        durations = bucket.pop("durations_ms")
        decided = bucket["pass"] + bucket["fail"]
        bucket["success_rate"] = round(bucket["pass"] / decided, 4) if decided else None
        bucket["avg_duration_ms"] = round(sum(durations) / len(durations), 1) if durations else None
        bucket["p95_duration_ms"] = percentile(durations, 0.95) if durations else None
        nodes[node] = bucket

    summary = {
        "generated_at": now_iso(),
        "workflow_version": 4,
        "events": len(records),
        "overall": {
            "success_rate": round(total_pass / (total_pass + total_fail), 4)
            if total_pass + total_fail
            else None,
            "human_interventions": total_human,
        },
        "failure_reasons": dict(failure_reasons.most_common()),
        "nodes": dict(sorted(nodes.items())),
    }
    out = summary_path(args.root)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps({"ok": True, "summary_path": str(out), "summary": summary}, ensure_ascii=False)
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    event = sub.add_parser("event", help="append one workflow event")
    event.add_argument("--root", help="repository root; defaults to git root of cwd")
    event.add_argument("--node", required=True)
    event.add_argument(
        "--status",
        required=True,
        choices=["start", "pass", "fail", "blocked", "human_intervention"],
    )
    event.add_argument("--phase", type=int, default=0)
    event.add_argument("--role", default="")
    event.add_argument("--agent-id", default="")
    event.add_argument("--duration-ms", type=int, default=0)
    event.add_argument("--failure-reason", default="")
    event.add_argument("--finding-id", default="")
    event.add_argument("--attempt", type=int, default=0)
    event.add_argument("--commit", default="")
    event.add_argument("--source-digest", default="")
    event.add_argument("--note", default="")
    event.set_defaults(func=append_event)

    summary = sub.add_parser("summary", help="rebuild summary.json from events.jsonl")
    summary.add_argument("--root", help="repository root; defaults to git root of cwd")
    summary.set_defaults(func=build_summary)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 - CLI should report structured errors
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)

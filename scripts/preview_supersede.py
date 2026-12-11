"""Fail-closed gate: at most one active QTS preview project per host.

Root cause covered: 2026-11-15 deployed ``qts-preview-b638de2`` while
``qts-branch-preview`` (2026-11-12) was still running.  Each preview used a
distinct Compose project and port, and ``server_preview.py`` asserted that
existing containers never change, so nothing in the flow could retire the old
instance.  This gate makes an older live preview a hard deployment failure.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Preview projects are ``qts-preview`` / ``qts-branch-preview`` optionally
# followed by an identifier (commit prefix, environment tag, ...).  The
# separator is deliberately loose (``-`` or ``_``) and the identifier is not
# limited to hex: an operator must not escape the exclusivity gate by naming
# the project ``qts-preview-feature`` or ``qts-preview_legacy``.
PREVIEW_PROJECT_RE = re.compile(r"^qts-(?:branch-)?preview(?:[-_].*)?$")
# Compose names containers ``<project>-<service>-<index>``.  A preview-looking
# name is a fail-closed signal when the Compose project label is missing or
# abnormal: the gate must not turn green merely because the label was lost.
PREVIEW_NAME_RE = re.compile(r"^qts-(?:branch-)?preview[-_]")
RUNNING_STATUSES = frozenset({"running", "restarting", "paused", "up"})
STOPPED_STATUSES = frozenset({"exited", "created", "dead", "removing"})


def evaluate_preview_supersede(
    *, containers: Mapping[str, Mapping[str, str]], target_project: str
) -> list[str]:
    """Return stable reason codes for every active preview that must be retired.

    ``containers`` maps a container name to a dict with ``compose_project`` and
    ``status``.  A missing/invalid label fails closed: the operator cannot get
    a green gate by hiding an unlabelled container.
    """
    errors: list[str] = []
    seen_projects: set[str] = set()
    for name, item in sorted(containers.items()):
        project = str(item.get("compose_project") or "").strip()
        status = str(item.get("status") or "").strip().lower()
        # ``docker ps`` renders "Up 3 weeks (healthy)"; normalize to "up".
        status = status.split()[0] if status else ""
        label_is_preview = bool(PREVIEW_PROJECT_RE.fullmatch(project))
        name_is_preview = bool(PREVIEW_NAME_RE.match(name))
        if not project:
            # No Compose label: a standalone sidecar is outside this gate, but a
            # preview-looking name means the identity is missing, not absent.
            if name_is_preview:
                errors.append(f"PREVIEW_PROJECT_UNKNOWN:{name}")
            continue
        if not label_is_preview:
            # An unrelated Compose project is left alone, unless its container
            # name still claims to be a preview: that label/name mismatch must
            # fail closed instead of silently passing the gate.
            if name_is_preview:
                errors.append(f"PREVIEW_PROJECT_UNKNOWN:{name}")
            continue
        # From here the Compose label is authoritative: it is a preview project.
        if status not in RUNNING_STATUSES | STOPPED_STATUSES:
            errors.append(f"PREVIEW_PROJECT_UNKNOWN:{name}")
            continue
        if project != target_project and status in RUNNING_STATUSES:
            seen_projects.add(project)
    for project in sorted(seen_projects):
        errors.append(f"STALE_PREVIEW_PROJECT:{project}")
    return errors


def collect_containers() -> dict[str, dict[str, str]]:
    """Inspect all containers with a Compose project label via docker inspect."""
    listed = subprocess.run(
        ["docker", "ps", "-aq"], capture_output=True, text=True, timeout=60, check=True
    )
    ids = listed.stdout.split()
    if not ids:
        return {}
    inspected = subprocess.run(
        ["docker", "inspect", *ids], capture_output=True, text=True, timeout=60, check=True
    )
    payload: list[dict[str, Any]] = json.loads(inspected.stdout)
    result: dict[str, dict[str, str]] = {}
    for item in payload:
        labels = (item.get("Config") or {}).get("Labels") or {}
        state = item.get("State") or {}
        result[str((item.get("Name") or "").lstrip("/"))] = {
            "compose_project": str(labels.get("com.docker.compose.project") or ""),
            "status": str(state.get("Status") or ""),
            "running": str(state.get("Running", "")).lower(),
            "health": str((state.get("Health") or {}).get("Status") or ""),
        }
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target-project", required=True)
    parser.add_argument(
        "--output", type=Path, default=None, help="Optional JSON evidence output path"
    )
    args = parser.parse_args()
    try:
        containers = collect_containers()
        errors = evaluate_preview_supersede(
            containers=containers, target_project=args.target_project
        )
    except Exception as exc:  # fail closed on collection failure
        containers = {}
        errors = [f"COLLECT_FAILED:{type(exc).__name__}"]
    snapshot = {
        "target_project": args.target_project,
        "containers": containers,
        "errors": errors,
        "passed": not errors,
    }
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    print(json.dumps({"passed": not errors, "errors": errors}, sort_keys=True))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())

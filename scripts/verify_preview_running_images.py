"""Verify that the running PR containers use the images recorded for this run."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Mapping


def _labels(row: Mapping[str, object]) -> dict[str, str]:
    return dict(
        item.split("=", 1) for item in str(row.get("Labels") or "").split(",") if "=" in item
    )


def verify_running_images(
    rows: list[dict[str, object]], *, runtime_id: str, ui_id: str
) -> list[str]:
    errors: list[str] = []
    services = {str(row.get("Service") or ""): row for row in rows}
    for service, expected in (("control", runtime_id), ("web", ui_id)):
        row = services.get(service)
        if row is None:
            errors.append(f"CONTAINER_MISSING:{service}")
            continue
        if str(row.get("State") or "").lower() != "running":
            errors.append(f"CONTAINER_NOT_RUNNING:{service}")
        if _labels(row).get("com.docker.compose.image", "").lower() != expected.lower():
            errors.append(f"IMAGE_ID_MISMATCH:{service}")
    for service in ("control", "research", "history", "alert-sink"):
        row = services.get(service)
        if row is None:
            continue
        labels = _labels(row)
        if labels.get("com.docker.compose.image", "").lower() != runtime_id.lower():
            errors.append(f"IMAGE_ID_MISMATCH:{service}")
        if labels.get("com.qts.preview.runtime_image_id", "").lower() != runtime_id.lower():
            errors.append(f"RUNTIME_IDENTITY_MISMATCH:{service}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("containers", type=Path)
    parser.add_argument("--runtime-id", required=True)
    parser.add_argument("--ui-id", required=True)
    args = parser.parse_args(argv)
    try:
        rows = [
            json.loads(line)
            for line in args.containers.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except (OSError, json.JSONDecodeError) as exc:
        print(f"PREVIEW_CONTAINERS_UNREADABLE: {exc}")
        return 1
    if not all(isinstance(row, dict) for row in rows):
        print("PREVIEW_CONTAINERS_INVALID")
        return 1
    errors = verify_running_images(rows, runtime_id=args.runtime_id, ui_id=args.ui_id)
    if errors:
        print("\n".join(errors))
        return 1
    print("PR preview running image identities verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

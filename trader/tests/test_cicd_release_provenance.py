"""Fail-closed release provenance gate (parent F-P5)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from scripts.verify_release_provenance import evaluate

COMMIT = "c6fe450260eeb59d46c9caee591fb1625510b443"
DIGEST = "sha256:" + "a" * 64
RELEASE_ID = "rel-1"
REPOSITORY = "xiaomiaoalex/quant_trading_system"

# trivy-action v0.36.0. Its composite action pins aquasecurity/setup-trivy to a
# commit that still resolves. v0.28.0 referenced setup-trivy@v0.2.1, a tag that
# no longer exists, so the release job died during "Set up job" before any step
# ran. Never reintroduce a movable tag here.
TRIVY_ACTION_PIN = "ed142fd0673e97e23eac54620cfb913e5ce36c25"


def _run(**overrides):
    run = {
        "id": 12345,
        "repository": {"full_name": REPOSITORY},
        "path": ".github/workflows/release-build.yml",
        "event": "workflow_run",
        "head_branch": "main",
        "status": "completed",
        "conclusion": "success",
        "head_sha": COMMIT,
    }
    run.update(overrides)
    return run


def _manifest(**overrides):
    manifest = {
        "release_id": RELEASE_ID,
        "commit": COMMIT,
        "image_digest": DIGEST,
        "environment": "demo",
    }
    manifest.update(overrides)
    return manifest


def _errors(run=None, manifest=None):
    return evaluate(
        run=run or _run(),
        manifest=manifest or _manifest(),
        repository=REPOSITORY,
        run_id="12345",
        commit=COMMIT,
        digest=DIGEST,
        release_id=RELEASE_ID,
    )


def test_matching_trusted_main_release_is_accepted():
    assert _errors() == []


def test_protected_deploy_rejects_legacy_swapped_or_foreign_images():
    runtime = f"ghcr.io/{REPOSITORY}@{DIGEST}"
    ui_digest = "sha256:" + "b" * 64
    ui = f"ghcr.io/{REPOSITORY}-ui@{ui_digest}"
    valid = _manifest(
        schema_version=2,
        workflow_run="12345",
        tree_clean=True,
        image=runtime,
        ui_image=ui,
        ui_image_digest=ui_digest,
    )

    def check(manifest, image=runtime):
        return evaluate(
            run=_run(),
            manifest=manifest,
            repository=REPOSITORY,
            run_id="12345",
            commit=COMMIT,
            digest=image,
            release_id=RELEASE_ID,
            require_ui=True,
        )

    assert check(valid) == []
    assert check(_manifest())
    assert check(valid, "ghcr.io/other/repo@" + DIGEST)
    for override in (
        {"workflow_run": "12346"},
        {"tree_clean": False},
        {"image": ui},
        {"ui_image": runtime},
        {"ui_image_digest": DIGEST},
        {"ui_image": f"ghcr.io/other/repo-ui@{ui_digest}"},
        {"ui_image": f"ghcr.io/{REPOSITORY}-ui@{DIGEST}", "ui_image_digest": DIGEST},
    ):
        assert check(valid | override), override


def test_non_main_or_unsuccessful_run_is_rejected():
    errors = _errors(run=_run(head_branch="feature/x", conclusion="failure", status="in_progress"))
    assert "PROVENANCE_BRANCH_MISMATCH" in errors
    assert "PROVENANCE_RUN_NOT_COMPLETED" in errors
    assert "PROVENANCE_RUN_NOT_SUCCESSFUL" in errors


def test_non_workflow_run_or_wrong_workflow_is_rejected():
    errors = _errors(run=_run(event="push", path=".github/workflows/other.yml"))
    assert "PROVENANCE_EVENT_MISMATCH" in errors
    assert "PROVENANCE_WORKFLOW_MISMATCH" in errors


def test_head_sha_and_manifest_mismatches_are_rejected():
    errors = _errors(
        run=_run(head_sha="0" * 40),
        manifest=_manifest(
            commit="0" * 40,
            image_digest="sha256:" + "b" * 64,
            release_id="other",
            environment="testnet",
        ),
    )
    assert "PROVENANCE_HEAD_SHA_MISMATCH" in errors
    assert "MANIFEST_COMMIT_MISMATCH" in errors
    assert "MANIFEST_DIGEST_MISMATCH" in errors
    assert "MANIFEST_RELEASE_ID_MISMATCH" in errors
    assert "MANIFEST_ENVIRONMENT_NOT_DEMO" in errors


def test_invalid_expected_commit_or_digest_is_rejected():
    errors = evaluate(
        run=_run(),
        manifest=_manifest(),
        repository=REPOSITORY,
        run_id="12345",
        commit="short",
        digest="latest",
        release_id=RELEASE_ID,
    )
    assert "EXPECTED_COMMIT_INVALID" in errors
    assert "EXPECTED_DIGEST_INVALID" in errors


def test_release_evidence_is_uploaded_only_for_published_main_builds():
    text = Path(".github/workflows/release-build.yml").read_text(encoding="utf-8")
    upload = text.split("- name: Upload release evidence", 1)[1]
    assert "if: env.PUBLISH == 'true'" in upload
    smoke = text.split("- name: Run fixed-digest isolated Compose startup smoke", 1)[1]
    assert "${IMAGE_NAME}@${{ steps.build.outputs.digest }}" in smoke
    assert "--require-digest" in smoke


def _release_workflow() -> str:
    return Path(".github/workflows/release-build.yml").read_text(encoding="utf-8")


def _step(text: str, name: str) -> str:
    """Return the YAML block of one named step, up to the next step."""
    return text.split(f"- name: {name}", 1)[1].split("- name:", 1)[0]


def test_trivy_action_is_pinned_to_a_full_commit_never_a_movable_ref():
    refs = re.findall(r"aquasecurity/trivy-action@([^\s#]+)", _release_workflow())
    assert len(refs) == 4, f"expected both scans for each image, got {len(refs)}"
    for ref in refs:
        assert re.fullmatch(r"[0-9a-f]{40}", ref), (
            "trivy-action must be pinned to a full 40-hex commit SHA; a tag can reference a "
            f"deleted transitive action and break the job before any step runs: {ref!r}"
        )
        assert ref == TRIVY_ACTION_PIN, (
            "trivy-action pin changed without updating the reviewed constant: "
            f"{ref!r} != {TRIVY_ACTION_PIN!r}"
        )


def test_the_sbom_gate_still_binds_the_built_digest_and_emits_cyclonedx():
    sbom = _step(_release_workflow(), "Scan the built image and write an SBOM")
    assert "steps.build.outputs.digest" in sbom, "SBOM must scan the fixed build digest on publish"
    assert "format: cyclonedx" in sbom
    assert "output: reports/sbom.cdx.json" in sbom


def test_release_console_uses_an_independent_scanned_digest():
    import yaml

    steps = yaml.safe_load(_release_workflow())["jobs"]["build-image"]["steps"]
    ui = next(step for step in steps if step.get("id") == "release-ui")
    assert ui["with"]["file"] == "Frontend/Dockerfile.preview"
    assert ui["with"]["push"] == "${{ env.PUBLISH == 'true' }}"
    assert ui["with"]["load"] == "${{ env.PUBLISH != 'true' }}"
    assert ui["with"]["sbom"] == "${{ env.PUBLISH == 'true' }}"
    assert "mode=max" in ui["with"]["provenance"]
    for output in ("ui-trivy.sarif", "ui-sbom.cdx.json"):
        scan = next(
            step for step in steps if step.get("with", {}).get("output") == "reports/" + output
        )
        assert "steps.release-ui.outputs.digest" in scan["with"]["image-ref"]
        assert "if" not in scan and "continue-on-error" not in scan
        if output.endswith("sarif"):
            assert scan["with"]["exit-code"] == "1"
            assert scan["with"]["severity"] == "CRITICAL,HIGH"
        else:
            assert scan["with"]["format"] == "cyclonedx"
    for script in ("compose_smoke.py", "release_manifest.py"):
        command = next(step["run"] for step in steps if script in step.get("run", ""))
        assert '--ui-image "${IMAGE_NAME}-ui@${{ steps.release-ui.outputs.digest }}"' in command


def test_the_vulnerability_gate_stays_fail_closed():
    scan = _step(_release_workflow(), "Fail on critical or high image vulnerabilities")
    assert "steps.build.outputs.digest" in scan, "vulnerability scan must target the fixed digest"
    assert "format: sarif" in scan
    assert "output: reports/trivy.sarif" in scan
    assert "severity: CRITICAL,HIGH" in scan
    assert 'exit-code: "1"' in scan, "release must fail on critical/high findings"
    assert "ignore-unfixed: true" in scan


def test_console_gateway_uses_a_pinned_runtime_and_matches_the_runbook():
    dockerfile = Path("Frontend/Dockerfile.preview").read_text(encoding="utf-8")
    stages = re.findall(r"^FROM (\S+)", dockerfile, re.MULTILINE)
    assert len(stages) == 2
    assert re.fullmatch(r"nginx:stable-alpine-slim@sha256:[0-9a-f]{64}", stages[-1])
    assert stages[-1] in Path("docs/BRANCH_PREVIEW_RUNBOOK.md").read_text(encoding="utf-8")

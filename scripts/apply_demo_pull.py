"""Verify one personal repository owner's approval on the Demo host. No GitHub token needed."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from scripts import deploy_preflight, verify_release_provenance
from scripts.check_demo_infrastructure import _check_environment
from scripts.demo_install import COMPOSE, Refused, check_deadline, docker, install

HOME = Path("/srv/qts-demo")
MAX_APPROVAL_SECONDS = 3600


def check_approval(
    *,
    repository: str,
    run_id: int,
    mode: str,
    commit: str,
    manifest_sha: str,
    now: float,
    repo: dict,
    environment: dict,
    policies: list,
    run: dict,
    jobs: list,
    reviews: list,
) -> float:
    owner = repo.get("owner") or {}
    if not (
        repo.get("full_name") == repository
        and repo.get("private") is False
        and repo.get("visibility") == "public"
        and repo.get("default_branch") == "main"
        and owner.get("type") == "User"
        and owner.get("login") == repository.split("/")[0]
        and type(owner.get("id")) is int
        and owner["id"] > 0
    ):
        raise Refused("PERSONAL_REPOSITORY_UNVERIFIED")
    errors: list[str] = []
    _check_environment(environment, errors, owner)
    if (
        errors
        or type(environment.get("id")) is not int
        or [(item.get("type"), item.get("name")) for item in policies] != [("branch", "main")]
    ):
        raise Refused("DEMO_ENVIRONMENT_NOT_PROTECTED")
    if not (
        run.get("id") == run_id
        and run.get("run_attempt") == 1
        and run.get("path") == ".github/workflows/deploy-demo.yml"
        and run.get("event") == "workflow_dispatch"
        and run.get("head_branch") == "main"
        and run.get("head_sha") == commit
        and run.get("status") == "completed"
        and run.get("conclusion") == "success"
        and run["actor"]["id"] == owner["id"]
        and run["repository"]["full_name"] == run["head_repository"]["full_name"] == repository
    ):
        raise Refused("APPROVAL_RUN_UNTRUSTED")
    if not (
        len(reviews) == 1
        and reviews[0].get("state") == "approved"
        and reviews[0]["user"]["id"] == owner["id"]
        and any(
            item.get("id") == environment["id"] and item.get("name") == "demo"
            for item in reviews[0]["environments"]
        )
    ):
        raise Refused("OWNER_APPROVAL_NOT_FOUND")
    matches = [job for job in jobs if job.get("name") == f"Demo pull {mode} {manifest_sha}"]
    if not (
        len(matches) == 1
        and matches[0].get("status") == "completed"
        and matches[0].get("conclusion") == "success"
        and matches[0].get("run_attempt") == 1
        and matches[0].get("run_id") == run_id
    ):
        raise Refused("APPROVAL_ARTIFACT_MISMATCH")
    approved_at = datetime.fromisoformat(matches[0]["completed_at"])
    if not approved_at.tzinfo or not 0 <= now - approved_at.timestamp() <= MAX_APPROVAL_SECONDS:
        raise Refused("APPROVAL_EXPIRED")
    return approved_at.timestamp() + MAX_APPROVAL_SECONDS


def _api(repository: str, path: str) -> Any:
    request = Request(
        f"https://api.github.com/repos/{repository}{path}",
        headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
    )
    with urlopen(request, timeout=15) as response:
        if response.url != request.full_url:
            raise Refused("GITHUB_API_REDIRECT")
        return json.load(response)


def _current_main(repository: str) -> str:
    reference = _api(repository, "/git/ref/heads/main")
    target = reference.get("object") or {}
    commit = target.get("sha")
    if not (
        reference.get("ref") == "refs/heads/main"
        and target.get("type") == "commit"
        and isinstance(commit, str)
        and re.fullmatch(r"[0-9a-f]{40}", commit)
    ):
        raise Refused("CLEAN_CURRENT_MAIN_REQUIRED")
    return commit


def verify(repository: str, run_id: int, mode: str, raw: bytes) -> tuple[dict, float]:
    if not re.fullmatch(r"[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+", repository) or run_id < 1:
        raise Refused("INVALID_PULL_TARGET")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if (
        subprocess.check_output(["git", "status", "--porcelain"])
        or _current_main(repository) != commit
    ):
        raise Refused("CLEAN_CURRENT_MAIN_REQUIRED")
    run_path = f"/actions/runs/{run_id}"
    policies = _api(repository, "/environments/demo/deployment-branch-policies")
    jobs = _api(repository, run_path + "/jobs?per_page=100")
    if policies.get("total_count") != 1 or len(jobs["jobs"]) != jobs.get("total_count"):
        raise Refused("APPROVAL_METADATA_INCOMPLETE")
    deadline = check_approval(
        repository=repository,
        run_id=run_id,
        mode=mode,
        commit=commit,
        manifest_sha=hashlib.sha256(raw).hexdigest(),
        repo=_api(repository, ""),
        environment=_api(repository, "/environments/demo"),
        policies=policies["branch_policies"],
        run=_api(repository, run_path),
        jobs=jobs["jobs"],
        reviews=_api(repository, run_path + "/approvals"),
        now=time.time(),
    )
    manifest = json.loads(raw)
    build = str(manifest["workflow_run"])
    if not build.isdigit() or verify_release_provenance.evaluate(
        run=_api(repository, f"/actions/runs/{build}"),
        manifest=manifest,
        repository=repository,
        run_id=build,
        commit=commit,
        digest=manifest["image"],
        release_id=manifest["release_id"],
        require_ui=True,
    ):
        raise Refused("UNTRUSTED_RELEASE")
    return manifest, deadline


def _gate(stage: str, output: Path) -> None:
    env = os.environ
    subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.deploy_gate",
            "--mode",
            stage,
            "--project",
            env["QTS_COMPOSE_PROJECT"],
            "--account-id",
            env["QTS_ACCOUNT_ID"],
            "--expected-release-id",
            env["QTS_RELEASE_ID"],
            "--expected-commit",
            env["QTS_RELEASE_COMMIT"],
            "--expected-digest",
            env["QTS_RUNTIME_DIGEST"],
            "--expected-ui-digest",
            env["QTS_UI_DIGEST"],
            "--web-url",
            env["QTS_ORIGIN"],
            "--wait-timeout",
            "600" if stage == "post" else "0",
            "--output",
            str(output / f"{stage}.json"),
        ],
        check=True,
        timeout=750,
    )


def apply(mode: str, output: Path, manifest: dict, deadline: float) -> None:
    check_deadline(deadline)
    output.mkdir(mode=0o700)
    if mode == "upgrade":
        docker(*COMPOSE, "pull")
        _gate("pre", output)
        pre = json.loads((output / "pre.json").read_text(encoding="utf-8"))
        previous = os.environ["QTS_PREVIOUS_IMAGE_DIGEST"].split("@")[-1]
        if not pre["containers"]["control"]["image"].endswith("@" + previous):
            raise Refused("PREVIOUS_RUNTIME_MISMATCH")
        if not deploy_preflight.evaluate(os.environ, release_manifest=manifest).ok:
            raise Refused("HOST_PREFLIGHT_EXPIRED")
        check_deadline(deadline)
        docker(*COMPOSE, "up", "-d", "--no-build", "--pull", "never")
    else:
        block = install(os.environ, manifest=manifest, deadline=deadline)
        (output / "initial-block.json").write_text(json.dumps(block), encoding="utf-8")
    if mode != "bootstrap":
        _gate("post", output)


def main() -> int:
    if sys.platform != "linux":
        raise SystemExit("LINUX_DEMO_HOST_REQUIRED")
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approval-run", type=int, required=True)
    parser.add_argument("--mode", choices=("bootstrap", "activate", "upgrade"), required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        os.umask(0o077)
        with (HOME / "pull.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            settings = HOME / f"{args.mode}.env"
            if (
                settings.is_symlink()
                or not settings.is_file()
                or settings.stat().st_mode & 0o777 != 0o600
                or settings.stat().st_uid != os.getuid()
            ):
                raise Refused("HOST_SETTINGS_NOT_PRIVATE")
            config = deploy_preflight._load_env_file(settings)
            manifest, deadline = verify(
                config["QTS_DEMO_REPOSITORY"],
                args.approval_run,
                args.mode,
                args.manifest.read_bytes(),
            )
            if any(
                not key.startswith("QTS_")
                and key
                not in (
                    "POSTGRES_PASSWORD",
                    "BINANCE_ENV",
                    "BINANCE_API_KEY_FILE_PATH",
                    "BINANCE_SECRET_KEY_FILE_PATH",
                )
                for key in config
            ):
                raise Refused("HOST_SETTING_NOT_ALLOWED")
            keep = {key: os.environ[key] for key in ("HOME", "PATH", "LANG") if key in os.environ}
            os.environ.clear()
            os.environ.update(keep)
            os.environ.update(config)
            os.environ.update(
                COMPOSE_DISABLE_ENV_FILE="1",
                QTS_DEPLOY_MODE=args.mode,
                QTS_RELEASE_ID=manifest["release_id"],
                QTS_RELEASE_COMMIT=manifest["commit"],
                QTS_RELEASE_IMAGE=manifest["image"],
                QTS_RUNTIME_DIGEST=manifest["image_digest"],
                QTS_EXPECTED_DIGEST=manifest["image_digest"],
                QTS_DEMO_UI_IMAGE=manifest["ui_image"],
                QTS_UI_DIGEST=manifest["ui_image_digest"],
            )
            output = HOME / f"approval-{args.approval_run}"
            if output.exists():
                raise Refused("APPROVAL_ALREADY_CONSUMED")
            report = deploy_preflight.evaluate(os.environ, release_manifest=manifest)
            if not report.ok:
                print(json.dumps(report.to_dict()))
                return 1
            docker(*COMPOSE, "config", "--quiet")
            if args.apply:
                apply(args.mode, output, manifest, deadline)
        print(
            json.dumps(
                {"ok": True, "mode": args.mode, "applied": args.apply, "trading_approved": False}
            )
        )
        return 0
    except Exception as exc:
        print(
            json.dumps(
                {"ok": False, "error": str(exc) if isinstance(exc, Refused) else type(exc).__name__}
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

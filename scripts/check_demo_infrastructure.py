"""Read-only GitHub prerequisites for Deploy Demo; not deployment approval."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

REQUIRED_VARIABLES = {
    "QTS_DEMO_COMPOSE_PROJECT",
    "QTS_DEMO_CONTROL_PORT",
    "QTS_DEMO_PREVIOUS_IMAGE_DIGEST",
    "QTS_DEMO_POSTGRES_IMAGE",
    "QTS_DEMO_DEPLOYMENT_ID",
    "QTS_DEMO_S3_ENDPOINT_URL",
    "QTS_DEMO_S3_BUCKET",
    "QTS_DEMO_USERNAME",
    "QTS_DEMO_ACCOUNT_ID",
    "QTS_DEMO_SYMBOLS",
    "QTS_DEMO_INSTRUMENTS",
    "QTS_DEMO_STRATEGY_MANAGER",
    "QTS_DEMO_STRATEGY_MODULE",
    "QTS_DEMO_STRATEGY_WARMUP_EVENTS",
    "QTS_DEMO_DR_EVIDENCE_PATH",
    "QTS_DEMO_DR_EVIDENCE_DIR",
    "QTS_DEMO_BACKUP_RPO_SECONDS",
    "QTS_DEMO_BACKUP_OFF_HOST_ATTESTED",
    "QTS_DEMO_BACKUP_ATTESTED_BY",
    "QTS_DEMO_SCHEMA_VERSION",
    "QTS_DEMO_SCHEMA_COMPAT_EVIDENCE_PATH",
    "QTS_DEMO_ROLLBACK_COMPAT_EVIDENCE_PATH",
    "QTS_DEMO_API_KEY_FILE",
    "QTS_DEMO_SECRET_KEY_FILE",
}
LEGACY_STRATEGY_VARIABLES = {
    "QTS_DEMO_DEPLOYMENT_ID",
    "QTS_DEMO_STRATEGY_MODULE",
    "QTS_DEMO_STRATEGY_WARMUP_EVENTS",
}
REQUIRED_SECRETS = {
    "DEMO_POSTGRES_PASSWORD",
    "DEMO_CONTROL_PASSWORD_HASH",
    "DEMO_ALERT_SIGNING_SECRET",
    "DEMO_EXTERNAL_ALERT_WEBHOOK_URL",
    "DEMO_EXTERNAL_ALERT_HEARTBEAT_URL",
    "DEMO_S3_ACCESS_KEY",
    "DEMO_S3_SECRET_KEY",
}


class CheckFailure(Exception):
    pass


def _get(endpoint: str, collection: str = "") -> dict:
    command = ["gh", "api", "--method", "GET", endpoint]
    if collection in ("variables", "secrets"):
        projection = f'.{collection} | if type == "array" then map({{name}}) else null end'
        command += ["--jq", f"{{total_count, {collection}: ({projection})}}"]
    try:
        result = subprocess.run(command, capture_output=True, timeout=30, check=False)
    except subprocess.TimeoutExpired:
        raise CheckFailure("GH_TIMEOUT") from None
    except OSError:
        raise CheckFailure("GH_UNAVAILABLE") from None
    if result.returncode:
        status = re.search(rb"\bHTTP (403|404)\b", result.stderr)
        raise CheckFailure("HTTP_" + status[1].decode() if status else "GH_API_FAILED")
    try:
        data = json.loads(result.stdout)
    except (ValueError, RecursionError):
        raise CheckFailure("INVALID_JSON") from None
    if not isinstance(data, dict):
        raise CheckFailure("INVALID_RESPONSE")
    return data


def _items(endpoint: str, collection: str) -> list[dict]:
    data = _get(f"{endpoint}?per_page=100", collection)
    items = data.get(collection)
    if (
        not isinstance(items, list)
        or not all(isinstance(item, dict) for item in items)
        or type(data.get("total_count")) is not int
    ):
        raise CheckFailure("INVALID_RESPONSE")
    if len(items) != data["total_count"]:
        raise CheckFailure("INCOMPLETE_LIST")
    return items


def _check_environment(environment: dict, errors: list[str], owner: dict | None = None) -> None:
    if environment.get("name") != "demo":
        errors.append("DEMO_ENVIRONMENT_UNVERIFIED")
    policy = environment.get("deployment_branch_policy")
    if (
        not isinstance(policy, dict)
        or policy.get("custom_branch_policies") is not True
        or policy.get("protected_branches") is not False
    ):
        errors.append("CUSTOM_BRANCH_POLICIES_REQUIRED")
    rules = environment.get("protection_rules")
    if not isinstance(rules, list) or not all(
        isinstance(rule, dict) and isinstance(rule.get("type"), str) for rule in rules
    ):
        errors.append("PROTECTION_RULES_INVALID")
        return
    required = [rule for rule in rules if rule.get("type") == "required_reviewers"]
    if len(required) != 1:
        errors.append("REQUIRED_REVIEWERS_UNVERIFIED")
        return
    reviewers = required[0].get("reviewers")
    if (
        not isinstance(reviewers, list)
        or not reviewers
        or not all(
            isinstance(entry, dict)
            and entry.get("type") in ("User", "Team")
            and isinstance(entry.get("reviewer"), dict)
            and type(entry["reviewer"].get("id")) is int
            and entry["reviewer"]["id"] > 0
            for entry in reviewers
        )
    ):
        errors.append("REQUIRED_REVIEWERS_UNVERIFIED")
    if owner is not None:
        if not (
            isinstance(reviewers, list)
            and len(reviewers) == 1
            and isinstance(reviewers[0], dict)
            and reviewers[0].get("type") == "User"
            and isinstance(reviewers[0].get("reviewer"), dict)
            and reviewers[0]["reviewer"].get("id") == owner.get("id")
            and reviewers[0]["reviewer"].get("login") == owner.get("login")
            and required[0].get("prevent_self_review") is False
        ):
            errors.append("PERSONAL_OWNER_APPROVAL_REQUIRED")
    elif required[0].get("prevent_self_review") is not True:
        errors.append("PREVENT_SELF_REVIEW_REQUIRED")


def _names(items: object) -> set[str]:
    if not isinstance(items, list) or not all(
        isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]
        for item in items
    ):
        raise CheckFailure("INVALID_NAMES")
    return {item["name"] for item in items}


def _check_runners(runners: list[dict]) -> None:
    online = False
    for runner in runners:
        labels = {name.lower() for name in _names(runner.get("labels"))}
        if not {"self-hosted", "qts-demo"} <= labels or runner.get("status") == "offline":
            continue
        if runner.get("status") != "online":
            raise CheckFailure("STATUS_UNKNOWN")
        if not {"linux", "x64"} <= labels or str(runner.get("os")).lower() != "linux":
            raise CheckFailure("PLATFORM_UNVERIFIED")
        online = True
    if not online:
        raise CheckFailure("NO_ONLINE_DEMO_RUNNER")


def evaluate(repository: str, *, personal_pull: bool = False) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/(?!\.{1,2}$)[\w.-]+", repository, re.ASCII):
        return {"ok": False, "errors": ["REPOSITORY_INVALID"]}
    root = f"repos/{repository}"
    demo = f"{root}/environments/demo"
    errors: list[str] = []
    missing: dict[str, list[str]] = {}
    owner: dict | None = {} if personal_pull else None
    try:
        repo = _get(root)
        if str(repo.get("full_name")).lower() != repository.lower():
            errors.append("REPOSITORY_UNVERIFIED")
        if personal_pull:
            owner = repo["owner"] if isinstance(repo.get("owner"), dict) else {}
            if not (
                repo.get("visibility") == "public"
                and repo.get("private") is False
                and repo.get("default_branch") == "main"
                and owner.get("type") == "User"
                and owner.get("login") == repository.split("/")[0]
                and type(owner.get("id")) is int
                and owner["id"] > 0
            ):
                errors.append("PERSONAL_REPOSITORY_UNVERIFIED")
        elif repo.get("visibility") == "public" or repo.get("private") is False:
            errors.append("PUBLIC_RUNNER_ISOLATION_MANUAL_CONFIRMATION_REQUIRED")
        elif repo.get("visibility") != "private" or repo.get("private") is not True:
            errors.append("REPOSITORY_VISIBILITY_UNVERIFIED")
    except CheckFailure as failure:
        errors.append(f"REPOSITORY_{failure}")
    try:
        _check_environment(_get(demo), errors, owner)
    except CheckFailure as failure:
        errors.append(f"ENVIRONMENT_{failure}")
    try:
        policies = _items(f"{demo}/deployment-branch-policies", "branch_policies")
        if (
            len(policies) != 1
            or policies[0].get("type") != "branch"
            or policies[0].get("name") != "main"
        ):
            errors.append("MAIN_BRANCH_ONLY_REQUIRED")
    except CheckFailure as failure:
        errors.append(f"BRANCH_POLICIES_{failure}")
    if personal_pull:
        try:
            for runner in _items(f"{root}/actions/runners", "runners"):
                if "qts-demo" in {name.lower() for name in _names(runner.get("labels"))}:
                    errors.append("PUBLIC_DEMO_RUNNER_FORBIDDEN")
        except CheckFailure as failure:
            errors.append(f"RUNNERS_{failure}")
        return {
            "ok": not errors,
            "errors": errors,
            "profile": "personal-pull",
            "host_evidence_evaluated": False,
            "deployment_approved": False,
        }
    for collection, required in (("variables", REQUIRED_VARIABLES), ("secrets", REQUIRED_SECRETS)):
        try:
            names = _names(_items(f"{demo}/{collection}", collection))
            if collection == "variables":
                if "QTS_DEMO_STRATEGY_MANAGER" in names:
                    required = required - LEGACY_STRATEGY_VARIABLES
                else:
                    required = required - {"QTS_DEMO_STRATEGY_MANAGER"}
            missing[collection] = sorted(required - names)
            if missing[collection]:
                errors.append(f"ENVIRONMENT_{collection.upper()}_MISSING")
        except CheckFailure as failure:
            errors.append(f"ENVIRONMENT_{collection.upper()}_{failure}")
    try:
        _check_runners(_items(f"{root}/actions/runners", "runners"))
    except CheckFailure as failure:
        errors.append(f"RUNNERS_{failure}")
    return {"ok": not errors, "errors": errors, "missing": missing}


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        print(json.dumps({"ok": False, "errors": ["INVALID_ARGUMENTS"]}))
        raise SystemExit(1)


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--personal-pull", action="store_true")
    parser.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args(argv)
    report = evaluate(args.repository, personal_pull=args.personal_pull)
    content = json.dumps(report, indent=2, sort_keys=True)
    try:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(content + "\n", encoding="utf-8")
    except OSError:
        print(json.dumps({"ok": False, "errors": ["JSON_OUTPUT_FAILED"]}))
        return 1
    print(content)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""换版前预览实例独占门禁的契约测试。

11-12 的 ``qts-branch-preview`` 与 11-15 的 ``qts-preview-b638de2``
并行存活的根因是流程设计：每次部署使用独立 project/端口，且部署脚本把
"既有容器不变"当作验收成功条件，结构上不可能清理旧实例。门禁必须在
部署前 fail-closed：目标 project 之外不允许存在任何 running 的 preview
project。

本文件只测纯评估函数，不访问 Docker / 网络。
"""

from __future__ import annotations

import json

import pytest

from scripts.preview_supersede import collect_containers, evaluate_preview_supersede
from scripts.validate_preview_env import check_supersede


def _container(name: str, project: str, status: str = "running") -> tuple[str, dict[str, str]]:
    return name, {"compose_project": project, "status": status}


def test_only_target_preview_project_is_allowed() -> None:
    containers = dict(
        [
            _container("qts-preview-new-web-1", "qts-preview-new"),
            _container("qts-preview-new-control-1", "qts-preview-new"),
        ]
    )
    assert evaluate_preview_supersede(containers=containers, target_project="qts-preview-new") == []


def test_another_active_preview_project_is_rejected() -> None:
    """The exact 11-15 incident: a new project starts while the old one is up."""
    containers = dict(
        [
            _container("qts-preview-new-web-1", "qts-preview-new"),
            _container("qts-branch-preview-web-1", "qts-branch-preview"),
            _container("qts-branch-preview-control-1", "qts-branch-preview"),
        ]
    )
    errors = evaluate_preview_supersede(containers=containers, target_project="qts-preview-new")
    assert "STALE_PREVIEW_PROJECT:qts-branch-preview" in errors


def test_stopped_preview_project_is_allowed() -> None:
    containers = dict(
        [
            _container("qts-preview-new-web-1", "qts-preview-new"),
            _container("qts-branch-preview-web-1", "qts-branch-preview", "exited"),
        ]
    )
    assert evaluate_preview_supersede(containers=containers, target_project="qts-preview-new") == []


def test_unrelated_containers_are_not_treated_as_stale_preview() -> None:
    """Hermes and the egress proxy must stay untouched by a preview swap."""
    containers = dict(
        [
            _container("qts-preview-new-web-1", "qts-preview-new"),
            _container("hermes-alex-webui", "hermes-stack"),
            _container("qts-server-egress", "qts-server-egress"),
        ]
    )
    assert evaluate_preview_supersede(containers=containers, target_project="qts-preview-new") == []


def test_unlabeled_standalone_container_is_ignored() -> None:
    """Standalone containers (no Compose project, e.g. the rclone sidecar) are not previews."""
    containers = {
        "qts-preview-new-web-1": {"compose_project": "qts-preview-new", "status": "running"},
        "qts-p5-rclone-20261109": {"compose_project": "", "status": "running"},
    }
    assert evaluate_preview_supersede(containers=containers, target_project="qts-preview-new") == []


def test_preview_container_with_unreadable_status_fails_closed() -> None:
    """A preview container whose status cannot be read must not be assumed stopped."""
    containers = {
        "qts-preview-new-web-1": {"compose_project": "qts-preview-new", "status": "running"},
        "qts-branch-preview-control-1": {"compose_project": "qts-branch-preview", "status": ""},
    }
    errors = evaluate_preview_supersede(containers=containers, target_project="qts-preview-new")
    assert "PREVIEW_PROJECT_UNKNOWN:qts-branch-preview-control-1" in errors


def test_inspector_extra_fields_do_not_fail_closed() -> None:
    """collect_containers() adds running/health fields; they are diagnostic only."""
    containers = {
        "qts-preview-new-web-1": {
            "compose_project": "qts-preview-new",
            "status": "running",
            "running": "true",
            "health": "healthy",
        }
    }
    assert evaluate_preview_supersede(containers=containers, target_project="qts-preview-new") == []


def test_docker_ps_status_text_is_recognized() -> None:
    """Live ``docker ps`` reports 'Up 3 weeks (healthy)', not 'running'."""
    containers = {
        "qts-preview-new-web-1": {
            "compose_project": "qts-preview-new",
            "status": "Up 2 weeks (healthy)",
        },
        "qts-branch-preview-web-1": {
            "compose_project": "qts-branch-preview",
            "status": "Up 3 weeks (healthy)",
        },
    }
    errors = evaluate_preview_supersede(containers=containers, target_project="qts-preview-new")
    assert errors == ["STALE_PREVIEW_PROJECT:qts-branch-preview"]


def test_missing_status_on_non_preview_project_is_ignored() -> None:
    """Only statuses of preview projects matter; unrelated incomplete records are ignored."""
    containers = {"random-web-1": {"compose_project": "random-project"}}
    assert evaluate_preview_supersede(containers=containers, target_project="qts-preview-new") == []


@pytest.mark.parametrize(
    "project", ["qts-branch-preview", "qts-preview-b638de2", "qts-preview-2f5a3d5"]
)
def test_known_preview_project_names_are_detected(project: str) -> None:
    containers = dict([_container(f"{project}-web-1", project)])
    errors = evaluate_preview_supersede(containers=containers, target_project="qts-preview-new")
    assert f"STALE_PREVIEW_PROJECT:{project}" in errors


def test_validator_reports_stale_preview(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pre-start validator must fail on a live older preview project."""
    monkeypatch.setattr(
        "scripts.validate_preview_env.load_preview_containers",
        lambda: {
            "qts-branch-preview-web-1": {
                "compose_project": "qts-branch-preview",
                "status": "running",
            },
            "qts-preview-new-web-1": {"compose_project": "qts-preview-new", "status": "running"},
        },
    )
    problems = check_supersede(
        {"QTS_PREVIEW_COMPOSE_PROJECT": "qts-preview-new"}, check_docker=True
    )
    assert "STALE_PREVIEW_PROJECT:qts-branch-preview" in problems


def test_validator_ignores_docker_check_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "scripts.validate_preview_env.load_preview_containers",
        lambda: pytest.fail("must not inspect Docker when disabled"),
    )
    assert (
        check_supersede({"QTS_PREVIEW_COMPOSE_PROJECT": "qts-preview-new"}, check_docker=False)
        == []
    )


def test_restarting_old_preview_is_rejected() -> None:
    containers = dict(
        [
            _container("qts-preview-new-web-1", "qts-preview-new"),
            _container("qts-branch-preview-web-1", "qts-branch-preview", "restarting"),
        ]
    )
    errors = evaluate_preview_supersede(containers=containers, target_project="qts-preview-new")
    assert errors == ["STALE_PREVIEW_PROJECT:qts-branch-preview"]


def test_paused_old_preview_is_rejected() -> None:
    containers = dict(
        [
            _container("qts-preview-new-web-1", "qts-preview-new"),
            _container("qts-branch-preview-web-1", "qts-branch-preview", "paused"),
        ]
    )
    errors = evaluate_preview_supersede(containers=containers, target_project="qts-preview-new")
    assert errors == ["STALE_PREVIEW_PROJECT:qts-branch-preview"]


def test_target_preview_in_restarting_state_is_not_stale() -> None:
    containers = dict([_container("qts-preview-new-web-1", "qts-preview-new", "restarting")])
    assert evaluate_preview_supersede(containers=containers, target_project="qts-preview-new") == []


def test_unlabeled_preview_container_fails_closed() -> None:
    """A lost Compose label must not hide an old preview from the gate."""
    containers = {
        "qts-branch-preview-web-1": {"compose_project": "", "status": "running"},
        "qts-preview-new-web-1": {"compose_project": "qts-preview-new", "status": "running"},
    }
    errors = evaluate_preview_supersede(containers=containers, target_project="qts-preview-new")
    assert errors == ["PREVIEW_PROJECT_UNKNOWN:qts-branch-preview-web-1"]


def test_unlabeled_target_looking_container_fails_closed() -> None:
    """Identity is unproven even when the name looks like the target project."""
    containers = {
        "qts-preview-new-web-1": {"compose_project": "", "status": "running"},
    }
    errors = evaluate_preview_supersede(containers=containers, target_project="qts-preview-new")
    assert errors == ["PREVIEW_PROJECT_UNKNOWN:qts-preview-new-web-1"]


def test_abnormal_label_on_preview_name_fails_closed() -> None:
    """A preview-looking container labelled as another project is abnormal."""
    containers = {
        "qts-preview-old-web-1": {"compose_project": "hermes-stack", "status": "running"},
    }
    errors = evaluate_preview_supersede(containers=containers, target_project="qts-preview-new")
    assert errors == ["PREVIEW_PROJECT_UNKNOWN:qts-preview-old-web-1"]


def test_preview_name_boundary_near_misses_are_ignored() -> None:
    """Only the qts-preview/qts-branch-preview prefix is in scope."""
    containers = {
        "qts-previewer-web-1": {"compose_project": "qts-previewer", "status": "running"},
        "qts-previewx-web-1": {"compose_project": "qts-previewx", "status": "running"},
        "my-qts-preview-web-1": {"compose_project": "my-qts-preview", "status": "running"},
    }
    assert evaluate_preview_supersede(containers=containers, target_project="qts-preview-new") == []


def test_preview_container_with_unknown_status_word_fails_closed() -> None:
    containers = {
        "qts-branch-preview-web-1": {"compose_project": "qts-branch-preview", "status": "unknown"},
    }
    errors = evaluate_preview_supersede(containers=containers, target_project="qts-preview-new")
    assert errors == ["PREVIEW_PROJECT_UNKNOWN:qts-branch-preview-web-1"]


def test_validator_reports_collect_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "scripts.validate_preview_env.load_preview_containers",
        lambda: (_ for _ in ()).throw(RuntimeError("docker unavailable")),
    )
    problems = check_supersede(
        {"QTS_PREVIEW_COMPOSE_PROJECT": "qts-preview-new"}, check_docker=True
    )
    assert problems == ["PREVIEW_SUPERSEDE_COLLECT_FAILED:RuntimeError"]


def test_validator_requires_target_project(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "scripts.validate_preview_env.load_preview_containers",
        lambda: pytest.fail("must not inspect Docker without a target project"),
    )
    problems = check_supersede({}, check_docker=True)
    assert problems == ["QTS_PREVIEW_COMPOSE_PROJECT: missing; cannot check preview exclusivity"]


def test_underscore_preview_project_is_rejected() -> None:
    """Compose allows underscores; they must not escape the exclusivity gate."""
    containers = dict(
        [
            _container("qts-preview-new-web-1", "qts-preview-new"),
            _container("qts-preview_legacy-web-1", "qts-preview_legacy"),
        ]
    )
    errors = evaluate_preview_supersede(containers=containers, target_project="qts-preview-new")
    assert errors == ["STALE_PREVIEW_PROJECT:qts-preview_legacy"]


def test_underscore_preview_name_without_label_fails_closed() -> None:
    containers = {
        "qts-preview_legacy-web-1": {"compose_project": "", "status": "running"},
    }
    errors = evaluate_preview_supersede(containers=containers, target_project="qts-preview-new")
    assert errors == ["PREVIEW_PROJECT_UNKNOWN:qts-preview_legacy-web-1"]


def test_collect_containers_rejects_invalid_inspect_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Malformed Docker output must raise; the caller turns it into a failed gate."""

    class _Result:
        def __init__(self, stdout: str) -> None:
            self.stdout = stdout

    def _run(args: list[str], **kwargs: object) -> _Result:
        if args[:2] == ["docker", "ps"]:
            return _Result("abc123\n")
        return _Result("not-json")

    monkeypatch.setattr("scripts.preview_supersede.subprocess.run", _run)
    with pytest.raises(json.JSONDecodeError):
        collect_containers()

from __future__ import annotations

import subprocess

import pytest

from cyclo.errors import CycloError
from cyclo.runtime_tools import RuntimeTools


class FakeDocker:
    endpoint = "unix:///run/docker.sock"

    def __init__(self, replies=()) -> None:
        self.calls: list[tuple[list[str], dict[str, object]]] = []
        self.replies = list(replies)

    def run(self, arguments, **options):
        selected = list(arguments)
        self.calls.append((selected, dict(options)))
        if self.replies:
            return self.replies.pop(0)
        return subprocess.CompletedProcess(selected, 0, "", "")


def reply(status: int, *, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess([], status, stdout, stderr)


def test_runtime_tool_runner_requires_self_removal() -> None:
    docker = FakeDocker()
    tools = RuntimeTools(docker=docker)  # type: ignore[arg-type]

    with pytest.raises(CycloError, match="must be self-removing"):
        tools.run_container(["--network", "none", "image"], capture=False)

    result = tools.run_container(
        ["--rm", "--network", "none", "image"],
        capture=False,
    )

    assert result.returncode == 0
    assert docker.calls == [
        (
            ["run", "--rm", "--network", "none", "image"],
            {"check": False, "input_data": None, "capture": False},
        )
    ]


def test_abandoned_cleanup_uses_exact_label_and_full_container_id() -> None:
    identifier = "a" * 64
    docker = FakeDocker((reply(0, stdout=identifier + "\n"), reply(0)))
    tools = RuntimeTools(docker=docker)  # type: ignore[arg-type]

    tools.remove_abandoned_containers("io.cyclo.tool", "cyclo-test")

    assert docker.calls == [
        (
            [
                "container",
                "ls",
                "--all",
                "--quiet",
                "--no-trunc",
                "--filter",
                "label=io.cyclo.tool=cyclo-test",
            ],
            {"check": False},
        ),
        (
            ["container", "rm", "--force", "--", identifier],
            {"check": False},
        ),
    ]


def test_abandoned_cleanup_rejects_untrusted_docker_identity() -> None:
    docker = FakeDocker((reply(0, stdout="not-a-container-id\n"),))
    tools = RuntimeTools(docker=docker)  # type: ignore[arg-type]

    with pytest.raises(CycloError, match="invalid abandoned"):
        tools.remove_abandoned_containers("io.cyclo.tool", "cyclo-test")


def test_released_volume_deletion_reports_any_failure() -> None:
    existing = FakeDocker((reply(1, stderr="busy"),))
    with pytest.raises(CycloError, match="busy"):
        RuntimeTools(docker=existing).delete_released_volume(  # type: ignore[arg-type]
            "verified-volume"
        )

    assert existing.calls == [
        (["volume", "rm", "--", "verified-volume"], {"check": False})
    ]

from __future__ import annotations

import os
import subprocess
from typing import Mapping, Sequence

from .errors import CycloError


_MAX_DOCKER_DIAGNOSTIC_CHARS = 16_384
_TRUNCATED_DIAGNOSTIC_PREFIX = "[earlier Docker output omitted]\n"


def bounded_diagnostic(output: str) -> str:
    detail = output.strip()
    if len(detail) <= _MAX_DOCKER_DIAGNOSTIC_CHARS:
        return detail
    tail_size = _MAX_DOCKER_DIAGNOSTIC_CHARS - len(
        _TRUNCATED_DIAGNOSTIC_PREFIX
    )
    return _TRUNCATED_DIAGNOSTIC_PREFIX + detail[-tail_size:]


class DockerCLI:
    """Low-level local Docker transport shared by narrow Cyclo owners."""

    def __init__(self, *, endpoint: str | None = None) -> None:
        self.endpoint = endpoint

    def environment(self) -> dict[str, str]:
        environment = os.environ.copy()
        if self.endpoint:
            environment["DOCKER_HOST"] = self.endpoint
            environment.pop("DOCKER_CONTEXT", None)
        return environment

    def run(
        self,
        arguments: Sequence[str],
        *,
        check: bool = True,
        input_data: str | None = None,
        capture: bool = True,
        environment: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        selected_environment = (
            self.environment() if environment is None else dict(environment)
        )
        try:
            result = subprocess.run(
                ["docker", *arguments],
                check=False,
                text=True,
                input=input_data,
                capture_output=capture,
                env=selected_environment,
            )
        except OSError as exc:
            raise CycloError(f"cannot execute Docker: {exc}") from exc
        if check and result.returncode != 0:
            detail = bounded_diagnostic(result.stderr or result.stdout or "")
            raise CycloError(
                f"Docker command failed ({result.returncode})"
                + (f": {detail}" if detail else "")
            )
        return result

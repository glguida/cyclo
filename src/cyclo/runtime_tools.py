from __future__ import annotations

import re
import subprocess
from typing import Sequence

from .docker_cli import DockerCLI, bounded_diagnostic
from .errors import CycloError


_CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{64}$")


class RuntimeTools:
    """Own explicitly ephemeral Docker tools, never deployed components.

    DComp remains the sole owner of the declared component system. This class
    is the separate boundary for one-shot administrative containers and for an
    explicit deletion of a persistent volume after DComp has released it.
    """

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        docker: DockerCLI | None = None,
    ) -> None:
        self._docker = docker or DockerCLI(endpoint=endpoint)

    @property
    def endpoint(self) -> str | None:
        return self._docker.endpoint

    @endpoint.setter
    def endpoint(self, value: str | None) -> None:
        self._docker.endpoint = value

    def run_container(
        self,
        arguments: Sequence[str],
        *,
        input_data: str | None = None,
        capture: bool,
    ) -> subprocess.CompletedProcess[str]:
        """Run one caller-confined, self-removing administrative container."""

        if not arguments or arguments[0] != "--rm":
            raise CycloError("runtime tool container must be self-removing")
        return self._docker.run(
            ["run", *arguments],
            check=False,
            input_data=input_data,
            capture=capture,
        )

    def remove_abandoned_containers(self, label: str, owner: str) -> None:
        """Remove only containers carrying the exact runtime ownership label."""

        selector = _label_selector(label, owner)
        result = self._docker.run(
            [
                "container",
                "ls",
                "--all",
                "--quiet",
                "--no-trunc",
                "--filter",
                f"label={selector}",
            ],
            check=False,
        )
        if result.returncode != 0:
            detail = bounded_diagnostic(result.stderr or result.stdout or "")
            raise CycloError(
                "cannot enumerate abandoned runtime tools"
                + (f": {detail}" if detail else "")
            )
        identifiers = sorted(set((result.stdout or "").splitlines()))
        for identifier in identifiers:
            if not _CONTAINER_ID_RE.fullmatch(identifier):
                raise CycloError(
                    "Docker returned an invalid abandoned runtime-tool identity"
                )
            removed = self._docker.run(
                ["container", "rm", "--force", "--", identifier],
                check=False,
            )
            if removed.returncode != 0:
                detail = bounded_diagnostic(
                    removed.stderr or removed.stdout or ""
                )
                raise CycloError(
                    f"cannot remove abandoned runtime tool {identifier}"
                    + (f": {detail}" if detail else "")
                )

    def delete_released_volume(self, name: str) -> None:
        """Delete an opaque volume name already verified and released by DComp."""

        if not name or any(
            character.isspace()
            or ord(character) < 0x20
            or ord(character) == 0x7F
            for character in name
        ):
            raise CycloError("invalid verified Docker volume name")
        removed = self._docker.run(
            ["volume", "rm", "--", name],
            check=False,
        )
        if removed.returncode == 0:
            return
        detail = bounded_diagnostic(removed.stderr or removed.stdout or "")
        raise CycloError(
            "cannot delete released runtime volume"
            + (f": {detail}" if detail else "")
        )


def _label_selector(label: str, owner: str) -> str:
    for value, description in ((label, "label"), (owner, "owner")):
        if (
            not value
            or "=" in value
            or "," in value
            or any(
                character.isspace()
                or ord(character) < 0x20
                or ord(character) == 0x7F
                for character in value
            )
        ):
            raise CycloError(f"invalid runtime-tool {description}")
    return f"{label}={owner}"

from __future__ import annotations

import os
import re
import sys
from typing import Mapping, Sequence, TextIO

from . import gateway_client
from .dcomp import DCompComponentStatus, DCompStatus
from .errors import CycloError
from .runtime import CycloRuntime


_ENVIRONMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_GATEWAY_COMPONENT = "gateway"
_CREDENTIALS_VOLUME = "credentials"
_MAX_API_KEY_CHARACTERS = 64 * 1024


class GatewayAdmin:
    """Typed gateway component calls plus explicit gateway lifecycle actions."""

    def __init__(
        self,
        runtime: CycloRuntime,
        *,
        input_stream: TextIO | None = None,
        output: TextIO | None = None,
    ) -> None:
        self.runtime = runtime
        self.input = sys.stdin if input_stream is None else input_stream
        self.output = sys.stdout if output is None else output

    def providers(self) -> str:
        return _format_providers(
            gateway_client.list_login_providers(self._gateway_port())
        )

    def usage(self) -> dict[str, object]:
        return gateway_client.get_usage(self._gateway_port())

    def restart(self) -> None:
        self._gateway_status(require_ready=False)
        self.runtime.dcomp.restart(self.runtime.name, _GATEWAY_COMPONENT)
        observed = self.runtime.wait_status()
        gateway = observed.component(_GATEWAY_COMPONENT)
        if (
            gateway is None
            or gateway.status != "running"
            or gateway.health != "healthy"
        ):
            detail = gateway.problem if gateway is not None else "component is absent"
            raise CycloError(
                "gateway did not become ready after restart"
                + (f": {detail}" if detail else "")
            )

    def login(
        self,
        arguments: Sequence[str],
        *,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        provider, account, authentication, interactive, input_data = _login_request(
            arguments,
            os.environ if environment is None else environment,
            input_stream=self.input,
        )
        port = self._gateway_port()
        with self.runtime.dcomp.attach(
            self.runtime.name,
            _GATEWAY_COMPONENT,
            input_data=input_data,
        ):
            # The attachment holds DComp's shared generation lock. Resolve the
            # dynamic publication again inside it so a replacement between the
            # preflight status and attach cannot leave us calling a stale port.
            port = self._gateway_port()
            result = gateway_client.login(
                port,
                provider,
                account=account,
                authentication=authentication,
                interactive=interactive,
            )
        print(
            f"stored {result['authentication']} credential for {result['account']}",
            file=self.output,
        )

    def logout(self, account: str) -> None:
        if not account:
            raise CycloError("gateway logout requires an account")
        with self.runtime.store.locked(bind_host_config=False):
            removed = gateway_client.logout(self._gateway_port(), account)
        print(f"removed stored credential for {removed}", file=self.output)

    def rename(self, account: str, new_account: str) -> None:
        if not account or not new_account:
            raise CycloError("gateway rename requires two account names")
        with self.runtime.store.locked(bind_host_config=False):
            source, target = gateway_client.rename(
                self._gateway_port(),
                account,
                new_account,
            )
        print(f"renamed stored credential {source} to {target}", file=self.output)

    def credential_volume(self) -> str:
        return self.runtime.dcomp.volume(
            self.runtime.name,
            _GATEWAY_COMPONENT,
            _CREDENTIALS_VOLUME,
        )

    def destroy_store(self, confirmation: str) -> str:
        volume = self.credential_volume()
        if confirmation != volume:
            raise CycloError(
                "confirmation must exactly match the gateway volume name: "
                f"{volume}"
            )
        self.runtime.shutdown()
        self.runtime.tools.delete_released_volume(volume)
        return volume

    def _gateway_port(self) -> int:
        """Resolve a running gateway without applying or repairing the system."""

        status, _gateway = self._gateway_status(require_ready=True)
        return self.runtime.gateway_port(status)

    def _gateway_status(
        self,
        *,
        require_ready: bool,
    ) -> tuple[DCompStatus, DCompComponentStatus]:
        status = self.runtime.status()
        if status.operation:
            phase = f" ({status.phase})" if status.phase else ""
            raise CycloError(
                f"DComp operation {status.operation!r} is still pending{phase}; "
                "run `cyclo repair`"
            )
        gateway = status.component(_GATEWAY_COMPONENT)
        if not status.desired or gateway is None or not gateway.container_id:
            detail = gateway.problem if gateway is not None else "component is absent"
            raise CycloError(
                "gateway component is not ready; run `cyclo repair`"
                + (f" ({detail})" if detail else "")
            )
        if gateway.problem:
            raise CycloError(
                "gateway component failed DComp verification; run `cyclo repair`"
                f" ({gateway.problem})"
            )
        if require_ready and (
            gateway.status != "running" or gateway.health != "healthy"
        ):
            raise CycloError(
                "gateway component is not running and healthy; "
                "run `cyclo gateway restart`"
            )
        return status, gateway


def _login_request(
    arguments: Sequence[str],
    environment: Mapping[str, str],
    *,
    input_stream: TextIO,
) -> tuple[str, str, str, bool, str | None]:
    if not arguments or any(not item for item in arguments):
        raise CycloError("gateway login requires a provider")
    provider = arguments[0]
    account = ""
    authentication = "auto"
    interactive = True
    input_data: str | None = None
    seen_key_source = False
    index = 1
    while index < len(arguments):
        option = arguments[index]
        if option == "--as":
            index += 1
            if index >= len(arguments) or arguments[index].startswith("-"):
                raise CycloError("--as requires an account name")
            account = arguments[index]
        elif option == "--api-key-stdin":
            if seen_key_source:
                raise CycloError("use exactly one API-key source")
            seen_key_source = True
            authentication = "api_key"
            interactive = input_stream.isatty()
            if not interactive:
                value = input_stream.read(_MAX_API_KEY_CHARACTERS + 1)
                if len(value) > _MAX_API_KEY_CHARACTERS:
                    raise CycloError("API key on stdin is too large")
                if not value.strip():
                    raise CycloError("no API key on stdin")
                input_data = value.rstrip("\r\n") + "\n"
        elif option == "--api-key-env":
            if seen_key_source:
                raise CycloError("use exactly one API-key source")
            index += 1
            name = arguments[index] if index < len(arguments) else ""
            if _ENVIRONMENT_RE.fullmatch(name) is None:
                raise CycloError(
                    "--api-key-env requires an environment variable name"
                )
            value = environment.get(name)
            if not value:
                raise CycloError(f"environment variable {name} is empty or unset")
            seen_key_source = True
            authentication = "api_key"
            interactive = False
            input_data = value + "\n"
        else:
            raise CycloError(f"unknown gateway login option: {option}")
        index += 1
    return provider, account, authentication, interactive, input_data


def _format_providers(providers: Sequence[Mapping[str, object]]) -> str:
    rows: list[tuple[str, str, str, str]] = []
    for provider in providers:
        identifier = str(provider["id"])
        description = str(provider["description"])
        oauth = provider["oauth"] is True
        api_key = provider["api_key"] is True
        authentication = (
            "oauth or api-key" if oauth and api_key else "oauth" if oauth else "api-key"
        )
        command = f"cyclo gateway login {identifier}"
        rows.append((identifier, description, authentication, command))
    headers = ("PROVIDER", "DESCRIPTION", "AUTH", "LOGIN COMMAND")
    widths = [
        max([len(headers[index]), *(len(row[index]) for row in rows)])
        for index in range(len(headers))
    ]

    def line(values: Sequence[str]) -> str:
        return "  ".join(
            value.ljust(widths[index]) for index, value in enumerate(values)
        ).rstrip()

    return "\n".join(
        (
            "Supported gateway providers (login creates an account in the credential store):",
            line(headers),
            line(tuple("-" * width for width in widths)),
            *(line(row) for row in rows),
            "",
            "Use --as NAME to give an account a distinct catalogue prefix.",
            "Login selects OAuth when available, otherwise Pi's native "
            "API-key or ambient setup.",
            "Use --api-key-stdin or --api-key-env for a specific API-key "
            "login; piped input supplies one secret.",
            "OAuth URLs and device codes use the attached terminal; no login "
            "is needed to list this table.",
        )
    )

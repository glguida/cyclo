from __future__ import annotations

import json
import os
import re
import select
import shutil
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator, Mapping, TextIO

from .errors import CycloError
from .state import StateStore


DCOMP_API_VERSION = 2
DCOMP_MIN_VERSION = "0.2.0"
DCOMP_EXECUTABLE_ENV = "CYCLO_DCOMP"
_DCOMP_MIN_VERSION_CORE = (0, 2, 0)
_SEMANTIC_VERSION_RE = re.compile(
    r"^(0|[1-9][0-9]*)\."
    r"(0|[1-9][0-9]*)\."
    r"(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


@dataclass(frozen=True)
class DCompVersion:
    version: str
    api_version: int


@dataclass(frozen=True)
class DCompPublishedPort:
    protocol: str
    host_ip: str
    host_port: int
    container_port: int


@dataclass(frozen=True)
class DCompComponentStatus:
    name: str
    container_id: str
    status: str
    health: str
    exit_code: int
    problem: str
    published_ports: tuple[DCompPublishedPort, ...]


@dataclass(frozen=True)
class DCompNetworkStatus:
    key: str
    id: str
    internal: bool
    problem: str


@dataclass(frozen=True)
class DCompProxyStatus:
    instance_id: str = ""
    digest: str | None = None
    pid: int = 0
    ready: bool = False
    inputs: int = 0
    outputs: int = 0
    active_connections: int = 0
    problem: str = ""


@dataclass(frozen=True)
class DCompStatus:
    api_version: int
    name: str
    desired: bool
    operational: bool
    digest: str
    operation: str
    phase: str
    networks: tuple[DCompNetworkStatus, ...]
    components: tuple[DCompComponentStatus, ...]
    proxy: DCompProxyStatus = field(default_factory=DCompProxyStatus)
    retiring_networks: tuple[DCompNetworkStatus, ...] = ()
    retiring_components: tuple[DCompComponentStatus, ...] = ()

    def component(self, name: str) -> DCompComponentStatus | None:
        return next(
            (component for component in self.components if component.name == name),
            None,
        )


class DCompClient:
    """The complete Cyclo boundary to the external dcomp executable."""

    def __init__(
        self,
        store: StateStore,
        *,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        self.store = store
        self.state_root = store.root / "dcomp"
        self.runtime_root = store.root / "dcomp-runtime"
        self._environment = dict(
            os.environ if environment is None else environment
        )
        self.executable = _find_executable(self._environment)
        bound_endpoint = store.bound_docker_endpoint
        if bound_endpoint is not None:
            self._environment["DOCKER_HOST"] = bound_endpoint
            # A selected Docker context must not override this Cyclo
            # runtime's durable daemon binding.
            self._environment.pop("DOCKER_CONTEXT", None)
        self._compatible_version: DCompVersion | None = None

    def bind_docker(self, endpoint: str) -> None:
        """Pin every later DComp command to Cyclo's durable Docker endpoint."""

        existing = self._environment.get("DOCKER_HOST")
        if existing is not None and existing != endpoint:
            raise CycloError(
                "DComp client is already bound to another Docker endpoint"
            )
        self._environment["DOCKER_HOST"] = endpoint
        self._environment.pop("DOCKER_CONTEXT", None)

    def version(self) -> DCompVersion:
        process = self._run(
            ["version", "--json"],
            action="version",
            stateful=False,
        )
        payload = _json_object(process.stdout, "dcomp version")
        version = _string(payload, "version", "dcomp version")
        api_version = _integer(payload, "api_version", "dcomp version")
        if not version:
            raise CycloError("invalid dcomp version response: version is empty")
        return DCompVersion(version=version, api_version=api_version)

    def check(self, system_file: str | os.PathLike[str]) -> None:
        self.require_compatible()
        self._run(["check", os.fspath(system_file)], action="check")

    def up(self, system_file: str | os.PathLike[str]) -> None:
        self.require_compatible()
        self._run(["up", os.fspath(system_file)], action="up")

    def status(self, name: str) -> DCompStatus:
        self.require_compatible()
        process = self._run(
            ["status", "--json", name],
            action="status",
            accepted_returncodes=(0, 1),
        )
        try:
            status = _status_from_json(process.stdout)
        except CycloError as exc:
            if process.stderr:
                detail = _command_detail(process)
                raise CycloError(
                    _command_failure("status", process.returncode, detail)
                ) from exc
            raise
        if status.name != name:
            raise CycloError(
                "invalid dcomp status response: "
                f"requested {name!r}, received {status.name!r}"
            )
        expected_returncode = 0 if status.operational else 1
        if process.returncode != expected_returncode:
            raise CycloError(
                "invalid dcomp status response: operational state and "
                "exit status disagree"
            )
        return status

    def volume(self, system: str, component: str, logical_name: str) -> str:
        """Resolve one verified DComp-owned volume to its opaque Docker name."""

        self.require_compatible()
        process = self._run(
            ["volume", "--json", system, component, logical_name],
            action="volume",
        )
        source = "dcomp volume"
        payload = _json_object(process.stdout, source)
        expected_fields = {
            "api_version",
            "system",
            "component",
            "logical_name",
            "name",
        }
        if set(payload) != expected_fields:
            missing = sorted(expected_fields - set(payload))
            unknown = sorted(set(payload) - expected_fields)
            details = []
            if missing:
                details.append(f"missing {', '.join(missing)}")
            if unknown:
                details.append(f"unknown {', '.join(unknown)}")
            raise CycloError(
                "invalid dcomp volume response: " + "; ".join(details)
            )
        api_version = _integer(payload, "api_version", source)
        if api_version != DCOMP_API_VERSION:
            raise CycloError(
                "incompatible dcomp volume API: "
                f"need {DCOMP_API_VERSION}, found {api_version}"
            )
        returned_system = _string(payload, "system", source)
        returned_component = _string(payload, "component", source)
        returned_logical_name = _string(payload, "logical_name", source)
        if (
            returned_system != system
            or returned_component != component
            or returned_logical_name != logical_name
        ):
            raise CycloError(
                "invalid dcomp volume response: requested "
                f"{system}.{component}.{logical_name}, received "
                f"{returned_system}.{returned_component}."
                f"{returned_logical_name}"
            )
        name = _string(payload, "name", source)
        if not name:
            raise CycloError("invalid dcomp volume response: name is empty")
        return name

    def restart(self, name: str, *components: str) -> None:
        self.require_compatible()
        self._run(
            ["restart", name, *components],
            action="restart",
        )

    def logs(
        self,
        name: str,
        *components: str,
        follow: bool = False,
        output: TextIO | None = None,
    ) -> None:
        self.require_compatible()
        arguments = ["logs"]
        if follow:
            arguments.append("--follow")
        arguments.append(name)
        arguments.extend(components)
        self._run(
            arguments,
            action="logs",
            stdout=output,
        )

    @contextmanager
    def attach(
        self,
        system: str,
        component: str,
        *,
        input_data: str | None = None,
        ready_timeout: float = 10.0,
    ) -> Iterator[None]:
        """Attach this process's fd 0/1/2 to one verified DComp component."""

        self.require_compatible()
        if (
            not isinstance(ready_timeout, (int, float))
            or isinstance(ready_timeout, bool)
            or not 0 < ready_timeout < float("inf")
        ):
            raise CycloError("DComp attachment timeout must be positive and finite")
        ready_read, ready_write = os.pipe()
        command = [
            self.executable,
            "--state-root",
            os.fspath(self.state_root),
            "--runtime-root",
            os.fspath(self.runtime_root),
            "attach",
            "--ready-fd",
            str(ready_write),
            system,
            component,
        ]
        process: subprocess.Popen[bytes] | None = None
        try:
            try:
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.PIPE if input_data is not None else None,
                    stdout=None,
                    stderr=None,
                    env=self._environment,
                    pass_fds=(ready_write,),
                )
            except (ValueError, OSError) as exc:
                raise CycloError(f"cannot run dcomp attach: {exc}") from exc
            finally:
                os.close(ready_write)
                ready_write = -1
            if process.stdin is not None:
                assert input_data is not None
                try:
                    process.stdin.write(input_data.encode("utf-8"))
                    process.stdin.flush()
                except (BrokenPipeError, OSError) as exc:
                    raise CycloError(
                        "dcomp attach closed before accepting standard input"
                    ) from exc
            _wait_attachment_ready(
                process,
                ready_read,
                float(ready_timeout),
            )
            yield
        finally:
            if ready_write >= 0:
                os.close(ready_write)
            os.close(ready_read)
            if process is not None:
                if process.stdin is not None:
                    try:
                        process.stdin.close()
                    except (BrokenPipeError, OSError):
                        pass
                _stop_attachment(process)

    def down(self, name: str) -> None:
        self.require_compatible()
        self._run(["down", name], action="down")

    def resume(self, name: str) -> None:
        self.require_compatible()
        self._run(["resume", name], action="resume")

    def abort(self, name: str) -> None:
        self.require_compatible()
        self._run(["abort", name], action="abort")

    def require_compatible(self) -> DCompVersion:
        """Require the machine API and lifecycle semantics Cyclo depends on."""

        if self._compatible_version is not None:
            return self._compatible_version
        version = self.version()
        if version.api_version != DCOMP_API_VERSION:
            raise CycloError(
                "incompatible dcomp machine API: "
                f"need {DCOMP_API_VERSION}, found {version.api_version} "
                f"in dcomp {version.version}"
            )
        if not _meets_minimum_version(version.version):
            raise CycloError(
                f"dcomp {version.version} is too old; Cyclo requires dcomp "
                f">= {DCOMP_MIN_VERSION} (machine API {DCOMP_API_VERSION})"
            )
        self._compatible_version = version
        return version

    def _run(
        self,
        arguments: list[str],
        *,
        action: str,
        stateful: bool = True,
        accepted_returncodes: tuple[int, ...] = (0,),
        stdout: TextIO | None | int = subprocess.PIPE,
    ) -> subprocess.CompletedProcess[str]:
        command = [self.executable]
        if stateful:
            command.extend([
                "--state-root",
                os.fspath(self.state_root),
                "--runtime-root",
                os.fspath(self.runtime_root),
            ])
        command.extend(arguments)
        try:
            process = subprocess.run(
                command,
                check=False,
                text=True,
                stdin=None,
                stdout=stdout,
                stderr=subprocess.PIPE,
                env=self._environment,
            )
        except FileNotFoundError as exc:
            raise CycloError(
                f"cannot run dcomp {action}: executable is unavailable"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise CycloError(f"dcomp {action} timed out") from exc
        except ValueError as exc:
            raise CycloError(f"cannot run dcomp {action}: {exc}") from exc
        except OSError as exc:
            raise CycloError(f"cannot run dcomp {action}: {exc}") from exc
        if process.returncode not in accepted_returncodes:
            detail = _command_detail(process)
            raise CycloError(
                _command_failure(action, process.returncode, detail)
            )
        return process


def _find_executable(environment: Mapping[str, str]) -> str:
    override = environment.get(DCOMP_EXECUTABLE_ENV)
    if override is not None and not override:
        raise CycloError(f"{DCOMP_EXECUTABLE_ENV} is empty")
    requested = override or "dcomp"
    executable = shutil.which(requested, path=environment.get("PATH"))
    if executable is None:
        if override is not None:
            raise CycloError(
                f"dcomp executable from {DCOMP_EXECUTABLE_ENV} was not found: "
                f"{override}"
            )
        raise CycloError(
            "dcomp is not installed or not on PATH; set CYCLO_DCOMP to its "
            "executable"
        )
    return os.path.realpath(executable)


def _wait_attachment_ready(
    process: subprocess.Popen[bytes],
    descriptor: int,
    timeout: float,
) -> None:
    deadline = time.monotonic() + timeout
    while True:
        status = process.poll()
        if status is not None:
            raise CycloError(
                _command_failure("attach", status, "attachment ended before ready")
            )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CycloError("dcomp attach timed out before Docker was ready")
        try:
            readable, _, _ = select.select([descriptor], [], [], remaining)
        except (OSError, ValueError) as exc:
            raise CycloError(f"cannot wait for dcomp attachment: {exc}") from exc
        if not readable:
            raise CycloError("dcomp attach timed out before Docker was ready")
        try:
            marker = os.read(descriptor, 1)
        except OSError as exc:
            raise CycloError(f"cannot read dcomp attachment readiness: {exc}") from exc
        if marker == b"\x01":
            return
        if not marker:
            try:
                status = process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                status = process.poll()
            detail = "attachment ended before ready"
            raise CycloError(
                _command_failure(
                    "attach",
                    status if status is not None else 1,
                    detail,
                )
            )
        raise CycloError("dcomp attach returned an invalid readiness marker")


def _stop_attachment(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=5.0)
        except subprocess.TimeoutExpired as exc:
            raise CycloError("dcomp attach did not stop") from exc


def _meets_minimum_version(value: str) -> bool:
    match = _SEMANTIC_VERSION_RE.fullmatch(value)
    if match is None:
        raise CycloError(
            f"invalid dcomp version response: version is not semantic: {value!r}"
        )
    core = tuple(int(match.group(index)) for index in range(1, 4))
    prerelease = match.group(4)
    return core > _DCOMP_MIN_VERSION_CORE or (
        core == _DCOMP_MIN_VERSION_CORE and prerelease is None
    )


def _command_detail(process: subprocess.CompletedProcess[str]) -> str:
    raw = process.stderr or process.stdout or ""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].startswith("error:"):
            lines = lines[index:]
            lines[0] = lines[0].removeprefix("error:").lstrip()
            break
    return "\n".join(line for line in lines if line)[:2048]


def _command_failure(action: str, status: int, detail: str) -> str:
    message = f"dcomp {action} failed with status {status}"
    if not detail:
        return message
    indented = "\n".join(f"  {line}" for line in detail.splitlines())
    return f"{message}:\n{indented}"


def _json_object(raw: str | None, source: str) -> dict[str, object]:
    try:
        value = json.loads(raw or "")
    except (json.JSONDecodeError, TypeError) as exc:
        raise CycloError(
            f"invalid {source} response: expected one JSON object"
        ) from exc
    if not isinstance(value, dict):
        raise CycloError(f"invalid {source} response: expected one JSON object")
    return value


def _string(value: Mapping[str, object], key: str, source: str) -> str:
    result = value.get(key)
    if not isinstance(result, str):
        raise CycloError(f"invalid {source} response: {key} must be a string")
    return result


def _optional_string(
    value: Mapping[str, object],
    key: str,
    source: str,
) -> str | None:
    if key not in value:
        return None
    return _string(value, key, source)


def _integer(value: Mapping[str, object], key: str, source: str) -> int:
    result = value.get(key)
    if type(result) is not int:
        raise CycloError(f"invalid {source} response: {key} must be an integer")
    return result


def _boolean(value: Mapping[str, object], key: str, source: str) -> bool:
    result = value.get(key)
    if type(result) is not bool:
        raise CycloError(f"invalid {source} response: {key} must be a boolean")
    return result


def _array(
    value: Mapping[str, object],
    key: str,
    source: str,
) -> list[object]:
    result = value.get(key)
    if not isinstance(result, list):
        raise CycloError(f"invalid {source} response: {key} must be an array")
    return result


def _optional_array(
    value: Mapping[str, object],
    key: str,
    source: str,
) -> list[object]:
    if key not in value:
        return []
    return _array(value, key, source)


def _nested_object(value: object, source: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise CycloError(f"invalid {source} response: expected an object")
    return value


def _status_from_json(raw: str | None) -> DCompStatus:
    source = "dcomp status"
    payload = _json_object(raw, source)
    api_version = _integer(payload, "api_version", source)
    if api_version != DCOMP_API_VERSION:
        raise CycloError(
            "incompatible dcomp status API: "
            f"need {DCOMP_API_VERSION}, found {api_version}"
        )

    networks = tuple(
        _network_from_object(item, index)
        for index, item in enumerate(_array(payload, "networks", source))
    )
    components = tuple(
        _component_from_object(item, index)
        for index, item in enumerate(_array(payload, "components", source))
    )
    retiring_networks = tuple(
        _network_from_object(item, index, collection="retiring_networks")
        for index, item in enumerate(
            _optional_array(payload, "retiring_networks", source)
        )
    )
    retiring_components = tuple(
        _component_from_object(item, index, collection="retiring_components")
        for index, item in enumerate(
            _optional_array(payload, "retiring_components", source)
        )
    )
    _require_unique((network.key for network in networks), "network keys")
    _require_unique((component.name for component in components), "component names")
    _require_unique(
        (network.key for network in retiring_networks),
        "retiring network keys",
    )
    _require_unique(
        (component.name for component in retiring_components),
        "retiring component names",
    )
    return DCompStatus(
        api_version=api_version,
        name=_string(payload, "name", source),
        desired=_boolean(payload, "desired", source),
        operational=_boolean(payload, "operational", source),
        digest=_string(payload, "digest", source),
        operation=_string(payload, "operation", source),
        phase=_string(payload, "phase", source),
        networks=networks,
        components=components,
        proxy=_proxy_from_object(payload.get("proxy")),
        retiring_networks=retiring_networks,
        retiring_components=retiring_components,
    )


def _proxy_from_object(value: object) -> DCompProxyStatus:
    source = "dcomp status proxy"
    payload = _nested_object(value, source)
    return DCompProxyStatus(
        instance_id=_string(payload, "instance_id", source),
        digest=_optional_string(payload, "digest", source),
        pid=_nonnegative_integer(payload, "pid", source),
        ready=_boolean(payload, "ready", source),
        inputs=_nonnegative_integer(payload, "inputs", source),
        outputs=_nonnegative_integer(payload, "outputs", source),
        active_connections=_nonnegative_integer(
            payload,
            "active_connections",
            source,
        ),
        problem=_string(payload, "problem", source),
    )


def _network_from_object(
    value: object,
    index: int,
    *,
    collection: str = "networks",
) -> DCompNetworkStatus:
    source = f"dcomp status {collection}[{index}]"
    payload = _nested_object(value, source)
    return DCompNetworkStatus(
        key=_string(payload, "key", source),
        id=_string(payload, "id", source),
        internal=_boolean(payload, "internal", source),
        problem=_string(payload, "problem", source),
    )


def _component_from_object(
    value: object,
    index: int,
    *,
    collection: str = "components",
) -> DCompComponentStatus:
    source = f"dcomp status {collection}[{index}]"
    payload = _nested_object(value, source)
    ports = tuple(
        _published_port_from_object(
            item,
            index,
            port_index,
            collection=collection,
        )
        for port_index, item in enumerate(
            _array(payload, "published_ports", source)
        )
    )
    return DCompComponentStatus(
        name=_string(payload, "name", source),
        container_id=_string(payload, "container_id", source),
        status=_string(payload, "status", source),
        health=_string(payload, "health", source),
        exit_code=_integer(payload, "exit_code", source),
        problem=_string(payload, "problem", source),
        published_ports=ports,
    )


def _published_port_from_object(
    value: object,
    component_index: int,
    port_index: int,
    *,
    collection: str = "components",
) -> DCompPublishedPort:
    source = (
        f"dcomp status {collection}[{component_index}]"
        f".published_ports[{port_index}]"
    )
    payload = _nested_object(value, source)
    protocol = _string(payload, "protocol", source)
    if protocol not in {"tcp", "udp"}:
        raise CycloError(
            f"invalid {source} response: protocol must be tcp or udp"
        )
    host_port = _port(payload, "host_port", source, allow_zero=True)
    container_port = _port(payload, "container_port", source, allow_zero=False)
    return DCompPublishedPort(
        protocol=protocol,
        host_ip=_string(payload, "host_ip", source),
        host_port=host_port,
        container_port=container_port,
    )


def _port(
    value: Mapping[str, object],
    key: str,
    source: str,
    *,
    allow_zero: bool,
) -> int:
    port = _integer(value, key, source)
    minimum = 0 if allow_zero else 1
    if not minimum <= port <= 65535:
        raise CycloError(f"invalid {source} response: {key} is out of range")
    return port


def _nonnegative_integer(
    value: Mapping[str, object],
    key: str,
    source: str,
) -> int:
    result = _integer(value, key, source)
    if result < 0:
        raise CycloError(
            f"invalid {source} response: {key} must not be negative"
        )
    return result


def _require_unique(values: Iterable[str], description: str) -> None:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            raise CycloError(
                f"invalid dcomp status response: duplicate {description[:-1]} "
                f"{value!r}"
            )
        seen.add(value)

from __future__ import annotations

import io
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from cyclo.dcomp import (
    DCOMP_API_VERSION,
    DCOMP_MIN_VERSION,
    DCompClient,
    DCompComponentStatus,
    DCompNetworkStatus,
    DCompProxyStatus,
    DCompPublishedPort,
)
from cyclo.errors import CycloError
from cyclo.state import StateStore


VERSION = json.dumps(
    {"version": DCOMP_MIN_VERSION, "api_version": DCOMP_API_VERSION}
)


def status_json(*, operational: bool = True, name: str = "cyclo-test") -> str:
    return json.dumps(
        {
            "api_version": DCOMP_API_VERSION,
            "name": name,
            "desired": True,
            "operational": operational,
            "digest": "sha256:composition",
            "operation": "",
            "phase": "",
            "proxy": {
                "instance_id": "proxy-instance",
                "digest": "sha256:wiring",
                "pid": 1234,
                "ready": True,
                "inputs": 1,
                "outputs": 1,
                "active_connections": 1,
                "problem": "",
            },
            "networks": [
                {
                    "key": "component/team",
                    "id": "network-id",
                    "internal": False,
                    "problem": "",
                }
            ],
            "components": [
                {
                    "name": "team",
                    "container_id": "container-id",
                    "status": "running",
                    "health": "healthy",
                    "exit_code": 0,
                    "problem": "",
                    "published_ports": [
                        {
                            "protocol": "tcp",
                            "host_ip": "0.0.0.0",
                            "host_port": 49152,
                            "container_port": 4137,
                        }
                    ],
                }
            ],
        }
    )


def volume_json(
    *,
    system: str = "cyclo-test",
    component: str = "gateway",
    logical_name: str = "credentials",
    name: str = "opaque-docker-volume",
) -> str:
    return json.dumps(
        {
            "api_version": DCOMP_API_VERSION,
            "system": system,
            "component": component,
            "logical_name": logical_name,
            "name": name,
        }
    )


def install_fake_discovery(
    monkeypatch: pytest.MonkeyPatch,
    *,
    result: str | None = "/opt/dcomp/bin/dcomp",
) -> list[tuple[str, str | None]]:
    calls: list[tuple[str, str | None]] = []

    def which(command: str, *, path: str | None = None) -> str | None:
        calls.append((command, path))
        return result

    monkeypatch.setattr("cyclo.dcomp.shutil.which", which)
    return calls


def test_discovers_override_and_pins_state_and_docker_endpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    discovered = install_fake_discovery(monkeypatch)
    store = StateStore(tmp_path / "cyclo")
    store._docker_endpoint = "unix:///run/user/1000/docker.sock"
    calls: list[tuple[list[str], dict[str, object]]] = []

    def run(command: list[str], **options: object):
        calls.append((list(command), dict(options)))
        stdout = VERSION if command[-2:] == ["version", "--json"] else ""
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(subprocess, "run", run)
    client = DCompClient(
        store,
        environment={
            "PATH": "/custom/bin",
            "CYCLO_DCOMP": "dcomp-dev",
            "DOCKER_CONTEXT": "wrong-context",
        },
    )
    client.up(tmp_path / "system.dcomp")

    assert discovered == [("dcomp-dev", "/custom/bin")]
    assert client.executable == "/opt/dcomp/bin/dcomp"
    assert calls[0][0] == ["/opt/dcomp/bin/dcomp", "version", "--json"]
    assert calls[1][0] == [
        "/opt/dcomp/bin/dcomp",
        "--state-root",
        str(tmp_path / "cyclo" / "dcomp"),
        "--runtime-root",
        str(tmp_path / "cyclo" / "dcomp-runtime"),
        "up",
        str(tmp_path / "system.dcomp"),
    ]
    for _command, options in calls:
        environment = options["env"]
        assert isinstance(environment, dict)
        assert environment["DOCKER_HOST"] == "unix:///run/user/1000/docker.sock"
        assert "DOCKER_CONTEXT" not in environment


def test_endpoint_can_be_bound_after_client_construction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    environments = []

    def run(command, **options):
        environments.append(options["env"])
        return subprocess.CompletedProcess(command, 0, VERSION, "")

    monkeypatch.setattr(subprocess, "run", run)
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin", "DOCKER_CONTEXT": "ambient"},
    )
    client.bind_docker("unix:///run/docker.sock")
    client.version()

    assert environments[0]["DOCKER_HOST"] == "unix:///run/docker.sock"
    assert "DOCKER_CONTEXT" not in environments[0]


def test_uses_path_without_any_repository_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    discovered = install_fake_discovery(monkeypatch, result=None)

    with pytest.raises(CycloError, match="not installed or not on PATH"):
        DCompClient(
            StateStore(tmp_path / "state"),
            environment={"PATH": "/usr/bin"},
        )

    assert discovered == [("dcomp", "/usr/bin")]


def test_empty_or_missing_override_fails_clearly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch, result=None)
    with pytest.raises(CycloError, match="CYCLO_DCOMP is empty"):
        DCompClient(
            StateStore(tmp_path / "empty"),
            environment={"PATH": "/usr/bin", "CYCLO_DCOMP": ""},
        )

    with pytest.raises(CycloError, match="from CYCLO_DCOMP was not found"):
        DCompClient(
            StateStore(tmp_path / "missing"),
            environment={"PATH": "/usr/bin", "CYCLO_DCOMP": "/missing/dcomp"},
        )


def test_rejects_incompatible_or_malformed_machine_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    replies = iter(
        [
            json.dumps({"version": "9.0.0", "api_version": 3}),
            "dcomp version 0.1.0",
        ]
    )

    def run(command: list[str], **_options: object):
        return subprocess.CompletedProcess(command, 0, next(replies), "")

    monkeypatch.setattr(subprocess, "run", run)
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )
    with pytest.raises(CycloError, match="incompatible dcomp machine API"):
        client.check(tmp_path / "system.dcomp")
    with pytest.raises(CycloError, match="expected one JSON object"):
        client.check(tmp_path / "system.dcomp")


@pytest.mark.parametrize("version", ("0.1.2", "0.1.99", "0.2.0-alpha.1"))
def test_rejects_dcomp_below_required_minimum_before_stateful_use(
    version: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    commands: list[list[str]] = []

    def run(command: list[str], **_options: object):
        commands.append(list(command))
        return subprocess.CompletedProcess(
            command,
            0,
            json.dumps({"version": version, "api_version": DCOMP_API_VERSION}),
            "",
        )

    monkeypatch.setattr(subprocess, "run", run)
    state = tmp_path / "state"
    client = DCompClient(StateStore(state), environment={"PATH": "/bin"})

    with pytest.raises(CycloError, match=r"requires dcomp >= 0\.2\.0"):
        client.up(tmp_path / "system.dcomp")

    assert commands == [["/opt/dcomp/bin/dcomp", "version", "--json"]]
    assert not state.exists()


@pytest.mark.parametrize("version", ("0.2.0", "0.2.0+local.2", "0.3.0"))
def test_accepts_minimum_and_newer_semantic_dcomp_versions(
    version: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_options: subprocess.CompletedProcess(
            command,
            0,
            json.dumps({"version": version, "api_version": DCOMP_API_VERSION}),
            "",
        ),
    )
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )

    assert client.require_compatible().version == version


def test_rejects_nonsemantic_dcomp_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_options: subprocess.CompletedProcess(
            command,
            0,
            json.dumps({"version": "release-1", "api_version": DCOMP_API_VERSION}),
            "",
        ),
    )
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )

    with pytest.raises(CycloError, match="version is not semantic"):
        client.require_compatible()


def test_parses_typed_machine_status_and_accepts_degraded_exit_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    commands: list[list[str]] = []

    def run(command: list[str], **_options: object):
        commands.append(list(command))
        if command[-2:] == ["version", "--json"]:
            return subprocess.CompletedProcess(command, 0, VERSION, "")
        return subprocess.CompletedProcess(
            command,
            1,
            status_json(operational=False),
            "",
        )

    monkeypatch.setattr(subprocess, "run", run)
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )
    status = client.status("cyclo-test")

    assert not status.operational
    assert status.proxy == DCompProxyStatus(
        instance_id="proxy-instance",
        digest="sha256:wiring",
        pid=1234,
        ready=True,
        inputs=1,
        outputs=1,
        active_connections=1,
        problem="",
    )
    assert status.networks == (
        DCompNetworkStatus(
            key="component/team",
            id="network-id",
            internal=False,
            problem="",
        ),
    )
    assert status.components == (
        DCompComponentStatus(
            name="team",
            container_id="container-id",
            status="running",
            health="healthy",
            exit_code=0,
            problem="",
            published_ports=(
                DCompPublishedPort(
                    protocol="tcp",
                    host_ip="0.0.0.0",
                    host_port=49152,
                    container_port=4137,
                ),
            ),
        ),
    )
    assert status.component("team") == status.components[0]
    assert status.component("missing") is None
    assert commands[1] == [
        "/opt/dcomp/bin/dcomp",
        "--state-root",
        str(tmp_path / "state" / "dcomp"),
        "--runtime-root",
        str(tmp_path / "state" / "dcomp-runtime"),
        "status",
        "--json",
        "cyclo-test",
    ]


def test_status_accepts_omitted_unconverged_proxy_digest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    payload = {
        "api_version": DCOMP_API_VERSION,
        "name": "cyclo-test",
        "desired": False,
        "operational": False,
        "digest": "",
        "operation": "",
        "phase": "",
        "proxy": {
            "instance_id": "",
            "pid": 0,
            "ready": False,
            "inputs": 0,
            "outputs": 0,
            "active_connections": 0,
            "problem": "",
        },
        "networks": [],
        "components": [],
    }
    replies = iter(
        (
            subprocess.CompletedProcess([], 0, VERSION, ""),
            subprocess.CompletedProcess([], 1, json.dumps(payload), ""),
        )
    )
    monkeypatch.setattr(subprocess, "run", lambda *_args, **_options: next(replies))
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )

    status = client.status("cyclo-test")

    assert status.proxy.digest is None


def test_status_rejects_nonstring_present_proxy_digest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    payload = json.loads(status_json())
    payload["proxy"]["digest"] = None
    replies = iter((VERSION, json.dumps(payload)))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_options: subprocess.CompletedProcess(
            command, 0, next(replies), ""
        ),
    )
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )

    with pytest.raises(CycloError, match="proxy response: digest must be a string"):
        client.status("cyclo-test")


def test_resolves_verified_volume_through_machine_api(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    commands: list[list[str]] = []

    def run(command: list[str], **_options: object):
        commands.append(list(command))
        stdout = (
            VERSION
            if command[-2:] == ["version", "--json"]
            else volume_json()
        )
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(subprocess, "run", run)
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )

    assert (
        client.volume("cyclo-test", "gateway", "credentials")
        == "opaque-docker-volume"
    )
    assert commands[1] == [
        "/opt/dcomp/bin/dcomp",
        "--state-root",
        str(tmp_path / "state" / "dcomp"),
        "--runtime-root",
        str(tmp_path / "state" / "dcomp-runtime"),
        "volume",
        "--json",
        "cyclo-test",
        "gateway",
        "credentials",
    ]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"api_version": 1}, "incompatible dcomp volume API"),
        ({"system": "other"}, "requested cyclo-test.gateway.credentials"),
        ({"name": ""}, "name is empty"),
        ({"name": 7}, "name must be a string"),
        ({"extra": True}, "unknown extra"),
    ],
)
def test_volume_fails_closed_on_invalid_machine_data(
    change: dict[str, object],
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    payload = json.loads(volume_json())
    payload.update(change)
    replies = iter((VERSION, json.dumps(payload)))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_options: subprocess.CompletedProcess(
            command, 0, next(replies), ""
        ),
    )
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )

    with pytest.raises(CycloError, match=message):
        client.volume("cyclo-test", "gateway", "credentials")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"api_version": 1}, "incompatible dcomp status API"),
        ({"name": "other"}, "requested 'cyclo-test', received 'other'"),
        ({"components": {}}, "components must be an array"),
        ({"desired": 1}, "desired must be a boolean"),
    ],
)
def test_status_fails_closed_on_invalid_machine_data(
    change: dict[str, object],
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    payload = json.loads(status_json())
    payload.update(change)
    replies = iter((VERSION, json.dumps(payload)))

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_options: subprocess.CompletedProcess(
            command, 0, next(replies), ""
        ),
    )
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )
    with pytest.raises(CycloError, match=message):
        client.status("cyclo-test")


def test_status_requires_exit_code_to_match_operational_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    replies = iter((VERSION, status_json(operational=True)))
    returncodes = iter((0, 1))

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_options: subprocess.CompletedProcess(
            command, next(returncodes), next(replies), ""
        ),
    )
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )
    with pytest.raises(CycloError, match="exit status disagree"):
        client.status("cyclo-test")


def test_all_control_methods_use_argv_and_check_api_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    commands: list[list[str]] = []

    def run(command: list[str], **_options: object):
        commands.append(list(command))
        stdout = VERSION if command[-2:] == ["version", "--json"] else ""
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(subprocess, "run", run)
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )
    definition = tmp_path / "system with spaces.dcomp"
    client.check(definition)
    client.up(definition)
    client.restart("cyclo-test")
    client.restart("cyclo-test", "gateway", "team")
    client.down("cyclo-test")
    client.resume("cyclo-test")
    client.abort("cyclo-test")

    prefix = [
        "/opt/dcomp/bin/dcomp",
        "--state-root",
        str(tmp_path / "state" / "dcomp"),
        "--runtime-root",
        str(tmp_path / "state" / "dcomp-runtime"),
    ]
    assert commands == [
        ["/opt/dcomp/bin/dcomp", "version", "--json"],
        [*prefix, "check", str(definition)],
        [*prefix, "up", str(definition)],
        [*prefix, "restart", "cyclo-test"],
        [*prefix, "restart", "cyclo-test", "gateway", "team"],
        [*prefix, "down", "cyclo-test"],
        [*prefix, "resume", "cyclo-test"],
        [*prefix, "abort", "cyclo-test"],
    ]


def test_logs_stream_to_requested_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    calls: list[tuple[list[str], object]] = []
    output = io.StringIO()

    def run(command: list[str], **options: object):
        calls.append((list(command), options["stdout"]))
        stdout = VERSION if command[-2:] == ["version", "--json"] else None
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(subprocess, "run", run)
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )
    client.logs("cyclo-test", "team", follow=True, output=output)

    assert calls[-1] == (
        [
            "/opt/dcomp/bin/dcomp",
            "--state-root",
            str(tmp_path / "state" / "dcomp"),
            "--runtime-root",
            str(tmp_path / "state" / "dcomp-runtime"),
            "logs",
            "--follow",
            "cyclo-test",
            "team",
        ],
        output,
    )


def test_attach_uses_inherited_ready_descriptor_and_keeps_secret_off_argv(
    tmp_path: Path,
) -> None:
    executable = tmp_path / "fake-dcomp"
    log = tmp_path / "attach.json"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, signal, sys, time\n"
        "if sys.argv[1:] == ['version', '--json']:\n"
        "    print(json.dumps({'version': '0.2.0', 'api_version': 2}))\n"
        "    raise SystemExit(0)\n"
        "args = sys.argv[1:]\n"
        "fd = int(args[args.index('--ready-fd') + 1])\n"
        "os.write(fd, b'\\x01')\n"
        "os.close(fd)\n"
        "value = sys.stdin.readline()\n"
        "with open(os.environ['ATTACH_LOG'], 'w', encoding='utf-8') as stream:\n"
        "    json.dump({'argv': args, 'stdin': value}, stream)\n"
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit(130))\n"
        "while True:\n"
        "    time.sleep(1)\n",
        encoding="utf-8",
    )
    executable.chmod(0o700)
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={
            "PATH": os.environ.get("PATH", ""),
            "CYCLO_DCOMP": str(executable),
            "ATTACH_LOG": str(log),
        },
    )

    with client.attach(
        "cyclo-test",
        "gateway",
        input_data="private\n",
    ):
        deadline = time.monotonic() + 2
        while not log.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert log.exists()

    document = json.loads(log.read_text(encoding="utf-8"))
    assert document["argv"][:5] == [
        "--state-root",
        str(tmp_path / "state" / "dcomp"),
        "--runtime-root",
        str(tmp_path / "state" / "dcomp-runtime"),
        "attach",
    ]
    assert document["argv"][-2:] == ["cyclo-test", "gateway"]
    assert document["stdin"] == "private\n"
    assert "private" not in repr(document["argv"])


def test_status_command_error_does_not_masquerade_as_degraded_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    calls = 0

    def run(command: list[str], **_options: object):
        nonlocal calls
        calls += 1
        if calls == 1:
            return subprocess.CompletedProcess(command, 0, VERSION, "")
        return subprocess.CompletedProcess(
            command,
            1,
            "",
            "cannot inspect Docker daemon",
        )

    monkeypatch.setattr(subprocess, "run", run)
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )
    with pytest.raises(CycloError, match="cannot inspect Docker daemon"):
        client.status("cyclo-test")


def test_failed_operation_surfaces_terminal_error_without_progress(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    calls = 0

    def run(command: list[str], **_options: object):
        nonlocal calls
        calls += 1
        if calls == 1:
            return subprocess.CompletedProcess(command, 0, VERSION, "")
        return subprocess.CompletedProcess(
            command,
            1,
            "",
            "created network component/service\n"
            "started component gateway\n"
            "error: start service: runtime rejected request\n",
        )

    monkeypatch.setattr(subprocess, "run", run)
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )

    with pytest.raises(CycloError) as failure:
        client.up(tmp_path / "system.dcomp")

    assert str(failure.value) == (
        "dcomp up failed with status 1:\n"
        "  start service: runtime rejected request"
    )


def test_failed_operation_preserves_unmarked_multiline_diagnostic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)
    calls = 0

    def run(command: list[str], **_options: object):
        nonlocal calls
        calls += 1
        if calls == 1:
            return subprocess.CompletedProcess(command, 0, VERSION, "")
        return subprocess.CompletedProcess(
            command,
            2,
            "",
            "bad configuration\nwith context\n",
        )

    monkeypatch.setattr(subprocess, "run", run)
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )

    with pytest.raises(CycloError) as failure:
        client.check(tmp_path / "system.dcomp")

    assert str(failure.value) == (
        "dcomp check failed with status 2:\n"
        "  bad configuration\n"
        "  with context"
    )


@pytest.mark.parametrize("failure", ("exit", "missing", "os-error", "invalid"))
def test_subprocess_failures_are_cyclo_errors(
    failure: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_discovery(monkeypatch)

    def run(command: list[str], **_options: object):
        if failure == "exit":
            return subprocess.CompletedProcess(
                command,
                2,
                "",
                "bad configuration\nwith context",
            )
        if failure == "missing":
            raise FileNotFoundError(command[0])
        if failure == "os-error":
            raise OSError("cannot execute")
        raise ValueError("embedded null byte")

    monkeypatch.setattr(subprocess, "run", run)
    client = DCompClient(
        StateStore(tmp_path / "state"),
        environment={"PATH": "/bin"},
    )
    with pytest.raises(CycloError, match="dcomp version"):
        client.version()

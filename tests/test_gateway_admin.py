from __future__ import annotations

import io
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from cyclo.dcomp import (
    DCompComponentStatus,
    DCompPublishedPort,
    DCompProxyStatus,
    DCompStatus,
)
from cyclo.errors import CycloError
from cyclo.gateway_admin import GatewayAdmin
from cyclo.runtime import CycloRuntime
from cyclo.state import StateStore


VOLUME_NAME = "opaque-volume-from-dcomp"
GATEWAY_PORT = 49152


def component(
    name: str = "gateway",
    *,
    container_id: str = "a" * 64,
    status: str = "running",
    health: str = "healthy",
    problem: str = "",
) -> DCompComponentStatus:
    return DCompComponentStatus(
        name=name,
        container_id=container_id,
        status=status,
        health=health,
        exit_code=0,
        problem=problem,
        published_ports=(
            DCompPublishedPort(
                protocol="tcp",
                host_ip="127.0.0.1",
                host_port=GATEWAY_PORT,
                container_port=8080,
            ),
        ),
    )


def status(
    *components: DCompComponentStatus,
    desired: bool = True,
    operation: str = "",
) -> DCompStatus:
    return DCompStatus(
        api_version=2,
        name="cyclo-test",
        desired=desired,
        operational=desired
        and not operation
        and all(
            item.status == "running" and item.health == "healthy"
            for item in components
        ),
        digest="a" * 64 if desired else "",
        operation=operation,
        phase="applying" if operation else "",
        networks=(),
        components=components,
        proxy=DCompProxyStatus(
            instance_id="proxy" if desired else "",
            digest="sha256:wiring" if desired else "",
            pid=1234 if desired else 0,
            ready=desired,
        ),
    )


class FakeTools:
    endpoint = None

    def __init__(self) -> None:
        self.deleted_volumes: list[str] = []

    def delete_released_volume(self, name: str) -> None:
        self.deleted_volumes.append(name)


class FakeStore:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.lock_depth = 0

    @contextmanager
    def locked(self, **options: object):
        self.calls.append(("lock", options))
        self.lock_depth += 1
        try:
            yield
        finally:
            self.lock_depth -= 1
            self.calls.append(("unlock",))


class FakeDComp:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    def require_compatible(self):
        return SimpleNamespace(version="0.2.0", api_version=2)

    @contextmanager
    def attach(
        self,
        system: str,
        component_name: str,
        *,
        input_data: str | None = None,
    ):
        self.calls.append(("attach", system, component_name, input_data))
        yield

    def volume(self, system: str, component_name: str, logical_name: str) -> str:
        self.calls.append(("volume", system, component_name, logical_name))
        return VOLUME_NAME

    def restart(self, name: str, *components: str) -> None:
        self.calls.append(("restart", name, *components))


class FakeRuntime:
    def __init__(
        self,
        observed: DCompStatus | None = None,
        *,
        waited: DCompStatus | None = None,
    ) -> None:
        self.observed = observed or status(component())
        self.waited = waited or status(component())
        self.status_calls = 0
        self.gateway_port_calls = 0
        self.shutdown_calls = 0
        self.dcomp = FakeDComp()
        self.store = FakeStore()
        self.tools = FakeTools()
        self.name = "cyclo-test"

    def status(self) -> DCompStatus:
        self.status_calls += 1
        return self.observed

    def gateway_port(self, selected: DCompStatus) -> int:
        assert selected is self.observed
        self.gateway_port_calls += 1
        return GATEWAY_PORT

    def wait_status(self) -> DCompStatus:
        return self.waited

    def shutdown(self) -> DCompStatus:
        self.shutdown_calls += 1
        return status(desired=False)


def test_discovery_is_one_read_only_component_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = FakeRuntime()
    calls: list[int] = []
    monkeypatch.setattr(
        "cyclo.gateway_client.list_login_providers",
        lambda port: calls.append(port)
        or (
            {
                "id": "openai-codex",
                "description": "OpenAI Codex subscription",
                "oauth": True,
                "api_key": False,
            },
        ),
    )

    output = GatewayAdmin(runtime).providers()  # type: ignore[arg-type]

    assert calls == [GATEWAY_PORT]
    assert "openai-codex" in output
    assert "cyclo gateway login openai-codex" in output
    assert runtime.status_calls == 1
    assert runtime.dcomp.calls == []


def test_usage_is_one_read_only_component_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = FakeRuntime()
    report = {"version": 1, "totals": {}, "by_provider": {}, "by_model": {}}
    monkeypatch.setattr(
        "cyclo.gateway_client.get_usage",
        lambda port: report if port == GATEWAY_PORT else None,
    )

    assert GatewayAdmin(runtime).usage() is report  # type: ignore[arg-type]
    assert runtime.status_calls == 1
    assert runtime.dcomp.calls == []


def test_api_key_environment_uses_component_stdin_and_admin_rpc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = FakeRuntime()
    output = io.StringIO()
    calls: list[tuple[object, ...]] = []

    def login(port: int, provider: str, **options: object):
        calls.append((port, provider, options))
        return {"account": "work", "authentication": "api_key"}

    monkeypatch.setattr("cyclo.gateway_client.login", login)
    GatewayAdmin(runtime, output=output).login(  # type: ignore[arg-type]
        ("openai", "--as", "work", "--api-key-env", "SECRET"),
        environment={"SECRET": "private"},
    )

    assert runtime.dcomp.calls == [
        ("attach", "cyclo-test", "gateway", "private\n"),
    ]
    assert calls == [
        (
            GATEWAY_PORT,
            "openai",
            {
                "account": "work",
                "authentication": "api_key",
                "interactive": False,
            },
        )
    ]
    assert "private" not in repr(calls)
    assert output.getvalue() == "stored api_key credential for work\n"


def test_piped_api_key_is_line_framed_for_component_stdin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = FakeRuntime()
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        "cyclo.gateway_client.login",
        lambda _port, _provider, **options: calls.append(options)
        or {"account": "openai", "authentication": "api_key"},
    )

    GatewayAdmin(
        runtime,  # type: ignore[arg-type]
        input_stream=io.StringIO("piped-key-without-newline"),
        output=io.StringIO(),
    ).login(("openai", "--api-key-stdin"))

    assert runtime.dcomp.calls == [
        ("attach", "cyclo-test", "gateway", "piped-key-without-newline\n"),
    ]
    assert calls == [
        {"account": "", "authentication": "api_key", "interactive": False}
    ]


def test_oauth_login_inherits_stdio_and_does_not_restart_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = FakeRuntime()
    monkeypatch.setattr(
        "cyclo.gateway_client.login",
        lambda port, provider, **options: {
            "account": provider,
            "authentication": "oauth",
        },
    )

    GatewayAdmin(runtime, output=io.StringIO()).login(  # type: ignore[arg-type]
        ("openai-codex",)
    )

    assert runtime.dcomp.calls == [
        ("attach", "cyclo-test", "gateway", None),
    ]


def test_logout_and_rename_hold_runtime_lock_through_admin_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = FakeRuntime()
    output = io.StringIO()
    calls: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        "cyclo.gateway_client.logout",
        lambda port, account: calls.append(
            ("logout", port, account, runtime.store.lock_depth)
        )
        or account,
    )
    monkeypatch.setattr(
        "cyclo.gateway_client.rename",
        lambda port, account, new_account: calls.append(
            ("rename", port, account, new_account, runtime.store.lock_depth)
        )
        or (account, new_account),
    )
    admin = GatewayAdmin(runtime, output=output)  # type: ignore[arg-type]

    admin.logout("work")
    admin.rename("work", "personal")

    assert calls == [
        ("logout", GATEWAY_PORT, "work", 1),
        ("rename", GATEWAY_PORT, "work", "personal", 1),
    ]
    assert runtime.store.calls == [
        ("lock", {"bind_host_config": False}),
        ("unlock",),
        ("lock", {"bind_host_config": False}),
        ("unlock",),
    ]
    assert runtime.dcomp.calls == []
    assert output.getvalue() == (
        "removed stored credential for work\n"
        "renamed stored credential work to personal\n"
    )


@pytest.mark.parametrize(
    "observed",
    (
        status(desired=False),
        status(),
    ),
)
def test_interface_calls_never_apply_an_absent_gateway(
    observed: DCompStatus,
) -> None:
    runtime = FakeRuntime(observed)

    with pytest.raises(CycloError, match=r"not ready.*cyclo repair"):
        GatewayAdmin(runtime).providers()  # type: ignore[arg-type]

    assert runtime.dcomp.calls == []
    assert runtime.gateway_port_calls == 0


def test_interface_calls_distinguish_restart_from_repair() -> None:
    unhealthy = FakeRuntime(status(component(status="exited", health="unhealthy")))
    with pytest.raises(CycloError, match=r"cyclo gateway restart"):
        GatewayAdmin(unhealthy).providers()  # type: ignore[arg-type]

    unverified = FakeRuntime(status(component(problem="stdio policy mismatch")))
    with pytest.raises(CycloError, match=r"DComp verification.*cyclo repair"):
        GatewayAdmin(unverified).providers()  # type: ignore[arg-type]

    assert unhealthy.dcomp.calls == []
    assert unverified.dcomp.calls == []


def test_interface_calls_reject_pending_lifecycle_operation() -> None:
    runtime = FakeRuntime(status(component(), operation="apply"))

    with pytest.raises(CycloError, match=r"operation 'apply'.*cyclo repair"):
        GatewayAdmin(runtime).usage()  # type: ignore[arg-type]

    assert runtime.dcomp.calls == []


def test_restart_is_the_only_account_command_that_restarts_gateway() -> None:
    runtime = FakeRuntime(status(component(status="exited", health="unhealthy")))

    GatewayAdmin(runtime).restart()  # type: ignore[arg-type]

    assert runtime.dcomp.calls == [("restart", "cyclo-test", "gateway")]


def test_restart_rejects_an_unverified_gateway() -> None:
    runtime = FakeRuntime(status(component(problem="unexpected container policy")))

    with pytest.raises(CycloError, match=r"DComp verification.*cyclo repair"):
        GatewayAdmin(runtime).restart()  # type: ignore[arg-type]

    assert runtime.dcomp.calls == []


def test_restart_reports_gateway_that_does_not_recover() -> None:
    runtime = FakeRuntime(
        waited=status(
            component(
                status="exited",
                health="unhealthy",
                problem="catalogue failed",
            )
        )
    )

    with pytest.raises(
        CycloError,
        match="gateway did not become ready.*catalogue failed",
    ):
        GatewayAdmin(runtime).restart()  # type: ignore[arg-type]


def test_destroy_store_resolves_exact_name_then_shuts_down() -> None:
    runtime = FakeRuntime(status(desired=False))
    admin = GatewayAdmin(runtime)  # type: ignore[arg-type]

    assert admin.destroy_store(VOLUME_NAME) == VOLUME_NAME
    assert runtime.dcomp.calls == [
        ("volume", "cyclo-test", "gateway", "credentials")
    ]
    assert runtime.shutdown_calls == 1
    assert runtime.tools.deleted_volumes == [VOLUME_NAME]


def test_destroy_store_rejects_guessed_name_before_mutation() -> None:
    runtime = FakeRuntime(status(desired=False))

    with pytest.raises(CycloError, match=VOLUME_NAME):
        GatewayAdmin(runtime).destroy_store("guessed")  # type: ignore[arg-type]

    assert runtime.shutdown_calls == 0
    assert runtime.tools.deleted_volumes == []


def test_gateway_calls_do_not_parse_host_configuration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = tmp_path / "host.conf"
    config.write_text("invalid host configuration\n", encoding="utf-8")
    observed = status(component())

    class RuntimeDComp(FakeDComp):
        executable = "/usr/bin/dcomp"

        def status(self, _name: str) -> DCompStatus:
            return observed

    runtime = CycloRuntime(
        StateStore(tmp_path / "state"),
        config,
        dcomp=RuntimeDComp(),  # type: ignore[arg-type]
        images=SimpleNamespace(endpoint=None),  # type: ignore[arg-type]
        tools=FakeTools(),  # type: ignore[arg-type]
    )
    monkeypatch.setattr(
        "cyclo.gateway_client.get_usage",
        lambda port: {"version": 1, "port": port},
    )

    assert GatewayAdmin(runtime).usage() == {"version": 1, "port": GATEWAY_PORT}
    with pytest.raises(CycloError, match="expected provider"):
        runtime.host

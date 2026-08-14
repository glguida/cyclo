from __future__ import annotations

from typing import Any

import pytest
from connectrpc.code import Code
from connectrpc.errors import ConnectError

import cyclo.gateway_client as gateway_client
from cyclo.errors import CycloError
from cyclo.gateway.v1.gateway_pb import (
    AuthenticationMethod,
    GetUsageRequest,
    GetUsageResponse,
    ListProvidersRequest,
    ListProvidersResponse,
    LoginProvider,
    LoginRequest,
    LoginResponse,
    LogoutRequest,
    LogoutResponse,
    RenameRequest,
    RenameResponse,
    UsageCounters,
)


class StubDiscoveryClient:
    response = ListProvidersResponse()
    calls: list[tuple[str, dict[str, object], ListProvidersRequest]] = []

    def __init__(self, address: str, **options: object) -> None:
        self.address = address
        self.options = options

    def list_providers(self, request: ListProvidersRequest) -> ListProvidersResponse:
        type(self).calls.append((self.address, self.options, request))
        return type(self).response


class StubUsageClient:
    response = GetUsageResponse()
    calls: list[tuple[str, dict[str, object], GetUsageRequest]] = []

    def __init__(self, address: str, **options: object) -> None:
        self.address = address
        self.options = options

    def get_usage(self, request: GetUsageRequest) -> GetUsageResponse:
        type(self).calls.append((self.address, self.options, request))
        return type(self).response


class StubAdminClient:
    calls: list[tuple[str, dict[str, object], object]] = []

    def __init__(self, address: str, **options: object) -> None:
        self.address = address
        self.options = options

    def login(self, request: LoginRequest) -> LoginResponse:
        type(self).calls.append((self.address, self.options, request))
        return LoginResponse(
            account=request.account,
            authentication=request.authentication,
        )

    def logout(self, request: LogoutRequest) -> LogoutResponse:
        type(self).calls.append((self.address, self.options, request))
        return LogoutResponse(account=request.account)

    def rename(self, request: RenameRequest) -> RenameResponse:
        type(self).calls.append((self.address, self.options, request))
        return RenameResponse(
            account=request.account,
            new_account=request.new_account,
        )


@pytest.fixture(autouse=True)
def generated_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    StubDiscoveryClient.calls = []
    StubUsageClient.calls = []
    StubAdminClient.calls = []
    monkeypatch.setattr(gateway_client, "DiscoveryClientSync", StubDiscoveryClient)
    monkeypatch.setattr(gateway_client, "UsageClientSync", StubUsageClient)
    monkeypatch.setattr(gateway_client, "AdminClientSync", StubAdminClient)


def test_calls_generated_discovery_and_usage_clients() -> None:
    StubDiscoveryClient.response = ListProvidersResponse(
        providers=[
            LoginProvider(
                id="openai-codex",
                description="OpenAI Codex subscription",
                oauth=True,
            ),
            LoginProvider(
                id="openai",
                description="OpenAI API",
                api_key=True,
            ),
        ]
    )
    StubUsageClient.response = GetUsageResponse(
        version=1,
        totals=UsageCounters(requests=2, total_tokens=15, outcomes={"ok": 2}),
        by_provider={
            "openai": UsageCounters(requests=2, total_tokens=15),
        },
    )

    assert gateway_client.list_login_providers(1234) == (
        {
            "id": "openai-codex",
            "description": "OpenAI Codex subscription",
            "oauth": True,
            "api_key": False,
        },
        {
            "id": "openai",
            "description": "OpenAI API",
            "oauth": False,
            "api_key": True,
        },
    )
    usage = gateway_client.get_usage(1234)

    assert usage["totals"] == {
        "requests": 2,
        "latency_ms": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 15,
        "cached_input_tokens": 0,
        "reasoning_tokens": 0,
        "outcomes": {"ok": 2},
    }
    assert usage["by_provider"] == {
        "openai": {
            "requests": 2,
            "latency_ms": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 15,
            "cached_input_tokens": 0,
            "reasoning_tokens": 0,
            "outcomes": {},
        }
    }
    assert usage["by_model"] == {}
    discovery_address, discovery_options, discovery_request = (
        StubDiscoveryClient.calls[0]
    )
    usage_address, usage_options, usage_request = StubUsageClient.calls[0]
    assert discovery_address == usage_address == "http://127.0.0.1:1234"
    assert discovery_options == usage_options == {
        "timeout_ms": 10_000,
        "read_max_bytes": 16 * 1024 * 1024,
    }
    assert isinstance(discovery_request, ListProvidersRequest)
    assert isinstance(usage_request, GetUsageRequest)


def test_admin_operations_use_generated_messages_and_enum_values() -> None:
    assert gateway_client.login(
        1234,
        "openai",
        account="work",
        authentication="api_key",
        interactive=False,
    ) == {"account": "work", "authentication": "api_key"}
    assert gateway_client.logout(1234, "work") == "work"
    assert gateway_client.rename(1234, "old", "new") == ("old", "new")

    login_call, logout_call, rename_call = StubAdminClient.calls
    assert login_call[:2] == (
        "http://127.0.0.1:1234",
        {"read_max_bytes": 16 * 1024 * 1024},
    )
    login_request = login_call[2]
    assert isinstance(login_request, LoginRequest)
    assert login_request.provider == "openai"
    assert login_request.account == "work"
    assert login_request.authentication is AuthenticationMethod.API_KEY
    assert login_request.interactive is False

    assert logout_call[1]["timeout_ms"] == 10_000
    logout_request = logout_call[2]
    assert isinstance(logout_request, LogoutRequest)
    assert logout_request.account == "work"

    rename_request = rename_call[2]
    assert isinstance(rename_request, RenameRequest)
    assert rename_request.account == "old"
    assert rename_request.new_account == "new"


def test_accepts_provider_and_public_model_id_contract_boundaries() -> None:
    account = f"{'a' * 63}-"
    public_model = f"{account}/{'m' * 1024}"
    StubDiscoveryClient.response = ListProvidersResponse(
        providers=[
            LoginProvider(
                id="work-",
                description="d" * 1025,
                api_key=True,
            )
        ]
    )
    StubUsageClient.response = GetUsageResponse(
        version=1,
        by_provider={account: UsageCounters(requests=1)},
        by_model={public_model: UsageCounters(requests=1)},
    )

    assert gateway_client.list_login_providers(1234)[0]["id"] == "work-"
    usage = gateway_client.get_usage(1234)

    assert tuple(usage["by_provider"]) == (account,)
    assert tuple(usage["by_model"]) == (public_model,)


def test_rejects_malformed_gateway_response() -> None:
    StubDiscoveryClient.response = ListProvidersResponse(
        providers=[LoginProvider(id="UPPER", description="bad", api_key=True)]
    )

    with pytest.raises(CycloError, match="provider/account prefix"):
        gateway_client.list_login_providers(1234)


def test_translates_generated_client_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(
        _self: StubDiscoveryClient,
        _request: ListProvidersRequest,
    ) -> ListProvidersResponse:
        raise ConnectError(Code.UNAVAILABLE, "connection refused")

    monkeypatch.setattr(StubDiscoveryClient, "list_providers", fail)
    with pytest.raises(
        CycloError,
        match=r"gateway RPC failed \(unavailable\): connection refused",
    ):
        gateway_client.list_login_providers(1234)


@pytest.mark.parametrize("port", [0, 65536, True, "1234"])
def test_rejects_invalid_gateway_ports(port: Any) -> None:
    with pytest.raises(CycloError, match="port must be between 1 and 65535"):
        gateway_client.list_login_providers(port)

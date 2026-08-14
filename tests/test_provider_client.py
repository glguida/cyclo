from __future__ import annotations

from typing import Any

import pytest
from connectrpc.code import Code
from connectrpc.errors import ConnectError

import cyclo.provider_client as provider_client
from cyclo.errors import CycloError
from cyclo.provider.v1.provider_pb import (
    ListModelsRequest,
    ListModelsResponse,
    Model,
)


class StubProviderClient:
    response = ListModelsResponse()
    calls: list[tuple[str, dict[str, object], ListModelsRequest]] = []

    def __init__(self, address: str, **options: object) -> None:
        self.address = address
        self.options = options

    def list_models(self, request: ListModelsRequest) -> ListModelsResponse:
        type(self).calls.append((self.address, self.options, request))
        return type(self).response


@pytest.fixture(autouse=True)
def generated_client(monkeypatch: pytest.MonkeyPatch) -> None:
    StubProviderClient.calls = []
    monkeypatch.setattr(provider_client, "ProviderClientSync", StubProviderClient)


def test_lists_models_with_generated_provider_client() -> None:
    StubProviderClient.response = ListModelsResponse(
        models=[Model(id="example/model")]
    )

    assert provider_client.list_models(1234) == {
        "models": [{"id": "example/model"}]
    }
    address, options, request = StubProviderClient.calls[0]
    assert address == "http://127.0.0.1:1234"
    assert options == {
        "timeout_ms": 10_000,
        "read_max_bytes": 16 * 1024 * 1024,
    }
    assert isinstance(request, ListModelsRequest)


def test_empty_proto_catalogue_is_normalized() -> None:
    StubProviderClient.response = ListModelsResponse()

    assert provider_client.list_models(1234) == {"models": []}


def test_translates_generated_client_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(
        _self: StubProviderClient,
        _request: ListModelsRequest,
    ) -> ListModelsResponse:
        raise ConnectError(Code.UNAVAILABLE, "connection refused")

    monkeypatch.setattr(StubProviderClient, "list_models", fail)
    with pytest.raises(
        CycloError,
        match=r"provider RPC failed \(unavailable\): connection refused",
    ):
        provider_client.list_models(1234)


@pytest.mark.parametrize("port", [0, 65536, True, "1234"])
def test_rejects_invalid_provider_ports(port: Any) -> None:
    with pytest.raises(CycloError, match="port must be between 1 and 65535"):
        provider_client.list_models(port)

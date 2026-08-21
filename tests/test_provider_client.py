from __future__ import annotations

import pytest

import cyclo.provider_client as provider_client
from cyclo.errors import CycloError


@pytest.fixture
def rest(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    state: dict[str, object] = {
        "response": {},
        "calls": [],
    }

    def request_json(port: int, path: str, **options: object) -> dict[str, object]:
        calls = state["calls"]
        assert isinstance(calls, list)
        calls.append((port, path, options))
        response = state["response"]
        if isinstance(response, Exception):
            raise response
        assert isinstance(response, dict)
        return dict(response)

    monkeypatch.setattr(provider_client, "request_json", request_json)
    return state


def test_lists_models_through_the_provider_rest_api(rest: dict[str, object]) -> None:
    rest["response"] = {"models": [{"id": "example/model"}]}

    assert provider_client.list_models(1234) == {
        "models": [{"id": "example/model"}],
    }
    assert rest["calls"] == [
        (1234, "/v1/models", {"api": "provider"}),
    ]


def test_empty_rest_catalogue_is_normalized(rest: dict[str, object]) -> None:
    rest["response"] = {}

    assert provider_client.list_models(1234) == {"models": []}


def test_propagates_provider_rest_errors(rest: dict[str, object]) -> None:
    rest["response"] = CycloError(
        "provider API failed with HTTP 503: connection refused"
    )

    with pytest.raises(
        CycloError,
        match=r"provider API failed with HTTP 503: connection refused",
    ):
        provider_client.list_models(1234)

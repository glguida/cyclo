from __future__ import annotations

import pytest

import cyclo.gateway_client as gateway_client
from cyclo.errors import CycloError


def counters(**values: object) -> dict[str, object]:
    return {
        "requests": "0",
        "latency_ms": "0",
        "input_tokens": "0",
        "output_tokens": "0",
        "total_tokens": "0",
        "cached_input_tokens": "0",
        "reasoning_tokens": "0",
        "outcomes": {},
    } | values


@pytest.fixture
def rest(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    state: dict[str, object] = {
        "responses": {},
        "calls": [],
    }

    def request_json(port: int, path: str, **options: object) -> dict[str, object]:
        calls = state["calls"]
        responses = state["responses"]
        assert isinstance(calls, list)
        assert isinstance(responses, dict)
        calls.append((port, path, options))
        response = responses[path]
        if isinstance(response, Exception):
            raise response
        assert isinstance(response, dict)
        return dict(response)

    monkeypatch.setattr(gateway_client, "request_json", request_json)
    return state


def test_calls_discovery_and_usage_rest_routes(rest: dict[str, object]) -> None:
    responses = rest["responses"]
    assert isinstance(responses, dict)
    responses["/v1/providers"] = {
        "providers": [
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
        ],
    }
    responses["/v1/usage"] = {
        "version": 1,
        "totals": counters(requests="2", total_tokens="15", outcomes={"ok": "2"}),
        "by_provider": {
            "openai": counters(requests="2", total_tokens="15"),
        },
        "by_model": {},
    }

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
        },
    }
    assert usage["by_model"] == {}
    assert rest["calls"] == [
        (1234, "/v1/providers", {"api": "gateway"}),
        (1234, "/v1/usage", {"api": "gateway"}),
    ]


def test_admin_operations_use_json_documents(rest: dict[str, object]) -> None:
    responses = rest["responses"]
    assert isinstance(responses, dict)
    responses.update(
        {
            "/v1/login": {"account": "work", "authentication": "api_key"},
            "/v1/logout": {"account": "work"},
            "/v1/rename": {"account": "old", "new_account": "new"},
        }
    )

    assert gateway_client.login(
        1234,
        "openai",
        account="work",
        authentication="api_key",
        interactive=False,
    ) == {"account": "work", "authentication": "api_key"}
    assert gateway_client.logout(1234, "work") == "work"
    assert gateway_client.rename(1234, "old", "new") == ("old", "new")

    assert rest["calls"] == [
        (
            1234,
            "/v1/login",
            {
                "api": "gateway",
                "method": "POST",
                "timeout": None,
                "document": {
                    "provider": "openai",
                    "account": "work",
                    "authentication": "api_key",
                    "interactive": False,
                },
            },
        ),
        (
            1234,
            "/v1/logout",
            {
                "api": "gateway",
                "method": "POST",
                "document": {"account": "work"},
            },
        ),
        (
            1234,
            "/v1/rename",
            {
                "api": "gateway",
                "method": "POST",
                "document": {"account": "old", "new_account": "new"},
            },
        ),
    ]


def test_accepts_contract_boundaries_and_uint64_counters(
    rest: dict[str, object],
) -> None:
    account = f"{'a' * 63}-"
    public_model = f"{account}/{'m' * 1024}"
    responses = rest["responses"]
    assert isinstance(responses, dict)
    responses["/v1/providers"] = {
        "providers": [
            {
                "id": "work-",
                "description": "d" * 1025,
                "oauth": False,
                "api_key": True,
            }
        ]
    }
    responses["/v1/usage"] = {
        "version": 1,
        "totals": counters(),
        "by_provider": {account: counters(requests="18446744073709551615")},
        "by_model": {public_model: counters(requests="1")},
    }

    assert gateway_client.list_login_providers(1234)[0]["id"] == "work-"
    usage = gateway_client.get_usage(1234)

    assert usage["by_provider"][account]["requests"] == 18_446_744_073_709_551_615
    assert tuple(usage["by_model"]) == (public_model,)


def test_rejects_malformed_gateway_response(rest: dict[str, object]) -> None:
    responses = rest["responses"]
    assert isinstance(responses, dict)
    responses["/v1/providers"] = {
        "providers": [
            {
                "id": "UPPER",
                "description": "bad",
                "oauth": False,
                "api_key": True,
            }
        ]
    }

    with pytest.raises(CycloError, match="provider/account prefix"):
        gateway_client.list_login_providers(1234)


def test_propagates_gateway_rest_errors(rest: dict[str, object]) -> None:
    responses = rest["responses"]
    assert isinstance(responses, dict)
    responses["/v1/providers"] = CycloError(
        "gateway API failed with HTTP 503: connection refused"
    )

    with pytest.raises(
        CycloError,
        match=r"gateway API failed with HTTP 503: connection refused",
    ):
        gateway_client.list_login_providers(1234)

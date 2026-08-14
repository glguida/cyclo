from __future__ import annotations

import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Iterator

import pytest

from cyclo.errors import CycloError
from cyclo.gateway_client import (
    get_usage,
    list_login_providers,
    login,
    logout,
    rename,
)


class GatewayHandler(BaseHTTPRequestHandler):
    requests: list[tuple[str, dict[str, object]]] = []
    responses: dict[str, dict[str, object]] = {}

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        body = json.loads(self.rfile.read(length))
        assert isinstance(body, dict)
        type(self).requests.append((self.path, body))
        response = type(self).responses[self.path]
        encoded = json.dumps(response).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, _format: str, *_args: object) -> None:
        pass


@contextmanager
def gateway_server(
    responses: dict[str, dict[str, object]],
) -> Iterator[ThreadingHTTPServer]:
    GatewayHandler.requests = []
    GatewayHandler.responses = responses
    server = ThreadingHTTPServer(("127.0.0.1", 0), GatewayHandler)
    thread = Thread(target=server.serve_forever)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_calls_separate_read_only_discovery_and_usage_interfaces() -> None:
    discovery_path = "/cyclo.gateway.v1.Discovery/ListProviders"
    usage_path = "/cyclo.gateway.v1.Usage/GetUsage"
    with gateway_server(
        {
            discovery_path: {
                "providers": [
                    {
                        "id": "openai-codex",
                        "description": "OpenAI Codex subscription",
                        "oauth": True,
                    },
                    {
                        "id": "openai",
                        "description": "OpenAI API",
                        "apiKey": True,
                    },
                ]
            },
            usage_path: {
                "version": 1,
                "totals": {
                    "requests": "2",
                    "totalTokens": "15",
                    "outcomes": {"ok": "2"},
                },
                "byProvider": {
                    "openai": {"requests": "2", "totalTokens": "15"}
                },
            },
        }
    ) as server:
        assert list_login_providers(server.server_port) == (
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
        usage = get_usage(server.server_port)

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
    assert GatewayHandler.requests == [
        (discovery_path, {}),
        (usage_path, {}),
    ]


def test_admin_operations_are_typed_unary_calls() -> None:
    login_path = "/cyclo.gateway.v1.Admin/Login"
    logout_path = "/cyclo.gateway.v1.Admin/Logout"
    rename_path = "/cyclo.gateway.v1.Admin/Rename"
    with gateway_server(
        {
            login_path: {
                "account": "work",
                "authentication": "AUTHENTICATION_METHOD_API_KEY",
            },
            logout_path: {"account": "work"},
            rename_path: {"account": "old", "newAccount": "new"},
        }
    ) as server:
        assert login(
            server.server_port,
            "openai",
            account="work",
            authentication="api_key",
            interactive=False,
        ) == {"account": "work", "authentication": "api_key"}
        assert logout(server.server_port, "work") == "work"
        assert rename(server.server_port, "old", "new") == ("old", "new")

    assert GatewayHandler.requests == [
        (
            login_path,
            {
                "provider": "openai",
                "account": "work",
                "authentication": "AUTHENTICATION_METHOD_API_KEY",
                "interactive": False,
            },
        ),
        (logout_path, {"account": "work"}),
        (rename_path, {"account": "old", "newAccount": "new"}),
    ]


def test_accepts_provider_and_public_model_id_contract_boundaries() -> None:
    discovery_path = "/cyclo.gateway.v1.Discovery/ListProviders"
    usage_path = "/cyclo.gateway.v1.Usage/GetUsage"
    account = f"{'a' * 63}-"
    public_model = f"{account}/{'m' * 1024}"
    with gateway_server(
        {
            discovery_path: {
                "providers": [
                    {
                        "id": "work-",
                        "description": "d" * 1025,
                        "apiKey": True,
                    }
                ]
            },
            usage_path: {
                "version": 1,
                "byProvider": {account: {"requests": "1"}},
                "byModel": {public_model: {"requests": "1"}},
            },
        }
    ) as server:
        assert list_login_providers(server.server_port)[0]["id"] == "work-"
        usage = get_usage(server.server_port)

    assert tuple(usage["by_provider"]) == (account,)
    assert tuple(usage["by_model"]) == (public_model,)


def test_rejects_malformed_gateway_response() -> None:
    path = "/cyclo.gateway.v1.Discovery/ListProviders"
    with gateway_server(
        {path: {"providers": [{"id": "UPPER", "description": "bad"}]}}
    ) as server:
        with pytest.raises(CycloError, match="provider/account prefix"):
            list_login_providers(server.server_port)

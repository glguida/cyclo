from __future__ import annotations

import json
from collections.abc import Callable
from typing import TypeVar

from connectrpc.errors import ConnectError

from .errors import CycloError
from .provider.v1.provider_connect import ProviderClientSync
from .provider.v1.provider_pb import ListModelsRequest


_MAX_RPC_BYTES = 16 * 1024 * 1024
_RPC_TIMEOUT_MS = 10_000
_Response = TypeVar("_Response")


def list_models(port: int) -> dict[str, object]:
    client = ProviderClientSync(
        _address(port),
        timeout_ms=_RPC_TIMEOUT_MS,
        read_max_bytes=_MAX_RPC_BYTES,
    )
    response = _provider_call(lambda: client.list_models(ListModelsRequest()))
    try:
        document = json.loads(response.to_json())
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise CycloError("generated Provider response is not valid JSON") from exc
    if not isinstance(document, dict):
        raise CycloError("generated Provider response is not an object")
    # ProtoJSON omits an empty repeated field. Present one stable catalogue
    # shape to Cyclo's existing domain layer.
    document.setdefault("models", [])
    return document


def _address(port: int) -> str:
    if type(port) is not int or not 1 <= port <= 65535:
        raise CycloError("provider RPC port must be between 1 and 65535")
    return f"http://127.0.0.1:{port}"


def _provider_call(call: Callable[[], _Response]) -> _Response:
    try:
        return call()
    except ConnectError as exc:
        detail = f": {exc.message}" if exc.message else ""
        raise CycloError(
            f"provider RPC failed ({exc.code.name.lower()}){detail}"
        ) from exc

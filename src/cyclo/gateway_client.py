from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TypeVar

from connectrpc.errors import ConnectError

from .errors import CycloError
from .gateway.v1.gateway_connect import (
    AdminClientSync,
    DiscoveryClientSync,
    UsageClientSync,
)
from .gateway.v1.gateway_pb import (
    AuthenticationMethod,
    GetUsageRequest,
    ListProvidersRequest,
    LoginRequest,
    LogoutRequest,
    RenameRequest,
    UsageCounters,
)
from .model_ids import is_provider_prefix, split_public_model_id


_AUTHENTICATION = {
    "auto": AuthenticationMethod.UNSPECIFIED,
    "oauth": AuthenticationMethod.OAUTH,
    "api_key": AuthenticationMethod.API_KEY,
}
_MAX_RPC_BYTES = 16 * 1024 * 1024
_RPC_TIMEOUT_MS = 10_000
_Response = TypeVar("_Response")


def list_login_providers(port: int) -> tuple[dict[str, object], ...]:
    client = DiscoveryClientSync(
        _address(port),
        timeout_ms=_RPC_TIMEOUT_MS,
        read_max_bytes=_MAX_RPC_BYTES,
    )
    response = _gateway_call(
        lambda: client.list_providers(ListProvidersRequest())
    )
    providers = []
    for index, item in enumerate(response.providers):
        source = f"gateway discovery providers[{index}]"
        provider = {
            "id": _provider_prefix(item.id, f"{source}.id"),
            "description": _text(item.description, f"{source}.description"),
            "oauth": item.oauth,
            "api_key": item.api_key,
        }
        if not provider["oauth"] and not provider["api_key"]:
            raise CycloError(
                f"invalid {source}: at least one authentication method is required"
            )
        providers.append(provider)
    return tuple(providers)


def get_usage(port: int) -> dict[str, object]:
    client = UsageClientSync(
        _address(port),
        timeout_ms=_RPC_TIMEOUT_MS,
        read_max_bytes=_MAX_RPC_BYTES,
    )
    response = _gateway_call(lambda: client.get_usage(GetUsageRequest()))
    if response.version <= 0:
        raise CycloError("invalid gateway usage response: version must be positive")
    return {
        "version": response.version,
        "totals": _counters(response.totals),
        "by_provider": _counter_map(
            response.by_provider,
            "gateway usage by_provider",
            _provider_prefix,
        ),
        "by_model": _counter_map(
            response.by_model,
            "gateway usage by_model",
            _public_model_id,
        ),
    }


def login(
    port: int,
    provider: str,
    *,
    account: str = "",
    authentication: str,
    interactive: bool,
) -> dict[str, str]:
    selected = _AUTHENTICATION.get(authentication)
    if selected is None:
        raise CycloError("gateway login authentication must be auto, oauth, or api_key")
    request = LoginRequest(
        provider=_provider_prefix(provider, "gateway login provider"),
        account=(
            _provider_prefix(account, "gateway login account") if account else ""
        ),
        authentication=selected,
        interactive=_boolean(interactive, "gateway login interactive"),
    )
    client = AdminClientSync(_address(port), read_max_bytes=_MAX_RPC_BYTES)
    response = _gateway_call(lambda: client.login(request))
    return {
        "account": _provider_prefix(
            response.account,
            "gateway login response account",
        ),
        "authentication": _authentication(
            response.authentication,
            "gateway login response authentication",
        ),
    }


def logout(port: int, account: str) -> str:
    requested = _provider_prefix(account, "gateway logout account")
    client = AdminClientSync(
        _address(port),
        timeout_ms=_RPC_TIMEOUT_MS,
        read_max_bytes=_MAX_RPC_BYTES,
    )
    response = _gateway_call(
        lambda: client.logout(LogoutRequest(account=requested))
    )
    returned = _provider_prefix(
        response.account,
        "gateway logout response account",
    )
    if returned != requested:
        raise CycloError("invalid gateway logout response: account does not match request")
    return returned


def rename(port: int, account: str, new_account: str) -> tuple[str, str]:
    source = _provider_prefix(account, "gateway rename account")
    target = _provider_prefix(new_account, "gateway rename new account")
    client = AdminClientSync(
        _address(port),
        timeout_ms=_RPC_TIMEOUT_MS,
        read_max_bytes=_MAX_RPC_BYTES,
    )
    response = _gateway_call(
        lambda: client.rename(RenameRequest(account=source, new_account=target))
    )
    returned_source = _provider_prefix(
        response.account,
        "gateway rename response account",
    )
    returned_target = _provider_prefix(
        response.new_account,
        "gateway rename response new account",
    )
    if (returned_source, returned_target) != (source, target):
        raise CycloError("invalid gateway rename response: accounts do not match request")
    return returned_source, returned_target


def _address(port: int) -> str:
    if type(port) is not int or not 1 <= port <= 65535:
        raise CycloError("gateway RPC port must be between 1 and 65535")
    return f"http://127.0.0.1:{port}"


def _gateway_call(call: Callable[[], _Response]) -> _Response:
    try:
        return call()
    except ConnectError as exc:
        detail = f": {exc.message}" if exc.message else ""
        raise CycloError(
            f"gateway RPC failed ({exc.code.name.lower()}){detail}"
        ) from exc


def _provider_prefix(value: object, source: str) -> str:
    if not is_provider_prefix(value):
        raise CycloError(f"invalid {source}: expected a provider/account prefix")
    assert isinstance(value, str)
    return value


def _public_model_id(value: object, source: str) -> str:
    if split_public_model_id(value) is None:
        raise CycloError(f"invalid {source}: expected a public model ID")
    assert isinstance(value, str)
    return value


def _text(value: object, source: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
    ):
        raise CycloError(f"invalid {source}: expected safe non-empty text")
    return value


def _boolean(value: object, source: str) -> bool:
    if type(value) is not bool:
        raise CycloError(f"invalid {source}: expected a boolean")
    return value


def _authentication(value: AuthenticationMethod, source: str) -> str:
    if value is AuthenticationMethod.OAUTH:
        return "oauth"
    if value is AuthenticationMethod.API_KEY:
        return "api_key"
    raise CycloError(f"invalid {source}: unsupported authentication method")


def _counters(value: UsageCounters | None) -> dict[str, object]:
    counters = value if value is not None else UsageCounters()
    return {
        "requests": counters.requests,
        "latency_ms": counters.latency_ms,
        "input_tokens": counters.input_tokens,
        "output_tokens": counters.output_tokens,
        "total_tokens": counters.total_tokens,
        "cached_input_tokens": counters.cached_input_tokens,
        "reasoning_tokens": counters.reasoning_tokens,
        "outcomes": {
            _text(name, "gateway usage outcome"): count
            for name, count in counters.outcomes.items()
        },
    }


def _counter_map(
    value: Mapping[str, UsageCounters],
    source: str,
    key: Callable[[object, str], str],
) -> dict[str, object]:
    return {
        key(name, f"{source} key"): _counters(counters)
        for name, counters in value.items()
    }

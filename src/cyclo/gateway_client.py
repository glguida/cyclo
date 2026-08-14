from __future__ import annotations

from typing import Callable, Mapping

from .dcomp_system import (
    GATEWAY_ADMIN_SERVICE,
    GATEWAY_DISCOVERY_SERVICE,
    GATEWAY_USAGE_SERVICE,
)
from .errors import CycloError
from .model_ids import is_provider_prefix, split_public_model_id
from .provider_client import unary


_AUTHENTICATION = {
    "auto": "AUTHENTICATION_METHOD_UNSPECIFIED",
    "oauth": "AUTHENTICATION_METHOD_OAUTH",
    "api_key": "AUTHENTICATION_METHOD_API_KEY",
}
_COUNTER_FIELDS = (
    "requests",
    "latency_ms",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "cached_input_tokens",
    "reasoning_tokens",
)


def list_login_providers(port: int) -> tuple[dict[str, object], ...]:
    document = _gateway_unary(port, GATEWAY_DISCOVERY_SERVICE, "ListProviders")
    raw = document.get("providers", [])
    if not isinstance(raw, list):
        raise CycloError("invalid gateway discovery response: providers must be an array")
    providers = []
    for index, item in enumerate(raw):
        source = f"gateway discovery providers[{index}]"
        value = _object(item, source)
        provider = {
            "id": _provider_prefix(value.get("id"), f"{source}.id"),
            "description": _text(value.get("description"), f"{source}.description"),
            "oauth": _boolean(value.get("oauth", False), f"{source}.oauth"),
            "api_key": _boolean(value.get("apiKey", False), f"{source}.apiKey"),
        }
        if not provider["oauth"] and not provider["api_key"]:
            raise CycloError(
                f"invalid {source}: at least one authentication method is required"
            )
        providers.append(provider)
    return tuple(providers)


def get_usage(port: int) -> dict[str, object]:
    document = _gateway_unary(port, GATEWAY_USAGE_SERVICE, "GetUsage")
    version = document.get("version", 0)
    if type(version) is not int or version <= 0:
        raise CycloError("invalid gateway usage response: version must be positive")
    return {
        "version": version,
        "totals": _counters(document.get("totals", {}), "gateway usage totals"),
        "by_provider": _counter_map(
            document.get("byProvider", {}),
            "gateway usage byProvider",
            _provider_prefix,
        ),
        "by_model": _counter_map(
            document.get("byModel", {}),
            "gateway usage byModel",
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
    request = {
        "provider": _provider_prefix(provider, "gateway login provider"),
        "authentication": selected,
        "interactive": _boolean(interactive, "gateway login interactive"),
    }
    if account:
        request["account"] = _provider_prefix(account, "gateway login account")
    response = _gateway_unary(
        port,
        GATEWAY_ADMIN_SERVICE,
        "Login",
        request,
        timeout=None,
    )
    return {
        "account": _provider_prefix(
            response.get("account"),
            "gateway login response account",
        ),
        "authentication": _authentication(
            response.get("authentication"),
            "gateway login response authentication",
        ),
    }


def logout(port: int, account: str) -> str:
    requested = _provider_prefix(account, "gateway logout account")
    response = _gateway_unary(
        port,
        GATEWAY_ADMIN_SERVICE,
        "Logout",
        {"account": requested},
    )
    returned = _provider_prefix(
        response.get("account"),
        "gateway logout response account",
    )
    if returned != requested:
        raise CycloError("invalid gateway logout response: account does not match request")
    return returned


def rename(port: int, account: str, new_account: str) -> tuple[str, str]:
    source = _provider_prefix(account, "gateway rename account")
    target = _provider_prefix(new_account, "gateway rename new account")
    response = _gateway_unary(
        port,
        GATEWAY_ADMIN_SERVICE,
        "Rename",
        {"account": source, "newAccount": target},
    )
    returned_source = _provider_prefix(
        response.get("account"),
        "gateway rename response account",
    )
    returned_target = _provider_prefix(
        response.get("newAccount"),
        "gateway rename response new account",
    )
    if (returned_source, returned_target) != (source, target):
        raise CycloError("invalid gateway rename response: accounts do not match request")
    return returned_source, returned_target


def _gateway_unary(
    port: int,
    service: str,
    method: str,
    request: Mapping[str, object] | None = None,
    *,
    timeout: float | None = 10.0,
) -> dict[str, object]:
    return unary(
        "127.0.0.1",
        port,
        service,
        method,
        request,
        timeout=timeout,
        boundary="gateway",
    )


def _object(value: object, source: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise CycloError(f"invalid {source}: expected an object")
    return value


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


def _authentication(value: object, source: str) -> str:
    if value == _AUTHENTICATION["oauth"]:
        return "oauth"
    if value == _AUTHENTICATION["api_key"]:
        return "api_key"
    raise CycloError(f"invalid {source}: unsupported authentication method")


def _counter(value: object, source: str) -> int:
    if isinstance(value, str) and value.isascii() and value.isdigit():
        result = int(value)
    elif type(value) is int:
        result = value
    else:
        raise CycloError(f"invalid {source}: expected an unsigned integer")
    if result < 0 or result > 2**64 - 1:
        raise CycloError(f"invalid {source}: unsigned integer is out of range")
    return result


def _counters(value: object, source: str) -> dict[str, object]:
    raw = _object(value, source)
    outcomes_raw = _object(raw.get("outcomes", {}), f"{source}.outcomes")
    outcomes = {
        _text(name, f"{source}.outcomes key"): _counter(
            count,
            f"{source}.outcomes[{name!r}]",
        )
        for name, count in outcomes_raw.items()
    }
    return {
        **{
            field: _counter(
                raw.get(_camel(field), "0"),
                f"{source}.{_camel(field)}",
            )
            for field in _COUNTER_FIELDS
        },
        "outcomes": outcomes,
    }


def _counter_map(
    value: object,
    source: str,
    key: Callable[[object, str], str],
) -> dict[str, object]:
    raw = _object(value, source)
    return {
        key(name, f"{source} key"): _counters(counters, f"{source}[{name!r}]")
        for name, counters in raw.items()
    }


def _camel(value: str) -> str:
    head, *tail = value.split("_")
    return head + "".join(part.capitalize() for part in tail)

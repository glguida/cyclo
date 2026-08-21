from __future__ import annotations

from collections.abc import Callable

from .errors import CycloError
from .model_ids import is_provider_prefix, split_public_model_id
from .rest_client import request_json


_AUTHENTICATION = {
    "auto",
    "oauth",
    "api_key",
}


def list_login_providers(port: int) -> tuple[dict[str, object], ...]:
    response = request_json(port, "/v1/providers", api="gateway")
    raw_providers = response.get("providers")
    if not isinstance(raw_providers, list):
        raise CycloError("invalid gateway discovery response: providers must be a list")
    providers = []
    for index, item in enumerate(raw_providers):
        source = f"gateway discovery providers[{index}]"
        if not isinstance(item, dict):
            raise CycloError(f"invalid {source}: expected an object")
        provider = {
            "id": _provider_prefix(item.get("id"), f"{source}.id"),
            "description": _text(
                item.get("description"),
                f"{source}.description",
            ),
            "oauth": _boolean(item.get("oauth"), f"{source}.oauth"),
            "api_key": _boolean(item.get("api_key"), f"{source}.api_key"),
        }
        if not provider["oauth"] and not provider["api_key"]:
            raise CycloError(
                f"invalid {source}: at least one authentication method is required"
            )
        providers.append(provider)
    return tuple(providers)


def get_usage(port: int) -> dict[str, object]:
    response = request_json(port, "/v1/usage", api="gateway")
    version = response.get("version")
    if type(version) is not int or version <= 0:
        raise CycloError("invalid gateway usage response: version must be positive")
    return {
        "version": version,
        "totals": _counters(response.get("totals"), "gateway usage totals"),
        "by_provider": _counter_map(
            response.get("by_provider"),
            "gateway usage by_provider",
            _provider_prefix,
        ),
        "by_model": _counter_map(
            response.get("by_model"),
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
    if authentication not in _AUTHENTICATION:
        raise CycloError("gateway login authentication must be auto, oauth, or api_key")
    response = request_json(
        port,
        "/v1/login",
        api="gateway",
        method="POST",
        timeout=None,
        document={
            "provider": _provider_prefix(provider, "gateway login provider"),
            "account": (
                _provider_prefix(account, "gateway login account")
                if account
                else ""
            ),
            "authentication": authentication,
            "interactive": _boolean(interactive, "gateway login interactive"),
        },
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
    response = request_json(
        port,
        "/v1/logout",
        api="gateway",
        method="POST",
        document={"account": requested},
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
    response = request_json(
        port,
        "/v1/rename",
        api="gateway",
        method="POST",
        document={"account": source, "new_account": target},
    )
    returned_source = _provider_prefix(
        response.get("account"),
        "gateway rename response account",
    )
    returned_target = _provider_prefix(
        response.get("new_account"),
        "gateway rename response new account",
    )
    if (returned_source, returned_target) != (source, target):
        raise CycloError("invalid gateway rename response: accounts do not match request")
    return returned_source, returned_target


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
    if value in {"oauth", "api_key"}:
        assert isinstance(value, str)
        return value
    raise CycloError(f"invalid {source}: unsupported authentication method")


def _counters(value: object, source: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise CycloError(f"invalid {source}: expected an object")
    outcomes = value.get("outcomes")
    if not isinstance(outcomes, dict):
        raise CycloError(f"invalid {source}.outcomes: expected an object")
    return {
        name: _counter(value.get(name), f"{source}.{name}")
        for name in (
            "requests",
            "latency_ms",
            "input_tokens",
            "output_tokens",
            "total_tokens",
            "cached_input_tokens",
            "reasoning_tokens",
        )
    } | {
        "outcomes": {
            _text(name, f"{source} outcome"): _counter(
                count,
                f"{source}.outcomes[{name!r}]",
            )
            for name, count in outcomes.items()
        },
    }


def _counter_map(
    value: object,
    source: str,
    key: Callable[[object, str], str],
) -> dict[str, object]:
    if not isinstance(value, dict):
        raise CycloError(f"invalid {source}: expected an object")
    return {
        key(name, f"{source} key"): _counters(
            counters,
            f"{source}[{name!r}]",
        )
        for name, counters in value.items()
    }


def _counter(value: object, source: str) -> int:
    if (
        isinstance(value, str)
        and value.isascii()
        and value.isdecimal()
        and len(value) <= 20
    ):
        result = int(value, 10)
    elif type(value) is int:
        result = value
    else:
        raise CycloError(f"invalid {source}: expected a non-negative integer")
    if not 0 <= result <= 18_446_744_073_709_551_615:
        raise CycloError(f"invalid {source}: expected a non-negative integer")
    return result

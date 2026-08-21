from __future__ import annotations

import http.client
import json
import socket
import urllib.error
import urllib.request
from collections.abc import Mapping

from .errors import CycloError


MAX_API_BYTES = 16 * 1024 * 1024
DEFAULT_API_TIMEOUT = 10.0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        request,
        file_pointer,
        code,
        message,
        headers,
        url,
    ):
        return None


_DIRECT_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    _NoRedirect(),
)


def request_json(
    port: int,
    path: str,
    *,
    api: str,
    method: str = "GET",
    document: Mapping[str, object] | None = None,
    timeout: float | None = DEFAULT_API_TIMEOUT,
) -> dict[str, object]:
    if type(port) is not int or not 1 <= port <= 65535:
        raise CycloError(f"{api} API port must be between 1 and 65535")
    if not path.startswith("/") or any(ord(character) < 0x20 for character in path):
        raise CycloError(f"invalid {api} API path")
    data = None
    headers = {"Accept": "application/json"}
    if document is not None:
        try:
            data = json.dumps(
                dict(document),
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
            raise CycloError(f"cannot encode {api} API request") from exc
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        options = {} if timeout is None else {"timeout": timeout}
        # The component endpoint is a DComp-reported loopback publication.
        # Ignore proxy settings and reject redirects so an untrusted custom
        # component cannot turn this client into a request to another host.
        with _DIRECT_OPENER.open(request, **options) as response:
            raw = _read_bounded(response, api)
            content_type = response.headers.get_content_type()
    except urllib.error.HTTPError as exc:
        raw = _read_bounded(exc, api)
        raise CycloError(_http_failure(api, exc.code, raw)) from exc
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        socket.timeout,
        OSError,
    ) as exc:
        reason = getattr(exc, "reason", exc)
        detail = _safe_text(reason)
        suffix = f": {detail}" if detail else ""
        raise CycloError(f"{api} API request failed{suffix}") from exc
    if content_type != "application/json":
        raise CycloError(f"invalid {api} API response: expected application/json")
    return _decode_object(raw, f"{api} API")


def _read_bounded(response: object, api: str) -> bytes:
    try:
        raw = response.read(MAX_API_BYTES + 1)  # type: ignore[attr-defined]
    except (http.client.HTTPException, OSError) as exc:
        raise CycloError(f"cannot read {api} API response") from exc
    if len(raw) > MAX_API_BYTES:
        raise CycloError(f"invalid {api} API response: body is too large")
    return raw


def _decode_object(raw: bytes, source: str) -> dict[str, object]:
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise CycloError(f"invalid {source} response: expected a JSON object") from exc
    if not isinstance(document, dict):
        raise CycloError(f"invalid {source} response: expected a JSON object")
    return document


def _http_failure(api: str, status: int, raw: bytes) -> str:
    message = ""
    try:
        document = _decode_object(raw, f"{api} API error")
        error = document.get("error")
        if isinstance(error, dict):
            message = _safe_text(error.get("message"))
    except CycloError:
        pass
    suffix = f": {message}" if message else ""
    return f"{api} API failed with HTTP {status}{suffix}"


def _safe_text(value: object) -> str:
    cleaned = "".join(
        " " if ord(character) < 0x20 or ord(character) == 0x7F else character
        for character in str(value)
    )
    return " ".join(cleaned.split())[:512]

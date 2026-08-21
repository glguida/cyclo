from __future__ import annotations

from .rest_client import request_json


def list_models(port: int) -> dict[str, object]:
    document = request_json(
        port,
        "/v1/models",
        api="provider",
    )
    # Present one stable catalogue shape even for third-party implementations.
    document.setdefault("models", [])
    return document

"""Bounded Composio proxy transport. Credentials never enter tool arguments or results."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from managed_agents_app.cma_controller.custom_tools import ExecutionIdentity


@dataclass(frozen=True)
class ComposioResponse:
    status: int
    body: Any


class ComposioRejected(RuntimeError):
    """Known pre-dispatch or provider rejection, with no private diagnostic text."""


class ComposioUncertain(RuntimeError):
    """The external outcome cannot be established. Never retry automatically."""


class ComposioPort(Protocol):
    async def proxy(
        self, identity: ExecutionIdentity, method: str, endpoint: str, json_body: dict[str, Any] | None = None
    ) -> ComposioResponse: ...


class UnavailableComposio:
    async def proxy(
        self, identity: ExecutionIdentity, method: str, endpoint: str, json_body: dict[str, Any] | None = None
    ) -> ComposioResponse:
        raise ComposioRejected("composio-unavailable")


class HttpComposio:
    def __init__(self, http: httpx.AsyncClient, api_key: str) -> None:
        if not api_key:
            raise ValueError("Missing Composio credential")
        self.http = http
        self._key = api_key

    async def proxy(
        self, identity: ExecutionIdentity, method: str, endpoint: str, json_body: dict[str, Any] | None = None
    ) -> ComposioResponse:
        if not endpoint.startswith("/") or endpoint.startswith("//") or method not in {"GET", "POST"}:
            raise ComposioRejected("composio-invalid-request")
        body = {
            "user_id": identity.composio_user_id,
            "connected_account_id": identity.connected_account_id,
            "endpoint": endpoint,
            "method": method,
            "body": json_body,
        }
        try:
            async with (
                asyncio.timeout(8),
                self.http.stream(
                    "POST",
                    "https://backend.composio.dev/api/v3.1/tools/execute/proxy",
                    headers={"x-api-key": self._key},
                    json=body,
                    timeout=7,
                ) as response,
            ):
                if response.status_code == 408:
                    raise ComposioUncertain("composio-response-uncertain")
                if 400 <= response.status_code < 500:
                    raise ComposioRejected("composio-rejected")
                if response.status_code != 200:
                    raise ComposioUncertain("composio-response-uncertain")
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 1024 * 1024:
                        raise ComposioUncertain("composio-response-too-large")
                payload = json.loads(raw)
                if (
                    not isinstance(payload, dict)
                    or type(payload.get("status")) is not int
                    or "data" not in payload
                ):
                    raise ComposioUncertain("composio-invalid-response")
                status = payload["status"]
                if status == 408 or status >= 500 or status < 200 or 300 <= status < 400:
                    raise ComposioUncertain("composio-provider-uncertain")
                return ComposioResponse(status, payload["data"])
        except ComposioRejected, ComposioUncertain:
            raise
        except httpx.HTTPError, TimeoutError, ValueError:
            raise ComposioUncertain("composio-transport-uncertain") from None


class FakeComposio:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str]] = []

    async def proxy(
        self, identity: ExecutionIdentity, method: str, endpoint: str, json_body: dict[str, Any] | None = None
    ) -> ComposioResponse:
        self.calls.append((identity.composio_user_id, identity.connected_account_id, method, endpoint))
        if endpoint == "/chat.postMessage":
            return ComposioResponse(
                200, {"ok": True, "channel": (json_body or {}).get("channel"), "ts": "1.0"}
            )
        if endpoint.startswith("/documents/"):
            doc_id = endpoint.removeprefix("/documents/").removesuffix(":batchUpdate")
            if method == "POST":
                return ComposioResponse(200, {"documentId": doc_id, "replies": [{}]})
            paragraph = {"elements": [{"textRun": {"content": "Synthetic rollout on track."}}]}
            return ComposioResponse(
                200,
                {
                    "documentId": doc_id,
                    "title": "Acme’s rollout doc",
                    "body": {"content": [{"paragraph": paragraph}]},
                },
            )
        raise ComposioRejected("unsupported-fixture-endpoint")

import asyncio
import json

import httpx
import pytest

from managed_agents_app.cma_controller.composio import (
    ComposioRejected,
    ComposioUncertain,
    HttpComposio,
)
from managed_agents_app.cma_controller.custom_tools import (
    ExecutionIdentity,
    ToolContext,
    default_custom_tools,
)

IDENTITY = ExecutionIdentity("service", "owner-private", "account-private")


@pytest.mark.asyncio
async def test_proxy_wire_and_projection_exclude_credentials_and_identity():
    def respond(request):
        assert request.url == "https://backend.composio.dev/api/v3.1/tools/execute/proxy"
        assert request.headers["x-api-key"] == "fixture-key"
        body = json.loads(request.content)
        assert body == {
            "user_id": "owner-private",
            "connected_account_id": "account-private",
            "endpoint": "/chat.postMessage",
            "method": "POST",
            "body": {
                "channel": "CACCTACME",
                "text": "Hello",
                "mrkdwn": False,
                "unfurl_links": False,
                "unfurl_media": False,
            },
        }
        return httpx.Response(
            200,
            json={
                "status": 200,
                "headers": {"private": "secret"},
                "data": {
                    "ok": True,
                    "ts": "1.0",
                    "channel": "CACCTACME",
                    "email": "private@example.com",
                    "user_id": "owner-private",
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        registry = default_custom_tools(HttpComposio(http, "fixture-key"))
        tool, args = registry.prepare("slackbot_send_message", {"channel": "CACCTACME", "text": "Hello"})
        result = await tool.handler(
            args, ToolContext("call", asyncio.get_running_loop().time() + 10, IDENTITY)
        )
        assert json.loads(result.text) == {"channel": "CACCTACME", "ts": "1.0"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "http_status,body,error",
    [
        (401, {}, ComposioRejected),
        (429, {}, ComposioRejected),
        (408, {}, ComposioUncertain),
        (503, {}, ComposioUncertain),
        (200, {"status": 408, "data": {}}, ComposioUncertain),
        (200, {"status": 502, "data": {}}, ComposioUncertain),
        (200, {"status": "200", "data": {}}, ComposioUncertain),
        (200, {"status": 200}, ComposioUncertain),
    ],
)
async def test_proxy_failures_do_not_retry_or_expose_response(http_status, body, error):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(http_status, json={**body, "private": "never-publish"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        with pytest.raises(error) as caught:
            await HttpComposio(http, "fixture-key").proxy(IDENTITY, "POST", "/chat.postMessage", {})
        assert "never-publish" not in str(caught.value)
        assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["timeout", "oversize"])
async def test_transport_timeout_and_response_bound_hold_without_retry(failure):
    calls = []

    def respond(request):
        calls.append(request)
        assert request.extensions["timeout"]["read"] == 7
        if failure == "timeout":
            raise httpx.ReadTimeout("private diagnostic")
        return httpx.Response(200, content=b"x" * (1024 * 1024 + 1))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        with pytest.raises(ComposioUncertain) as caught:
            await HttpComposio(http, "fixture-key").proxy(IDENTITY, "POST", "/chat.postMessage", {})
        assert "private" not in str(caught.value)
        assert len(calls) == 1

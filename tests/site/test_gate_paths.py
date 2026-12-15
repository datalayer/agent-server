# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The Gate cannot be walked around by spelling an API address another way."""

from __future__ import annotations

from typing import Any
from urllib.parse import unquote

import httpx
import pytest

from agent_server.site.middleware import AgentServerMiddleware
from agent_server.site.openapi import plain_path, touches_prefix
from agent_server.site.proxy import create_proxy_app

#: Spellings of DELETE /api/orders/1 (denied by the policy) that a lenient server could serve.
SPELLINGS = [
    b"/foo/../api/orders/1",
    b"/foo/%2e%2e/api/orders/1",
    b"/foo/..%2Fapi/orders/1",
    b"//api/orders/1",
    b"/./api/orders/1",
    b"/API/orders/1",
    b"/Api/orders/1",
    b"/api;x=1/orders/1",
    b"/api./orders/1",
    b"/api%20/orders/1",
    b"/api/orders/1/.",
    b"/foo/%252e%252e/api/orders/1",
    b"/foo\\..\\api/orders/1",
]


def scope_of(raw_path: bytes, method: str = "DELETE") -> dict[str, Any]:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": unquote(raw_path.decode("latin-1")),
        "raw_path": raw_path,
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"shop.example")],
        "client": ("127.0.0.1", 1),
        "server": ("shop.example", 443),
    }


async def call(app, scope: dict[str, Any]) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app(scope, receive, send)
    return sent


@pytest.mark.parametrize("raw_path", SPELLINGS)
async def test_the_middleware_refuses_a_spelling_of_an_api_address(config, raw_path: bytes) -> None:
    reached: list[str] = []

    async def site(scope, receive, send):  # pragma: no cover - must not be reached
        reached.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"deleted"})

    sent = await call(AgentServerMiddleware(site, config), scope_of(raw_path))
    assert reached == []
    assert sent[0]["status"] in (400, 403)


@pytest.mark.parametrize("raw_path", SPELLINGS)
async def test_the_proxy_never_forwards_a_spelling_of_an_api_address(
    config, raw_path: bytes
) -> None:
    forwarded: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        forwarded.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(b"deleted"))

    app = create_proxy_app(
        config, client=httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    )
    sent = await call(app, scope_of(raw_path))
    assert forwarded == []
    assert sent[0]["status"] in (400, 403)


async def test_the_plain_address_is_still_decided_by_the_policy(config) -> None:
    async def site(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    middleware = AgentServerMiddleware(site, config)
    denied = await call(middleware, scope_of(b"/api/orders/1"))
    read = await call(middleware, scope_of(b"/api/products", method="GET"))
    trailing = await call(middleware, scope_of(b"/api/products/", method="GET"))
    assert denied[0]["status"] == 403
    assert read[0]["status"] == 200 and trailing[0]["status"] == 200


async def test_pages_beside_the_api_are_untouched(config) -> None:
    async def site(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": scope["path"].encode()})

    middleware = AgentServerMiddleware(site, config)
    for raw in (b"/apiary", b"/docs/../products", b"/api-docs", b"/Products//1"):
        sent = await call(middleware, scope_of(raw, method="GET"))
        assert sent[0]["status"] == 200, raw


async def test_a_websocket_spelling_of_the_api_is_closed(config) -> None:
    sent = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message)

    async def site(scope, receive, send):  # pragma: no cover - never reached
        raise AssertionError("the site was reached")

    await AgentServerMiddleware(site, config)(
        {"type": "websocket", "path": "/API/stream"}, receive, send
    )
    assert sent[0]["code"] == 1008


def test_plain_path() -> None:
    assert plain_path("/foo/../api/orders") == "/api/orders"
    assert plain_path("/x/%252e%252e/api/") == "/api/"
    assert plain_path("/api;jsessionid=1/x") == "/api/x"
    assert plain_path("/api/orders") == "/api/orders"
    assert touches_prefix("/API/x", "/api") and not touches_prefix("/apiary", "/api")


@pytest.mark.parametrize("value", ["..", ".", "", "../orders/1", "a/../../orders", "..\\orders"])
def test_a_tool_path_parameter_cannot_move_the_call(config, value: str) -> None:
    from agent_server.site.mcp import ToolInputRefused, build_request
    from agent_server.site.openapi import toolset

    operation = toolset(config.openapi_document, config.api_prefix)["getProduct"]
    with pytest.raises(ToolInputRefused, match="cannot be"):
        build_request(operation, {"id": value})
    path, _, _ = build_request(operation, {"id": "tea/green..x"})
    assert path == "/api/products/tea%2Fgreen..x"

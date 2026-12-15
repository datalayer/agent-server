# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml

from agent_server.site.config import ConfigRefused
from agent_server.site.proxy import app_from_env, create_proxy_app


def streamed(
    status: int, body: bytes = b"", headers: dict[str, str] | None = None
) -> httpx.Response:
    """A response as a real transport gives it: a stream not yet read."""
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(body))


class Upstream:
    """The site behind the proxy: records what reached it."""

    def __init__(
        self, status: int = 200, body: bytes | None = None, headers: dict[str, str] | None = None
    ) -> None:
        self.requests: list[httpx.Request] = []
        self.status, self.body, self.headers = status, body, headers

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.body is not None or self.headers is not None:
            return streamed(self.status, self.body or b"", self.headers)
        body = json.dumps({"url": str(request.url)}).encode()
        return streamed(200, body, {"content-type": "application/json", "x-upstream": "yes"})


def proxy(config, upstream: Upstream):
    client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    return create_proxy_app(config, client=client), client


async def test_only_the_allowlisted_headers_are_forwarded(config, client_for) -> None:
    upstream = Upstream()
    app, _ = proxy(config, upstream)
    async with client_for(app) as client:
        response = await client.get(
            "/products?page=2",
            headers={
                "Authorization": "Bearer secret",
                "Cookie": "session=secret",
                "Accept": "text/html",
                "User-Agent": "test-agent",
                "X-Custom": "1",
                "TE": "trailers",
                "Proxy-Authorization": "Basic x",
            },
        )
    assert response.status_code == 200
    assert response.json() == {"url": "https://backend.internal/products?page=2"}
    sent = upstream.requests[0].headers
    assert sent["accept"] == "text/html"
    assert sent["user-agent"] == "test-agent"
    assert sent["host"] == "backend.internal"
    for name in (
        "authorization",
        "cookie",
        "x-custom",
        "te",
        "proxy-authorization",
        "accept-encoding",
        "connection",
    ):
        assert name not in sent


async def test_credentials_are_forwarded_when_the_operator_lists_them(
    make_config, client_for
) -> None:
    upstream = Upstream()
    app, _ = proxy(make_config(forward_headers=["Authorization", "Cookie", "Connection"]), upstream)
    async with client_for(app) as client:
        await client.get(
            "/account", headers={"Authorization": "Bearer t", "Cookie": "s=1", "Connection": "x"}
        )
    sent = upstream.requests[0].headers
    assert sent["authorization"] == "Bearer t"
    assert sent["cookie"] == "s=1"
    assert "connection" not in sent  # hop-by-hop is never forwarded, even when listed


async def test_hop_by_hop_response_headers_are_dropped(config, client_for) -> None:
    upstream = Upstream(
        200,
        b"hello",
        {"Connection": "x-private", "X-Private": "1", "Keep-Alive": "timeout=5", "X-Kept": "yes"},
    )
    app, _ = proxy(config, upstream)
    async with client_for(app) as client:
        response = await client.get("/page")
    assert response.text == "hello"
    assert response.headers["x-kept"] == "yes"
    for name in ("x-private", "keep-alive", "connection"):
        assert name not in response.headers


async def test_redirects_are_returned_not_followed(config, client_for) -> None:
    upstream = Upstream(302, b"", {"Location": "https://elsewhere.example/"})
    app, _ = proxy(config, upstream)
    async with client_for(app) as client:
        response = await client.get("/old")
    assert response.status_code == 302
    assert response.headers["location"] == "https://elsewhere.example/"
    assert len(upstream.requests) == 1


@pytest.mark.parametrize(
    "raw_path", [b"@evil.example/x", b"//evil.example/x", b"evil.example", b"/\\evil.example"]
)
async def test_a_target_leaving_the_upstream_is_refused(config, raw_path: bytes) -> None:
    upstream = Upstream()
    app, _ = proxy(config, upstream)
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": raw_path.decode(),
        "raw_path": raw_path,
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"shop.example")],
        "client": ("127.0.0.1", 1),
        "server": ("shop.example", 443),
    }
    await app(scope, receive, send)
    assert sent[0]["status"] in (400, 404)
    assert upstream.requests == []


async def test_a_gated_api_call_is_refused_before_the_upstream(config, client_for) -> None:
    upstream = Upstream()
    app, _ = proxy(config, upstream)
    async with client_for(app) as client:
        response = await client.delete("/api/orders/1")
        allowed = await client.post("/api/orders", json={"sku": "T-1"})
    assert response.status_code == 403
    assert allowed.status_code == 200
    assert [str(r.url) for r in upstream.requests] == ["https://backend.internal/api/orders"]
    assert json.loads(upstream.requests[0].content) == {"sku": "T-1"}


async def test_a_tool_call_goes_to_the_upstream(config, client_for) -> None:
    upstream = Upstream()
    app, _ = proxy(config, upstream)
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "getProduct", "arguments": {"id": "x y"}},
    }
    async with client_for(app) as client:
        answer = (await client.post("/mcp", json=message)).json()
    assert answer["result"]["isError"] is False
    assert str(upstream.requests[0].url) == "https://backend.internal/api/products/x%20y"


async def test_the_discovery_documents_come_from_the_proxy(config, client_for) -> None:
    upstream = Upstream()
    app, _ = proxy(config, upstream)
    async with client_for(app) as client:
        assert (await client.get("/llms.txt")).text.startswith("# Shop")
    assert upstream.requests == []


async def test_the_client_is_closed_on_shutdown(config) -> None:
    app, client = proxy(config, Upstream())
    messages = iter([{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}])
    sent: list[str] = []

    async def receive():
        return next(messages)

    async def send(message):
        sent.append(message["type"])

    await app({"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}, receive, send)
    assert sent == ["lifespan.startup.complete", "lifespan.shutdown.complete"]
    assert client.is_closed


def test_the_proxy_needs_an_upstream(make_config) -> None:
    with pytest.raises(ConfigRefused, match="the proxy needs 'upstream'"):
        create_proxy_app(make_config(upstream=None))


def test_app_from_env(monkeypatch, tmp_path: Path, policy_file: Path) -> None:
    monkeypatch.delenv("AGENT_SERVER_CONFIG", raising=False)
    with pytest.raises(ConfigRefused, match="AGENT_SERVER_CONFIG names no configuration file"):
        app_from_env()
    path = tmp_path / "agent-server.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "name": "Shop",
                "origin": "https://shop.example",
                "upstream": "http://127.0.0.1:9",
                "policy": str(policy_file),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENT_SERVER_CONFIG", str(path))
    assert app_from_env() is not None

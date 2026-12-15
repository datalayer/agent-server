# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""What the proxy sends upstream and back: addresses, redirects, cookies, sizes, time."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from agent_server.site.middleware import AgentServerMiddleware
from agent_server.site.proxy import create_proxy_app, upstream_client


def proxied(config, handler) -> tuple[Any, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    async def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        answer = handler(request)
        return await answer if asyncio.iscoroutine(answer) else answer

    client = httpx.AsyncClient(transport=httpx.MockTransport(record))
    return create_proxy_app(config, client=client), seen


def visitor(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://shop.example"
    )


def answer(status: int = 200, headers: list[tuple[str, str]] | None = None) -> httpx.Response:
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(b"ok"))


# -- redirects and cookies ----------------------------------------------------


@pytest.mark.parametrize(
    ("upstream", "location", "public"),
    [
        (
            "https://backend.internal",
            "https://backend.internal/login?next=/a",
            "https://shop.example/login?next=/a",
        ),
        ("https://backend.internal", "https://backend.internal", "https://shop.example/"),
        (
            "https://backend.internal/app",
            "https://backend.internal/app/login",
            "https://shop.example/login",
        ),
        (
            "https://backend.internal",
            "https://accounts.example/sso",
            "https://accounts.example/sso",
        ),
        (
            "https://backend.internal",
            "http://backend.internal/login",
            "http://backend.internal/login",
        ),
        ("https://backend.internal", "/login", "/login"),
    ],
)
async def test_a_redirect_to_the_upstream_is_made_public(
    make_config, upstream: str, location: str, public: str
) -> None:
    app, _ = proxied(
        make_config(upstream=upstream), lambda r: answer(302, [("location", location)])
    )
    async with visitor(app) as client:
        response = await client.get("/account")
    assert response.status_code == 302
    assert response.headers["location"] == public


async def test_a_cookie_for_the_upstream_host_becomes_one_for_the_public_host(config) -> None:
    cookies = [
        ("set-cookie", "a=1; Domain=backend.internal; Path=/; HttpOnly"),
        ("set-cookie", "b=2; domain=.Backend.Internal; Secure"),
        ("set-cookie", "c=3; Domain=shop.example"),
        ("set-cookie", "d=4"),
    ]
    app, _ = proxied(config, lambda r: answer(200, cookies))
    async with visitor(app) as client:
        response = await client.get("/")
    assert response.headers.get_list("set-cookie") == [
        "a=1; Path=/; HttpOnly",
        "b=2; Secure",
        "c=3; Domain=shop.example",
        "d=4",
    ]


# -- who is calling -----------------------------------------------------------


async def test_a_caller_cannot_say_who_it_is(make_config) -> None:
    config = make_config(
        forward_headers=["accept", "x-forwarded-for", "x-forwarded-host", "forwarded", "x-real-ip"]
    )
    app, seen = proxied(config, lambda r: answer())
    async with visitor(app) as client:
        await client.get(
            "/",
            headers={
                "x-forwarded-for": "6.6.6.6",
                "x-forwarded-host": "evil.example",
                "x-forwarded-proto": "http",
                "forwarded": "for=6.6.6.6",
                "x-real-ip": "6.6.6.6",
            },
        )
    sent = seen[0].headers
    assert sent["x-forwarded-for"] == "127.0.0.1"
    assert sent["x-forwarded-proto"] == "https"
    assert sent["x-forwarded-host"] == "shop.example"
    assert sent["forwarded"] == "for=127.0.0.1;proto=https;host=shop.example"
    assert "x-real-ip" not in sent
    assert "6.6.6.6" not in str(sent.multi_items())


async def test_a_trusted_proxy_extends_the_chain(make_config) -> None:
    config = make_config(proxy={"trusted_proxies": ["127.0.0.0/8"]})
    app, seen = proxied(config, lambda r: answer())
    async with visitor(app) as client:
        await client.get(
            "/",
            headers={
                "x-forwarded-for": "203.0.113.9, not-an-address",
                "x-forwarded-proto": "https",
                "x-forwarded-host": "www.shop.example",
            },
        )
    sent = seen[0].headers
    assert sent["x-forwarded-for"] == "203.0.113.9, 127.0.0.1"
    assert sent["x-forwarded-host"] == "www.shop.example"
    assert sent["forwarded"] == "for=203.0.113.9, for=127.0.0.1;proto=https;host=www.shop.example"


def test_a_trusted_proxy_is_a_network(make_config) -> None:
    with pytest.raises(ValidationError, match="is not a network"):
        make_config(proxy={"trusted_proxies": ["the office"]})


# -- sizes --------------------------------------------------------------------


async def test_a_declared_body_over_the_limit_is_refused_before_the_upstream(make_config) -> None:
    app, seen = proxied(make_config(proxy={"max_body": 10}), lambda r: answer())
    async with visitor(app) as client:
        response = await client.post("/contact", content=b"x" * 11)
        small = await client.post("/contact", content=b"x" * 10)
    assert response.status_code == 413 and response.json()["error"] == "too_large"
    assert small.status_code == 200
    assert len(seen) == 1


async def test_a_streamed_body_over_the_limit_is_cut(make_config) -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        await request.aread()
        return answer()

    app, _ = proxied(make_config(proxy={"max_body": 10}), handler)

    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(4):
            yield b"xxxx"

    async with visitor(app) as client:
        response = await client.post("/contact", content=chunks())
    assert response.status_code == 413


async def test_a_gated_body_over_its_limit_is_refused(make_config, site) -> None:
    middleware = AgentServerMiddleware(site, make_config(gate={"max_body": 8}))
    async with visitor(middleware) as client:
        response = await client.post("/api/orders", content=b'{"sku": "long-name"}')
    assert response.status_code == 413
    assert middleware.budget.used == 0


async def test_gated_bodies_held_at_once_are_bounded(make_config) -> None:
    release = asyncio.Event()
    entered = asyncio.Event()

    async def slow_site(scope, receive, send):
        await receive()
        entered.set()
        await release.wait()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"done"})

    middleware = AgentServerMiddleware(slow_site, make_config(gate={"max_buffered": 30}))
    async with visitor(middleware) as client:
        first = asyncio.create_task(client.post("/api/orders", content=b"x" * 20))
        await entered.wait()
        assert middleware.budget.used == 20
        second = await client.post("/api/orders", content=b"y" * 20)
        assert second.status_code == 503 and second.headers["retry-after"] == "1"
        release.set()
        assert (await first).status_code == 200
    assert middleware.budget.used == 0


async def test_mcp_bodies_share_the_bound(make_config, site) -> None:
    middleware = AgentServerMiddleware(site, make_config(gate={"max_body": 16}))
    async with visitor(middleware) as client:
        response = await client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )
    assert response.status_code == 413


# -- time and connections -----------------------------------------------------


def test_the_upstream_client_carries_the_timeouts(make_config) -> None:
    client = upstream_client(
        make_config(proxy={"timeouts": {"connect": 2, "read": 7, "write": 8}, "max_connections": 9})
    )
    assert client.timeout.connect == 2 and client.timeout.read == 7 and client.timeout.write == 8
    assert client.follow_redirects is False
    pool = client._transport._pool  # type: ignore[attr-defined]
    assert pool._max_connections == 9


async def test_an_upstream_slower_than_the_total_is_a_504(make_config) -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return answer()

    app, _ = proxied(make_config(proxy={"timeouts": {"total": 0.05}}), slow)
    async with visitor(app) as client:
        response = await client.get("/")
    assert response.status_code == 504 and response.json()["error"] == "timeout"


async def test_an_upstream_timeout_is_a_504(config) -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    app, _ = proxied(config, timeout)
    async with visitor(app) as client:
        assert (await client.get("/")).status_code == 504

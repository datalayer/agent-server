# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

from __future__ import annotations

import json

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

from agent_server.site.middleware import AgentServerMiddleware


@pytest.fixture
def middleware(config, site) -> AgentServerMiddleware:
    return AgentServerMiddleware(site, config)


async def test_discovery_documents_are_served(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        llms = await client.get("/llms.txt")
        assert llms.status_code == 200
        assert llms.headers["content-type"].startswith("text/markdown")
        assert llms.text.startswith("# Shop")
        robots = await client.get("/robots.txt")
        assert "User-agent: OAI-SearchBot" in robots.text
        catalog = await client.get("/.well-known/api-catalog")
        assert catalog.headers["content-type"].startswith("application/linkset+json")
        assert 'rel="api-catalog"' in catalog.headers["link"]
        head = await client.head("/.well-known/api-catalog")
        assert head.status_code == 200 and head.content == b""
        card = await client.get("/.well-known/mcp/server-card.json")
        assert card.json()["endpoint"] == "https://shop.example/mcp"
        described = await client.get("/openapi.json")
        assert described.json()["servers"] == [{"url": "https://shop.example"}]


async def test_ordinary_pages_pass_through_untouched(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        page = await client.post("/checkout?step=2", content=b"form=1", headers={"Cookie": "s=1"})
    assert page.headers["x-site"] == "yes"
    echo = page.json()
    assert echo["path"] == "/checkout"
    assert echo["query"] == "step=2"
    assert echo["body"] == "form=1"
    assert echo["headers"]["cookie"] == "s=1"
    assert middleware.gate.counts() == {"allow": 0, "ask": 0, "deny": 0, "pending": 0}


async def test_a_path_that_only_starts_like_the_prefix_is_not_gated(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        response = await client.delete("/apiary")
    assert response.headers["x-site"] == "yes"


async def test_an_allowed_api_call_reaches_the_site(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        response = await client.post("/api/orders", json={"sku": "T-1"})
    assert response.status_code == 200
    assert json.loads(response.json()["body"]) == {"sku": "T-1"}


async def test_a_denied_api_call_is_403(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        response = await client.delete("/api/orders/1")
    assert response.status_code == 403
    assert response.json()["error"] == "denied"
    assert "staff delete orders" in response.json()["reason"]
    assert middleware.gate.counts()["deny"] == 1


async def test_an_asked_api_call_and_its_retry(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        first = await client.put("/api/carts/1", json={"items": 2})
        assert first.status_code == 403
        assert first.json()["error"] == "approval_required"
        approval = first.json()["approval"]["id"]
        pending = await client.put(
            "/api/carts/1", json={"items": 2}, headers={"Agent-Approval": approval}
        )
        assert pending.json()["error"] == "approval_required"
        middleware.gate.approvals.grant(approval)
        other_body = await client.put(
            "/api/carts/1", json={"items": 200}, headers={"Agent-Approval": approval}
        )
        assert other_body.status_code == 403
        assert other_body.json()["error"] == "denied"
        done = await client.put(
            "/api/carts/1", json={"items": 2}, headers={"Agent-Approval": approval}
        )
        assert done.status_code == 200
        assert json.loads(done.json()["body"]) == {"items": 2}
        again = await client.put(
            "/api/carts/1", json={"items": 2}, headers={"Agent-Approval": approval}
        )
        assert again.status_code == 403


async def test_identify_names_the_caller(config, site, client_for) -> None:
    middleware = AgentServerMiddleware(site, config, identify=lambda scope: "agent-9")
    async with client_for(middleware) as client:
        await client.get("/api/products")
    assert middleware.gate.activity.entries[-1].subject == "agent-9"  # type: ignore[attr-defined]


async def test_channels_switched_off_pass_through(make_config, site, client_for) -> None:
    middleware = AgentServerMiddleware(
        site, make_config(channels={"web": False, "api": False, "mcp": False})
    )
    async with client_for(middleware) as client:
        for path in ("/llms.txt", "/robots.txt", "/.well-known/api-catalog", "/openapi.json"):
            assert (await client.get(path)).headers["x-site"] == "yes"
        assert (await client.post("/mcp", json={})).headers["x-site"] == "yes"
        assert (await client.delete("/api/orders/1")).headers["x-site"] == "yes"
    assert middleware.gate.counts()["deny"] == 0


async def test_with_fastapi_style_add_middleware(config, client_for) -> None:
    async def home(request):
        return PlainTextResponse("home")

    async def product(request):
        return JSONResponse({"id": request.path_params["id"]})

    app = Starlette(routes=[Route("/", home), Route("/api/products/{id}", product)])
    app.add_middleware(AgentServerMiddleware, config=config)
    async with client_for(app) as client:
        assert (await client.get("/")).text == "home"
        assert (await client.get("/api/products/7")).json() == {"id": "7"}
        assert (await client.get("/llms.txt")).text.startswith("# Shop")
        assert (await client.delete("/api/products/7")).status_code == 403


async def test_non_http_scopes_pass_through(config) -> None:
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["type"])

    middleware = AgentServerMiddleware(app, config)
    await middleware({"type": "lifespan"}, None, None)
    await middleware({"type": "websocket", "path": "/live"}, None, None)
    assert seen == ["lifespan", "websocket"]


async def test_a_websocket_under_the_api_prefix_is_closed(config) -> None:
    sent = []

    async def app(scope, receive, send):  # pragma: no cover - never reached
        raise AssertionError("the site was reached")

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message)

    await AgentServerMiddleware(app, config)(
        {"type": "websocket", "path": "/api/stream"}, receive, send
    )
    assert sent == [{"type": "websocket.close", "code": 1008, "reason": "not open to agents"}]


async def test_an_api_call_is_classed_as_its_operation(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        refund = await client.post("/api/orders/42/refund")
        assert refund.status_code == 403
        assert refund.json()["error"] == "approval_required"
        assert "a person approves refunds" in refund.json()["reason"]
        assert "POST (/api/orders/42/refund)" in refund.json()["reason"]
    entry = middleware.gate.activity.entries[-1]  # type: ignore[attr-defined]
    assert entry.action_class == "buy"
    assert entry.rule == "refunds-ask"

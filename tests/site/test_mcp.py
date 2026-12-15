# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_server.site.middleware import AgentServerMiddleware


@pytest.fixture
def middleware(config, site) -> AgentServerMiddleware:
    return AgentServerMiddleware(site, config)


async def rpc(
    client, method: str, params: dict[str, Any] | None = None, *, request_id: int = 1, headers=None
) -> dict:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    response = await client.post("/mcp", json=message, headers=headers or {})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    return response.json()


async def test_initialize_echoes_a_supported_version(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        answer = await rpc(
            client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}
        )
        assert answer["result"]["protocolVersion"] == "2025-06-18"
        assert answer["result"]["capabilities"] == {"tools": {}}
        assert answer["result"]["serverInfo"]["name"] == "Shop"
        unknown = await rpc(client, "initialize", {"protocolVersion": "1999-01-01"})
        assert unknown["result"]["protocolVersion"] == "2025-11-25"


async def test_notifications_are_accepted_and_get_is_refused(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        response = await client.post(
            "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        assert response.status_code == 202
        assert response.content == b""
        assert (await client.get("/mcp")).status_code == 405
        assert (await rpc(client, "ping"))["result"] == {}


async def test_an_unknown_method_and_bad_json(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        answer = await rpc(client, "resources/list")
        assert answer["error"]["code"] == -32601
        bad = await client.post(
            "/mcp", content=b"{not json", headers={"content-type": "application/json"}
        )
        assert bad.json()["error"]["code"] == -32700


async def test_tools_list(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        tools = (await rpc(client, "tools/list"))["result"]["tools"]
    assert [tool["name"] for tool in tools][:2] == ["listProducts", "getProduct"]
    assert all(tool["inputSchema"]["type"] == "object" for tool in tools)


async def test_an_allowed_call_reaches_the_site(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        answer = await rpc(
            client,
            "tools/call",
            {"name": "listProducts", "arguments": {"q": "green tea", "tags": ["a", "b"]}},
        )
    result = answer["result"]
    assert result["isError"] is False
    echo = json.loads(result["content"][0]["text"])
    assert echo["method"] == "GET"
    assert echo["path"] == "/api/products"
    assert echo["query"] == "q=green+tea&tags=a&tags=b"


async def test_path_parameters_are_percent_encoded(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        answer = await rpc(
            client, "tools/call", {"name": "getProduct", "arguments": {"id": "a/b ?#../x"}}
        )
    echo = json.loads(answer["result"]["content"][0]["text"])
    assert echo["raw_path"] == "/api/products/a%2Fb%20%3F%23..%2Fx"
    assert echo["path"] == "/api/products/a/b ?#../x"


async def test_a_body_is_sent_as_json(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        answer = await rpc(
            client, "tools/call", {"name": "createOrder", "arguments": {"body": {"sku": "T-1"}}}
        )
    echo = json.loads(answer["result"]["content"][0]["text"])
    assert echo["method"] == "POST"
    assert json.loads(echo["body"]) == {"sku": "T-1"}
    assert echo["headers"]["content-type"] == "application/json"


async def test_a_missing_required_input_is_a_tool_error(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        answer = await rpc(client, "tools/call", {"name": "createOrder", "arguments": {}})
        assert answer["result"]["isError"] is True
        unknown = await rpc(client, "tools/call", {"name": "nope", "arguments": {}})
        assert unknown["error"]["code"] == -32602


async def test_a_denied_call_never_reaches_the_site(middleware, client_for) -> None:
    async with client_for(middleware) as client:
        answer = await rpc(client, "tools/call", {"name": "deleteOrder", "arguments": {"id": "1"}})
    result = answer["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["error"] == "denied"
    assert "staff delete orders" in result["content"][0]["text"]
    assert "method" not in result["content"][0]["text"]


async def test_an_asked_call_waits_for_its_approval(middleware, client_for) -> None:
    call = {"name": "refundOrder", "arguments": {"id": "42"}}
    async with client_for(middleware) as client:
        first = (await rpc(client, "tools/call", call))["result"]
        assert first["isError"] is True
        assert first["structuredContent"]["error"] == "approval_required"
        approval = first["structuredContent"]["approval"]["id"]
        pending = (
            await rpc(client, "tools/call", {**call, "_meta": {"agent-approval": approval}})
        )["result"]
        assert pending["structuredContent"]["error"] == "approval_required"
        middleware.gate.approvals.grant(approval)
        done = (await rpc(client, "tools/call", {**call, "_meta": {"agent-approval": approval}}))[
            "result"
        ]
        assert done["isError"] is False
        assert json.loads(done["content"][0]["text"])["path"] == "/api/orders/42/refund"
        # The header works too, and the approval is spent.
        spent = (await rpc(client, "tools/call", call, headers={"Agent-Approval": approval}))[
            "result"
        ]
        assert spent["structuredContent"]["error"] == "denied"


async def test_a_site_error_is_a_tool_error(make_config, site, client_for) -> None:
    document = make_config().openapi_document
    document = {
        **document,
        "paths": {**document["paths"], "/api/fail": {"get": {"operationId": "fail"}}},
    }
    middleware = AgentServerMiddleware(site, make_config(openapi=document))
    async with client_for(middleware) as client:
        answer = await rpc(client, "tools/call", {"name": "fail", "arguments": {}})
    assert answer["result"]["isError"] is True

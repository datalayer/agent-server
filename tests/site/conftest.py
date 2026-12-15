# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A small shop site, its OpenAPI description, its policy and its configuration."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from agent_server.site.config import AgentServerConfig

ORIGIN = "https://shop.example"

POLICY = {
    "scope": "organization",
    "rules": [
        {
            "name": "refunds-ask",
            "decision": "ask",
            "classes": ["buy"],
            "reason": "a person approves refunds",
        },
        {
            "name": "no-deletes",
            "decision": "deny",
            "classes": ["delete"],
            "reason": "staff delete orders",
        },
        {"name": "reads", "decision": "allow", "classes": ["read"]},
        {"name": "orders", "decision": "allow", "classes": ["write"], "paths": ["/api/orders"]},
    ],
}

OPENAPI: dict[str, Any] = {
    "openapi": "3.1.0",
    "info": {"title": "Shop", "version": "1"},
    "servers": [{"url": "https://backend.internal"}],
    "paths": {
        "/api/products": {
            "get": {
                "operationId": "listProducts",
                "summary": "List the products",
                "parameters": [
                    {"name": "q", "in": "query", "schema": {"type": "string"}},
                    {
                        "name": "tags",
                        "in": "query",
                        "schema": {"type": "array", "items": {"type": "string"}},
                    },
                    {"name": "x-trace", "in": "header", "schema": {"type": "string"}},
                ],
            }
        },
        "/api/products/{id}": {
            "parameters": [{"$ref": "#/components/parameters/Id"}],
            "get": {"operationId": "getProduct", "summary": "One product"},
        },
        "/api/orders": {
            "post": {
                "operationId": "createOrder",
                "summary": "Place an order",
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {"schema": {"$ref": "#/components/schemas/Order"}}
                    },
                },
            }
        },
        "/api/orders/{id}": {
            "parameters": [{"$ref": "#/components/parameters/Id"}],
            "delete": {"operationId": "deleteOrder"},
        },
        "/api/orders/{id}/refund": {
            "parameters": [{"$ref": "#/components/parameters/Id"}],
            "post": {
                "operationId": "refundOrder",
                "x-agent-action": "buy",
                "summary": "Refund an order",
            },
        },
        "/api/ping": {"get": {"summary": "Ping"}},
        "/about": {"get": {"operationId": "about"}},
    },
    "components": {
        "parameters": {
            "Id": {"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}
        },
        "schemas": {
            "Order": {
                "type": "object",
                "properties": {"sku": {"type": "string"}, "quantity": {"type": "integer"}},
                "required": ["sku"],
            }
        },
    },
}


@pytest.fixture
def policy_file(tmp_path: Path) -> Path:
    path = tmp_path / "policy.yaml"
    path.write_text(yaml.safe_dump(POLICY), encoding="utf-8")
    return path


@pytest.fixture
def make_config(policy_file: Path) -> Callable[..., AgentServerConfig]:
    def make(**overrides: Any) -> AgentServerConfig:
        data: dict[str, Any] = {
            "name": "Shop",
            "description": "A small shop.",
            "origin": ORIGIN,
            "upstream": "https://backend.internal",
            "openapi": OPENAPI,
            "policy": str(policy_file),
            "pages": [
                {"title": "Catalogue", "url": "/products", "description": "Everything we sell"}
            ],
        }
        data.update(overrides)
        return AgentServerConfig.model_validate(data)

    return make


@pytest.fixture
def config(make_config: Callable[..., AgentServerConfig]) -> AgentServerConfig:
    return make_config()


async def site_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    """The site: answers every request with what it received; ``/fail`` answers 500."""
    if scope["type"] != "http":
        return
    body = b""
    while True:
        message = await receive()
        body += message.get("body", b"")
        if not message.get("more_body"):
            break
    echo = {
        "method": scope["method"],
        "path": scope["path"],
        "raw_path": scope.get("raw_path", b"").decode("latin-1"),
        "query": scope.get("query_string", b"").decode("latin-1"),
        "body": body.decode("utf-8"),
        "headers": {k.decode(): v.decode() for k, v in scope["headers"]},
    }
    status = 500 if scope["path"].endswith("/fail") else 200
    payload = json.dumps(echo).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json"), (b"x-site", b"yes")],
        }
    )
    await send({"type": "http.response.body", "body": payload})


def _client_for(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN)


@pytest.fixture
def client_for() -> Callable[[Any], httpx.AsyncClient]:
    """An httpx client calling an ASGI app at the site's origin."""
    return _client_for


@pytest.fixture
def site() -> Any:
    return site_app

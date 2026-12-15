# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

from __future__ import annotations

import pytest

from agent_server.site.config import ConfigRefused
from agent_server.site.discovery import (
    api_catalog,
    llms_txt,
    mcp_server_card,
    openapi_document,
    robots_txt,
    served_documents,
)
from agent_server.site.openapi import action_class_of, operations, tool_of, toolset


def test_llms_txt(config) -> None:
    text = llms_txt(config)
    assert text.startswith("# Shop\n\n> A small shop.\n")
    # A page of the site is linked by its Markdown address (llmstxt.org: ".md" added).
    assert "## Pages\n\n- [Catalogue](https://shop.example/products.md): Everything we sell" in text
    assert "## Agents" in text
    assert "[API description](https://shop.example/openapi.json)" in text
    assert "[MCP endpoint](https://shop.example/mcp)" in text


def test_llms_txt_links_pages_as_they_are_when_markdown_is_off(make_config) -> None:
    text = llms_txt(make_config(markdown=False))
    assert "- [Catalogue](https://shop.example/products): Everything we sell" in text


def test_llms_txt_markdown_links_by_the_convention(make_config) -> None:
    text = llms_txt(
        make_config(
            pages=[
                {"title": "Home", "url": "/"},
                {"title": "Docs", "url": "https://shop.example/docs/"},
                {"title": "Notes", "url": "/notes.md"},
                {"title": "Search", "url": "/search?q=tea"},
                {"title": "Elsewhere", "url": "https://other.example/page"},
            ]
        )
    )
    assert "[Home](https://shop.example/index.html.md)" in text
    assert "[Docs](https://shop.example/docs/index.html.md)" in text
    assert "[Notes](https://shop.example/notes.md)" in text
    assert "[Search](https://shop.example/search?q=tea)" in text
    assert "[Elsewhere](https://other.example/page)" in text


def test_llms_txt_names_only_the_channels_that_are_on(make_config) -> None:
    text = llms_txt(make_config(channels={"mcp": False, "api": False}))
    assert "## Agents" not in text
    assert "openapi.json" not in text


def test_robots_txt(make_config) -> None:
    text = robots_txt(
        make_config(crawlers={"allow": ["OAI-SearchBot"], "deny": ["GPTBot", "CCBot"]})
    )
    assert text == (
        "User-agent: OAI-SearchBot\nAllow: /\n\n"
        "User-agent: GPTBot\nUser-agent: CCBot\nDisallow: /\n"
    )
    assert "Sitemap" not in text


def test_robots_txt_names_the_sitemap_when_configured(make_config) -> None:
    text = robots_txt(make_config(sitemap="https://shop.example/sitemap.xml"))
    assert text.endswith("Sitemap: https://shop.example/sitemap.xml\n")
    assert "User-agent: Claude-SearchBot" in text


def test_api_catalog(config) -> None:
    catalog = api_catalog(config)
    first, described = catalog["linkset"]
    assert first == {
        "anchor": "https://shop.example/.well-known/api-catalog",
        "item": [{"href": "https://shop.example/api"}],
    }
    assert described["anchor"] == "https://shop.example/api"
    assert described["service-desc"][0]["href"] == "https://shop.example/openapi.json"


def test_mcp_server_card(config) -> None:
    card = mcp_server_card(config)
    assert card["endpoint"] == "https://shop.example/mcp"
    assert card["transport"] == "streamable-http"
    names = [tool["name"] for tool in card["tools"]]
    assert names == [
        "listProducts",
        "getProduct",
        "createOrder",
        "deleteOrder",
        "refundOrder",
        "get_api_ping",
    ]


def test_openapi_document_points_at_the_origin(config) -> None:
    document = openapi_document(config)
    assert document is not None
    assert document["servers"] == [{"url": "https://shop.example"}]
    assert config.openapi_document["servers"] == [{"url": "https://backend.internal"}]


def test_served_documents(make_config) -> None:
    assert served_documents(make_config()) == [
        "/llms.txt",
        "/robots.txt",
        "/.well-known/api-catalog",
        "/.well-known/mcp/server-card.json",
        "/openapi.json",
    ]
    assert served_documents(make_config(openapi=None, channels={"mcp": False})) == [
        "/llms.txt",
        "/robots.txt",
        "/.well-known/api-catalog",
    ]
    assert served_documents(make_config(channels={"web": False})) == []


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        ("GET", "read"),
        ("HEAD", "read"),
        ("OPTIONS", "read"),
        ("DELETE", "delete"),
        ("POST", "write"),
        ("PUT", "write"),
        ("PATCH", "write"),
        ("TRACE", "execute"),
    ],
)
def test_action_class_of_a_method(method: str, expected: str) -> None:
    assert action_class_of(method) == expected


def test_x_agent_action_overrides_the_method() -> None:
    assert action_class_of("POST", {"x-agent-action": "buy"}) == "buy"
    with pytest.raises(ConfigRefused):
        action_class_of("POST", {"x-agent-action": "pay"})


def test_operations_resolve_references_and_classes(config) -> None:
    found = {op.operation_id: op for op in operations(config.openapi_document)}
    assert found["refundOrder"].action_class == "buy"
    assert found["deleteOrder"].action_class == "delete"
    assert found["get_api_ping"].path == "/api/ping"
    assert found["getProduct"].parameters[0]["name"] == "id"
    assert found["createOrder"].request_schema["required"] == ["sku"]


def test_only_operations_under_the_prefix_become_tools(config) -> None:
    tools = toolset(config.openapi_document, "/api")
    assert "about" not in tools
    assert "listProducts" in tools


def test_tool_of_an_operation(config) -> None:
    tools = toolset(config.openapi_document, "/api")
    listing = tool_of(tools["listProducts"])
    assert listing["inputSchema"]["properties"].keys() == {
        "q",
        "tags",
    }  # header parameters are not the agent's
    assert listing["annotations"]["readOnlyHint"] is True
    create = tool_of(tools["createOrder"])
    assert create["inputSchema"]["required"] == ["body"]
    assert create["inputSchema"]["properties"]["body"]["properties"]["quantity"] == {
        "type": "integer"
    }
    refund = tool_of(tools["refundOrder"])
    assert refund["inputSchema"]["required"] == ["id"]
    assert refund["description"] == "Refund an order"


def test_a_base_path_from_the_server_url_is_part_of_the_path() -> None:
    document = {
        "openapi": "3.0.0",
        "servers": [{"url": "https://api.example/api/v1"}],
        "paths": {"/things/{id}": {"get": {}}},
    }
    tools = toolset(document, "/api")
    assert list(tools) == ["get_api_v1_things_id"]
    assert tools["get_api_v1_things_id"].path == "/api/v1/things/{id}"


def test_two_operations_making_one_tool_are_refused() -> None:
    document = {
        "openapi": "3.0.0",
        "paths": {
            "/api/a": {"get": {"operationId": "same"}},
            "/api/b": {"get": {"operationId": "same"}},
        },
    }
    with pytest.raises(ConfigRefused, match="two operations make the tool 'same'"):
        toolset(document, "/api")


def test_the_operation_index_prefers_a_literal_path() -> None:
    from agent_server.site.openapi import OperationIndex

    document = {
        "openapi": "3.0.0",
        "paths": {
            "/api/orders/{id}": {"post": {"operationId": "update"}},
            "/api/orders/export": {"post": {"operationId": "export", "x-agent-action": "send"}},
        },
    }
    index = OperationIndex(operations(document))
    assert index.match("POST", "/api/orders/export").operation_id == "export"
    assert index.match("post", "/api/orders/7").operation_id == "update"
    assert index.match("POST", "/api/orders/7/x") is None
    assert index.match("GET", "/api/orders/7") is None

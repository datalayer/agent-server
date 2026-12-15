# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The documents an agent finds a site by, made from the configuration.

- ``/llms.txt`` (llmstxt.org): the site's name, what it is, its pages (each
  page of the site linked by its Markdown address, ``.md`` added, when
  ``markdown`` is on), and the agent addresses (the API description, the MCP
  endpoint);
- ``/robots.txt``: which AI crawlers may read the site;
- ``/.well-known/api-catalog`` (RFC 9727): where the API and its description are;
- ``/.well-known/mcp/server-card.json``: the MCP endpoint and its tools;
- ``/openapi.json``: the OpenAPI description, its server set to the site's origin.

Pure functions: nothing here reads a request or a file.
"""

from __future__ import annotations

import copy
from typing import Any

from .config import AgentServerConfig
from .markdown import markdown_path, same_site
from .openapi import base_path, tool_of, toolset

LLMS_TXT_PATH = "/llms.txt"
ROBOTS_TXT_PATH = "/robots.txt"
API_CATALOG_PATH = "/.well-known/api-catalog"
MCP_SERVER_CARD_PATH = "/.well-known/mcp/server-card.json"
OPENAPI_PATH = "/openapi.json"

API_CATALOG_TYPE = 'application/linkset+json; profile="https://www.rfc-editor.org/info/rfc9727"'
OPENAPI_TYPE = "application/vnd.oai.openapi+json"


def _absolute(config: AgentServerConfig, url: str) -> str:
    if url.startswith(("http://", "https://")):
        return url
    return config.origin + (url if url.startswith("/") else "/" + url)


def _page_link(config: AgentServerConfig, url: str) -> str:
    """A page's link in llms.txt: its Markdown address when the site serves pages as Markdown."""
    absolute = _absolute(config, url)
    if not config.markdown or not same_site(absolute, config.origin):
        return absolute
    path = absolute[len(config.origin) :] or "/"
    if "?" in path or "#" in path or path.lower().endswith(".md"):
        return absolute
    return config.origin + markdown_path(path)


def api_available(config: AgentServerConfig) -> bool:
    """Whether the API channel is on and an OpenAPI description says what it holds."""
    return config.channels.api and config.openapi_document is not None


def served_documents(config: AgentServerConfig) -> list[str]:
    """The paths of the documents this configuration serves."""
    if not config.channels.web:
        return []
    paths = [LLMS_TXT_PATH, ROBOTS_TXT_PATH]
    if config.channels.api:
        paths.append(API_CATALOG_PATH)
    if config.channels.mcp:
        paths.append(MCP_SERVER_CARD_PATH)
    if api_available(config):
        paths.append(OPENAPI_PATH)
    return paths


def llms_txt(config: AgentServerConfig) -> str:
    lines = [f"# {config.name}", ""]
    if config.description:
        lines += [f"> {config.description}", ""]
    if config.pages:
        lines += ["## Pages", ""]
        for page in config.pages:
            entry = f"- [{page.title}]({_page_link(config, page.url)})"
            if page.description:
                entry += f": {page.description}"
            lines.append(entry)
        lines.append("")
    agents: list[str] = []
    if api_available(config):
        agents.append(
            f"- [API description]({config.origin}{OPENAPI_PATH}): the OpenAPI description "
            "of the API "
            f"under {config.api_prefix}; every call is decided by the site's policy"
        )
    if config.channels.mcp:
        agents.append(
            f"- [MCP endpoint]({config.origin}{config.mcp_path}): Streamable HTTP, tools only; "
            f"its card is at {config.origin}{MCP_SERVER_CARD_PATH}"
        )
    if agents:
        lines += ["## Agents", "", *agents, ""]
    return "\n".join(lines)


def robots_txt(config: AgentServerConfig) -> str:
    groups: list[str] = []
    if config.crawlers.allow:
        groups.append(
            "\n".join([*(f"User-agent: {token}" for token in config.crawlers.allow), "Allow: /"])
        )
    if config.crawlers.deny:
        groups.append(
            "\n".join([*(f"User-agent: {token}" for token in config.crawlers.deny), "Disallow: /"])
        )
    text = "\n\n".join(groups)
    if config.sitemap:
        text += ("\n\n" if text else "") + f"Sitemap: {config.sitemap}"
    return text + "\n"


def api_catalog(config: AgentServerConfig) -> dict[str, Any]:
    """The RFC 9727 linkset: the catalog lists the API, the API links its description."""
    api = config.origin + config.api_prefix
    description: dict[str, Any] = {"anchor": api}
    if config.openapi_document is not None:
        description["service-desc"] = [{"href": config.origin + OPENAPI_PATH, "type": OPENAPI_TYPE}]
    if config.channels.web:
        description["service-doc"] = [
            {"href": config.origin + LLMS_TXT_PATH, "type": "text/markdown"}
        ]
    return {
        "linkset": [
            {"anchor": config.origin + API_CATALOG_PATH, "item": [{"href": api}]},
            description,
        ]
    }


def mcp_tools(config: AgentServerConfig) -> list[dict[str, Any]]:
    """The MCP tools: one per operation under the API prefix."""
    return [
        tool_of(operation)
        for operation in toolset(config.openapi_document, config.api_prefix).values()
    ]


def mcp_server_card(config: AgentServerConfig) -> dict[str, Any]:
    return {
        "name": config.name,
        "description": config.description,
        "endpoint": config.origin + config.mcp_path,
        "transport": "streamable-http",
        "capabilities": {"tools": {}},
        "tools": [
            {"name": tool["name"], "description": tool["description"]} for tool in mcp_tools(config)
        ],
    }


def openapi_document(config: AgentServerConfig) -> dict[str, Any] | None:
    """The OpenAPI description with one server, the site's origin: agents call through it."""
    if config.openapi_document is None:
        return None
    document = copy.deepcopy(config.openapi_document)
    document["servers"] = [{"url": config.origin + base_path(config.openapi_document)}]
    return document


__all__ = [
    "API_CATALOG_PATH",
    "API_CATALOG_TYPE",
    "LLMS_TXT_PATH",
    "MCP_SERVER_CARD_PATH",
    "OPENAPI_PATH",
    "OPENAPI_TYPE",
    "ROBOTS_TXT_PATH",
    "api_available",
    "api_catalog",
    "llms_txt",
    "mcp_server_card",
    "mcp_tools",
    "openapi_document",
    "robots_txt",
    "served_documents",
]

# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Datalayer Agent Server: put an Agent Server in front of your site.

Discovery documents (llms.txt, robots.txt, the API catalog, the MCP server
card), an MCP endpoint made of the site's API operations, and a Gate deciding
every API and tool call by an agent-shield policy. See ``agent_server.site``.
"""

from .__version__ import __version__

# Imported on first use: a host CLI imports this package to list its commands, and the
# site layer brings Starlette, httpx and agent-shield.
_SITE_NAMES = frozenset(
    {
        "APPROVAL_HEADER",
        "ActivityEntry",
        "ActivityLog",
        "AgentServerConfig",
        "AgentServerMiddleware",
        "Approval",
        "ApprovalStore",
        "Channels",
        "ConfigRefused",
        "Crawlers",
        "Decider",
        "Gate",
        "GateDecision",
        "GateOutcome",
        "GateRequest",
        "InMemoryActivityLog",
        "InMemoryApprovalStore",
        "JsonlActivityLog",
        "McpEndpoint",
        "Operation",
        "Page",
        "Report",
        "Reporter",
        "ShieldDecider",
        "action_class_of",
        "api_catalog",
        "app_from_env",
        "console_state",
        "create_console_app",
        "create_proxy_app",
        "gate_from_config",
        "html_to_markdown",
        "llms_txt",
        "load_config",
        "load_openapi",
        "mcp_server_card",
        "mcp_tools",
        "openapi_document",
        "operations",
        "reporter_from_config",
        "robots_txt",
        "tool_of",
        "toolset",
    }
)


def __getattr__(name: str):
    if name in _SITE_NAMES:
        from . import site

        return getattr(site, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["__version__", *sorted(_SITE_NAMES)]

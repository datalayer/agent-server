# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The Agent Server in front of a site: discovery documents, an MCP endpoint, and the Gate.

Two ways to run it:

- inside the site's own ASGI app:
  ``app.add_middleware(AgentServerMiddleware, config=load_config(...))``;
- as a proxy in front of it: ``create_proxy_app(load_config(...))``,
  or ``agent-server proxy --config``.
"""

from __future__ import annotations

from .config import (
    AgentServerConfig,
    Channels,
    ConfigRefused,
    Crawlers,
    Enrichment,
    Page,
    Report,
    load_config,
)
from .console import console_state, create_console_app
from .discovery import (
    api_catalog,
    llms_txt,
    mcp_server_card,
    mcp_tools,
    openapi_document,
    robots_txt,
)
from .gate import (
    ActivityEntry,
    ActivityLog,
    Approval,
    ApprovalStore,
    Decider,
    Gate,
    GateDecision,
    GateOutcome,
    GateRequest,
    InMemoryActivityLog,
    InMemoryApprovalStore,
    JsonlActivityLog,
    ShieldDecider,
    gate_from_config,
)
from .markdown import html_to_markdown
from .mcp import McpEndpoint
from .middleware import APPROVAL_HEADER, AgentServerMiddleware
from .openapi import Operation, action_class_of, load_openapi, operations, tool_of, toolset
from .proxy import app_from_env, create_proxy_app
from .report import Reporter, reporter_from_config

__all__ = [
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
    "Enrichment",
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
]

# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Which requests come from AI agents: one list of agent families, read everywhere.

The list names each family by the token it sends in its ``User-Agent`` (and
that a robots.txt names), the company behind it, and what it fetches for:

- ``training``: a crawler collecting pages to train models;
- ``search``: a crawler indexing pages for an AI search or answer engine;
- ``user``: a fetch made while a person talks to an assistant.

robots.txt lets the ``search`` and ``user`` families in by default
(``DEFAULT_CRAWLERS_ALLOW``); the operator names the others. robots.txt asks;
with ``crawlers.enforce`` a request whose ``User-Agent`` names a token under
``crawlers.deny`` is refused (``named_token``). Reporting
counts a request as an agent's when its ``User-Agent`` names a family, when it
asks for Markdown, or when it reaches the MCP endpoint.

A ``User-Agent`` is what a caller says, not proof of who it is: an agent is
``verified`` only when it proved its identity (a signature, an address its
company publishes, reverse DNS: see ``verify``).

``Google-Extended`` and ``Applebot-Extended`` are robots.txt tokens only:
those companies fetch with their ordinary crawlers, so no request names them.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

Purpose = Literal["training", "search", "user"]


@dataclass(frozen=True)
class AgentFamily:
    token: str
    operator: str
    purpose: Purpose


#: The AI agent and crawler families this package knows, by their User-Agent token.
AGENT_FAMILIES: tuple[AgentFamily, ...] = (
    AgentFamily("GPTBot", "OpenAI", "training"),
    AgentFamily("OAI-SearchBot", "OpenAI", "search"),
    AgentFamily("ChatGPT-User", "OpenAI", "user"),
    AgentFamily("ClaudeBot", "Anthropic", "training"),
    AgentFamily("Claude-SearchBot", "Anthropic", "search"),
    AgentFamily("Claude-User", "Anthropic", "user"),
    AgentFamily("PerplexityBot", "Perplexity", "search"),
    AgentFamily("Perplexity-User", "Perplexity", "user"),
    AgentFamily("Google-Extended", "Google", "training"),
    AgentFamily("Applebot-Extended", "Apple", "training"),
    AgentFamily("Bytespider", "ByteDance", "training"),
    AgentFamily("CCBot", "Common Crawl", "training"),
    AgentFamily("Amazonbot", "Amazon", "training"),
    AgentFamily("meta-externalagent", "Meta", "training"),
    AgentFamily("meta-externalfetcher", "Meta", "user"),
    AgentFamily("MistralAI-User", "Mistral AI", "user"),
    AgentFamily("DuckAssistBot", "DuckDuckGo", "search"),
    AgentFamily("cohere-ai", "Cohere", "training"),
)

#: The families a robots.txt lets in unless the operator says otherwise: search and user fetches.
DEFAULT_CRAWLERS_ALLOW: tuple[str, ...] = tuple(
    family.token for family in AGENT_FAMILIES if family.purpose in ("search", "user")
)


def token_pattern(token: str) -> re.Pattern[str]:
    """A token as a whole word of a User-Agent: "ClaudeBot" is not found in "NotClaudeBot2"."""
    return re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(token)}(?![A-Za-z0-9_])", re.IGNORECASE)


_FAMILY_PATTERNS = tuple((family.token, token_pattern(family.token)) for family in AGENT_FAMILIES)


def agent_family(user_agent: str | None) -> str | None:
    """The family a ``User-Agent`` names, as the list spells it, or ``None``."""
    if not user_agent:
        return None
    for token, pattern in _FAMILY_PATTERNS:
        if pattern.search(user_agent):
            return token
    return None


def named_token(user_agent: str | None, tokens: Sequence[str]) -> str | None:
    """The first of ``tokens`` a ``User-Agent`` names as a whole word, or ``None``.

    What ``crawlers.enforce`` refuses by: the tokens under ``crawlers.deny``,
    which may name a crawler this package's list does not know.
    """
    if not user_agent:
        return None
    for token in tokens:
        if token and token_pattern(token).search(user_agent):
            return token
    return None


def _quality(parameters: list[str]) -> float:
    for parameter in parameters:
        name, _, value = parameter.partition("=")
        if name.strip().lower() == "q":
            try:
                return min(max(float(value.strip()), 0.0), 1.0)
            except ValueError:
                return 0.0
    return 1.0


def wants_markdown(accept: str | None) -> bool:
    """Whether an ``Accept`` header ranks ``text/markdown`` above ``text/html``.

    HTML's rank is that of ``text/html``, else ``text/*``, else ``*/*``. Ranked
    equal, the type listed first wins, as most servers read it.
    """
    if not accept:
        return False
    markdown: tuple[float, int] | None = None
    html: dict[str, tuple[float, int]] = {}
    for position, item in enumerate(accept.split(",")):
        media, *parameters = item.split(";")
        media = media.strip().lower()
        ranked = (_quality(parameters), -position)
        if media == "text/markdown":
            markdown = ranked
        elif media in ("text/html", "text/*", "*/*"):
            html.setdefault(media, ranked)
    if markdown is None or markdown[0] <= 0:
        return False
    rival = html.get("text/html") or html.get("text/*") or html.get("*/*")
    return rival is None or markdown > rival


__all__ = [
    "AGENT_FAMILIES",
    "DEFAULT_CRAWLERS_ALLOW",
    "AgentFamily",
    "agent_family",
    "named_token",
    "token_pattern",
    "wants_markdown",
]

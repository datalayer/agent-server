# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

from __future__ import annotations

import pytest

from agent_server.site.agents import AGENT_FAMILIES, DEFAULT_CRAWLERS_ALLOW, agent_family
from agent_server.site.config import Crawlers


@pytest.mark.parametrize(
    ("user_agent", "family"),
    [
        (
            "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.2; +https://openai.com/gptbot)",
            "GPTBot",
        ),
        ("Mozilla/5.0 (compatible; ChatGPT-User/1.0; +https://openai.com/bot)", "ChatGPT-User"),
        ("Mozilla/5.0 (compatible; ClaudeBot/1.0; +claudebot@anthropic.com)", "ClaudeBot"),
        ("Claude-User/1.0", "Claude-User"),
        ("Mozilla/5.0 (compatible; PerplexityBot/1.0)", "PerplexityBot"),
        ("Perplexity-User/1.0", "Perplexity-User"),
        (
            "meta-externalagent/1.1 (+https://developers.facebook.com/docs/sharing/webmasters/crawler)",
            "meta-externalagent",
        ),
        ("CCBot/2.0 (https://commoncrawl.org/faq/)", "CCBot"),
        ("mistralai-user/1.0", "MistralAI-User"),
        ("Mozilla/5.0 (X11; Linux x86_64) Gecko/20100101 Firefox/140.0", None),
        ("NotGPTBotAtAll", None),
        ("", None),
        (None, None),
    ],
)
def test_agent_family(user_agent: str | None, family: str | None) -> None:
    assert agent_family(user_agent) == family


def test_one_list_feeds_robots_txt() -> None:
    tokens = [family.token for family in AGENT_FAMILIES]
    assert len(tokens) == len(set(tokens))
    assert Crawlers().allow == list(DEFAULT_CRAWLERS_ALLOW)
    for token in (
        "OAI-SearchBot",
        "ChatGPT-User",
        "Claude-SearchBot",
        "Claude-User",
        "PerplexityBot",
        "Perplexity-User",
    ):
        assert token in DEFAULT_CRAWLERS_ALLOW
    for token in ("GPTBot", "ClaudeBot", "CCBot", "Google-Extended", "Bytespider"):
        assert token not in DEFAULT_CRAWLERS_ALLOW

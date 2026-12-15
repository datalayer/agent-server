# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Which agents are let in, and the Markdown its owner wrote for a page.

``crawlers.enforce`` refuses a crawler named under ``crawlers.deny`` by its
``User-Agent``; ``markdown_pages`` sends a file of the owner's in place of the
conversion.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, Response
from starlette.routing import Route

from agent_server.site.agents import named_token
from agent_server.site.config import MAX_MARKDOWN_PAGE, ConfigRefused, load_config
from agent_server.site.middleware import AgentServerMiddleware
from agent_server.site.proxy import create_proxy_app

GPTBOT = "Mozilla/5.0 AppleWebKit/537.36 (compatible; GPTBot/1.2; +https://openai.com/gptbot)"
CHATGPT = "Mozilla/5.0 (compatible; ChatGPT-User/1.0; +https://openai.com/bot)"
BROWSER = "Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0"
DRAWN = "<!doctype html><title>Shop</title><body><div id=root></div></body>"


class Recorder:
    """A reporter that keeps what it is given."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def record(self, event: dict[str, Any]) -> None:
        self.events.append(event)


def make_site() -> tuple[Starlette, list[Request]]:
    seen: list[Request] = []

    async def page(request: Request) -> Response:
        seen.append(request)
        return HTMLResponse(DRAWN)

    return Starlette(routes=[Route("/{path:path}", page, methods=["GET", "HEAD", "POST"])]), seen


def client_of(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://shop.example"
    )


def test_a_token_is_named_as_a_whole_word() -> None:
    assert named_token(GPTBOT, ["CCBot", "GPTBot"]) == "GPTBot"
    assert named_token(GPTBOT.lower(), ["GPTBot"]) == "GPTBot"
    assert named_token("NotGPTBot2/1.0", ["GPTBot"]) is None
    assert named_token(BROWSER, ["GPTBot"]) is None
    assert named_token(None, ["GPTBot"]) is None
    # A crawler this package's list does not know is named all the same.
    assert named_token("SomeNewBot/3.1", ["SomeNewBot"]) == "SomeNewBot"


async def test_without_enforce_a_denied_crawler_is_only_asked(make_config) -> None:
    site, seen = make_site()
    config = make_config(crawlers={"allow": [], "deny": ["GPTBot"]})
    async with client_of(AgentServerMiddleware(site, config)) as client:
        assert (await client.get("/tea", headers={"user-agent": GPTBOT})).status_code == 200
        assert "User-agent: GPTBot\nDisallow: /" in (await client.get("/robots.txt")).text
    assert len(seen) == 1


async def test_with_enforce_a_denied_crawler_is_refused_everywhere_but_robots(make_config) -> None:
    site, seen = make_site()
    recorder = Recorder()
    config = make_config(crawlers={"allow": ["ChatGPT-User"], "deny": ["GPTBot"], "enforce": True})
    app = AgentServerMiddleware(site, config, reporter=recorder)
    async with client_of(app) as client:
        for path in ("/tea", "/tea.md", "/llms.txt", "/api/products", "/mcp", "/logo.png"):
            refused = await client.get(path, headers={"user-agent": GPTBOT})
            assert refused.status_code == 403, path
            assert "GPTBot" in refused.text
        assert (await client.post("/mcp", headers={"user-agent": GPTBOT})).status_code == 403
        assert (await client.head("/tea", headers={"user-agent": GPTBOT})).text == ""
        robots = await client.get("/robots.txt", headers={"user-agent": GPTBOT})
        assert robots.status_code == 200 and "Disallow: /" in robots.text
        # The site was never asked for the crawler; everyone else gets through.
        assert seen == []
        assert (await client.get("/tea", headers={"user-agent": CHATGPT})).status_code == 200
        assert (await client.get("/tea", headers={"user-agent": BROWSER})).status_code == 200
    refusals = [event for event in recorder.events if event["kind"] == "agent.refused"]
    assert len(refusals) == 8
    assert refusals[0] == {
        "at": refusals[0]["at"],
        "kind": "agent.refused",
        "path": "/tea",
        "status": 403,
        "agent": "GPTBot",
        "verified": False,
        "ms": refusals[0]["ms"],
    }
    # robots.txt, read by the crawler, is a file served; the assistant's page is a page read.
    assert [event["kind"] for event in recorder.events if event["kind"] != "agent.refused"] == [
        "file.served",
        "page.read",
    ]


async def test_a_denied_crawler_unknown_to_the_list_is_refused_under_its_own_name(
    make_config,
) -> None:
    site, _ = make_site()
    recorder = Recorder()
    config = make_config(crawlers={"allow": [], "deny": ["SomeNewBot"], "enforce": True})
    async with client_of(AgentServerMiddleware(site, config, reporter=recorder)) as client:
        answer = await client.get("/tea", headers={"user-agent": "SomeNewBot/3.1"})
    assert answer.status_code == 403
    assert recorder.events[0]["agent"] == "SomeNewBot"


async def test_the_proxy_refuses_before_the_upstream_is_asked(make_config) -> None:
    asked: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            stream=httpx.ByteStream(DRAWN.encode()),
        )

    config = make_config(crawlers={"allow": [], "deny": ["GPTBot"], "enforce": True})
    app = create_proxy_app(
        config, client=httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    )
    async with client_of(app) as client:
        assert (await client.get("/tea", headers={"user-agent": GPTBOT})).status_code == 403
        assert asked == []
        assert (await client.get("/tea", headers={"user-agent": BROWSER})).status_code == 200
    assert len(asked) == 1


def test_a_crawler_token_is_letters_digits_and_marks(make_config) -> None:
    with pytest.raises(ValidationError, match="not a User-Agent token"):
        make_config(crawlers={"allow": [], "deny": ["GPT Bot\nAllow: /"]})


async def test_markdown_written_for_a_page_is_sent_in_place_of_the_conversion(
    make_config, tmp_path: Path
) -> None:
    written = tmp_path / "home.md"
    written.write_text("# Shop\n\nTea and coffee, delivered in two days.\n", encoding="utf-8")
    pricing = tmp_path / "pricing.md"
    pricing.write_text("# Prices\n\nSencha: 8 €.\n", encoding="utf-8")
    site, seen = make_site()
    recorder = Recorder()
    config = make_config(markdown_pages={"/": str(written), "/pricing/": str(pricing)})
    app = AgentServerMiddleware(site, config, reporter=recorder)
    async with client_of(app) as client:
        asked = await client.get("/", headers={"accept": "text/markdown"})
        assert asked.status_code == 200
        assert asked.headers["content-type"] == "text/markdown; charset=utf-8"
        assert asked.headers["vary"] == "Accept"
        assert asked.text == written.read_text(encoding="utf-8")
        assert (await client.get("/index.html.md")).text == asked.text
        # /pricing and /pricing/ name one page, by Accept and by its .md address.
        for path in ("/pricing", "/pricing/"):
            answer = await client.get(path, headers={"accept": "text/markdown"})
            assert answer.text.startswith("# Prices"), path
        assert (await client.get("/pricing.md")).text.startswith("# Prices")
        head = await client.head("/", headers={"accept": "text/markdown"})
        assert head.status_code == 200 and head.text == ""
        assert head.headers["content-length"] == str(len(written.read_bytes()))
        # The site was asked for none of them.
        assert seen == []
        # A page with nothing written is converted as before; a person gets the page.
        other = await client.get("/other", headers={"accept": "text/markdown"})
        assert other.headers["content-type"].startswith("text/markdown") and "# Shop" in other.text
        person = await client.get("/", headers={"accept": "text/html", "user-agent": BROWSER})
        assert person.text == DRAWN
    reads = [event for event in recorder.events if event["path"] in ("/", "/index.html.md")]
    assert [(event["kind"], event["markdown"], event["status"]) for event in reads] == [
        ("page.read", True, 200)
    ] * 3


async def test_markdown_off_sends_nothing_written(make_config, tmp_path: Path) -> None:
    written = tmp_path / "home.md"
    written.write_text("# Shop\n", encoding="utf-8")
    site, _ = make_site()
    config = make_config(markdown=False, markdown_pages={"/": str(written)})
    async with client_of(AgentServerMiddleware(site, config)) as client:
        answer = await client.get("/", headers={"accept": "text/markdown"})
    assert answer.text == DRAWN


def test_a_written_page_that_cannot_be_read_is_refused_at_load(
    make_config, tmp_path: Path, policy_file: Path
) -> None:
    with pytest.raises(ValidationError, match="no Markdown file"):
        make_config(markdown_pages={"/": str(tmp_path / "missing.md")})
    large = tmp_path / "large.md"
    large.write_bytes(b"x" * (MAX_MARKDOWN_PAGE + 1))
    with pytest.raises(ValidationError, match="larger than"):
        make_config(markdown_pages={"/": str(large)})
    binary = tmp_path / "binary.md"
    binary.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ValidationError, match="not UTF-8"):
        make_config(markdown_pages={"/": str(binary)})
    with pytest.raises(ValidationError, match="named by its path"):
        make_config(markdown_pages={"pricing": str(large)})
    with pytest.raises(ValidationError, match="named by its path"):
        make_config(markdown_pages={"/pricing?plan=1": str(large)})
    # In the file, the Markdown is read from the configuration's own folder.
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "home.md").write_text("# Home\n", encoding="utf-8")
    path = tmp_path / "agent-server.yaml"
    document = {
        "name": "Shop",
        "origin": "https://shop.example",
        "policy": str(policy_file),
        "markdown_pages": {"/": "pages/home.md"},
        "crawlers": {"allow": ["ChatGPT-User"], "deny": ["GPTBot"], "enforce": True},
    }
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    loaded = load_config(path)
    assert loaded.written_markdown("/") == b"# Home\n"
    assert loaded.crawlers.enforce is True
    document["markdown_pages"] = {"/": "pages/gone.md"}
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    with pytest.raises(ConfigRefused, match="no Markdown file"):
        load_config(path)

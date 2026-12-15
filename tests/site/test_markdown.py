# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Markdown for agents: the converter, and the answers in both modes."""

from __future__ import annotations

import gzip

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from agent_server.site.agents import wants_markdown
from agent_server.site.markdown import (
    html_candidates,
    html_to_markdown,
    is_markdown_address,
    markdown_path,
)
from agent_server.site.middleware import AgentServerMiddleware
from agent_server.site.proxy import create_proxy_app

PAGE = """<!doctype html>
<html><head><title>Shop · Tea</title><base href="/shop/">
<style>body { color: red }</style><script>track()</script></head>
<body>
<header><a href="/">Shop</a><nav><a href="/tea">Tea</a><a href="/coffee">Coffee</a></nav></header>
<div role="navigation">Breadcrumbs</div>
<main>
<h1>Green <em>tea</em></h1>
<p>Our <a href="leaves?grade=1">leaves</a> are <strong>fresh</strong>; brew with <code>80 °C</code>
water.<br>Steep three minutes.
<ul><li>Sencha<li>Matcha<ul><li>Ceremonial</ul><li>Gyokuro</ul>
<ol><li>Warm the pot</li><li>Pour</li></ol>
<pre><code class="language-python">def brew(minutes=3):
    return "tea"
</code></pre>
<table><thead><tr><th>Name<th>Price</thead><tbody><tr><td>Sencha<td>8 | 10</tbody></table>
<blockquote><p>The best tea.</p></blockquote>
<img src="/img/tea.png" alt="A cup">
<a href="javascript:alert(1)">Click</a>
<div hidden>Hidden offer</div><div aria-hidden="true">Decoration</div>
<form><input name="q"><button>Search</button></form>
</main>
<footer>© Shop</footer>
</body></html>"""


def test_the_converter_keeps_the_content_and_drops_the_rest() -> None:
    text = html_to_markdown(PAGE, "https://shop.example/tea")
    assert text.startswith("# Green *tea*\n")
    assert "[leaves](https://shop.example/shop/leaves?grade=1)" in text
    assert "**fresh**" in text and "`80 °C`" in text
    assert "water.  \nSteep three minutes." in text
    assert "- Sencha\n- Matcha\n  - Ceremonial\n- Gyokuro" in text
    assert "1. Warm the pot\n2. Pour" in text
    assert '```python\ndef brew(minutes=3):\n    return "tea"\n```' in text
    assert "| Name | Price |\n| --- | --- |\n| Sencha | 8 \\| 10 |" in text
    assert "> The best tea." in text
    assert "![A cup](https://shop.example/img/tea.png)" in text
    for gone in (
        "track()",
        "color: red",
        "Breadcrumbs",
        "Coffee",
        "© Shop",
        "Hidden offer",
        "Decoration",
        "Search",
        "javascript:",
        "alert",
    ):
        assert gone not in text


def test_without_main_the_site_header_goes_and_the_title_leads() -> None:
    html = (
        "<html><head><title>About us</title></head><body>"
        "<header>Site banner</header><article><header><h2>Our story</h2></header>"
        "<p>Since 1901.</p></article><footer>Footer</footer></body></html>"
    )
    text = html_to_markdown(html, "https://shop.example/about")
    assert text == "# About us\n\n## Our story\n\nSince 1901.\n"


@pytest.mark.parametrize(
    ("accept", "wanted"),
    [
        ("text/markdown", True),
        ("text/markdown, text/html;q=0.9", True),
        ("text/html, text/markdown", False),
        ("text/markdown, text/html", True),
        ("text/html;q=0.9, text/markdown;q=0.8", False),
        ("text/markdown;q=0, */*", False),
        ("text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8", False),
        ("text/markdown;q=0.9, */*;q=0.8", True),
        (None, False),
    ],
)
def test_markdown_is_wanted_when_ranked_above_html(accept: str | None, wanted: bool) -> None:
    assert wants_markdown(accept) is wanted


def test_markdown_addresses() -> None:
    assert markdown_path("/") == "/index.html.md"
    assert markdown_path("/docs/") == "/docs/index.html.md"
    assert markdown_path("/docs/intro") == "/docs/intro.md"
    assert html_candidates("/docs/intro.md") == ["/docs/intro"]
    assert html_candidates("/index.html.md") == ["/index.html", "/"]
    assert is_markdown_address("/a/readme.MD") and not is_markdown_address("/.md")


# -- the middleware -----------------------------------------------------------


def make_site() -> tuple[Starlette, list[Request]]:
    seen: list[Request] = []

    async def page(request: Request) -> Response:
        seen.append(request)
        path = request.url.path
        if path == "/notes.md":
            return PlainTextResponse("# The site's own notes", media_type="text/markdown")
        if path in ("/tea", "/"):
            return HTMLResponse(PAGE, headers={"cache-control": "max-age=60", "set-cookie": "s=1"})
        if path == "/big":
            return HTMLResponse("<p>" + "x" * 5000 + "</p>")
        if path == "/zipped":
            return Response(
                gzip.compress(PAGE.encode()),
                media_type="text/html",
                headers={"content-encoding": "gzip"},
            )
        if path == "/catch-all.md":
            return HTMLResponse("<h1>Rendered at any address</h1>")
        if path == "/data.json":
            return JSONResponse({"a": 1})
        if path.startswith("/api/"):
            return HTMLResponse("<p>api html</p>")
        return PlainTextResponse("not found", status_code=404)

    return Starlette(routes=[Route("/{path:path}", page, methods=["GET", "HEAD"])]), seen


def client_of(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://shop.example"
    )


async def test_a_page_asked_as_markdown_is_converted(make_config) -> None:
    site, seen = make_site()
    async with client_of(AgentServerMiddleware(site, make_config())) as client:
        response = await client.get(
            "/tea", headers={"accept": "text/markdown", "accept-encoding": "gzip"}
        )
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/markdown; charset=utf-8"
    assert response.headers["vary"] == "Accept"
    assert response.headers["cache-control"] == "max-age=60"
    assert "set-cookie" not in response.headers
    assert response.text.startswith("# Green *tea*")
    # The site was asked for its HTML, uncompressed.
    assert seen[0].headers["accept"] == "text/html"
    assert "accept-encoding" not in seen[0].headers


async def test_people_get_the_page_untouched(make_config) -> None:
    site, _ = make_site()
    async with client_of(AgentServerMiddleware(site, make_config())) as client:
        response = await client.get("/tea", headers={"accept": "text/html,*/*;q=0.8"})
    assert response.text == PAGE
    assert "vary" not in response.headers


async def test_a_dot_md_address_is_the_page_as_markdown(make_config) -> None:
    site, _ = make_site()
    async with client_of(AgentServerMiddleware(site, make_config())) as client:
        page = await client.get("/tea.md")
        home = await client.get("/index.html.md")
        own = await client.get("/notes.md")
        missing = await client.get("/nothing.md")
        head = await client.head("/tea.md")
        catch_all = await client.get("/catch-all.md")
        catch_all_head = await client.head("/catch-all.md")
        own_head = await client.head("/notes.md")
    assert page.status_code == 200 and page.text.startswith("# Green *tea*")
    assert home.status_code == 200 and home.text.startswith("# Green *tea*")
    assert own.text == "# The site's own notes"
    assert missing.status_code == 404
    assert catch_all.text == "# Rendered at any address\n"
    assert catch_all_head.text == "" and int(catch_all_head.headers["content-length"]) == 26
    assert own_head.text == "" and own_head.headers["content-type"].startswith("text/markdown")
    assert head.status_code == 200 and head.text == ""
    assert int(head.headers["content-length"]) == len(page.content)


async def test_what_cannot_be_converted_is_passed_on(make_config) -> None:
    site, _ = make_site()
    md = {"accept": "text/markdown"}
    async with client_of(
        AgentServerMiddleware(site, make_config(markdown_max_html=1000))
    ) as client:
        big = await client.get("/big", headers=md)
        zipped = await client.get("/zipped", headers=md)
        data = await client.get("/data.json", headers=md)
        missing = await client.get("/nowhere", headers=md)
        api = await client.get("/api/products", headers=md)
    assert big.headers["content-type"].startswith("text/html") and big.text.endswith("</p>")
    assert len(big.text) > 5000 and big.headers["vary"] == "Accept"
    assert zipped.headers["content-type"].startswith("text/html")
    assert data.json() == {"a": 1}
    assert missing.status_code == 404
    # The API is never converted.
    assert api.headers["content-type"].startswith("text/html")


async def test_markdown_off_passes_everything(make_config) -> None:
    site, _ = make_site()
    async with client_of(AgentServerMiddleware(site, make_config(markdown=False))) as client:
        response = await client.get("/tea", headers={"accept": "text/markdown"})
        dot_md = await client.get("/tea.md")
    assert response.text == PAGE
    assert dot_md.status_code == 404


async def test_the_proxy_serves_markdown_from_the_upstream(make_config) -> None:
    asked: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if request.url.path == "/tea":
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                stream=httpx.ByteStream(PAGE.encode()),
            )
        return httpx.Response(404, stream=httpx.ByteStream(b"no"))

    client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    proxy = create_proxy_app(make_config(), client=client)
    async with client_of(proxy) as agent:
        by_accept = await agent.get("/tea", headers={"accept": "text/markdown"})
        by_address = await agent.get("/tea.md")
        person = await agent.get("/tea", headers={"accept": "text/html"})
    assert by_accept.headers["content-type"] == "text/markdown; charset=utf-8"
    assert "[leaves](https://shop.example/shop/leaves?grade=1)" in by_accept.text
    assert by_address.text == by_accept.text
    assert person.text == PAGE
    assert asked[0].headers["accept"] == "text/html"
    assert [request.url.path for request in asked] == ["/tea", "/tea.md", "/tea", "/tea"]

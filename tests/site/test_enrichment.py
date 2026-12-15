# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Agent enrichment: the agent's tag added to the pages people fetch, and to nothing else."""

from __future__ import annotations

import gzip
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

from agent_server.cli import app as cli
from agent_server.site.config import load_config
from agent_server.site.console import console_state
from agent_server.site.enrich import (
    MARKER,
    MAX_TAG,
    build_tag,
    charset_of,
    csp_refusal,
    read_tag,
)
from agent_server.site.gate import gate_from_config
from agent_server.site.middleware import AgentServerMiddleware
from agent_server.site.proxy import create_proxy_app

SCRIPT = "https://agents.example/embed/agent.js"
TAG = f'<script src="{SCRIPT}" async></script>\n<demo-agent agent="A1"></demo-agent>'
PAGE = "<!doctype html><html><head><title>Shop</title></head><body><h1>Shop</h1></body></html>"
BROWSER = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0", "Accept": "text/html"}
ENRICHMENT: dict[str, Any] = {"enabled": True, "html": TAG, "agent": "A1"}


class Upstream:
    """The site behind the proxy: one answer, and the requests that reached it."""

    def __init__(
        self,
        body: bytes | str = PAGE,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
        chunks: int = 1,
    ) -> None:
        self.requests: list[httpx.Request] = []
        self.body = body.encode("utf-8") if isinstance(body, str) else body
        self.status = status
        self.headers = {"content-type": "text/html; charset=utf-8", **(headers or {})}
        self.chunks = chunks

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = b"" if request.method == "HEAD" else self.body
        if self.chunks > 1:
            size = max(1, len(body) // self.chunks)
            pieces = [body[at : at + size] for at in range(0, len(body), size)]

            async def stream():
                for piece in pieces:
                    yield piece

            return httpx.Response(self.status, headers=self.headers, content=stream())
        return httpx.Response(self.status, headers=self.headers, stream=httpx.ByteStream(body))


async def fetch(
    make_config,
    client_for,
    upstream: Upstream,
    path: str = "/",
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    **config: Any,
) -> httpx.Response:
    loaded = make_config(**{"enrichment": ENRICHMENT, **config})
    app = create_proxy_app(
        loaded, client=httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    )
    async with client_for(app) as client:
        return await client.request(method, path, headers=BROWSER if headers is None else headers)


def enriched(response: httpx.Response) -> bool:
    return MARKER in response.text


# -- what is enriched -------------------------------------------------------


async def test_a_page_a_person_fetches_gets_the_tag_once_before_body_end(
    make_config, client_for
) -> None:
    upstream = Upstream(headers={"etag": '"abc"', "content-md5": "x", "accept-ranges": "bytes"})
    response = await fetch(make_config, client_for, upstream, "/products")
    assert response.status_code == 200
    assert response.text == PAGE.replace("</body>", MARKER + TAG + "\n</body>")
    assert response.text.count(SCRIPT) == 1
    # The length is the enriched page's; the validators of the upstream's bytes are gone.
    assert int(response.headers["content-length"]) == len(response.content)
    for gone in ("etag", "content-md5", "accept-ranges"):
        assert gone not in response.headers
    # An agent is answered another page: the caches in between are told.
    assert {part.strip() for part in response.headers["vary"].split(",")} == {
        "Accept",
        "User-Agent",
    }
    # The upstream was asked for the page plain.
    assert upstream.requests[0].headers.get("accept-encoding") in (None, "identity")


async def test_off_by_default_and_when_disabled(make_config, client_for) -> None:
    upstream = Upstream(headers={"etag": '"abc"'})
    for enrichment in ({}, {"enabled": False, "html": TAG}):
        response = await fetch(make_config, client_for, upstream, enrichment=enrichment)
        assert response.text == PAGE and response.headers["etag"] == '"abc"'
        assert "vary" not in response.headers


async def test_a_page_streamed_in_pieces_is_enriched(make_config, client_for) -> None:
    page = PAGE.replace("<h1>Shop</h1>", "<p>" + "word " * 2000 + "</p>").replace(
        "</body>", "</BoDy >"
    )
    response = await fetch(make_config, client_for, Upstream(page, chunks=7))
    assert response.text == page.replace("</BoDy >", MARKER + TAG + "\n</BoDy >")


async def test_the_tag_goes_before_the_last_body_end(make_config, client_for) -> None:
    page = "<html><body><script>var s = '</body>';</script><p>x</p></body></html>"
    response = await fetch(make_config, client_for, Upstream(page))
    assert response.text.endswith(f"<p>x</p>{MARKER}{TAG}\n</body></html>")
    assert response.text.count(MARKER) == 1


@pytest.mark.parametrize(
    ("path", "expected"),
    [("/", True), ("/docs/intro", True), ("/admin/users", False), ("/shop", False)],
)
async def test_only_the_paths_named(make_config, client_for, path: str, expected: bool) -> None:
    paths = {"include": ["/", "/docs/*", "/admin/*"], "exclude": ["/admin/*"]}
    response = await fetch(
        make_config, client_for, Upstream(), path, enrichment={**ENRICHMENT, "paths": paths}
    )
    assert enriched(response) is expected


# -- what is not ------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"User-Agent": "Mozilla/5.0 (compatible; ClaudeBot/1.0)", "Accept": "text/html"},
        {"User-Agent": "Mozilla/5.0 AppleWebKit ChatGPT-User/1.0", "Accept": "*/*"},
    ],
)
async def test_an_agent_is_answered_the_page_as_the_site_wrote_it(
    make_config, client_for, headers: dict[str, str]
) -> None:
    response = await fetch(make_config, client_for, Upstream(), headers=headers)
    assert response.text == PAGE
    assert "User-Agent" in response.headers["vary"]
    with_agents = await fetch(
        make_config,
        client_for,
        Upstream(),
        headers=headers,
        enrichment={**ENRICHMENT, "agents": True},
    )
    # One page for everyone: nothing to vary on.
    assert enriched(with_agents) and "vary" not in with_agents.headers


async def test_markdown_for_an_agent_never_holds_the_tag(make_config, client_for) -> None:
    for path, headers in (("/", {"Accept": "text/markdown"}), ("/products.md", BROWSER)):
        response = await fetch(make_config, client_for, Upstream(), path, headers=headers)
        assert response.headers["content-type"].startswith("text/markdown")
        assert "# Shop" in response.text
        assert SCRIPT not in response.text and "demo-agent" not in response.text
    # Markdown switched off: who asks for it is still an agent, and gets the plain page.
    response = await fetch(
        make_config, client_for, Upstream(), headers={"Accept": "text/markdown"}, markdown=False
    )
    assert response.text == PAGE


async def test_the_agent_servers_own_addresses_are_never_enriched(make_config, client_for) -> None:
    upstream = Upstream()
    for path in ("/llms.txt", "/robots.txt", "/.well-known/api-catalog", "/openapi.json"):
        response = await fetch(make_config, client_for, upstream, path)
        assert response.status_code == 200 and not enriched(response)
    assert upstream.requests == []
    # A gated API path that answers HTML, and the MCP address, are not pages.
    response = await fetch(make_config, client_for, upstream, "/api/products")
    assert response.text == PAGE
    response = await fetch(make_config, client_for, upstream, "/mcp")
    assert not enriched(response)
    # With the channels off those paths are the site's, and still no page of the enrichment.
    response = await fetch(
        make_config,
        client_for,
        upstream,
        "/llms.txt",
        channels={"web": False, "api": False, "mcp": False},
    )
    assert enriched(response)  # the site's own HTML at a path the Agent Server does not serve


@pytest.mark.parametrize(
    "upstream",
    [
        Upstream(status=404),
        Upstream(status=500),
        Upstream(b"", status=304),
        Upstream(b"", status=302, headers={"location": "https://shop.example/next"}),
        Upstream(status=206, headers={"content-range": "bytes 0-10/90"}),
        Upstream(headers={"content-type": "application/json"}),
        Upstream(headers={"content-type": "application/xhtml+xml"}),
        Upstream(headers={"content-type": "text/plain"}),
        Upstream(headers={"cache-control": "public, no-transform"}),
        Upstream("<div>a fragment, with no body end</div>"),
    ],
    ids=[
        "404",
        "500",
        "304",
        "302",
        "206",
        "json",
        "xhtml",
        "text",
        "no-transform",
        "fragment",
    ],
)
async def test_other_answers_are_passed_on_untouched(
    make_config, client_for, upstream: Upstream
) -> None:
    upstream.headers.setdefault("etag", '"abc"')
    response = await fetch(make_config, client_for, upstream)
    assert response.status_code == upstream.status
    assert response.content == upstream.body
    assert response.headers["etag"] == '"abc"'


async def test_head_post_and_range_requests_are_untouched(make_config, client_for) -> None:
    upstream = Upstream(headers={"etag": '"abc"'})
    head = await fetch(make_config, client_for, upstream, method="HEAD")
    assert head.content == b"" and head.headers["etag"] == '"abc"'
    post = await fetch(make_config, client_for, upstream, "/form", method="POST")
    assert post.text == PAGE
    ranged = await fetch(
        make_config, client_for, upstream, headers={**BROWSER, "Range": "bytes=0-10"}
    )
    assert ranged.text == PAGE and ranged.headers["etag"] == '"abc"'


async def test_never_twice(make_config, client_for) -> None:
    once = await fetch(make_config, client_for, Upstream())
    again = await fetch(make_config, client_for, Upstream(once.text, headers={"etag": '"abc"'}))
    assert again.text == once.text and again.headers["etag"] == '"abc"'


@pytest.mark.parametrize(
    "already",
    [
        f'<script async src="{SCRIPT}"></script>',
        '<Demo-Agent agent="other"></Demo-Agent>',
    ],
)
async def test_a_page_that_holds_the_tag_already_is_untouched(
    make_config, client_for, already: str
) -> None:
    page = PAGE.replace("</body>", already + "</body>")
    response = await fetch(make_config, client_for, Upstream(page))
    assert response.text == page


async def test_nothing_of_the_request_is_written_into_the_page(make_config, client_for) -> None:
    mark = "REFLECTED-7f3a"
    response = await fetch(
        make_config,
        client_for,
        Upstream(),
        f"/{mark}?q={mark}",
        headers={**BROWSER, "Referer": f"https://x.example/{mark}", "X-Probe": mark},
    )
    assert enriched(response) and mark not in response.text


# -- encodings and charsets -------------------------------------------------


async def test_the_upstream_is_asked_plain_even_when_accept_encoding_is_forwarded(
    make_config, client_for
) -> None:
    upstream = Upstream()
    response = await fetch(
        make_config,
        client_for,
        upstream,
        headers={**BROWSER, "Accept-Encoding": "gzip, br, zstd"},
        forward_headers=["accept", "user-agent", "accept-encoding"],
    )
    assert enriched(response)
    assert upstream.requests[0].headers["accept-encoding"] == "identity"
    # An agent's request is not enriched: its own Accept-Encoding goes on as it is.
    agent = {"User-Agent": "ClaudeBot/1.0", "Accept-Encoding": "gzip"}
    await fetch(
        make_config,
        client_for,
        upstream,
        headers=agent,
        forward_headers=["accept", "user-agent", "accept-encoding"],
    )
    assert upstream.requests[1].headers["accept-encoding"] == "gzip"


@pytest.mark.parametrize("encoding", ["gzip", "br", "zstd"])
async def test_a_compressed_answer_is_never_touched(
    make_config, client_for, encoding: str, caplog
) -> None:
    packed = gzip.compress(PAGE.encode())  # the bytes are opaque to the proxy whatever the coding
    upstream = Upstream(packed, headers={"content-encoding": encoding, "etag": '"abc"'})
    loaded = make_config(enrichment=ENRICHMENT)
    app = create_proxy_app(
        loaded, client=httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    )
    with caplog.at_level(logging.WARNING, logger="agent_server.enrichment"):
        async with client_for(app) as client:
            for _ in range(3):
                async with client.stream("GET", "/", headers=BROWSER) as response:
                    raw = b"".join([chunk async for chunk in response.aiter_raw()])
                assert raw == packed
                assert response.headers["content-encoding"] == encoding
                assert response.headers["etag"] == '"abc"'
    said = [record for record in caplog.records if "compressed" in record.getMessage()]
    assert len(said) == 1 and encoding in said[0].getMessage()


@pytest.mark.parametrize(
    ("content_type", "body", "codec"),
    [
        (
            "text/html; charset=ISO-8859-1",
            PAGE.replace("Shop", "Café").encode("latin-1"),
            "latin-1",
        ),
        ("text/html", b"\xef\xbb\xbf" + PAGE.replace("Shop", "Café").encode("utf-8"), "utf-8"),
        (
            "text/html",
            PAGE.replace("<head>", '<head><meta charset="windows-1252">')
            .replace("Shop", "Café")
            .encode("cp1252"),
            "cp1252",
        ),
        ("text/html", PAGE.replace("Shop", "Café").encode("utf-8"), "utf-8"),
    ],
    ids=["header", "bom", "meta", "default"],
)
async def test_the_charset_is_the_headers_then_the_pages_then_utf8(
    make_config, client_for, content_type: str, body: bytes, codec: str
) -> None:
    response = await fetch(
        make_config, client_for, Upstream(body, headers={"content-type": content_type})
    )
    expected = body.decode(codec).replace("</body>", MARKER + TAG + "\n</body>").encode(codec)
    assert response.content == expected
    assert response.headers["content-type"] == content_type


async def test_a_page_that_does_not_read_in_its_charset_is_untouched(
    make_config, client_for, caplog
) -> None:
    body = PAGE.replace("Shop", "Café").encode("latin-1")  # not UTF-8, though it says so
    for content_type in ("text/html; charset=utf-8", "text/html; charset=no-such-charset"):
        with caplog.at_level(logging.WARNING, logger="agent_server.enrichment"):
            response = await fetch(
                make_config, client_for, Upstream(body, headers={"content-type": content_type})
            )
        assert response.content == body
    assert any("does not read" in record.getMessage() for record in caplog.records)


def test_charset_of_reads_the_header_first() -> None:
    assert charset_of('text/html; charset="Shift_JIS"', b"<meta charset=utf-8>") == "Shift_JIS"
    assert (
        charset_of(
            "text/html", b'<meta http-equiv="Content-Type" content="text/html; charset=koi8-r">'
        )
        == "koi8-r"
    )
    assert charset_of("text/html", b"<p>") == "utf-8"


async def test_a_tag_with_characters_the_charset_lacks_is_written_as_references(
    make_config, client_for
) -> None:
    tag = f'<script src="{SCRIPT}" async></script><demo-agent title="Olá ✓"></demo-agent>'
    body = PAGE.encode("latin-1")
    response = await fetch(
        make_config,
        client_for,
        Upstream(body, headers={"content-type": "text/html; charset=latin-1"}),
        enrichment={"enabled": True, "html": tag},
    )
    assert 'title="Olá &#10003;"' in response.content.decode("latin-1")


async def test_a_page_larger_than_the_cap_is_passed_on_untouched_and_said_once(
    make_config, client_for, caplog
) -> None:
    page = PAGE.replace("<h1>Shop</h1>", "<p>" + "x" * 5000 + "</p>")
    enrichment = {**ENRICHMENT, "max_html": 1000}
    with caplog.at_level(logging.WARNING, logger="agent_server.enrichment"):
        # Its length declared, then streamed without one: both whole, both untouched.
        declared = await fetch(
            make_config,
            client_for,
            Upstream(page, headers={"content-length": str(len(page)), "etag": '"abc"'}),
            enrichment=enrichment,
        )
        streamed = await fetch(
            make_config, client_for, Upstream(page, chunks=9), enrichment=enrichment
        )
    assert declared.text == page and declared.headers["etag"] == '"abc"'
    assert streamed.text == page
    assert (
        sum("larger than" in record.getMessage() for record in caplog.records) == 2
    )  # one a proxy


# -- Content-Security-Policy -----------------------------------------------

TAG_OF = read_tag(TAG)
ORIGIN = "https://shop.example"


@pytest.mark.parametrize(
    ("policy", "refused"),
    [
        ("img-src 'self'", None),
        ("default-src 'self'", ("default-src", "https://agents.example")),
        ("default-src 'self'; script-src 'self' https://agents.example", None),
        ("script-src 'self' agents.example", None),
        ("script-src 'self' *.example", None),
        ("script-src https:", None),
        ("script-src *", None),
        ("script-src 'none'", ("script-src", "https://agents.example")),
        ("script-src https://agents.example/embed/", None),
        ("script-src https://agents.example/other/", ("script-src", "https://agents.example")),
        ("script-src https://agents.example:8443", ("script-src", "https://agents.example")),
        ("script-src http://agents.example", None),
        ("script-src 'self' 'nonce-r4nd0m'", ("script-src", "https://agents.example")),
        ("script-src 'nonce-r4nd0m' https://agents.example", None),
        (
            "script-src 'nonce-r4nd0m' 'strict-dynamic' https://agents.example",
            ("script-src", "https://agents.example"),
        ),
        (
            "script-src https://agents.example; script-src-elem 'self'",
            ("script-src-elem", "https://agents.example"),
        ),
        ("script-src *, script-src 'self'", ("script-src", "https://agents.example")),
        ("sandbox allow-forms", ("sandbox", "allow-scripts")),
        ("sandbox allow-scripts", None),
    ],
)
def test_what_a_policy_lets_through(policy: str, refused: tuple[str, str] | None) -> None:
    found = csp_refusal([policy], TAG_OF, ORIGIN)
    assert (None if found is None else (found.directive, found.add)) == refused


def test_code_written_in_the_tag_needs_unsafe_inline_and_a_site_script_needs_self() -> None:
    inline = read_tag("<script>start()</script><demo-agent></demo-agent>")
    assert csp_refusal(["script-src 'unsafe-inline'"], inline, ORIGIN) is None
    assert csp_refusal(["script-src 'self'"], inline, ORIGIN) is not None
    assert csp_refusal(["script-src 'unsafe-inline' 'nonce-x'"], inline, ORIGIN) is not None
    own = read_tag('<script src="/static/agent.js"></script><demo-agent></demo-agent>')
    assert csp_refusal(["script-src 'self'"], own, ORIGIN) is None
    assert csp_refusal(["script-src https://cdn.example"], own, ORIGIN) is not None


async def test_a_policy_that_stops_the_tag_leaves_the_page_and_names_the_directive_once(
    make_config, client_for, caplog
) -> None:
    upstream = Upstream(headers={"content-security-policy": "default-src 'self'", "etag": '"abc"'})
    loaded = make_config(enrichment=ENRICHMENT)
    app = create_proxy_app(
        loaded, client=httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    )
    with caplog.at_level(logging.WARNING, logger="agent_server.enrichment"):
        async with client_for(app) as client:
            for path in ("/", "/products"):
                response = await client.get(path, headers=BROWSER)
                assert response.text == PAGE and response.headers["etag"] == '"abc"'
                # The site's policy is its own: never rewritten.
                assert response.headers["content-security-policy"] == "default-src 'self'"
    lines = [record.getMessage() for record in caplog.records]
    assert len(lines) == 1
    assert "add https://agents.example to default-src" in lines[0] and "not enriched" in lines[0]


async def test_a_policy_in_a_meta_element_counts_too(make_config, client_for) -> None:
    page = PAGE.replace(
        "<head>",
        '<head><meta http-equiv="Content-Security-Policy" content="script-src \'self\'">',
    )
    response = await fetch(make_config, client_for, Upstream(page))
    assert response.text == page
    allowed = page.replace("'self'", "'self' https://agents.example")
    assert enriched(await fetch(make_config, client_for, Upstream(allowed)))


async def test_a_policy_that_allows_the_script_and_a_report_only_one_do_not_stop_it(
    make_config, client_for
) -> None:
    for headers in (
        {"content-security-policy": "default-src 'self'; script-src 'self' https://agents.example"},
        {"content-security-policy-report-only": "default-src 'none'"},
    ):
        response = await fetch(make_config, client_for, Upstream(headers=headers))
        assert enriched(response)
        assert {k: v for k, v in response.headers.items() if k in headers} == headers


async def test_csp_report_adds_the_tag_anyway_and_says_so(make_config, client_for, caplog) -> None:
    policy = "script-src 'self' 'nonce-r4nd0m'"
    with caplog.at_level(logging.WARNING, logger="agent_server.enrichment"):
        response = await fetch(
            make_config,
            client_for,
            Upstream(headers={"content-security-policy": policy}),
            enrichment={**ENRICHMENT, "csp": "report"},
        )
    assert enriched(response) and response.headers["content-security-policy"] == policy
    # No nonce is copied into the tag: the page's nonce is the site's to give.
    assert "nonce" not in response.text
    assert any("enriched, but" in record.getMessage() for record in caplog.records)


# -- the configuration ------------------------------------------------------


def test_the_tag_built_from_its_parts_is_escaped(make_config) -> None:
    loaded = make_config(
        enrichment={
            "enabled": True,
            "script": "https://agents.example/a.js?x=1&y=2",
            "element": "demo-agent",
            "agent": 'A"1<',
            "attributes": {"mode": "bubble", "label": "Tom & 'Co' <b>"},
        }
    )
    assert loaded.enrichment.tag.html == (
        '<script src="https://agents.example/a.js?x=1&amp;y=2" async></script>\n'
        '<demo-agent agent="A&quot;1&lt;" mode="bubble" '
        'label="Tom &amp; &#x27;Co&#x27; &lt;b&gt;"></demo-agent>'
    )
    assert loaded.enrichment.tag.scripts == ("https://agents.example/a.js?x=1&y=2",)
    assert loaded.enrichment.tag.elements == ("demo-agent",)


@pytest.mark.parametrize(
    ("enrichment", "says"),
    [
        ({"enabled": True}, "no tag"),
        ({"html": TAG, "script": SCRIPT, "element": "demo-agent"}, "not both"),
        ({"script": SCRIPT}, "both script and element"),
        ({"script": "http://agents.example/a.js", "element": "demo-agent"}, "over https"),
        ({"script": "javascript:alert(1)", "element": "demo-agent"}, "never code"),
        ({"script": " JaVa\tScript:alert(1)", "element": "demo-agent"}, "never code"),
        ({"script": "//agents.example/a.js", "element": "demo-agent"}, "https address"),
        ({"script": "https://u:p@agents.example/a.js", "element": "demo-agent"}, "credentials"),
        ({"script": SCRIPT, "element": "div"}, "custom element"),
        ({"script": SCRIPT, "element": "demo-agent><script"}, "custom element"),
        ({"script": SCRIPT, "element": "demo-agent", "attributes": {"a b": "x"}}, "attribute"),
        ({"script": SCRIPT, "element": "demo-agent", "attributes": {"onclick": "x()"}}, "code"),
        (
            {"script": SCRIPT, "element": "demo-agent", "attributes": {"href": "javascript:x()"}},
            "code",
        ),
        (
            {"script": SCRIPT, "element": "demo-agent", "agent": "A", "attributes": {"agent": "B"}},
            "given once",
        ),
        ({"html": "x" * (MAX_TAG + 1)}, "at most"),
        ({"html": "just words"}, "no element"),
        ({"html": '<script src="http://agents.example/a.js"></script>'}, "over https"),
        ({"html": '<a href="javascript:alert(1)">x</a>'}, "holds code"),
        ({"html": '<demo-agent onload="x()"></demo-agent>'}, "code in an attribute"),
        ({"html": "</body><demo-agent></demo-agent>"}, "page's own"),
        (
            {"html": '<meta http-equiv="refresh" content="0"><demo-agent></demo-agent>'},
            "page's own",
        ),
        ({"html": "<!-- hello --><demo-agent></demo-agent>"}, "no comment"),
        ({"html": TAG, "paths": {"include": ["docs/*"]}}, "starts with '/'"),
        ({"html": TAG, "position": "head"}, "body-end"),
        ({"html": TAG, "csp": "rewrite"}, "skip"),
        ({"html": TAG, "unknown": True}, "Extra inputs"),
    ],
)
def test_a_tag_that_cannot_be_trusted_is_refused_at_load(
    make_config, enrichment: dict[str, Any], says: str
) -> None:
    with pytest.raises(ValidationError) as refused:
        make_config(enrichment=enrichment)
    assert says in str(refused.value)


def test_a_script_on_localhost_or_of_the_site_itself_is_taken() -> None:
    assert build_tag("http://localhost:3000/a.js", "demo-agent", {}).scripts
    assert read_tag('<script src="/static/a.js"></script><demo-agent></demo-agent>').scripts


def _write(tmp_path: Path, policy_file: Path, enrichment: dict[str, Any] | None) -> Path:
    data: dict[str, Any] = {
        "name": "Shop",
        "origin": "https://shop.example",
        "upstream": "http://127.0.0.1:8000",
        "policy": str(policy_file),
    }
    if enrichment is not None:
        data["enrichment"] = enrichment
    path = tmp_path / "agent-server.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_site_check_and_the_console_say_what_is_enriched(tmp_path, policy_file) -> None:
    runner = CliRunner()
    off = runner.invoke(
        cli, ["site", "check", "--config", str(_write(tmp_path, policy_file, None))]
    )
    assert off.exit_code == 0 and "  enrichment: off" in off.output
    enrichment = {
        **ENRICHMENT,
        "paths": {"include": ["/", "/docs/*"], "exclude": ["/docs/internal/*"]},
    }
    path = _write(tmp_path, policy_file, enrichment)
    on = runner.invoke(cli, ["site", "check", "--config", str(path)])
    line = next(line for line in on.output.splitlines() if line.startswith("  enrichment:"))
    assert "on, agent A1" in line and "/, /docs/* except /docs/internal/*" in line
    assert "people's browsers only" in line and "skip" in line
    loaded = load_config(path)
    state = console_state(loaded, gate_from_config(loaded))
    assert state["enrichment"] == {
        "on": True,
        "agent": "A1",
        "include": ["/", "/docs/*"],
        "exclude": ["/docs/internal/*"],
        "agents": False,
        "csp": "skip",
    }
    off_state = load_config(_write(tmp_path, policy_file, None))
    assert console_state(off_state, gate_from_config(off_state))["enrichment"] == {"on": False}
    refused = runner.invoke(
        cli, ["site", "check", "--config", str(_write(tmp_path, policy_file, {"enabled": True}))]
    )
    assert refused.exit_code == 1 and "enrichment" in refused.output


# -- the middleware, inside the site's own app -----------------------------


async def test_the_middleware_enriches_the_html_its_app_answers(make_config, client_for) -> None:
    seen: list[dict[str, str]] = []

    async def site(scope: dict[str, Any], receive: Any, send: Any) -> None:
        seen.append({k.decode(): v.decode() for k, v in scope["headers"]})
        html = scope["path"] != "/data.json"
        body = PAGE.encode() if html else b'{"a": 1}'
        headers = [
            (b"content-type", b"text/html; charset=utf-8" if html else b"application/json"),
            (b"content-length", str(len(body)).encode()),
        ]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        # In two pieces, as a streaming app answers.
        await send({"type": "http.response.body", "body": body[:20], "more_body": True})
        await send({"type": "http.response.body", "body": body[20:]})

    app = AgentServerMiddleware(site, make_config(upstream=None, enrichment=ENRICHMENT))
    async with client_for(app) as client:
        page = await client.get("/", headers={**BROWSER, "Accept-Encoding": "gzip"})
        data = await client.get("/data.json", headers=BROWSER)
        agent = await client.get("/", headers={"User-Agent": "GPTBot/1.2"})
    assert page.text == PAGE.replace("</body>", MARKER + TAG + "\n</body>")
    assert int(page.headers["content-length"]) == len(page.content)
    assert seen[0]["accept-encoding"] == "identity"
    assert data.json() == {"a": 1} and "vary" not in data.headers
    assert agent.text == PAGE

# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""``AgentServerMiddleware``: the Agent Server inside a site's own ASGI app.

It adds, beside the site's own routes:

- the discovery documents (``/llms.txt``, ``/robots.txt``,
  ``/.well-known/api-catalog``, ``/.well-known/mcp/server-card.json``,
  ``/openapi.json``) when the ``web`` channel is on; they are served in place
  of any the site has at the same paths;
- the MCP endpoint at ``mcp_path`` when the ``mcp`` channel is on;
- the Gate on every request under ``api_prefix`` when the ``api`` channel is
  on: ``allow`` goes on to the site, ``ask`` and ``deny`` are answered ``403``
  with a JSON body saying which, and why.

With ``crawlers.enforce``, a request whose ``User-Agent`` names a crawler
under ``crawlers.deny`` is answered ``403`` whatever it asks, ``/robots.txt``
excepted (which tells it so); without it, ``robots.txt`` asks and nothing is
refused.

Whether a request comes from the agent it names is checked (see ``verify``)
when that is read: with reporting on, where each event says what was found,
or with ``verification.refuse_impersonators``, where a request proven not to
be the agent it names is answered ``403`` (``/robots.txt`` excepted). A check
that cannot be made refuses nobody.

Everything else reaches the site untouched: its pages are never gated. A
channel switched off is not served: its paths reach the site as they would
without the middleware (and requests under ``api_prefix`` are then not gated).

A request for a page that asks for Markdown (``Accept: text/markdown``
ranked above ``text/html``, or the page's address with ``.md`` added) is
answered with the page converted from its HTML, when ``markdown`` is on (see
``_markdown``), or with the Markdown written for that page when the
configuration names one (``markdown_pages``). People's requests reach the
site and come back untouched, unless agent enrichment is on
(``enrichment``, off by default): the pages
people fetch then come back with the configured agent's tag added before
``</body>`` (see ``enrich``); the Markdown an agent asks for never holds it.

A path that a lenient server could read as one under ``api_prefix`` (another
case, ``//``, ``..``, ``;``, encoded slashes or dots, trailing dots) but that
is not written plainly is refused with ``400``: the Gate decides the address
the site will serve, never a spelling of it.

With a ``report`` block, what agents did is sent to the reporting address
(see ``report``); without one, no reporting code runs.

Who calls an API is the business of ``identify(scope)``: it returns the
caller's identity, or ``None`` for an anonymous caller. The middleware parses
no token itself.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from urllib.parse import quote

import anyio

from ._asgi import (
    ASGIApp,
    BodyTooLargeError,
    BufferBudget,
    BufferFullError,
    Message,
    Receive,
    Scope,
    Send,
    header,
    read_body,
    replay,
    respond,
    respond_json,
)
from .agents import agent_family, named_token, wants_markdown
from .config import AgentServerConfig
from .discovery import (
    API_CATALOG_PATH,
    API_CATALOG_TYPE,
    LLMS_TXT_PATH,
    MCP_SERVER_CARD_PATH,
    OPENAPI_PATH,
    ROBOTS_TXT_PATH,
    api_catalog,
    llms_txt,
    mcp_server_card,
    openapi_document,
    robots_txt,
)
from .enrich import Enricher
from .gate import Gate, GateOutcome, GateRequest, gate_from_config
from .markdown import html_candidates, html_to_markdown, is_markdown_address
from .mcp import McpEndpoint
from .openapi import (
    OperationIndex,
    action_class_of,
    operations,
    plain_path,
    touches_prefix,
    under_prefix,
)
from .report import EventKind, Reporter, Timer, make_event, reporter_from_config
from .verify import IDENTITY_KEY, Identity, Verifier, identity_of, verifier_from_config

APPROVAL_HEADER = "agent-approval"
_BODILESS = {"GET", "HEAD", "OPTIONS", "DELETE"}


_GET_OR_HEAD = ("GET", "HEAD")
#: The headers of a page's answer its Markdown keeps.
_KEPT_ON_MARKDOWN = (b"cache-control", b"content-language", b"last-modified")


def _header_of(headers: list[tuple[bytes, bytes]], name: bytes) -> str:
    for key, value in headers:
        if key.lower() == name:
            return value.decode("latin-1")
    return ""


def _is_html(content_type: str) -> bool:
    return content_type.split(";", 1)[0].strip().lower() in ("text/html", "application/xhtml+xml")


def _charset(content_type: str) -> str:
    for parameter in content_type.split(";")[1:]:
        name, _, value = parameter.partition("=")
        if name.strip().lower() == "charset" and value.strip():
            return value.strip().strip('"')
    return "utf-8"


def _with_vary(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    for index, (key, value) in enumerate(headers):
        if key.lower() == b"vary":
            if b"accept" in [part.strip().lower() for part in value.split(b",")]:
                return headers
            return [*headers[:index], (key, value + b", Accept"), *headers[index + 1 :]]
    return [*headers, (b"vary", b"Accept")]


class _Observed:
    """A ``send`` that notes the answer's status and content type, for a report."""

    def __init__(self, send: Send) -> None:
        self._send = send
        self.status = 0
        self.content_type = ""

    async def __call__(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            self.status = int(message["status"])
            self.content_type = _header_of(list(message.get("headers") or []), b"content-type")
        await self._send(message)


class _PageAttempt:
    """One call of the site for a page an agent wants as Markdown.

    A ``200`` HTML answer (not compressed, not larger than ``limit``) is held
    to be converted. Any other answer is passed on as it is when ``passing``
    (with ``Vary: Accept``, and without its body for a ``HEAD``), else held
    back so another address can be tried. With ``unless_missing``, a ``404``
    is held back too, and any other answer is passed on without ``Vary``: the
    site's own file at a ``.md`` address.
    """

    def __init__(
        self, send: Send, *, limit: int, passing: bool, head: bool, unless_missing: bool = False
    ) -> None:
        self._send = send
        self._limit = limit
        self._passing = passing
        self._head = head
        self._unless_missing = unless_missing
        self.mode = "waiting"  # then "holding", "passing" or "dropping"
        self.status = 0
        self.headers: list[tuple[bytes, bytes]] = []
        self._chunks: list[bytes] = []
        self._size = 0

    @property
    def held(self) -> bool:
        return self.mode == "holding"

    @property
    def passed(self) -> bool:
        return self.mode == "passing"

    def html(self) -> str:
        return b"".join(self._chunks).decode(
            _charset(_header_of(self.headers, b"content-type")), errors="replace"
        )

    async def _pass_start(self) -> None:
        self.mode = "passing"
        headers = self.headers if self._unless_missing else _with_vary(self.headers)
        await self._send({"type": "http.response.start", "status": self.status, "headers": headers})

    async def _pass_body(self, body: bytes, more: bool) -> None:
        await self._send(
            {"type": "http.response.body", "body": b"" if self._head else body, "more_body": more}
        )

    async def __call__(self, message: Message) -> None:
        kind = message["type"]
        if kind == "http.response.start":
            await self._start(message)
        elif kind == "http.response.body":
            await self._body(message)
        elif self.mode == "passing":
            await self._send(message)

    async def _start(self, message: Message) -> None:
        self.status = int(message["status"])
        self.headers = list(message.get("headers") or [])
        content_type = _header_of(self.headers, b"content-type")
        encoding = _header_of(self.headers, b"content-encoding").strip().lower()
        if self.status == 200 and _is_html(content_type) and encoding in ("", "identity"):
            self.mode = "holding"
        elif self._unless_missing and self.status == 404:
            self.mode = "dropping"
        elif self._passing:
            await self._pass_start()
        else:
            self.mode = "dropping"

    async def _body(self, message: Message) -> None:
        body = message.get("body", b"")
        more = bool(message.get("more_body", False))
        if self.mode == "passing":
            await self._pass_body(body, more)
            return
        if self.mode != "holding":
            return
        self._chunks.append(body)
        self._size += len(body)
        if self._size > self._limit:
            # Too large to convert: the HTML as it is, or nothing.
            held, self._chunks = b"".join(self._chunks), []
            if self._passing:
                await self._pass_start()
                await self._pass_body(held, more)
            else:
                self.mode = "dropping"


async def _too_large(send: Send) -> None:
    await respond_json(send, 413, {"error": "too_large", "reason": "the request body is too large"})


async def _busy(send: Send) -> None:
    await respond_json(
        send,
        503,
        {"error": "busy", "reason": "too many request bodies are waiting for a decision"},
        extra=[("retry-after", "1")],
    )


class AgentServerMiddleware:
    """Pure ASGI: ``app.add_middleware(AgentServerMiddleware, config=config)``, or wrap an app."""

    def __init__(
        self,
        app: ASGIApp,
        config: AgentServerConfig,
        gate: Gate | None = None,
        identify: Callable[[Scope], str | None] | None = None,
        reporter: Reporter | None = None,
        verifier: Verifier | None = None,
    ) -> None:
        self.app = app
        self.config = config
        self.gate = gate if gate is not None else gate_from_config(config)
        self.identify = identify or (lambda scope: None)
        #: The reporter of ``config.report``; ``None`` when the configuration has no report block.
        self.reporter = reporter if reporter is not None else reporter_from_config(config)
        #: Checks who a request comes from; ``None`` when nothing would read what it finds.
        self.verifier = (
            verifier
            if verifier is not None
            else verifier_from_config(config, reporting=self.reporter is not None)
        )
        self._refuses_impersonators = config.verification.refuse_impersonators
        #: The gated bodies held in memory at once, across requests (``gate.max_buffered``).
        self.budget = BufferBudget(config.gate.max_buffered)
        self.mcp = (
            McpEndpoint(
                app, config, self.gate, self.identify, reporter=self.reporter, budget=self.budget
            )
            if config.channels.mcp
            else None
        )
        #: Adds the configuration's tag to the pages people fetch; ``None`` while enrichment is off.
        self.enricher = Enricher(config) if config.enrichment.enabled else None
        self._documents = self._build_documents()
        #: The crawlers refused by their User-Agent; none unless ``crawlers.enforce``.
        self._denied = tuple(config.crawlers.deny) if config.crawlers.enforce else ()
        # An API call is classed as its OpenAPI operation says (x-agent-action), else by its method.
        document = config.openapi_document
        self._operations = OperationIndex(operations(document) if document is not None else [])

    def _build_documents(self) -> dict[str, tuple[bytes, str, list[tuple[str, str]]]]:
        import json

        config = self.config
        if not config.channels.web:
            return {}
        documents: dict[str, tuple[bytes, str, list[tuple[str, str]]]] = {
            LLMS_TXT_PATH: (llms_txt(config).encode("utf-8"), "text/markdown; charset=utf-8", []),
            ROBOTS_TXT_PATH: (robots_txt(config).encode("utf-8"), "text/plain; charset=utf-8", []),
        }
        if config.channels.api:
            link = f'<{config.origin}{API_CATALOG_PATH}>; rel="api-catalog"'
            documents[API_CATALOG_PATH] = (
                json.dumps(api_catalog(config)).encode("utf-8"),
                API_CATALOG_TYPE,
                [("link", link)],
            )
            described = openapi_document(config)
            if described is not None:
                documents[OPENAPI_PATH] = (
                    json.dumps(described).encode("utf-8"),
                    "application/json",
                    [],
                )
        if config.channels.mcp:
            documents[MCP_SERVER_CARD_PATH] = (
                json.dumps(mcp_server_card(config)).encode("utf-8"),
                "application/json",
                [],
            )
        return documents

    async def __call__(  # noqa: C901
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] == "lifespan" and (self.reporter is not None or self.verifier is not None):
            await self.app(scope, self._lifespan(receive), send)
            return
        if scope["type"] == "websocket" and self._near_api(scope["path"]):
            # A WebSocket under the API prefix carries calls the Gate cannot see one by one:
            # refused.
            await receive()
            await send({"type": "websocket.close", "code": 1008, "reason": "not open to agents"})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        timer = Timer() if self.reporter is not None else None
        path: str = scope["path"]
        method: str = scope["method"].upper()
        if self._denied and path != ROBOTS_TXT_PATH:
            refused = named_token(header(scope, "user-agent"), self._denied)
            if refused is not None:
                await self._refuse(scope, send, refused, timer)
                return
        if self.verifier is not None:
            identity = await self.verifier.check(scope)
            scope = {**scope, IDENTITY_KEY: identity}
            if (
                self._refuses_impersonators
                and identity.outcome == "impersonator"
                and path != ROBOTS_TXT_PATH
            ):
                await self._refuse_impersonator(scope, send, identity, timer)
                return
        document = self._documents.get(path)
        if document is not None and method in _GET_OR_HEAD:
            body, content_type, extra = document
            await respond(send, 200, body, content_type, extra=extra, head=method == "HEAD")
            self._report_agent(scope, "file.served", 200, timer)
            return
        if self.mcp is not None and path == self.config.mcp_path:
            await self.mcp(scope, receive, send)
            return
        if self._near_api(path):
            await self._api(scope, receive, send, timer)
            return
        await self._page(scope, receive, send, timer)

    async def _refuse(self, scope: Scope, send: Send, token: str, timer: Timer | None) -> None:
        """``403`` to a crawler the configuration denies: the site is not asked."""
        await respond(
            send,
            403,
            f"This site does not admit {token}: see /robots.txt.\n".encode(),
            "text/plain; charset=utf-8",
            head=scope["method"].upper() == "HEAD",
        )
        if self.reporter is not None and timer is not None:
            self.reporter.record(
                make_event(
                    "agent.refused",
                    scope["path"],
                    403,
                    agent_family(header(scope, "user-agent")) or token,
                    ms=timer.ms(),
                )
            )

    async def _refuse_impersonator(
        self, scope: Scope, send: Send, identity: Identity, timer: Timer | None
    ) -> None:
        """``403`` to a request proven not to be the agent it names: the site is not asked."""
        name = self._agent(scope) or "the agent it names"
        await respond(
            send,
            403,
            f"This request says it is {name} and is not: it is refused.\n".encode(),
            "text/plain; charset=utf-8",
            head=scope["method"].upper() == "HEAD",
        )
        if self.reporter is not None and timer is not None:
            self.reporter.record(
                make_event(
                    "agent.refused",
                    scope["path"],
                    403,
                    self._agent(scope),
                    ms=timer.ms(),
                    identity=identity,
                )
            )

    async def _page(self, scope: Scope, receive: Receive, send: Send, timer: Timer | None) -> None:
        """A page or file of the site: as Markdown when asked, else untouched."""
        path: str = scope["path"]
        if self.config.markdown and scope["method"].upper() in _GET_OR_HEAD:
            asked = wants_markdown(header(scope, "accept"))
            if asked or is_markdown_address(path):
                await self._markdown(scope, receive, send, timer, asked=asked)
                return
        if self.reporter is None or not self._from_agent(scope):
            await self._site(scope, receive, send)
            return
        observed = _Observed(send)
        await self._site(scope, receive, observed)
        kind: EventKind = "page.read" if _is_html(observed.content_type) else "file.served"
        self._report_agent(scope, kind, observed.status, timer, markdown=False)

    async def _site(self, scope: Scope, receive: Receive, send: Send) -> None:
        """The site's own answer, enriched with the agent's tag when enrichment is on."""
        if self.enricher is None:
            await self.app(scope, receive, send)
        else:
            await self.enricher(self.app, scope, receive, send)

    # -- the API ------------------------------------------------------------

    def _action_class(self, method: str, path: str) -> str:
        operation = self._operations.match(method, path)
        return operation.action_class if operation is not None else action_class_of(method)

    def _gates(self, path: str) -> bool:
        return self.config.channels.api and under_prefix(path, self.config.api_prefix)

    def _near_api(self, path: str) -> bool:
        """Whether a path is, or could be read by a lenient server as, under the API prefix."""
        return self.config.channels.api and touches_prefix(path, self.config.api_prefix)

    async def _api(self, scope: Scope, receive: Receive, send: Send, timer: Timer | None) -> None:
        path = scope["path"]
        if not self._gates(path) or plain_path(path) != path:
            await respond_json(
                send,
                400,
                {
                    "error": "bad_request",
                    "reason": f"the address is not written plainly; call {plain_path(path)}",
                },
            )
            self._report_call(scope, 400, timer, None)
            return
        observed = _Observed(send) if self.reporter is not None else send
        outcome = await self._gated(scope, receive, observed)
        if isinstance(observed, _Observed):
            self._report_call(scope, observed.status, timer, outcome)

    async def _gated(self, scope: Scope, receive: Receive, send: Send) -> GateOutcome | None:
        method = scope["method"].upper()
        body = b""
        digest = None
        if method not in _BODILESS or header(scope, "content-length") not in (None, "0"):
            declared = header(scope, "content-length")
            if declared is not None and declared.isdigit() and int(declared) > self._max_body:
                await _too_large(send)
                return None
            try:
                body = await read_body(receive, self._max_body, self.budget)
            except BodyTooLargeError:
                await _too_large(send)
                return None
            except BufferFullError:
                await _busy(send)
                return None
            try:
                digest = hashlib.sha256(body).hexdigest()
                return await self._decided(scope, replay(body, receive), send, digest)
            finally:
                self.budget.give(len(body))
        return await self._decided(scope, receive, send, digest)

    @property
    def _max_body(self) -> int:
        return self.config.gate.max_body

    async def _decided(
        self, scope: Scope, receive: Receive, send: Send, digest: str | None
    ) -> GateOutcome:
        method = scope["method"].upper()
        query = scope.get("query_string", b"").decode("latin-1")
        url = self.config.origin + scope["path"] + (f"?{query}" if query else "")
        outcome = self.gate.check(
            GateRequest(
                channel="api",
                method=method,
                path=scope["path"],
                url=url,
                tool=None,
                input=None,
                subject=self.identify(scope),
                action_class=self._action_class(method, scope["path"]),
                body_digest=digest,
            ),
            approval_id=header(scope, APPROVAL_HEADER),
        )
        if outcome.verdict == "allow":
            await self.app(scope, receive, send)
            return outcome
        if outcome.verdict == "ask" and outcome.approval is not None:
            await respond_json(
                send,
                403,
                {
                    "error": "approval_required",
                    "approval": {"id": outcome.approval.id},
                    "reason": outcome.reason,
                },
            )
            return outcome
        await respond_json(send, 403, {"error": "denied", "reason": outcome.reason})
        return outcome

    # -- Markdown for agents ------------------------------------------------

    def _page_scope(self, scope: Scope, path: str | None) -> Scope:
        """The request for a page's HTML: ``GET``, asking for HTML, uncompressed."""
        inner = dict(scope)
        inner["method"] = "GET"
        headers = [
            (key, value)
            for key, value in scope.get("headers") or []
            if key.lower() not in (b"accept", b"accept-encoding")
        ]
        inner["headers"] = [*headers, (b"accept", b"text/html")]
        if path is not None:
            inner["path"] = path
            inner["raw_path"] = quote(path, safe="/%:@!$&'()*+,;=-._~").encode("latin-1")
        return inner

    async def _markdown(
        self, scope: Scope, receive: Receive, send: Send, timer: Timer | None, *, asked: bool
    ) -> None:
        """A page as Markdown, from the HTML the site answers for it.

        Asked by ``Accept``: the page at its own address, converted, or the
        site's answer as it is when it is not a ``200`` HTML page. Asked by a
        ``.md`` address: the site's own file there when it has one, else the
        page that address is the Markdown of (``/docs/intro`` for
        ``/docs/intro.md``), else the HTML the site answered at the ``.md``
        address itself, converted, else ``404``.
        """
        path = scope["path"]
        head = scope["method"].upper() == "HEAD"
        limit = self.config.markdown_max_html
        written = self._written(path, asked)
        if written is not None:
            # The Markdown its owner wrote for this page: sent as it is, the site not asked.
            headers = [
                (b"content-type", b"text/markdown; charset=utf-8"),
                (b"content-length", str(len(written)).encode()),
                (b"vary", b"Accept"),
            ]
            await send({"type": "http.response.start", "status": 200, "headers": headers})
            await send({"type": "http.response.body", "body": b"" if head else written})
            self._report_page(scope, 200, None, timer, markdown=True, agent_asked=True)
            return
        fresh = replay(b"", receive)
        if not asked or path.lower().endswith(".md"):
            own = _PageAttempt(send, limit=limit, passing=True, head=head, unless_missing=True)
            # Asked as GET: a HEAD answer has no HTML to convert; its body is not sent back.
            await self.app({**scope, "method": "GET"}, fresh, own)
            if own.passed:
                self._report_page(scope, own.status, own.headers, timer, markdown=False)
                return
            for candidate in html_candidates(path):
                attempt = _PageAttempt(send, limit=limit, passing=False, head=head)
                await self.app(self._page_scope(scope, candidate), replay(b"", receive), attempt)
                if attempt.held:
                    await self._send_markdown(send, attempt, candidate, head)
                    self._report_page(scope, 200, None, timer, markdown=True, agent_asked=True)
                    return
            if own.held:
                # The site answers the .md address with a page of its own: that page, converted.
                await self._send_markdown(send, own, path, head)
                self._report_page(scope, 200, None, timer, markdown=True, agent_asked=True)
                return
            await respond(send, 404, b"No page here.", "text/plain; charset=utf-8", head=head)
            self._report_page(scope, 404, None, timer, markdown=False)
            return
        attempt = _PageAttempt(send, limit=limit, passing=True, head=head)
        await self.app(self._page_scope(scope, None), fresh, attempt)
        if attempt.held:
            await self._send_markdown(send, attempt, path, head)
        self._report_page(scope, attempt.status, attempt.headers, timer, markdown=attempt.held)

    def _written(self, path: str, asked: bool) -> bytes | None:
        """The Markdown written for the page asked (``markdown_pages``), or ``None``.

        Asked by ``Accept``, the page is the one at the address; asked by a
        ``.md`` address, the page that address is the Markdown of.
        """
        if not self.config.markdown_pages:
            return None
        if asked and not path.lower().endswith(".md"):
            return self.config.written_markdown(path)
        for candidate in html_candidates(path):
            found = self.config.written_markdown(candidate)
            if found is not None:
                return found
        return None

    async def _send_markdown(
        self, send: Send, attempt: _PageAttempt, path: str, head: bool
    ) -> None:
        html = attempt.html()
        text = await anyio.to_thread.run_sync(html_to_markdown, html, self.config.origin + path)
        body = text.encode("utf-8")
        headers = [
            (b"content-type", b"text/markdown; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
            (b"vary", b"Accept"),
        ]
        headers += [(k, v) for k, v in attempt.headers if k.lower() in _KEPT_ON_MARKDOWN]
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": b"" if head else body})

    # -- reporting ----------------------------------------------------------

    def _lifespan(self, receive: Receive) -> Receive:
        reporter, verifier = self.reporter, self.verifier

        async def lifespan_receive() -> Message:
            message = await receive()
            if reporter is not None:
                if message["type"] == "lifespan.startup":
                    await reporter.start()
                elif message["type"] == "lifespan.shutdown":
                    await reporter.close()
            if verifier is not None and message["type"] == "lifespan.shutdown":
                await verifier.close()
            return message

        return lifespan_receive

    @staticmethod
    def _agent(scope: Scope) -> str | None:
        """The agent a request names in its ``User-Agent``, else the one its signature proved."""
        named = agent_family(header(scope, "user-agent"))
        if named is not None:
            return named
        identity = identity_of(scope)
        return identity.agent if identity is not None else None

    @classmethod
    def _from_agent(cls, scope: Scope) -> bool:
        return cls._agent(scope) is not None or wants_markdown(header(scope, "accept"))

    def _report_agent(
        self,
        scope: Scope,
        kind: EventKind,
        status: int,
        timer: Timer | None,
        *,
        markdown: bool | None = None,
        agent_asked: bool = False,
    ) -> None:
        """An event for a request an AI agent made; nothing for a person's request."""
        if self.reporter is None or timer is None:
            return
        if not agent_asked and not self._from_agent(scope):
            return
        self.reporter.record(
            make_event(
                kind,
                scope["path"],
                status,
                self._agent(scope),
                ms=timer.ms(),
                markdown=markdown,
                identity=identity_of(scope),
            )
        )

    def _report_page(
        self,
        scope: Scope,
        status: int,
        headers: list[tuple[bytes, bytes]] | None,
        timer: Timer | None,
        *,
        markdown: bool,
        agent_asked: bool = False,
    ) -> None:
        content_type = _header_of(headers, b"content-type") if headers else ""
        kind: EventKind = (
            "page.read" if markdown or headers is None or _is_html(content_type) else "file.served"
        )
        if kind == "file.served" and content_type.lower().startswith("text/markdown"):
            kind = "page.read"
            markdown = True
        self._report_agent(
            scope, kind, status, timer, markdown=markdown, agent_asked=agent_asked or markdown
        )

    def _report_call(
        self, scope: Scope, status: int, timer: Timer | None, outcome: GateOutcome | None
    ) -> None:
        """An event for every call to a gated path, an agent's or not."""
        if self.reporter is None or timer is None:
            return
        self.reporter.record(
            make_event(
                "api.call",
                scope["path"],
                status,
                self._agent(scope),
                ms=timer.ms(),
                decision=outcome.verdict if outcome is not None else None,
                identity=identity_of(scope),
            )
        )


__all__ = ["APPROVAL_HEADER", "AgentServerMiddleware"]

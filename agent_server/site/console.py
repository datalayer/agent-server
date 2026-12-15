# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The console of one Agent Server: what it serves, what it decided, the approvals waiting.

``create_console_app(config, gate)`` is an ASGI app of its own, sharing the
proxy's (or the middleware's) ``Gate``. It grants approvals, so it is never
mounted on the public site: it listens on another port, on this machine by
default (``agent-server proxy --console-port 8771``).

- ``GET /``: the page (``agent_server/static``, built by ``npm run build``);
- ``GET /api/state``: the site, its channels, its addresses, its actions and
  what the policy decides for each right now, the counts, and reporting's
  status (``reporting``: on or off, the host, the last delivery, the events
  sent, dropped and waiting), and agent enrichment (``enrichment``: on or off,
  the agent, the pages);
- ``GET /api/approvals``: the pending approvals, then the recent decided ones;
- ``POST /api/approvals/{id}/grant`` and ``POST /api/approvals/{id}/refuse``;
- ``GET /api/activity?limit=``: the last decisions, newest first.

With a token, every request carries it (``Authorization: Bearer <token>``,
or the cookie the page's first load sets from ``/?token=<token>``). Without
one, the console answers only requests addressed to this machine by name
(``localhost``, ``127.0.0.1``, ``[::1]``). A ``POST`` from another site is
refused.
"""

from __future__ import annotations

import hmac
from collections.abc import Callable
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import BaseRoute, Mount, Route
from starlette.staticfiles import StaticFiles

from agent_server.__version__ import __version__
from agent_server.web.pages import STATIC, bundle_built, console_page, not_built_sentence

from ._asgi import ASGIApp, Receive, Scope, Send, header, respond, respond_json
from .config import AgentServerConfig
from .discovery import served_documents
from .gate import Approval, Gate, GateRequest
from .openapi import toolset
from .report import Reporter, reporting_status

COOKIE = "agent_server_console"
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
MAX_ACTIVITY = 1000
_SECURITY_HEADERS = {
    "cache-control": "no-store",
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
}


def is_loopback(host: str) -> bool:
    return host.strip("[]") in LOOPBACK_HOSTS or host.startswith("127.")


def _host_name(value: str) -> str:
    """The name in a ``Host`` header: ``[::1]:8771`` is ``::1``."""
    return (urlsplit(f"//{value}").hostname or "").lower()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def enrichment_state(config: AgentServerConfig) -> dict[str, Any]:
    """Agent enrichment as the console says it: on or off, which agent, which pages."""
    enrichment = config.enrichment
    if not enrichment.enabled:
        return {"on": False}
    return {
        "on": True,
        "agent": enrichment.agent,
        "include": list(enrichment.paths.include),
        "exclude": list(enrichment.paths.exclude),
        "agents": enrichment.agents,
        "csp": enrichment.csp,
    }


def console_state(
    config: AgentServerConfig, gate: Gate, reporter: Reporter | None = None
) -> dict[str, Any]:
    """What the console's overview shows; the actions' decisions are previews, never recorded.

    ``reporting`` says whether what agents did is reported, where (the host,
    never the key), when it last was, and how many events were sent and dropped.
    """
    channels = config.channels
    documents = [{"path": path, "url": config.origin + path} for path in served_documents(config)]
    addresses = []
    if channels.mcp:
        addresses.append({"kind": "mcp", "url": config.origin + config.mcp_path})
    if channels.api:
        addresses.append({"kind": "api", "url": config.origin + config.api_prefix})
    actions = []
    for name, operation in toolset(config.openapi_document, config.api_prefix).items():
        decision = gate.preview(
            GateRequest(
                channel="mcp",
                method=operation.method,
                path=operation.path,
                url=config.origin + operation.path,
                tool=name,
                input=None,
                subject=None,
                action_class=operation.action_class,
            )
        )
        actions.append(
            {
                "tool": name,
                "method": operation.method,
                "path": operation.path,
                "summary": operation.summary,
                "actionClass": operation.action_class,
                "decision": decision.verdict,
                "reason": decision.reason,
                "rule": decision.rule,
            }
        )
    return {
        "name": config.name,
        "description": config.description,
        "origin": config.origin,
        "upstream": config.upstream,
        "channels": {"web": channels.web, "api": channels.api, "mcp": channels.mcp},
        "documents": documents,
        "addresses": addresses,
        "actions": actions,
        "counts": gate.counts(),
        "markdown": config.markdown,
        "enrichment": enrichment_state(config),
        "reporting": reporting_status(reporter),
        "version": __version__,
        "now": _now().isoformat(),
    }


def approvals_state(gate: Gate, limit: int = 50) -> dict[str, Any]:
    pending = sorted(gate.approvals.pending(), key=lambda item: item.created, reverse=True)
    return {
        "pending": [item.to_dict() for item in pending],
        "recent": [item.to_dict() for item in gate.approvals.recent(limit)],
        "now": _now().isoformat(),
    }


def activity_state(gate: Gate, limit: int) -> dict[str, Any]:
    entries = gate.activity.recent(min(max(limit, 0), MAX_ACTIVITY))
    return {"entries": [entry.to_dict() for entry in entries], "now": _now().isoformat()}


class _Guard:
    """Who may use the console: this machine by name, or whoever carries the token."""

    def __init__(self, app: ASGIApp, *, token: str | None, local_only: bool) -> None:
        self.app = app
        self.token = token
        self.local_only = local_only

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await receive()
            await send({"type": "websocket.close", "code": 1008})
            return
        host = header(scope, "host") or ""
        if self.local_only and not is_loopback(_host_name(host)):
            await respond(send, 403, b"This console answers on this machine only.", "text/plain")
            return
        if scope["method"] == "POST" and not self._same_origin(scope, host):
            await respond_json(
                send, 403, {"error": "cross_site", "reason": "a request from another site"}
            )
            return
        if self.token is not None:
            given = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("token")
            if scope["path"] == "/" and scope["method"] == "GET" and given:
                await self._sign_in(send, given[0])
                return
            if not self._carries_token(scope):
                await respond_json(
                    send,
                    401,
                    {"error": "unauthorized", "reason": "the console's token is required"},
                    extra=[("www-authenticate", "Bearer")],
                )
                return
        await self.app(scope, receive, send)

    def _matches(self, given: str | None) -> bool:
        if not given or self.token is None:
            return False
        return hmac.compare_digest(given.encode("utf-8"), self.token.encode("utf-8"))

    def _carries_token(self, scope: Scope) -> bool:
        authorization = header(scope, "authorization") or ""
        if authorization.lower().startswith("bearer "):
            return self._matches(authorization[7:].strip())
        cookie = SimpleCookie()
        try:
            cookie.load(header(scope, "cookie") or "")
        except Exception:
            return False
        morsel = cookie.get(COOKIE)
        return self._matches(morsel.value if morsel else None)

    async def _sign_in(self, send: Send, given: str) -> None:
        if not self._matches(given):
            await respond_json(
                send, 401, {"error": "unauthorized", "reason": "the console's token is wrong"}
            )
            return
        cookie = f"{COOKIE}={given}; HttpOnly; SameSite=Strict; Path=/"
        # The token leaves the address bar: the page is loaded again without it.
        await respond(
            send, 303, b"", "text/plain", extra=[("location", "/"), ("set-cookie", cookie)]
        )

    @staticmethod
    def _same_origin(scope: Scope, host: str) -> bool:
        if (header(scope, "sec-fetch-site") or "").lower() == "cross-site":
            return False
        origin = header(scope, "origin")
        if origin is None:
            return True  # not a browser's cross-site request: a browser always sends Origin on POST
        return urlsplit(origin).netloc.lower() == host.lower()


def _json(data: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=_SECURITY_HEADERS)


class _Routes:
    """The console's handlers, over one configuration and one Gate."""

    def __init__(
        self, config: AgentServerConfig, gate: Gate, static: Path, reporter: Reporter | None
    ) -> None:
        self.config = config
        self.gate = gate
        self.static = static
        self.reporter = reporter

    async def page(self, request: Request) -> Response:
        if not bundle_built(self.static):
            sentence = not_built_sentence(self.static)
            return PlainTextResponse(sentence, 503, headers=_SECURITY_HEADERS)
        data = {
            "state": console_state(self.config, self.gate, self.reporter),
            "approvals": approvals_state(self.gate),
            "activity": activity_state(self.gate, 100),
        }
        html = console_page(data, f"Agent Server console · {self.config.name}")
        return Response(html, media_type="text/html; charset=utf-8", headers=_SECURITY_HEADERS)

    async def state(self, request: Request) -> Response:
        return _json(console_state(self.config, self.gate, self.reporter))

    async def approvals(self, request: Request) -> Response:
        return _json(approvals_state(self.gate))

    async def activity(self, request: Request) -> Response:
        try:
            limit = int(request.query_params.get("limit", "100"))
        except ValueError:
            return _json({"error": "bad_request", "reason": "limit is a whole number"}, 400)
        return _json(activity_state(self.gate, limit))

    async def grant(self, request: Request) -> Response:
        return self._answer(request, self.gate.approvals.grant)

    async def refuse(self, request: Request) -> Response:
        return self._answer(request, self.gate.approvals.refuse)

    @staticmethod
    def _answer(request: Request, decide: Callable[[str], Approval]) -> Response:
        approval_id = request.path_params["approval_id"]
        try:
            approval = decide(approval_id)
        except KeyError:
            return _json({"error": "not_found", "reason": f"no approval {approval_id}"}, 404)
        except ValueError as already:
            return _json({"error": "conflict", "reason": str(already)}, 409)
        return _json({"approval": approval.to_dict()})


def create_console_app(
    config: AgentServerConfig,
    gate: Gate,
    *,
    token: str | None = None,
    local_only: bool = True,
    static: Path = STATIC,
    reporter: Reporter | None = None,
) -> ASGIApp:
    """The console of the Agent Server ``config`` describes, over its ``gate``.

    ``local_only`` answers only requests addressed to this machine by name; a
    console reachable from elsewhere needs ``token``. ``reporter`` is the
    proxy's (or the middleware's), whose status ``/api/state`` shows.
    """
    if not local_only and not token:
        raise ValueError("a console reachable from other machines needs a token")
    handlers = _Routes(config, gate, static, reporter)
    routes: list[BaseRoute] = [
        Route("/", handlers.page, methods=["GET"]),
        Route("/api/state", handlers.state, methods=["GET"]),
        Route("/api/approvals", handlers.approvals, methods=["GET"]),
        Route("/api/approvals/{approval_id}/grant", handlers.grant, methods=["POST"]),
        Route("/api/approvals/{approval_id}/refuse", handlers.refuse, methods=["POST"]),
        Route("/api/activity", handlers.activity, methods=["GET"]),
    ]
    if static.is_dir():
        routes.append(Mount("/static", StaticFiles(directory=static), name="static"))
    return _Guard(Starlette(routes=routes), token=token, local_only=local_only)


__all__ = [
    "COOKIE",
    "LOOPBACK_HOSTS",
    "activity_state",
    "approvals_state",
    "console_state",
    "create_console_app",
    "enrichment_state",
    "is_loopback",
]

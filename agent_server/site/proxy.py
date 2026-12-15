# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The Agent Server as a proxy in front of a site: ``create_proxy_app(config)``.

Every request is forwarded to ``config.upstream``, wrapped by
``AgentServerMiddleware``: the discovery documents and the MCP endpoint are
answered here, API calls pass the Gate first, everything else goes straight
to the site.

What is forwarded is narrow on purpose:

- only the request headers named in ``forward_headers`` (credentials such as
  ``authorization`` and ``cookie`` only when the operator lists them), never
  a hop-by-hop header;
- only to the upstream's own scheme, host and port: a request target that
  would make the forwarded URL point anywhere else is refused with ``400``;
- redirects are not followed: the upstream's ``3xx`` is returned, its
  ``Location`` made public when it names the upstream itself;
- the caller's address is sent as ``X-Forwarded-For`` and ``Forwarded``,
  never as the caller claims it (unless it is a trusted proxy);
- bodies are bounded (``proxy.max_body``), and so is the time a request takes
  (``proxy.timeouts``) and the connections open (``proxy.max_connections``).

Run it with uvicorn: ``uvicorn --factory agent_server.site.proxy:app_from_env --no-proxy-headers``
with ``AGENT_SERVER_CONFIG`` naming the configuration file, or
``agent-server proxy --config agent-server.yaml``.
"""

from __future__ import annotations

import contextlib
import ipaddress
import os
from collections.abc import AsyncIterator, Callable
from urllib.parse import quote, urlsplit

import anyio
import httpx
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from ._asgi import ASGIApp, Scope
from .config import AgentServerConfig, ConfigRefused, load_config
from .gate import Gate
from .middleware import AgentServerMiddleware
from .report import Reporter

CONFIG_ENV = "AGENT_SERVER_CONFIG"

#: Headers that belong to one connection, never forwarded either way (RFC 9110 7.6.1).
HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
#: What httpx sets to frame the forwarded request itself.
_FRAMING = frozenset({"host", "content-length", "transfer-encoding"})
_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def _hop_by_hop(headers: httpx.Headers | list[tuple[str, str]]) -> set[str]:
    named = set(HOP_BY_HOP)
    items = headers.multi_items() if isinstance(headers, httpx.Headers) else headers
    for key, value in items:
        if key.lower() == "connection":
            named |= {token.strip().lower() for token in value.split(",") if token.strip()}
    return named


#: Who the caller is and how it reached the site: set by the proxy, never copied from a
#: caller (unless it is a trusted proxy, for the X-Forwarded-* three).
_FORWARDING = frozenset(
    {"forwarded", "x-forwarded-for", "x-forwarded-proto", "x-forwarded-host", "x-real-ip"}
)


class _TooLargeError(Exception):
    pass


class _TooLongError(Exception):
    pass


def _ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(text.strip().strip("[]"))
    except ValueError:
        return None


def _forwarded_for(ip: str) -> str:
    """An address as RFC 7239 writes it: IPv6 quoted and in brackets."""
    return f'"[{ip}]"' if ":" in ip else ip


def _drop_cookie_domain(value: str, host: str) -> str:
    """A ``Set-Cookie`` without a ``Domain`` that names ``host`` (the upstream's own name)."""
    parts = value.split(";")
    kept = [parts[0]]
    for attribute in parts[1:]:
        name, _, domain = attribute.partition("=")
        if name.strip().lower() == "domain" and domain.strip().lstrip(".").lower() == host:
            continue
        kept.append(attribute)
    return ";".join(kept)


class Forwarder:
    """Forwards a request to the upstream, confined to its scheme, host and port.

    - the caller's address goes upstream as ``X-Forwarded-For`` and
      ``Forwarded``, with the public scheme and host (``X-Forwarded-Proto``,
      ``X-Forwarded-Host``); the ones a caller sends are replaced, unless the
      caller is one of ``proxy.trusted_proxies``, whose chain is extended;
    - a request body larger than ``proxy.max_body`` is answered ``413``, counted
      as it streams when its length is not declared;
    - the whole exchange is bounded by ``proxy.timeouts.total``;
    - an absolute redirect to the upstream's own address is made one to the
      public ``origin``; a cookie's ``Domain`` naming the upstream is dropped.
    """

    def __init__(self, config: AgentServerConfig, client: httpx.AsyncClient) -> None:
        if config.upstream is None:
            raise ConfigRefused(
                "the proxy needs 'upstream': the URL of the site it stands in front of"
            )
        self.upstream = httpx.URL(config.upstream)
        self.base_path = self.upstream.raw_path.decode("ascii").split("?")[0].rstrip("/")
        self.client = client
        self.forward = {name.lower() for name in config.forward_headers} - HOP_BY_HOP - _FORWARDING
        origin = urlsplit(config.origin)
        self.origin = config.origin
        self.public_scheme = origin.scheme
        self.public_host = origin.netloc
        self.trusted = [
            ipaddress.ip_network(network, strict=False) for network in config.proxy.trusted_proxies
        ]
        self.max_body = config.proxy.max_body
        self.total = config.proxy.timeouts.total

    def target(self, scope: Scope) -> httpx.URL | None:
        """The upstream URL of a request, or ``None`` when it would leave the upstream."""
        raw = scope.get("raw_path")
        raw_path = (
            raw.decode("latin-1") if raw else quote(scope["path"], safe="/%:@!$&'()*+,;=-._~")
        )
        if not raw_path.startswith("/") or raw_path.startswith("//") or "\\" in raw_path:
            return None
        query = scope.get("query_string", b"").decode("latin-1")
        text = f"{self.upstream.scheme}://{self.upstream.netloc.decode('ascii')}{self.base_path}{raw_path}"
        if query:
            text += "?" + query
        try:
            url = httpx.URL(text)
        except httpx.InvalidURL:
            return None
        if not self._is_upstream(url):
            return None
        return url

    def _is_upstream(self, url: httpx.URL) -> bool:
        return (url.scheme, url.host, url.port) == (
            self.upstream.scheme,
            self.upstream.host,
            self.upstream.port,
        )

    def _trusted(self, ip: str | None) -> bool:
        address = _ip(ip) if ip else None
        return address is not None and any(address in network for network in self.trusted)

    def forwarding(self, request: Request) -> list[tuple[str, str]]:
        """The forwarding headers sent upstream, the caller's own replaced unless it is trusted."""
        peer = request.client.host if request.client else None
        chain: list[str] = []
        proto, host = self.public_scheme, self.public_host
        if self._trusted(peer):
            given = request.headers.get("x-forwarded-for", "")
            chain = [hop.strip() for hop in given.split(",") if _ip(hop)]
            proto = request.headers.get("x-forwarded-proto", proto).split(",")[0].strip() or proto
            host = request.headers.get("x-forwarded-host", host).split(",")[0].strip() or host
        if peer and _ip(peer):
            chain.append(peer)
        headers = [("x-forwarded-proto", proto), ("x-forwarded-host", host)]
        if chain:
            headers.append(("x-forwarded-for", ", ".join(chain)))
            elements = [f"for={_forwarded_for(ip)}" for ip in chain]
            elements[-1] += f";proto={proto};host={host}"
            headers.append(("forwarded", ", ".join(elements)))
        else:
            headers.append(("forwarded", f"proto={proto};host={host}"))
        return headers

    def _location(self, value: str) -> str:
        """A redirect to the upstream's own address, as the public origin; others unchanged."""
        try:
            url = httpx.URL(value)
        except httpx.InvalidURL:
            return value
        if not url.is_absolute_url or not self._is_upstream(url):
            return value
        path = url.raw_path.decode("ascii")
        if self.base_path and (path == self.base_path or path.startswith(self.base_path + "/")):
            path = path[len(self.base_path) :] or "/"
        return self.origin + path

    def _response_headers(self, upstream: httpx.Response) -> list[tuple[bytes, bytes]]:
        dropped = _hop_by_hop(upstream.headers)
        host = (self.upstream.host or "").lower()
        out: list[tuple[bytes, bytes]] = []
        for key, value in upstream.headers.multi_items():
            name = key.lower()
            if name in dropped:
                continue
            if name in ("location", "content-location"):
                value = self._location(value)
            elif name == "set-cookie":
                value = _drop_cookie_domain(value, host)
            out.append((key.encode("latin-1"), value.encode("latin-1")))
        return out

    async def _body(self, request: Request) -> AsyncIterator[bytes]:
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > self.max_body:
                raise _TooLargeError
            yield chunk

    async def __call__(self, request: Request) -> Response:
        url = self.target(request.scope)
        if url is None:
            return JSONResponse(
                {"error": "bad_request", "reason": "the request target leaves the site"}, 400
            )
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > self.max_body:
            return _too_large()
        incoming = list(request.headers.items())
        dropped = _hop_by_hop(incoming)
        headers = [
            (k, v) for k, v in incoming if k.lower() in self.forward and k.lower() not in dropped
        ]
        headers += self.forwarding(request)
        has_body = request.method not in ("GET", "HEAD") or "content-length" in request.headers
        outbound = self.client.build_request(
            request.method,
            url,
            headers=headers,
            content=self._body(request) if has_body else None,
        )
        # httpx adds its own defaults (accept, accept-encoding, connection, user-agent):
        # only what the visitor sent and the operator listed goes upstream.
        sent = {k.lower() for k, _ in headers}
        for name in list(outbound.headers.keys()):
            if name.lower() not in sent and name.lower() not in _FRAMING:
                del outbound.headers[name]
        deadline = anyio.current_time() + self.total
        try:
            with anyio.fail_after(self.total):
                upstream = await self.client.send(outbound, stream=True, follow_redirects=False)
        except _TooLargeError:
            return _too_large()
        except TimeoutError:
            return _gateway_timeout()
        except httpx.TimeoutException:
            return _gateway_timeout()
        except httpx.HTTPError as error:
            if isinstance(error.__cause__ or error.__context__, _TooLargeError):
                return _too_large()
            return JSONResponse({"error": "bad_gateway", "reason": "the site did not answer"}, 502)
        response = StreamingResponse(
            self._relay(upstream, deadline),
            status_code=upstream.status_code,
            background=BackgroundTask(upstream.aclose),
        )
        response.raw_headers = self._response_headers(upstream)
        return response

    @staticmethod
    async def _relay(upstream: httpx.Response, deadline: float) -> AsyncIterator[bytes]:
        """The upstream's answer, cut off when the total time is spent."""
        async for chunk in upstream.aiter_raw():
            if anyio.current_time() > deadline:
                raise _TooLongError("the upstream's answer took longer than the total timeout")
            yield chunk


def _too_large() -> Response:
    return JSONResponse({"error": "too_large", "reason": "the request body is too large"}, 413)


def _gateway_timeout() -> Response:
    return JSONResponse({"error": "timeout", "reason": "the site did not answer in time"}, 504)


def upstream_client(config: AgentServerConfig) -> httpx.AsyncClient:
    """The client the proxy reaches the upstream with: its timeouts and connection limits."""
    timeouts = config.proxy.timeouts
    connections = config.proxy.max_connections
    return httpx.AsyncClient(
        follow_redirects=False,
        timeout=httpx.Timeout(
            connect=timeouts.connect,
            read=timeouts.read,
            write=timeouts.write,
            pool=timeouts.connect,
        ),
        limits=httpx.Limits(
            max_connections=connections, max_keepalive_connections=min(connections, 20)
        ),
    )


def create_proxy_app(
    config: AgentServerConfig,
    *,
    client: httpx.AsyncClient | None = None,
    gate: Gate | None = None,
    identify: Callable[[Scope], str | None] | None = None,
    reporter: Reporter | None = None,
) -> ASGIApp:
    """The proxy: the upstream site behind ``AgentServerMiddleware``.

    ``reporter`` is the configuration's own when not given (none without a ``report`` block).
    """
    if config.upstream is None:
        raise ConfigRefused("the proxy needs 'upstream': the URL of the site it stands in front of")
    http = client if client is not None else upstream_client(config)
    forwarder = Forwarder(config, http)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await http.aclose()

    async def forward(request: Request) -> Response:
        return await forwarder(request)

    inner = Starlette(
        routes=[Route("/{path:path}", forward, methods=_METHODS)],
        lifespan=lifespan,
    )
    return AgentServerMiddleware(inner, config, gate=gate, identify=identify, reporter=reporter)


def app_from_env() -> ASGIApp:
    """The proxy of the configuration ``AGENT_SERVER_CONFIG`` names (for ``uvicorn --factory``)."""
    path = os.environ.get(CONFIG_ENV)
    if not path:
        raise ConfigRefused(
            f"{CONFIG_ENV} names no configuration file; set it to the path of agent-server.yaml"
        )
    return create_proxy_app(load_config(path))


__all__ = [
    "CONFIG_ENV",
    "HOP_BY_HOP",
    "Forwarder",
    "app_from_env",
    "create_proxy_app",
    "upstream_client",
]

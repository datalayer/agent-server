# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The few ASGI helpers the middleware and the MCP endpoint share."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any
from urllib.parse import unquote, urlsplit

import anyio

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


class BodyTooLargeError(Exception):
    pass


class BufferFullError(Exception):
    """The bodies held at once already fill the budget."""


class BufferBudget:
    """The bytes of request bodies held in memory at once, across requests.

    One event loop serves every request, so no lock is needed: a body is
    counted as it is read, and given back when its request is done.
    """

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    def take(self, size: int) -> bool:
        if self.used + size > self.limit:
            return False
        self.used += size
        return True

    def give(self, size: int) -> None:
        self.used = max(0, self.used - size)


def header(scope: Scope, name: str) -> str | None:
    wanted = name.lower().encode("latin-1")
    for key, value in scope.get("headers") or []:
        if key.lower() == wanted:
            return value.decode("latin-1")
    return None


async def read_body(receive: Receive, limit: int, budget: BufferBudget | None = None) -> bytes:
    """The whole body, at most ``limit`` bytes; counted in ``budget`` (the caller gives it back).

    Past ``limit``, ``BodyTooLargeError``; past the budget, ``BufferFullError``:
    either way, what was taken from the budget is given back first.
    """
    chunks: list[bytes] = []
    size = 0
    try:
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                break
            chunk = message.get("body", b"")
            if size + len(chunk) > limit:
                raise BodyTooLargeError
            if budget is not None and not budget.take(len(chunk)):
                raise BufferFullError
            size += len(chunk)
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
    except (BodyTooLargeError, BufferFullError):
        if budget is not None:
            budget.give(size)
        raise
    return b"".join(chunks)


def replay(body: bytes, receive: Receive) -> Receive:
    """A ``receive`` that hands the app the body already read, then the original channel."""
    sent = False

    async def again() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return again


async def respond(
    send: Send,
    status: int,
    body: bytes,
    content_type: str,
    *,
    extra: list[tuple[str, str]] | None = None,
    head: bool = False,
) -> None:
    headers = [
        (b"content-type", content_type.encode("latin-1")),
        (b"content-length", str(len(body)).encode()),
    ]
    headers += [(k.encode("latin-1"), v.encode("latin-1")) for k, v in extra or []]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": b"" if head else body})


async def respond_json(
    send: Send, status: int, data: Any, *, content_type: str = "application/json", **kw: Any
) -> None:
    await respond(send, status, json.dumps(data, indent=None).encode("utf-8"), content_type, **kw)


async def call_app(
    app: ASGIApp,
    *,
    origin: str,
    method: str,
    raw_path: str,
    query: str,
    body: bytes,
    headers: list[tuple[str, str]],
) -> tuple[int, list[tuple[bytes, bytes]], bytes]:
    """Call ``app`` in this process with a request made here; its status, headers and whole body."""
    parts = urlsplit(origin)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": parts.scheme,
        "path": unquote(raw_path),
        "raw_path": raw_path.encode("ascii"),
        "root_path": "",
        "query_string": query.encode("ascii"),
        "headers": [(b"host", (parts.netloc or "").encode("latin-1"))]
        + [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers]
        + [(b"content-length", str(len(body)).encode())],
        "client": None,
        "server": (parts.hostname or "", port),
        "state": {},
    }
    sent = False
    status = 500
    response_headers: list[tuple[bytes, bytes]] = []
    chunks: list[bytes] = []

    async def receive() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        # Nobody disconnects from a call made here: wait until the app stops listening.
        await anyio.sleep_forever()
        return {"type": "http.disconnect"}  # pragma: no cover

    async def send(message: Message) -> None:
        nonlocal status, response_headers
        if message["type"] == "http.response.start":
            status = int(message["status"])
            response_headers = list(message.get("headers") or [])
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return status, response_headers, b"".join(chunks)

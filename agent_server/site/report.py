# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Reporting: what agents did on the site, sent to the address ``report`` names.

Off unless the configuration has a ``report`` block; with none, no code here
runs. With one, every request an AI agent makes (see ``agents``) and every
gated API or MCP call becomes an event:

``{"at", "kind", "path", "status", "agent", "verified", "identity", "method", "markdown",
"tool", "decision", "ms"}``

``kind`` is ``page.read``, ``file.served``, ``api.call``, ``mcp.call`` or
``agent.refused`` (a request refused because its ``User-Agent`` names a
crawler under ``crawlers.deny``, with ``crawlers.enforce``, or because it is
an impersonator, with ``verification.refuse_impersonators``); fields that do
not apply are left out. With verification on (see ``verify``), ``identity``
is ``verified``, ``impersonator`` or ``unchecked``, ``method`` the proof that
decided it (``signature``, ``address`` or ``dns``), and ``verified`` is true
for a verified agent alone. An event never carries a query
string, a request or response body, a header, an IP address, a cookie, a
user identifier or a tool's arguments.

Events wait in memory (at most ``capacity``; when full, the oldest is dropped
and counted) and are sent in the background, in batches of at most
``MAX_EVENTS`` events and ``MAX_BYTES`` bytes, every ``interval`` seconds or
as soon as a full batch is waiting::

    POST <url>
    Authorization: Bearer <site key>
    Content-Type: application/json

    {"schema": 1, "site": "<origin>", "batch_id": "<ULID>", "events": [...]}

The receiver answers ``202 {"accepted": n}``. A failure (no answer, ``429``,
a ``5xx``) keeps the batch and waits longer each time, up to ``MAX_BACKOFF``
seconds, or as long as ``Retry-After`` says; a ``413`` or ``422`` drops the
batch, which sending again would not change. A ``401`` or ``403`` (a key
revoked or unknown, a domain not proven) keeps the events and tries again
every 15 minutes, said once. A batch keeps its ``batch_id`` on every retry,
so the receiver counts it once even when an answer was lost. Events older than
2 days are dropped before a batch is made. Each failure is logged, never reaches a request.
Stopping the server sends what is waiting, within ``flush_deadline`` seconds.

A receiver older than ``identity`` and ``method`` refuses a batch that holds
them (``422``). Such a batch is sent again at once without the two fields
(``verified`` stays): when that is taken, the next batches leave them out
too, until an answer says ``{"identity": true}``, as a receiver that takes
them does. Nothing is lost either way, and no setting is needed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Literal

import httpx

from agent_server.__version__ import __version__

from .config import AgentServerConfig, Report
from .verify import Identity

log = logging.getLogger("agent_server.report")

SCHEMA = 1
MAX_EVENTS = 200
MAX_BYTES = 256 * 1024
MAX_PATH = 512
MAX_AGENT = 64
MAX_BACKOFF = 300.0
#: How often a refused site key is tried again: a refusal lasts until someone fixes it.
KEY_REFUSED_BACKOFF = 900.0
#: Events older than this are not sent: the receiver refuses a batch holding one.
MAX_AGE = timedelta(days=2) - timedelta(minutes=10)
_AGENT = re.compile(r"[A-Za-z0-9._-]{1,64}")
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

EventKind = Literal["page.read", "file.served", "api.call", "mcp.call", "agent.refused"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def make_event(
    kind: EventKind,
    path: str,
    status: int,
    agent: str | None,
    *,
    ms: int,
    markdown: bool | None = None,
    tool: str | None = None,
    decision: str | None = None,
    at: str | None = None,
    identity: Identity | None = None,
) -> dict[str, Any]:
    """One event, with only the fields that apply; the path is cut at its query string.

    A field that does not apply, or is not known, is absent: never ``null``.
    ``identity`` is what verification found of the request; ``None`` while it is off.
    """
    name = (agent or (identity.agent if identity is not None else None) or "")[:MAX_AGENT]
    event: dict[str, Any] = {
        "at": at or _now(),
        "kind": kind,
        "path": path.split("?", 1)[0][:MAX_PATH],
        "status": int(status),
        "agent": name if _AGENT.fullmatch(name) else "unknown",
        # True for an agent that proved who it is, and for no other.
        "verified": identity is not None and identity.outcome == "verified",
        "ms": max(0, int(ms)),
    }
    if identity is not None:
        event["identity"] = identity.outcome
        if identity.method is not None and identity.outcome != "unchecked":
            event["method"] = identity.method
    if kind == "page.read" and markdown is not None:
        event["markdown"] = bool(markdown)
    if kind == "mcp.call" and isinstance(tool, str) and tool:
        event["tool"] = tool
    if kind in ("api.call", "mcp.call") and decision in ("allow", "ask", "deny"):
        event["decision"] = decision
    return event


#: The fields a receiver older than verification does not take.
IDENTITY_FIELDS = ("identity", "method")


def without_identity(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The events as a receiver older than verification takes them."""
    return [{k: v for k, v in event.items() if k not in IDENTITY_FIELDS} for event in events]


def new_batch_id() -> str:
    """A ULID: 48 bits of milliseconds, then 80 random bits, in Crockford's base 32."""
    value = (int(time.time() * 1000) << 80) | int.from_bytes(os.urandom(10), "big")
    return "".join(_CROCKFORD[(value >> shift) & 31] for shift in range(125, -1, -5))


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


class Reporter:
    """The queue of events and the task that sends them."""

    def __init__(
        self,
        report: Report,
        site: str,
        *,
        client: httpx.AsyncClient | None = None,
        capacity: int = 10_000,
        interval: float = 5.0,
        timeout: float = 5.0,
        flush_deadline: float = 5.0,
        first_backoff: float = 1.0,
    ) -> None:
        self.url = report.url
        self.host = report.host
        self._key = report.key
        self.site = site
        self.capacity = capacity
        self.interval = interval
        self.flush_deadline = flush_deadline
        self.first_backoff = first_backoff
        self._client = client
        self._owns_client = client is None
        self._timeout = timeout
        self._queue: deque[dict[str, Any]] = deque()
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self._backoff = 0.0
        # The batch put back after a failure and its id: sent again as it was, under that id.
        self._retry: tuple[str, list[dict[str, Any]]] | None = None
        #: The receiver takes no ``identity``: events are sent without, until it says it does.
        self.plain = False
        self.sent = 0
        self.dropped = 0
        self.last_delivery: str | None = None
        self.last_status: int | None = None
        self.last_error: str | None = None

    # -- what the middleware calls ------------------------------------------

    def record(self, event: dict[str, Any]) -> None:
        """Queue one event; never raises, never waits."""
        if self._closed:
            self.dropped += 1
            return
        self._queue.append(event)
        self._trim()
        self._ensure_running()
        if len(self._queue) >= MAX_EVENTS and self._wake is not None:
            self._wake.set()

    @property
    def backoff(self) -> float:
        """Seconds the next try waits after a failure; ``0`` when the last send went through."""
        return self._backoff

    def status(self) -> dict[str, Any]:
        """What the console shows: never the key."""
        return {
            "on": True,
            "target": self.host,
            "lastDelivery": self.last_delivery,
            "lastStatus": self.last_status,
            "lastError": self.last_error,
            "sent": self.sent,
            "dropped": self.dropped,
            "waiting": len(self._queue),
        }

    async def start(self) -> None:
        self._ensure_running()

    async def close(self) -> None:
        """Send what is waiting, within ``flush_deadline`` seconds, then stop."""
        if self._closed:
            return
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self._flush(), timeout=self.flush_deadline)
        if self._queue:
            self.dropped += len(self._queue)
            log.warning(
                "Reporting stopped with %d event(s) not delivered to %s",
                len(self._queue),
                self.host,
            )
            self._queue.clear()
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    # -- the sending task ---------------------------------------------------

    def _trim(self) -> None:
        while len(self._queue) > self.capacity:
            self._queue.popleft()
            self.dropped += 1

    def _ensure_running(self) -> None:
        if self._task is not None or self._closed:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop yet: the first event recorded in one starts the task
        self._wake = asyncio.Event()
        self._task = loop.create_task(self._run(), name="agent-server-report")

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout, follow_redirects=False)
        return self._client

    async def _run(self) -> None:
        wake = self._wake
        if wake is None:  # pragma: no cover - set with the task
            return
        while True:
            if self._backoff:
                await asyncio.sleep(self._backoff)
            elif len(self._queue) < MAX_EVENTS:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(wake.wait(), timeout=self.interval)
            wake.clear()
            while self._queue:
                if not await self._send_one():
                    break

    async def _flush(self) -> None:
        while self._queue:
            if not await self._send_one():
                return

    def _take(self) -> tuple[str, list[dict[str, Any]]]:
        """The next batch and its id: at most ``MAX_EVENTS`` events that fit in ``MAX_BYTES``.

        A batch put back after a failure is taken again whole, under the id it was first
        sent with, so the receiver counts it once. One whose events changed meanwhile (the
        oldest dropped from a full queue, or grown too old) is a new batch with a new id.
        """
        oldest = (datetime.now(timezone.utc) - MAX_AGE).isoformat(timespec="milliseconds")
        oldest = oldest.replace("+00:00", "Z")
        retry, self._retry = self._retry, None
        if retry is not None:
            batch_id, kept = retry
            if (
                len(self._queue) >= len(kept)
                and all(self._queue[index] is event for index, event in enumerate(kept))
                and all(event["at"] >= oldest for event in kept)
            ):
                for _ in kept:
                    self._queue.popleft()
                return batch_id, kept
        batch: list[dict[str, Any]] = []
        size = len(json.dumps({"schema": SCHEMA, "site": self.site, "batch_id": "", "events": []}))
        size += 26
        while self._queue and len(batch) < MAX_EVENTS:
            if self._queue[0]["at"] < oldest:
                # Too old to be accepted: one such event would have the whole batch refused.
                self._queue.popleft()
                self.dropped += 1
                continue
            cost = len(json.dumps(self._queue[0])) + 1
            if size + cost > MAX_BYTES and batch:
                break
            size += cost
            batch.append(self._queue.popleft())
        return new_batch_id(), batch

    def _put_back(self, batch_id: str, batch: list[dict[str, Any]]) -> None:
        self._queue.extendleft(reversed(batch))
        self._retry = (batch_id, batch)
        self._trim()

    async def _send_one(self) -> bool:
        """Send one batch; ``False`` when sending should wait."""
        batch_id, batch = self._take()
        if not batch:
            return True
        try:
            response = await self._post(batch_id, batch, plain=self.plain)
            if (
                response.status_code == 422
                and not self.plain
                and any(name in event for event in batch for name in IDENTITY_FIELDS)
            ):
                # A receiver older than verification refuses the fields it does not know:
                # the same batch without them. Taken so, the next ones leave them out too.
                again = await self._post(batch_id, batch, plain=True)
                if again.status_code in (200, 202):
                    self.plain = True
                    log.warning(
                        "Reporting: %s does not take what verification found yet; events "
                        "are sent without it until it does.",
                        self.host,
                    )
                response = again
        except httpx.HTTPError as error:
            self._put_back(batch_id, batch)
            self._fail(None, f"{self.host} did not answer ({error.__class__.__name__})")
            return False
        self.last_status = response.status_code
        if response.status_code in (200, 202):
            self.sent += len(batch)
            self.last_delivery = _now()
            self.last_error = None
            self._backoff = 0.0
            if self.plain and _takes_identity(response):
                self.plain = False
            return True
        if response.status_code in (413, 422):
            self.dropped += len(batch)
            self.last_error = f"{self.host} refused a batch ({response.status_code})"
            log.warning("%s; its %d event(s) are dropped", self.last_error, len(batch))
            return True
        self._put_back(batch_id, batch)
        if response.status_code in (401, 403):
            self._key_refused(response.status_code)
            return False
        if response.status_code == 429:
            reason = f"{self.host} asks to slow down (429)"
        else:
            reason = f"{self.host} answered {response.status_code}"
        self._fail(_retry_after(response.headers.get("retry-after")), reason)
        return False

    async def _post(
        self, batch_id: str, batch: list[dict[str, Any]], *, plain: bool
    ) -> httpx.Response:
        events = without_identity(batch) if plain else batch
        return await self._http().post(
            self.url,
            json={"schema": SCHEMA, "site": self.site, "batch_id": batch_id, "events": events},
            headers={
                "authorization": f"Bearer {self._key}",
                "user-agent": f"datalayer-agent-server/{__version__}",
            },
            timeout=self._timeout,
        )

    def _key_refused(self, status: int) -> None:
        """A refused key does not mend by itself: tried again every 15 minutes, said once."""
        already = self.last_error is not None and "refused the site key" in self.last_error
        self.last_error = f"{self.host} refused the site key ({status})"
        self._backoff = KEY_REFUSED_BACKOFF
        if not already:
            log.error(
                "Reporting: %s: the key is revoked or unknown, or the website's domain is not "
                "proven. Events wait (at most %d, the oldest dropped first); trying again every "
                "%.0f minutes.",
                self.last_error,
                self.capacity,
                KEY_REFUSED_BACKOFF / 60,
            )

    def _fail(self, retry_after: float | None, reason: str) -> None:
        if retry_after is not None:
            self._backoff = min(retry_after, KEY_REFUSED_BACKOFF)
        else:
            self._backoff = min(
                MAX_BACKOFF, self._backoff * 2 if self._backoff else self.first_backoff
            )
        self.last_error = reason
        log.warning(
            "Reporting: %s; %d event(s) waiting, next try in %.0f s",
            reason,
            len(self._queue),
            self._backoff,
        )


def _takes_identity(response: httpx.Response) -> bool:
    """Whether a receiver's answer says it takes ``identity`` and ``method``."""
    try:
        said = response.json()
    except ValueError:
        return False
    return isinstance(said, dict) and said.get("identity") is True


def reporter_from_config(config: AgentServerConfig, **options: Any) -> Reporter | None:
    """The reporter of a configuration's ``report`` block, or ``None`` when it has none."""
    if config.report is None:
        return None
    return Reporter(config.report, config.origin, **options)


def reporting_status(reporter: Reporter | None) -> dict[str, Any]:
    """What the console shows of reporting."""
    if reporter is None:
        return {"on": False}
    return reporter.status()


class Timer:
    """Milliseconds since it was made."""

    def __init__(self) -> None:
        self._start = time.monotonic()

    def ms(self) -> int:
        return int((time.monotonic() - self._start) * 1000)


__all__ = [
    "IDENTITY_FIELDS",
    "MAX_BYTES",
    "MAX_EVENTS",
    "SCHEMA",
    "Reporter",
    "Timer",
    "make_event",
    "new_batch_id",
    "reporter_from_config",
    "reporting_status",
    "without_identity",
]

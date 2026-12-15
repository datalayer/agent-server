# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Reporting: what is sent, what never is, and that serving never waits on it."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route
from typer.testing import CliRunner

from agent_server.cli import app as cli
from agent_server.site.config import ConfigRefused, load_config
from agent_server.site.console import create_console_app
from agent_server.site.middleware import AgentServerMiddleware
from agent_server.site.report import MAX_BYTES, MAX_EVENTS, Reporter, make_event, new_batch_id

KEY = "dlsk_test_123"
URL = "https://reports.example/api/ai-agents/v1/server/site-events"
GPTBOT = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; GPTBot/1.2"
BROWSER = "Mozilla/5.0 (X11; Linux x86_64) Gecko/20100101 Firefox/140.0"


class Receiver:
    """The reporting address: records every request, answers as told."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.answers: list[tuple[int, dict[str, str]]] = []

    async def receive(self, request: Request) -> Response:
        body = await request.json()
        self.requests.append({"headers": dict(request.headers), "body": body})
        if self.answers:
            status, headers = self.answers.pop(0)
            return JSONResponse({"error": "no"}, status, headers=headers)
        return JSONResponse({"accepted": len(body["events"])}, 202)

    def app(self) -> Starlette:
        return Starlette(
            routes=[Route("/api/ai-agents/v1/server/site-events", self.receive, methods=["POST"])]
        )

    @property
    def events(self) -> list[dict[str, Any]]:
        return [event for request in self.requests for event in request["body"]["events"]]


@pytest.fixture
def key(monkeypatch) -> str:
    monkeypatch.setenv("DATALAYER_AGENT_SERVER_KEY", KEY)
    return KEY


@pytest.fixture
def receiver() -> Receiver:
    return Receiver()


@pytest.fixture
def reporting_config(make_config, key):
    return make_config(report={"url": URL, "key_env": "DATALAYER_AGENT_SERVER_KEY"})


def reporter_for(config, receiver: Receiver, **options: Any) -> Reporter:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=receiver.app()))
    defaults: dict[str, Any] = {"interval": 0.01, "first_backoff": 0.01, "flush_deadline": 2.0}
    return Reporter(config.report, config.origin, client=client, **{**defaults, **options})


async def site(request: Request) -> Response:
    if request.url.path.endswith(".png"):
        return Response(b"\x89PNG", media_type="image/png")
    return HTMLResponse("<html><head><title>Shop</title></head><body><h1>Hello</h1></body></html>")


def site_app() -> Starlette:
    return Starlette(routes=[Route("/{path:path}", site, methods=["GET", "POST", "DELETE"])])


# -- the configuration --------------------------------------------------------


def test_a_report_block_without_its_key_is_refused_in_a_sentence(
    tmp_path: Path, policy_file: Path, monkeypatch
) -> None:
    monkeypatch.delenv("DATALAYER_AGENT_SERVER_KEY", raising=False)
    path = tmp_path / "agent-server.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "name": "Shop",
                "origin": "https://shop.example",
                "policy": str(policy_file),
                "report": {"url": URL, "key_env": "DATALAYER_AGENT_SERVER_KEY"},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigRefused) as refused:
        load_config(path)
    assert "report: the environment variable DATALAYER_AGENT_SERVER_KEY holds no site key" in str(
        refused.value
    )
    result = CliRunner().invoke(cli, ["site", "check", "--config", str(path)])
    assert result.exit_code == 1
    assert "DATALAYER_AGENT_SERVER_KEY holds no site key" in result.output


@pytest.mark.parametrize(
    ("url", "accepted"),
    [
        (URL, True),
        ("http://localhost:8000/site-events", True),
        ("http://reports.example/site-events", False),
        ("https://reports.example/site-events?key=1", False),
        ("ftp://reports.example/site-events", False),
    ],
)
def test_the_report_url_is_https_or_this_machine(
    make_config, key, url: str, accepted: bool
) -> None:
    if accepted:
        assert make_config(report={"url": url, "key_env": "DATALAYER_AGENT_SERVER_KEY"}).report
    else:
        with pytest.raises(ValidationError):
            make_config(report={"url": url, "key_env": "DATALAYER_AGENT_SERVER_KEY"})


def test_the_key_is_read_from_datalayer_agent_server_key_by_default(make_config, key) -> None:
    report = make_config(report={"url": URL}).report
    assert report.key_env == "DATALAYER_AGENT_SERVER_KEY" and report.key == KEY


def test_the_key_itself_is_not_a_setting(make_config, key) -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        make_config(report={"url": URL, "key_env": "DATALAYER_AGENT_SERVER_KEY", "key": KEY})


def test_site_check_shows_the_host_and_the_key_presence_never_the_key(
    tmp_path: Path, policy_file: Path, key
) -> None:
    path = tmp_path / "agent-server.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "name": "Shop",
                "origin": "https://shop.example",
                "policy": str(policy_file),
                "report": {"url": URL, "key_env": "DATALAYER_AGENT_SERVER_KEY"},
            }
        ),
        encoding="utf-8",
    )
    result = CliRunner().invoke(cli, ["site", "check", "--config", str(path)])
    assert result.exit_code == 0, result.output
    assert (
        "reporting: to reports.example, site key present in DATALAYER_AGENT_SERVER_KEY"
        in result.output
    )
    assert KEY not in result.output
    assert "/api/ai-agents" not in result.output


def test_without_a_report_block_there_is_no_reporter(config, site) -> None:
    middleware = AgentServerMiddleware(site, config)
    assert middleware.reporter is None
    assert middleware.mcp is not None and middleware.mcp.reporter is None


# -- delivery -----------------------------------------------------------------


async def test_events_are_sent_in_a_batch_with_the_key_and_the_schema(
    reporting_config, receiver
) -> None:
    reporter = reporter_for(reporting_config, receiver)
    reporter.record(
        make_event("page.read", "/products?q=secret", 200, "GPTBot", ms=12, markdown=False)
    )
    reporter.record(make_event("api.call", "/api/orders", 403, None, ms=3, decision="deny"))
    await reporter.close()
    assert len(receiver.requests) == 1
    request = receiver.requests[0]
    assert request["headers"]["authorization"] == f"Bearer {KEY}"
    assert request["headers"]["content-type"] == "application/json"
    body = request["body"]
    assert body["schema"] == 1 and body["site"] == "https://shop.example"
    page, call = body["events"]
    assert page["kind"] == "page.read" and page["path"] == "/products"
    assert page["agent"] == "GPTBot" and page["verified"] is False and page["markdown"] is False
    assert page["at"].endswith("Z") and page["status"] == 200 and page["ms"] == 12
    assert "tool" not in page and "decision" not in page
    assert call == {
        k: call[k] for k in ("at", "kind", "path", "status", "agent", "verified", "decision", "ms")
    }
    assert call["agent"] == "unknown" and call["decision"] == "deny"
    assert reporter.status()["sent"] == 2 and reporter.status()["lastStatus"] == 202


def test_an_event_is_cut_to_its_limits() -> None:
    event = make_event(
        "mcp.call",
        "/" + "a" * 600,
        200,
        "x" * 80,
        ms=-4,
        tool="getProduct",
        decision="allow",
        markdown=True,
    )
    assert len(event["path"]) == 512 and len(event["agent"]) == 64 and event["ms"] == 0
    assert event["tool"] == "getProduct" and "markdown" not in event


async def test_batches_hold_at_most_200_events(reporting_config, receiver) -> None:
    reporter = reporter_for(reporting_config, receiver, interval=60)
    for index in range(450):
        reporter.record(make_event("page.read", f"/p/{index}", 200, "GPTBot", ms=1))
    await reporter.close()
    sizes = [len(request["body"]["events"]) for request in receiver.requests]
    assert sizes == [200, 200, 50]
    assert all(len(json.dumps(request["body"])) <= MAX_BYTES for request in receiver.requests)
    assert MAX_EVENTS == 200


async def test_a_full_batch_is_sent_without_waiting_for_the_interval(
    reporting_config, receiver
) -> None:
    reporter = reporter_for(reporting_config, receiver, interval=60)
    for index in range(200):
        reporter.record(make_event("page.read", f"/p/{index}", 200, "GPTBot", ms=1))
    for _ in range(200):
        if receiver.requests:
            break
        await asyncio.sleep(0.01)
    assert len(receiver.requests) == 1
    await reporter.close()


async def test_a_full_queue_drops_the_oldest_and_counts(reporting_config, receiver) -> None:
    reporter = reporter_for(reporting_config, receiver, capacity=3)
    for index in range(5):
        reporter.record(make_event("page.read", f"/p/{index}", 200, "GPTBot", ms=1))
    assert reporter.status()["dropped"] == 2
    await reporter.close()
    assert [event["path"] for event in receiver.events] == ["/p/2", "/p/3", "/p/4"]


async def test_a_429_is_retried_after_what_retry_after_says(reporting_config, receiver) -> None:
    receiver.answers.append((429, {"retry-after": "7"}))
    reporter = reporter_for(reporting_config, receiver, interval=60)
    reporter.record(make_event("page.read", "/p", 200, "GPTBot", ms=1))
    assert await reporter._send_one() is False
    assert reporter.backoff == 7
    assert reporter.status()["waiting"] == 1 and "slow down" in reporter.status()["lastError"]
    assert await reporter._send_one() is True
    assert reporter.backoff == 0 and reporter.status()["sent"] == 1
    await reporter.close()


async def test_failures_back_off_exponentially_and_log_once_each(
    reporting_config, receiver, caplog
) -> None:
    receiver.answers += [(503, {}), (500, {}), (502, {})]
    reporter = reporter_for(reporting_config, receiver, interval=60, first_backoff=1.0)
    reporter.record(make_event("page.read", "/p", 200, "GPTBot", ms=1))
    waits = []
    with caplog.at_level(logging.WARNING, logger="agent_server.report"):
        for _ in range(3):
            assert await reporter._send_one() is False
            waits.append(reporter.backoff)
    assert waits == [1.0, 2.0, 4.0]
    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 3 and "answered 503" in messages[0]
    assert all(KEY not in message for message in messages)
    assert await reporter._send_one() is True
    await reporter.close()
    # The same batch each time, accepted once.
    assert [len(request["body"]["events"]) for request in receiver.requests] == [1, 1, 1, 1]
    assert reporter.status()["sent"] == 1


async def test_a_refused_key_is_tried_every_15_minutes_and_said_once(
    reporting_config, receiver, caplog
) -> None:
    receiver.answers += [(401, {}), (403, {}), (401, {})]
    reporter = reporter_for(reporting_config, receiver, interval=60, capacity=5)
    reporter.record(make_event("page.read", "/p", 200, "GPTBot", ms=1))
    with caplog.at_level(logging.WARNING, logger="agent_server.report"):
        for _ in range(3):
            assert await reporter._send_one() is False
            assert reporter.backoff == 900
    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(caplog.records) == 1 and len(errors) == 1
    assert "refused the site key (401)" in errors[0].getMessage()
    assert "domain is not proven" in errors[0].getMessage() and KEY not in errors[0].getMessage()
    for index in range(10):
        reporter.record(make_event("page.read", f"/q/{index}", 200, "GPTBot", ms=1))
    assert reporter.status()["waiting"] == 5 and reporter.status()["dropped"] == 6
    assert await reporter._send_one() is True and reporter.backoff == 0
    await reporter.close()


async def test_events_older_than_two_days_are_not_sent(reporting_config, receiver) -> None:
    def ago(delta: timedelta) -> str:
        at = datetime.now(timezone.utc) - delta
        return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    reporter = reporter_for(reporting_config, receiver, interval=60)
    reporter.record(make_event("page.read", "/old", 200, "GPTBot", ms=1, at=ago(timedelta(days=2))))
    reporter.record(make_event("page.read", "/day", 200, "GPTBot", ms=1, at=ago(timedelta(days=1))))
    reporter.record(make_event("page.read", "/new", 200, "GPTBot", ms=1))
    await reporter.close()
    assert [event["path"] for event in receiver.events] == ["/day", "/new"]
    assert reporter.status()["dropped"] == 1


async def test_a_batch_keeps_its_id_on_every_retry(reporting_config, receiver) -> None:
    receiver.answers += [(503, {}), (429, {"retry-after": "1"}), (401, {})]
    reporter = reporter_for(reporting_config, receiver, interval=60)
    reporter.record(make_event("page.read", "/p", 200, "GPTBot", ms=1))
    for _ in range(3):
        assert await reporter._send_one() is False
        # Events arriving meanwhile wait for the next batch: the retried one is sent as it was.
        reporter.record(make_event("page.read", "/later", 200, "GPTBot", ms=1))
    assert await reporter._send_one() is True
    assert await reporter._send_one() is True
    await reporter.close()
    ids = [request["body"]["batch_id"] for request in receiver.requests]
    assert len(ids) == 5 and len(set(ids[:4])) == 1 and ids[4] != ids[0]
    assert all(re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{26}", batch_id) for batch_id in ids)
    assert [len(request["body"]["events"]) for request in receiver.requests] == [1, 1, 1, 1, 3]


async def test_a_batch_that_changed_while_waiting_gets_a_new_id(reporting_config, receiver) -> None:
    receiver.answers.append((503, {}))
    reporter = reporter_for(reporting_config, receiver, interval=60, capacity=2)
    reporter.record(make_event("page.read", "/a", 200, "GPTBot", ms=1))
    reporter.record(make_event("page.read", "/b", 200, "GPTBot", ms=1))
    assert await reporter._send_one() is False
    # A full queue drops the oldest: what is sent next is not the batch first sent.
    reporter.record(make_event("page.read", "/c", 200, "GPTBot", ms=1))
    assert await reporter._send_one() is True
    await reporter.close()
    first, second = (request["body"] for request in receiver.requests)
    assert [event["path"] for event in second["events"]] == ["/b", "/c"]
    assert second["batch_id"] != first["batch_id"]


def test_batch_ids_are_ulids_that_sort_by_time() -> None:
    ids = [new_batch_id() for _ in range(50)]
    assert len(set(ids)) == 50
    assert all(re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{26}", batch_id) for batch_id in ids)
    assert ids[0][:6] <= ids[-1][:6]


@pytest.mark.parametrize("kind", ["page.read", "file.served", "api.call", "mcp.call"])
def test_an_event_never_holds_null(kind) -> None:
    bare = make_event(kind, "/p", 200, None, ms=0, markdown=None, tool=None, decision=None)
    full = make_event(kind, "/p", 200, "GPTBot", ms=0, markdown=True, tool="t", decision="allow")
    for event in (bare, full):
        assert None not in event.values()
    assert set(bare) == {"at", "kind", "path", "status", "agent", "verified", "ms"}
    applies = {
        "page.read": {"markdown"},
        "file.served": set(),
        "api.call": {"decision"},
        "mcp.call": {"tool", "decision"},
    }[kind]
    assert set(full) - set(bare) == applies


@pytest.mark.parametrize(
    ("agent", "sent"),
    [
        ("GPTBot", "GPTBot"),
        ("meta-externalagent", "meta-externalagent"),
        ("bad agent!", "unknown"),
        ("", "unknown"),
        ("x" * 80, "x" * 64),
    ],
)
def test_the_agent_is_a_plain_token(agent: str, sent: str) -> None:
    assert make_event("page.read", "/", 200, agent, ms=0)["agent"] == sent


async def test_a_refused_batch_is_dropped_not_resent(reporting_config, receiver) -> None:
    receiver.answers.append((422, {}))
    reporter = reporter_for(reporting_config, receiver, interval=60)
    reporter.record(make_event("page.read", "/p", 200, "GPTBot", ms=1))
    assert await reporter._send_one() is True
    assert reporter.status()["dropped"] == 1 and reporter.status()["waiting"] == 0
    await reporter.close()


async def test_an_unreachable_receiver_never_reaches_a_request(reporting_config) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    reporter = Reporter(
        reporting_config.report,
        reporting_config.origin,
        client=httpx.AsyncClient(transport=httpx.MockTransport(refuse)),
        interval=0.01,
        first_backoff=0.01,
        flush_deadline=0.2,
    )
    middleware = AgentServerMiddleware(site_app(), reporting_config, reporter=reporter)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=middleware), base_url="https://shop.example"
    ) as client:
        for _ in range(3):
            assert (
                await client.get("/products", headers={"user-agent": GPTBOT})
            ).status_code == 200
            await asyncio.sleep(0.02)
    await reporter.close()
    assert reporter.status()["sent"] == 0
    assert reporter.status()["dropped"] == 3
    assert "did not answer" in reporter.status()["lastError"]


async def test_shutdown_flushes_through_the_lifespan(reporting_config, receiver) -> None:
    reporter = reporter_for(reporting_config, receiver, interval=60)
    middleware = AgentServerMiddleware(site_app(), reporting_config, reporter=reporter)
    messages = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        message = messages.pop(0)
        if message["type"] == "lifespan.shutdown":
            reporter.record(make_event("page.read", "/last", 200, "GPTBot", ms=1))
        return message

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await middleware({"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}, receive, send)
    assert [event["path"] for event in receiver.events] == ["/last"]
    assert [message["type"] for message in sent] == [
        "lifespan.startup.complete",
        "lifespan.shutdown.complete",
    ]


# -- what is reported ---------------------------------------------------------


async def reported(config, receiver, calls) -> list[dict[str, Any]]:
    reporter = reporter_for(config, receiver, interval=60)
    middleware = AgentServerMiddleware(site_app(), config, reporter=reporter)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=middleware), base_url="https://shop.example"
    ) as client:
        await calls(client)
    await reporter.close()
    return receiver.events


async def test_people_are_never_reported_agents_are(reporting_config, receiver) -> None:
    async def calls(client: httpx.AsyncClient) -> None:
        await client.get("/products", headers={"user-agent": BROWSER, "accept": "text/html"})
        await client.get("/robots.txt", headers={"user-agent": BROWSER})
        await client.get("/products?session=abc", headers={"user-agent": GPTBOT})
        await client.get("/logo.png", headers={"user-agent": "Claude-User/1.0"})
        await client.get("/llms.txt", headers={"user-agent": "PerplexityBot/1.0"})
        await client.get("/about", headers={"user-agent": "curl/8", "accept": "text/markdown"})

    events = await reported(reporting_config, receiver, calls)
    assert [(e["kind"], e["path"], e["agent"], e.get("markdown")) for e in events] == [
        ("page.read", "/products", "GPTBot", False),
        ("file.served", "/logo.png", "Claude-User", None),
        ("file.served", "/llms.txt", "PerplexityBot", None),
        ("page.read", "/about", "unknown", True),
    ]
    assert all(e["verified"] is False for e in events)


async def test_every_gated_call_is_reported_with_its_decision(reporting_config, receiver) -> None:
    async def calls(client: httpx.AsyncClient) -> None:
        await client.get("/api/products?q=tea", headers={"user-agent": BROWSER})
        await client.delete("/api/orders/1", headers={"user-agent": GPTBOT})
        await client.post("/api/orders/1/refund", content=b'{"secret": 1}')
        await client.get("/API/products")

    events = await reported(reporting_config, receiver, calls)
    assert [(e["kind"], e["path"], e["status"], e.get("decision"), e["agent"]) for e in events] == [
        ("api.call", "/api/products", 200, "allow", "unknown"),
        ("api.call", "/api/orders/1", 403, "deny", "GPTBot"),
        ("api.call", "/api/orders/1/refund", 403, "ask", "unknown"),
        ("api.call", "/API/products", 400, None, "unknown"),
    ]


async def test_mcp_calls_carry_the_tool_and_the_decision_never_the_arguments(
    reporting_config, receiver
) -> None:
    async def calls(client: httpx.AsyncClient) -> None:
        await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        await client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "deleteOrder", "arguments": {"id": "secret-order"}},
            },
            headers={"user-agent": "Claude-User/1.0"},
        )
        await client.get("/mcp")

    events = await reported(reporting_config, receiver, calls)
    assert [
        (e["kind"], e["status"], e.get("tool"), e.get("decision"), e["agent"]) for e in events
    ] == [
        ("mcp.call", 200, None, None, "unknown"),
        ("mcp.call", 200, "deleteOrder", "deny", "Claude-User"),
        ("mcp.call", 405, None, None, "unknown"),
    ]
    assert "secret-order" not in json.dumps(receiver.requests)


async def test_nothing_private_is_ever_sent(reporting_config, receiver) -> None:
    async def calls(client: httpx.AsyncClient) -> None:
        await client.get(
            "/products?email=a@b.example",
            headers={
                "user-agent": GPTBOT,
                "cookie": "session=s3cr3t",
                "authorization": "Bearer t0k",
            },
        )
        await client.post(
            "/api/orders", json={"sku": "private-sku"}, headers={"user-agent": GPTBOT}
        )

    events = await reported(reporting_config, receiver, calls)
    sent = json.dumps([request["body"] for request in receiver.requests])
    for secret in ("a@b.example", "s3cr3t", "t0k", "private-sku", "127.0.0.1", "testclient"):
        assert secret not in sent
    allowed = {
        "at",
        "kind",
        "path",
        "status",
        "agent",
        "verified",
        "identity",
        "method",
        "markdown",
        "tool",
        "decision",
        "ms",
    }
    assert all(set(event) <= allowed for event in events)
    # Verification is on with reporting: each event says what it found, here nothing.
    assert {event["identity"] for event in events} == {"unchecked"}


async def test_the_console_shows_reporting(reporting_config, receiver, config, tmp_path) -> None:
    from agent_server.site.gate import gate_from_config

    reporter = reporter_for(reporting_config, receiver, interval=60)
    reporter.record(make_event("page.read", "/p", 200, "GPTBot", ms=1))
    await reporter._send_one()
    gate = gate_from_config(reporting_config)
    console = create_console_app(reporting_config, gate, static=tmp_path, reporter=reporter)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=console), base_url="http://127.0.0.1:8771"
    ) as client:
        state = (await client.get("/api/state")).json()
    reporting = state["reporting"]
    assert reporting["on"] is True and reporting["target"] == "reports.example"
    assert reporting["sent"] == 1 and reporting["dropped"] == 0 and reporting["lastDelivery"]
    assert KEY not in json.dumps(state)
    assert state["markdown"] is True
    off = create_console_app(config, gate_from_config(config), static=tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=off), base_url="http://127.0.0.1:8771"
    ) as client:
        assert (await client.get("/api/state")).json()["reporting"] == {"on": False}
    await reporter.close()


# -- an app that knows no lifespan ----------------------------------------------


async def test_an_app_without_a_lifespan_is_served_and_reports(reporting_config, receiver) -> None:
    """Django's ASGI application refuses the lifespan scope and the server goes on without
    one: wrapped (``AgentServerMiddleware(get_asgi_application(), config=…)``), its pages are
    served, and the reporter starts with the first event instead of with the startup."""

    async def without_lifespan(scope, receive, send) -> None:
        if scope["type"] != "http":
            raise ValueError("this app can only handle ASGI/HTTP connections, not lifespan")
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/html; charset=utf-8")],
            }
        )
        await send({"type": "http.response.body", "body": b"<html><body><h1>Hi</h1></body></html>"})

    async def nothing() -> dict[str, Any]:
        return {"type": "lifespan.startup"}

    async def nowhere(message: dict[str, Any]) -> None:
        return None

    reporter = reporter_for(reporting_config, receiver, interval=60)
    application = AgentServerMiddleware(
        without_lifespan, config=reporting_config, reporter=reporter
    )
    with pytest.raises(ValueError):
        await application({"type": "lifespan", "asgi": {"version": "3.0"}}, nothing, nowhere)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="https://shop.example"
    ) as client:
        assert (await client.get("/llms.txt")).text.startswith("# ")
        page = await client.get("/hello", headers={"user-agent": GPTBOT, "accept": "text/markdown"})
        assert page.headers["content-type"].startswith("text/markdown")
        assert "Hi" in page.text
    await reporter.close()
    assert "/hello" in [event["path"] for event in receiver.events]

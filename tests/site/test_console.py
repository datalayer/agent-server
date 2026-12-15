# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from agent_server.cli import app as cli
from agent_server.site.console import COOKIE, create_console_app
from agent_server.site.gate import gate_from_config
from agent_server.site.middleware import AgentServerMiddleware
from agent_server.web.pages import BUNDLE

CONSOLE = "http://127.0.0.1:8771"
TOKEN = "s3cret-token"  # noqa: S105 - a test's token


def console_client(app, base: str = CONSOLE) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base)


@pytest.fixture
def gate(config):
    return gate_from_config(config)


@pytest.fixture
def built(tmp_path: Path) -> Path:
    static = tmp_path / "static"
    static.mkdir()
    (static / BUNDLE).write_text("/* the console */", encoding="utf-8")
    return static


@pytest.fixture
def unbuilt(tmp_path: Path) -> Path:
    return tmp_path / "nothing-here"


async def test_state_reflects_the_config_and_the_policy_without_recording(
    config, gate, unbuilt
) -> None:
    console = create_console_app(config, gate, static=unbuilt)
    async with console_client(console) as client:
        state = (await client.get("/api/state")).json()
    assert state["name"] == "Shop"
    assert state["origin"] == "https://shop.example"
    assert state["upstream"] == "https://backend.internal"
    assert state["channels"] == {"web": True, "api": True, "mcp": True}
    assert {"path": "/llms.txt", "url": "https://shop.example/llms.txt"} in state["documents"]
    assert {"kind": "mcp", "url": "https://shop.example/mcp"} in state["addresses"]
    actions = {action["tool"]: action for action in state["actions"]}
    assert actions["listProducts"]["decision"] == "allow"
    assert actions["deleteOrder"]["decision"] == "deny"
    assert "staff delete orders" in actions["deleteOrder"]["reason"]
    assert actions["refundOrder"]["decision"] == "ask"
    assert actions["refundOrder"]["actionClass"] == "buy"
    assert actions["refundOrder"]["path"] == "/api/orders/{id}/refund"
    # Previews are not decisions: nothing recorded, no approval made.
    assert state["counts"] == {"allow": 0, "ask": 0, "deny": 0, "pending": 0}
    assert gate.activity.recent() == []
    assert gate.approvals.pending() == []


async def test_grant_and_refuse_change_what_a_retry_gets(
    config, gate, site, client_for, unbuilt
) -> None:
    middleware = AgentServerMiddleware(site, config, gate=gate)
    console = create_console_app(config, gate, static=unbuilt)
    async with client_for(middleware) as public, console_client(console) as admin:
        first = (await public.post("/api/orders/1/refund")).json()
        second = (await public.post("/api/orders/2/refund")).json()
        pending = (await admin.get("/api/approvals")).json()
        assert [item["id"] for item in pending["pending"]] == [
            second["approval"]["id"],
            first["approval"]["id"],
        ]
        assert pending["pending"][0]["request"]["path"] == "/api/orders/2/refund"
        assert "fingerprint" not in pending["pending"][0]

        granted = await admin.post(f"/api/approvals/{first['approval']['id']}/grant")
        assert granted.status_code == 200
        assert granted.json()["approval"]["status"] == "granted"
        refused = await admin.post(f"/api/approvals/{second['approval']['id']}/refuse")
        assert refused.json()["approval"]["status"] == "refused"
        again = await admin.post(f"/api/approvals/{second['approval']['id']}/grant")
        assert again.status_code == 409
        assert (await admin.post("/api/approvals/nope/grant")).status_code == 404

        ok = await public.post(
            "/api/orders/1/refund", headers={"Agent-Approval": first["approval"]["id"]}
        )
        assert ok.status_code == 200
        no = await public.post(
            "/api/orders/2/refund", headers={"Agent-Approval": second["approval"]["id"]}
        )
        assert no.json()["error"] == "denied"

        recent = (await admin.get("/api/approvals")).json()
        assert recent["pending"] == []
        assert {item["status"] for item in recent["recent"]} == {"used", "refused"}
        activity = (await admin.get("/api/activity", params={"limit": 2})).json()["entries"]
        assert [entry["verdict"] for entry in activity] == ["deny", "allow"]
        state = (await admin.get("/api/state")).json()
        assert state["counts"] == {"allow": 1, "ask": 2, "deny": 1, "pending": 0}


async def test_approval_routes_are_post_only(config, gate, unbuilt) -> None:
    async with console_client(create_console_app(config, gate, static=unbuilt)) as client:
        assert (await client.get("/api/approvals/x/grant")).status_code == 405


async def test_a_cross_site_post_is_refused(config, gate, unbuilt) -> None:
    console = create_console_app(config, gate, static=unbuilt)
    async with console_client(console) as client:
        other = await client.post(
            "/api/approvals/x/grant", headers={"Origin": "https://evil.example"}
        )
        assert other.status_code == 403
        assert other.json()["error"] == "cross_site"
        fetched = await client.post(
            "/api/approvals/x/grant", headers={"Sec-Fetch-Site": "cross-site"}
        )
        assert fetched.status_code == 403
        same = await client.post("/api/approvals/x/grant", headers={"Origin": CONSOLE})
        assert same.status_code == 404


async def test_without_a_token_only_this_machine_by_name(config, gate, unbuilt) -> None:
    console = create_console_app(config, gate, static=unbuilt)
    async with console_client(console, "http://rebound.example:8771") as client:
        assert (await client.get("/api/state")).status_code == 403
    async with console_client(console, "http://localhost:8771") as client:
        assert (await client.get("/api/state")).status_code == 200


async def test_a_token_is_required_and_compared(config, gate, built) -> None:
    console = create_console_app(config, gate, token=TOKEN, local_only=False, static=built)
    async with console_client(console, "http://console.internal:8771") as client:
        assert (await client.get("/api/state")).status_code == 401
        wrong = await client.get("/api/state", headers={"Authorization": "Bearer s3cret-tokem"})
        assert wrong.status_code == 401
        right = await client.get("/api/state", headers={"Authorization": "Bearer s3cret-token"})
        assert right.status_code == 200
        assert (await client.get("/?token=nope")).status_code == 401

        signed = await client.get("/?token=s3cret-token")
        assert signed.status_code == 303
        assert signed.headers["location"] == "/"
        cookie = signed.headers["set-cookie"]
        assert f"{COOKIE}=s3cret-token" in cookie
        assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
        page = await client.get("/")  # the cookie the sign-in set
        assert page.status_code == 200
        assert 'id="agent-server-console-data"' in page.text
        assert "/static/console.agent-server.js" in page.text
        assert (await client.get(f"/static/{BUNDLE}")).status_code == 200


def test_a_console_off_this_machine_needs_a_token(config, gate) -> None:
    with pytest.raises(ValueError, match="needs a token"):
        create_console_app(config, gate, local_only=False)


async def test_the_page_without_the_bundle_says_how_to_build_it(config, gate, unbuilt) -> None:
    async with console_client(create_console_app(config, gate, static=unbuilt)) as client:
        page = await client.get("/")
        assert page.status_code == 503
        assert "npm install && npm run build" in page.text
        assert (await client.get("/api/state")).status_code == 200


def test_the_cli_refuses_a_console_off_this_machine_without_a_token(
    tmp_path: Path, policy_file: Path, monkeypatch
) -> None:
    monkeypatch.delenv("AGENT_SERVER_CONSOLE_TOKEN", raising=False)
    path = tmp_path / "agent-server.yaml"
    path.write_text(
        "name: Shop\norigin: https://shop.example\nupstream: http://127.0.0.1:9\n"
        f"policy: {policy_file}\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        cli,
        ["proxy", "--config", str(path), "--console-port", "8771", "--console-host", "0.0.0.0"],  # noqa: S104
    )
    assert result.exit_code == 2
    assert "--console-token" in result.output


def test_the_cli_says_plainly_when_the_console_leaves_this_machine(
    tmp_path: Path, policy_file: Path, monkeypatch
) -> None:
    from agent_server import cli as module

    served: list[list] = []

    async def serve(apps: list) -> None:  # pragma: no cover - never awaited
        return None

    def run(coroutine) -> None:
        # No event loop in a sync test: what would be served is recorded, nothing listens.
        served.append(coroutine.cr_frame.f_locals["apps"])
        coroutine.close()

    monkeypatch.setattr(module, "_serve", serve)
    monkeypatch.setattr(module.asyncio, "run", run)
    path = tmp_path / "agent-server.yaml"
    path.write_text(
        "name: Shop\norigin: https://shop.example\nupstream: http://127.0.0.1:9\n"
        f"policy: {policy_file}\n",
        encoding="utf-8",
    )
    opened = CliRunner().invoke(
        cli,
        [
            "proxy",
            "--config",
            str(path),
            "--console-port",
            "8771",
            "--console-host",
            "0.0.0.0",  # noqa: S104
            "--console-token",
            TOKEN,
        ],
    )
    assert opened.exit_code == 0, opened.output
    assert "The console listens on 0.0.0.0: other machines can reach it" in opened.output
    assert [(host, port) for _, host, port in served[0]][1] == ("0.0.0.0", 8771)  # noqa: S104
    local = CliRunner().invoke(cli, ["proxy", "--config", str(path), "--console-port", "8771"])
    assert local.exit_code == 0
    assert "other machines" not in local.output
    assert [(host, port) for _, host, port in served[1]][1] == ("127.0.0.1", 8771)

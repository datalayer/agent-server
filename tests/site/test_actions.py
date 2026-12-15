# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Request actions: each a tool of the MCP endpoint, checked against its fields, decided by
the Gate, delivered to the address the configuration names with the site key, read back by
its reference; nothing is sent when the fields are wrong, the policy refuses or asks, or no
address is named."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from conftest import ORIGIN, POLICY
from pydantic import ValidationError

from agent_server.site.actions import STATUS_TOOL, Deliverer
from agent_server.site.gate import gate_from_config
from agent_server.site.mcp import McpEndpoint

REQUESTS_URL = "https://receiver.example/api/ai-agents/v1/server/site-requests"
REFERENCE = "01JZ0000000000000000000000"
ACTIONS = [
    {
        "name": "contact_sales",
        "title": "Contact sales",
        "description": "Ask the sales team to get back to the person.",
        "fields": [
            {"name": "email", "label": "Email", "required": True},
            {"name": "message", "label": "What they need", "required": True},
            {"name": "company", "label": "Company"},
        ],
    }
]
ALLOWING = {
    **POLICY,
    "rules": [
        *POLICY["rules"],
        {"name": "requests", "decision": "allow", "classes": ["send"], "paths": ["/actions/*"]},
    ],
}


class Receiver:
    """The receiving address: what it was sent, and what it answers."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.keys: list[str] = []
        self.status = 201
        self.stands = {"uid": REFERENCE, "action": "contact_sales", "state": "open", "answer": ""}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.keys.append(request.headers.get("authorization", ""))
        if request.method == "GET":
            if not str(request.url).endswith("/" + REFERENCE):
                return httpx.Response(404, json={"detail": "No such request."})
            return httpx.Response(200, json={"request": self.stands})
        self.sent.append(json.loads(request.content))
        if self.status != 201:
            return httpx.Response(
                self.status, json={"detail": "This website sent its requests of the day."}
            )
        return httpx.Response(201, json={"request": {"uid": REFERENCE, "state": "open"}})


@pytest.fixture
def receiver() -> Receiver:
    return Receiver()


@pytest.fixture
def endpoint_for(make_config, site, tmp_path: Path, monkeypatch, receiver):
    monkeypatch.setenv("DATALAYER_AGENT_SERVER_KEY", "dlsk_test")

    def make(policy: dict[str, Any] = ALLOWING, **overrides: Any) -> McpEndpoint:
        policy_file = tmp_path / "actions-policy.yaml"
        policy_file.write_text(yaml.safe_dump(policy), encoding="utf-8")
        config = make_config(
            policy=str(policy_file),
            actions=ACTIONS,
            report={"url": "https://receiver.example/events", "requests_url": REQUESTS_URL},
            **overrides,
        )
        deliverer = Deliverer(
            REQUESTS_URL, config.report.key, config.origin, transport=httpx.MockTransport(receiver)
        )
        return McpEndpoint(site, config, gate_from_config(config), deliverer=deliverer)

    return make


async def call(
    endpoint: McpEndpoint, name: str, arguments: dict[str, Any], **meta: Any
) -> dict[str, Any]:
    transport = httpx.ASGITransport(app=endpoint)
    params: dict[str, Any] = {"name": name, "arguments": arguments}
    if meta:
        params["_meta"] = meta
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
        response = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
            headers={"user-agent": "Mozilla/5.0 (compatible; ChatGPT-User/1.0)"},
        )
    assert response.status_code == 200
    return response.json()["result"]


async def test_an_action_is_a_tool_beside_the_operations(endpoint_for) -> None:
    endpoint = endpoint_for()
    by_name = {tool["name"]: tool for tool in endpoint.tools}
    assert "listProducts" in by_name
    tool = by_name["contact_sales"]
    assert tool["title"] == "Contact sales"
    assert tool["inputSchema"]["required"] == ["email", "message"]
    assert set(tool["inputSchema"]["properties"]) == {"email", "message", "company"}
    assert tool["inputSchema"]["additionalProperties"] is False
    assert tool["annotations"]["readOnlyHint"] is False
    assert by_name[STATUS_TOOL]["annotations"]["readOnlyHint"] is True


async def test_a_request_is_delivered_with_the_site_key_and_answers_its_reference(
    endpoint_for, receiver
) -> None:
    result = await call(
        endpoint_for(),
        "contact_sales",
        {"email": " ada@example.com ", "message": "A quote for 40 seats", "company": ""},
    )
    assert result["isError"] is False
    assert result["structuredContent"] == {
        "reference": REFERENCE,
        "action": "contact_sales",
        "state": "open",
    }
    assert REFERENCE in result["content"][0]["text"]
    assert receiver.keys == ["Bearer dlsk_test"]
    (sent,) = receiver.sent
    assert sent["site"] == ORIGIN and sent["action"] == "contact_sales" and sent["schema"] == 1
    # Trimmed, and an optional field left empty is left out.
    assert sent["fields"] == {"email": "ada@example.com", "message": "A quote for 40 seats"}
    assert sent["agent"] == "ChatGPT-User"
    assert len(sent["request_id"]) == 26


@pytest.mark.parametrize(
    ("arguments", "says"),
    [
        ({"email": "ada@example.com"}, "the field 'message' is required"),
        ({"email": "ada@example.com", "message": "   "}, "the field 'message' is required"),
        (
            {"email": "ada@example.com", "message": "x", "phone": "1"},
            "'phone' is not a field of contact_sales",
        ),
        ({"email": 3, "message": "x"}, "the field 'email' is text"),
        ({"email": "a", "message": "x" * 4001}, "holds at most 4000 characters"),
    ],
)
async def test_wrong_fields_are_said_and_nothing_is_sent(
    endpoint_for, receiver, arguments, says
) -> None:
    result = await call(endpoint_for(), "contact_sales", arguments)
    assert result["isError"] is True
    assert says in result["content"][0]["text"]
    assert receiver.sent == []


async def test_a_policy_that_asks_holds_the_request_until_a_person_grants_it(
    endpoint_for, receiver
) -> None:
    # The site's policy names no rule for a send: it is asked about, and nothing leaves.
    endpoint = endpoint_for(policy=POLICY)
    arguments = {"email": "ada@example.com", "message": "Call me"}
    held = await call(endpoint, "contact_sales", arguments)
    assert held["isError"] is True
    assert held["structuredContent"]["error"] == "approval_required"
    assert receiver.sent == []
    approval = held["structuredContent"]["approval"]["id"]
    endpoint.gate.approvals.grant(approval)
    sent = await call(endpoint, "contact_sales", arguments, **{"agent-approval": approval})
    assert sent["isError"] is False
    assert len(receiver.sent) == 1


async def test_a_policy_that_denies_sends_nothing(endpoint_for, receiver) -> None:
    denying = {
        **POLICY,
        "rules": [
            {"name": "no-requests", "decision": "deny", "classes": ["send"], "reason": "closed"},
            *POLICY["rules"],
        ],
    }
    result = await call(
        endpoint_for(policy=denying), "contact_sales", {"email": "a@example.com", "message": "x"}
    )
    assert result["isError"] is True
    assert result["structuredContent"]["error"] == "denied"
    assert receiver.sent == []


async def test_a_refused_delivery_is_said_with_the_receivers_sentence(
    endpoint_for, receiver
) -> None:
    receiver.status = 429
    result = await call(endpoint_for(), "contact_sales", {"email": "a@example.com", "message": "x"})
    assert result["isError"] is True
    assert "This website sent its requests of the day." in result["content"][0]["text"]
    assert "Nothing was sent" in result["content"][0]["text"]


async def test_request_status_reads_a_request_back_by_its_reference(endpoint_for, receiver) -> None:
    endpoint = endpoint_for()
    receiver.stands = {
        "uid": REFERENCE,
        "action": "contact_sales",
        "state": "answered",
        "answer": "We wrote to Ada on Monday.",
    }
    result = await call(endpoint, STATUS_TOOL, {"reference": REFERENCE.lower()})
    assert result["isError"] is False
    assert result["structuredContent"] == {
        "reference": REFERENCE,
        "action": "contact_sales",
        "state": "answered",
        "answer": "We wrote to Ada on Monday.",
    }
    assert "We wrote to Ada on Monday." in result["content"][0]["text"]
    unknown = await call(endpoint, STATUS_TOOL, {"reference": "01JZ1111111111111111111111"})
    assert (
        unknown["isError"] is True
        and "no request has that reference" in unknown["content"][0]["text"]
    )
    wrong = await call(endpoint, STATUS_TOOL, {"reference": "../keys"})
    assert wrong["isError"] is True
    # Only the two reads reached the receiver: a reference that is not one never leaves.
    assert len(receiver.keys) == 2 and receiver.sent == []


def test_actions_need_an_address_and_distinct_names(make_config, monkeypatch) -> None:
    monkeypatch.setenv("DATALAYER_AGENT_SERVER_KEY", "dlsk_test")
    with pytest.raises(ValidationError, match=r"report\.requests_url"):
        make_config(actions=ACTIONS)
    with pytest.raises(ValidationError, match=r"report\.requests_url"):
        make_config(actions=ACTIONS, report={"url": "https://receiver.example/events"})
    report = {"url": "https://receiver.example/events", "requests_url": REQUESTS_URL}
    with pytest.raises(ValidationError, match="two actions are named contact_sales"):
        make_config(actions=ACTIONS + ACTIONS, report=report)
    with pytest.raises(ValidationError, match="request_status"):
        make_config(actions=[{**ACTIONS[0], "name": "request_status"}], report=report)
    with pytest.raises(ValidationError, match="names the field email twice"):
        make_config(
            actions=[{**ACTIONS[0], "fields": [{"name": "email"}, {"name": "email"}]}],
            report=report,
        )
    with pytest.raises(ValidationError):
        make_config(actions=[{**ACTIONS[0], "name": "Contact Sales"}], report=report)
    with pytest.raises(ValidationError, match="requests_url"):
        make_config(
            actions=ACTIONS,
            report={
                "url": "https://receiver.example/events",
                "requests_url": "http://receiver.example/x",
            },
        )


def test_an_action_cannot_take_the_name_of_an_operations_tool(
    make_config, site, monkeypatch
) -> None:
    from agent_server.site.config import ConfigRefused

    monkeypatch.setenv("DATALAYER_AGENT_SERVER_KEY", "dlsk_test")
    config = make_config(
        actions=[{**ACTIONS[0], "name": "about"}],
        report={"url": "https://receiver.example/events", "requests_url": REQUESTS_URL},
    )
    # `about` is not under the API's prefix, so it is no tool: the name is free.
    McpEndpoint(site, config, gate_from_config(config))
    openapi = json.loads(json.dumps(config.openapi))
    openapi["paths"]["/api/ping"]["get"]["operationId"] = "contact_sales"
    taken = make_config(
        actions=ACTIONS,
        openapi=openapi,
        report={"url": "https://receiver.example/events", "requests_url": REQUESTS_URL},
    )
    with pytest.raises(ConfigRefused, match="contact_sales is already the tool"):
        McpEndpoint(site, taken, gate_from_config(taken))


async def test_no_actions_no_tools_of_them(config, site) -> None:
    endpoint = McpEndpoint(site, config, gate_from_config(config))
    assert STATUS_TOOL not in {tool["name"] for tool in endpoint.tools}
    assert endpoint.deliverer is None

# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agent_server.site.gate import (
    Gate,
    GateDecision,
    GateRequest,
    InMemoryActivityLog,
    JsonlActivityLog,
    ShieldDecider,
)

MOMENT = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)


def request(
    method: str = "GET",
    path: str = "/api/products",
    action_class: str = "read",
    *,
    channel: str = "api",
    tool: str | None = None,
    tool_input: dict | None = None,
    subject: str | None = None,
) -> GateRequest:
    return GateRequest(
        channel=channel,  # type: ignore[arg-type]
        method=method,
        path=path,
        url=f"https://shop.example{path}",
        tool=tool,
        input=tool_input,
        subject=subject,
        action_class=action_class,
    )


@pytest.fixture
def gate(policy_file: Path) -> Gate:
    ids = iter(f"approval-{n}" for n in range(1, 100))
    return Gate(
        decider=ShieldDecider.from_file(policy_file), clock=lambda: MOMENT, new_id=lambda: next(ids)
    )


def test_a_read_is_allowed_by_its_rule(gate: Gate) -> None:
    outcome = gate.check(request())
    assert outcome.verdict == "allow"
    assert outcome.rule == "reads"


def test_a_delete_is_denied_with_the_rules_reason(gate: Gate) -> None:
    outcome = gate.check(request("DELETE", "/api/orders/1", "delete"))
    assert outcome.verdict == "deny"
    assert outcome.rule == "no-deletes"
    assert "staff delete orders" in outcome.reason


def test_a_rule_paths_glob_matches_the_http_path(gate: Gate) -> None:
    assert gate.check(request("POST", "/api/orders", "write")).verdict == "allow"
    # A write no rule names falls to the engine's default: ask.
    outcome = gate.check(request("POST", "/api/carts", "write"))
    assert outcome.verdict == "ask"
    assert outcome.rule is None


def test_a_tool_call_is_decided_as_the_operation(gate: Gate) -> None:
    outcome = gate.check(request(channel="mcp", tool="listProducts", tool_input={"q": "tea"}))
    assert outcome.verdict == "allow"


def test_ask_creates_a_pending_approval(gate: Gate) -> None:
    outcome = gate.check(request("POST", "/api/orders/1/refund", "buy"))
    assert outcome.verdict == "ask"
    assert outcome.approval is not None
    assert outcome.approval.id == "approval-1"
    assert outcome.approval.created == MOMENT
    assert outcome.approval.status == "pending"
    assert "a person approves refunds" in outcome.reason
    assert gate.counts()["pending"] == 1


def test_a_granted_approval_lets_the_same_call_through_once(gate: Gate) -> None:
    call = request("POST", "/api/orders/1/refund", "buy")
    approval = gate.check(call).approval
    assert approval is not None
    gate.approvals.grant(approval.id)
    assert gate.check(call, approval_id=approval.id).verdict == "allow"
    again = gate.check(call, approval_id=approval.id)
    assert again.verdict == "deny"
    assert "already used" in again.reason


def test_a_pending_approval_still_asks(gate: Gate) -> None:
    call = request("POST", "/api/orders/1/refund", "buy")
    approval = gate.check(call).approval
    assert approval is not None
    outcome = gate.check(call, approval_id=approval.id)
    assert outcome.verdict == "ask"
    assert outcome.approval is not None and outcome.approval.id == approval.id
    assert "still pending" in outcome.reason
    assert gate.counts()["pending"] == 1


def test_a_refused_approval_is_a_deny(gate: Gate) -> None:
    call = request("POST", "/api/orders/1/refund", "buy")
    approval = gate.check(call).approval
    assert approval is not None
    gate.approvals.refuse(approval.id)
    outcome = gate.check(call, approval_id=approval.id)
    assert outcome.verdict == "deny"
    assert "was refused" in outcome.reason


@pytest.mark.parametrize(
    "other",
    [
        request("POST", "/api/orders/2/refund", "buy"),
        request("POST", "/api/orders/1/refund", "buy", subject="someone-else"),
        request(
            "POST",
            "/api/orders/1/refund",
            "buy",
            channel="mcp",
            tool="refundOrder",
            tool_input={"id": "1"},
        ),
    ],
)
def test_an_approval_holds_for_its_own_call_only(gate: Gate, other: GateRequest) -> None:
    approval = gate.check(request("POST", "/api/orders/1/refund", "buy")).approval
    assert approval is not None
    gate.approvals.grant(approval.id)
    outcome = gate.check(other, approval_id=approval.id)
    assert outcome.verdict == "deny"
    assert "another call" in outcome.reason


def test_an_approval_for_other_tool_input_is_refused(gate: Gate) -> None:
    call = request(
        "POST",
        "/api/orders/1/refund",
        "buy",
        channel="mcp",
        tool="refundOrder",
        tool_input={"id": "1"},
    )
    approval = gate.check(call).approval
    assert approval is not None
    gate.approvals.grant(approval.id)
    other = request(
        "POST",
        "/api/orders/1/refund",
        "buy",
        channel="mcp",
        tool="refundOrder",
        tool_input={"id": "1", "x": 1},
    )
    assert gate.check(other, approval_id=approval.id).verdict == "deny"
    assert gate.check(call, approval_id=approval.id).verdict == "allow"


def test_an_unknown_approval_is_refused(gate: Gate) -> None:
    outcome = gate.check(request("POST", "/api/orders/1/refund", "buy"), approval_id="made-up")
    assert outcome.verdict == "deny"
    assert "no approval made-up" in outcome.reason


def test_a_policy_deny_wins_over_a_granted_approval(gate: Gate) -> None:
    call = request("DELETE", "/api/orders/1", "delete")
    assert gate.check(call, approval_id="anything").verdict == "deny"


class Failing:
    def decide(self, request: GateRequest) -> GateDecision:
        raise RuntimeError("the policy service is down")


def test_a_failing_decider_is_a_deny_and_is_recorded() -> None:
    activity = InMemoryActivityLog()
    gate = Gate(decider=Failing(), activity=activity)
    outcome = gate.check(request())
    assert outcome.verdict == "deny"
    assert outcome.reason == "the decision failed"
    assert activity.counts() == {"allow": 0, "ask": 0, "deny": 1}
    assert activity.entries[-1].reason == "the decision failed"


def test_activity_counts_every_verdict(gate: Gate) -> None:
    gate.check(request())
    gate.check(request("DELETE", "/api/orders/1", "delete"))
    gate.check(request("POST", "/api/orders/1/refund", "buy"))
    gate.check(request("POST", "/api/orders/1/refund", "buy"))
    assert gate.counts() == {"allow": 1, "ask": 2, "deny": 1, "pending": 2}


def test_activity_records_keys_never_values(policy_file: Path, tmp_path: Path) -> None:
    log = JsonlActivityLog(tmp_path / "activity.jsonl")
    gate = Gate(decider=ShieldDecider.from_file(policy_file), activity=log, clock=lambda: MOMENT)
    gate.check(
        request(
            "GET",
            "/api/products",
            channel="mcp",
            tool="listProducts",
            tool_input={"q": "secret-search-term", "token": "s3cr3t"},
            subject="agent-7",
        )
    )
    text = (tmp_path / "activity.jsonl").read_text(encoding="utf-8")
    assert "secret-search-term" not in text
    assert "s3cr3t" not in text
    entry = json.loads(text.splitlines()[0])
    assert entry["input_keys"] == ["q", "token"]
    assert entry["subject"] == "agent-7"
    assert entry["verdict"] == "allow"
    assert entry["time"] == MOMENT.isoformat()
    assert log.counts()["allow"] == 1


def test_the_activity_log_records_the_path_not_the_query(gate: Gate) -> None:
    call = GateRequest(
        channel="api",
        method="GET",
        path="/api/products",
        url="https://shop.example/api/products?email=someone%40example.com",
        tool=None,
        input=None,
        subject=None,
        action_class="read",
    )
    gate.check(call)
    entry = gate.activity.entries[-1]  # type: ignore[attr-defined]
    assert "someone" not in json.dumps(entry.to_dict())

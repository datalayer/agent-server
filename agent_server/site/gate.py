# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The Gate: every API call and MCP tool call is decided before it reaches the site.

A decision is one of three verdicts:

- ``allow``: the call goes on to the site;
- ``ask``: the call waits for a person's approval; the answer carries an
  approval id, and the same call presented again with that id goes on once
  the approval is granted, exactly once;
- ``deny``: the call is refused, with the reason.

The decision is the policy's (``ShieldDecider``, over agent-shield). A decider
that fails is a ``deny``: the Gate never lets a call through because it could
not decide it. Every decision is written to the activity log, which records
who asked, what and the verdict, never header values or request bodies: for a
tool call, the names of its arguments, not their values.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
from collections import Counter, deque
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol

Channel = Literal["api", "mcp"]
Verdict = Literal["allow", "ask", "deny"]
ApprovalStatus = Literal["pending", "granted", "refused", "used"]


@dataclass(frozen=True)
class GateRequest:
    """One call, as the Gate sees it."""

    channel: Channel
    method: str
    path: str
    url: str
    tool: str | None
    input: dict[str, Any] | None
    subject: str | None
    action_class: str
    #: The SHA-256 of an API call's body, so an approval holds for that body alone.
    body_digest: str | None = None

    def fingerprint(self) -> str:
        """What makes two calls the same call, for an approval."""
        material = json.dumps(
            [
                self.channel,
                self.method.upper(),
                self.url,
                self.tool,
                self.input,
                self.body_digest,
                self.subject,
            ],
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def summary(self) -> dict[str, Any]:
        """What a person deciding an approval, or the activity log, is told: no values."""
        return {
            "channel": self.channel,
            "method": self.method.upper(),
            "path": self.path,
            "tool": self.tool,
            "input_keys": sorted(self.input) if self.input else [],
            "subject": self.subject,
            "action_class": self.action_class,
        }


@dataclass(frozen=True)
class GateDecision:
    verdict: Verdict
    reason: str
    rule: str | None = None


class Decider(Protocol):
    def decide(self, request: GateRequest) -> GateDecision: ...


class ShieldDecider:
    """Decides a call by agent-shield policies.

    An API call is the action kind ``http``, a tool call ``mcp``; the action's
    class is the call's, its ``path`` the HTTP path (so a rule's ``paths``
    globs match API calls and the tool calls made of them alike), its tool and
    input the tool call's. The URL is not given to the engine: agent-shield
    reads a URL as an outbound fetch and decides it by ``network.fetch``,
    which is not what an inbound call is. The caller is the ``agent`` subject
    when ``identify`` named one.
    """

    def __init__(self, policies: Sequence[Any], *, workspace: str = "/") -> None:
        if not policies:
            raise ValueError("a ShieldDecider needs at least one policy document")
        self._policies = list(policies)
        self._workspace = workspace

    @classmethod
    def from_file(cls, path: str | Path, *, workspace: str = "/") -> ShieldDecider:
        from agent_shield.policy import load_policies

        return cls([loaded.policy for loaded in load_policies(Path(path))], workspace=workspace)

    def decide(self, request: GateRequest) -> GateDecision:
        from agent_shield.policy import Action, Context, Subject, decide

        # The engine's sentence adds the path in brackets: "POST (/api/orders/1/refund): …".
        title = request.method.upper()
        if request.tool:
            title = f"the tool {request.tool}, {title}"
        action = Action.model_validate(
            {
                "kind": "http" if request.channel == "api" else "mcp",
                "class": request.action_class,
                "title": title,
                "path": request.path,
                "tool": request.tool,
                "input": request.input,
            }
        )
        context = Context(
            workspace=self._workspace,
            subject=Subject(type="agent", id=request.subject) if request.subject else None,
        )
        decision = decide(action, context, self._policies)
        return GateDecision(verdict=decision.verdict, reason=decision.sentence, rule=decision.rule)


@dataclass
class Approval:
    """A call waiting for a person's word."""

    id: str
    fingerprint: str
    request: dict[str, Any]
    reason: str
    created: datetime
    status: ApprovalStatus = "pending"
    #: When a person granted or refused it.
    decided: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        """What a console shows: the call's summary (no values), never the fingerprint."""
        return {
            "id": self.id,
            "request": dict(self.request),
            "reason": self.reason,
            "created": self.created.isoformat(),
            "status": self.status,
            "decided": self.decided.isoformat() if self.decided else None,
        }


class ApprovalStore(Protocol):
    def add(self, approval: Approval) -> None: ...
    def get(self, approval_id: str) -> Approval | None: ...
    def grant(self, approval_id: str) -> Approval: ...
    def refuse(self, approval_id: str) -> Approval: ...
    def use(self, approval_id: str) -> bool:
        """Mark a granted approval used; ``False`` when it was not granted (or already used)."""
        ...

    def pending(self) -> list[Approval]: ...

    def recent(self, limit: int = 50) -> list[Approval]:
        """The approvals granted, refused or used, the last decided first."""
        ...


class InMemoryApprovalStore:
    """Approvals held in this process; gone when it stops.

    Every pending approval is kept; of the decided ones, the last ``keep``.
    """

    def __init__(self, keep: int = 500, clock: Callable[[], datetime] | None = None) -> None:
        self._items: dict[str, Approval] = {}
        self._lock = threading.Lock()
        self._keep = keep
        self._clock = clock or _utc_now

    def add(self, approval: Approval) -> None:
        with self._lock:
            self._items[approval.id] = approval

    def _trim(self) -> None:
        decided = [item for item in self._items.values() if item.status != "pending"]
        if len(decided) <= self._keep:
            return
        decided.sort(key=lambda item: item.decided or item.created)
        for item in decided[: len(decided) - self._keep]:
            del self._items[item.id]

    def get(self, approval_id: str) -> Approval | None:
        with self._lock:
            found = self._items.get(approval_id)
            return replace(found) if found is not None else None

    def _answer(self, approval_id: str, status: ApprovalStatus) -> Approval:
        with self._lock:
            found = self._items.get(approval_id)
            if found is None:
                raise KeyError(f"no approval {approval_id!r}")
            if found.status != "pending":
                raise ValueError(f"the approval {approval_id} is already {found.status}")
            found.status = status
            found.decided = self._clock()
            self._trim()
            return replace(found)

    def grant(self, approval_id: str) -> Approval:
        return self._answer(approval_id, "granted")

    def refuse(self, approval_id: str) -> Approval:
        return self._answer(approval_id, "refused")

    def use(self, approval_id: str) -> bool:
        with self._lock:
            found = self._items.get(approval_id)
            if found is None or found.status != "granted":
                return False
            found.status = "used"
            return True

    def pending(self) -> list[Approval]:
        with self._lock:
            return [replace(item) for item in self._items.values() if item.status == "pending"]

    def recent(self, limit: int = 50) -> list[Approval]:
        with self._lock:
            decided = [replace(item) for item in self._items.values() if item.status != "pending"]
        decided.sort(key=lambda item: item.decided or item.created, reverse=True)
        return decided[:limit]


@dataclass(frozen=True)
class ActivityEntry:
    """One decision, as recorded."""

    time: str
    channel: str
    method: str
    path: str
    tool: str | None
    input_keys: list[str]
    subject: str | None
    action_class: str
    verdict: Verdict
    reason: str
    rule: str | None
    approval: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ActivityLog(Protocol):
    def record(self, entry: ActivityEntry) -> None: ...
    def counts(self) -> dict[str, int]: ...
    def recent(self, limit: int = 100) -> list[ActivityEntry]:
        """The last decisions, newest first."""
        ...


class InMemoryActivityLog:
    """The last ``size`` decisions, and the count of every verdict since the start."""

    def __init__(self, size: int = 1000) -> None:
        self.entries: deque[ActivityEntry] = deque(maxlen=size)
        self._counts: Counter[str] = Counter()
        self._lock = threading.Lock()

    def record(self, entry: ActivityEntry) -> None:
        with self._lock:
            self.entries.append(entry)
            self._counts[entry.verdict] += 1

    def counts(self) -> dict[str, int]:
        with self._lock:
            return {verdict: self._counts[verdict] for verdict in ("allow", "ask", "deny")}

    def recent(self, limit: int = 100) -> list[ActivityEntry]:
        with self._lock:
            entries = list(self.entries)
        return entries[::-1][: max(0, limit)]


class JsonlActivityLog(InMemoryActivityLog):
    """Every decision appended to a JSON Lines file, one object a line, and held in memory."""

    def __init__(self, path: str | Path, size: int = 1000) -> None:
        super().__init__(size)
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, entry: ActivityEntry) -> None:
        line = json.dumps(entry.to_dict(), sort_keys=True)
        with self._lock, self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        super().record(entry)


@dataclass(frozen=True)
class GateOutcome:
    """What the Gate answered for one call."""

    verdict: Verdict
    reason: str
    rule: str | None = None
    approval: Approval | None = None

    @property
    def allowed(self) -> bool:
        return self.verdict == "allow"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _new_id() -> str:
    return secrets.token_urlsafe(18)


@dataclass
class Gate:
    """A decider, the approvals waiting and the activity log."""

    decider: Decider
    approvals: ApprovalStore = field(default_factory=InMemoryApprovalStore)
    activity: ActivityLog = field(default_factory=InMemoryActivityLog)
    clock: Callable[[], datetime] = _utc_now
    new_id: Callable[[], str] = _new_id

    def counts(self) -> dict[str, int]:
        """The calls allowed, asked about and denied, and the approvals still pending."""
        return {**self.activity.counts(), "pending": len(self.approvals.pending())}

    def preview(self, request: GateRequest) -> GateDecision:
        """What the policy would decide for a call, right now: not recorded, no approval made."""
        return self._decide(request)

    def _decide(self, request: GateRequest) -> GateDecision:
        try:
            decision = self.decider.decide(request)
        except Exception:
            return GateDecision(verdict="deny", reason="the decision failed", rule=None)
        if decision.verdict not in ("allow", "ask", "deny"):
            return GateDecision(verdict="deny", reason="the decision failed", rule=None)
        return decision

    def check(self, request: GateRequest, approval_id: str | None = None) -> GateOutcome:
        """Decide one call; with ``approval_id``, the retry of a call that was asked about."""
        outcome = self._check(request, approval_id)
        self.activity.record(
            ActivityEntry(
                time=self.clock().isoformat(),
                verdict=outcome.verdict,
                reason=outcome.reason,
                rule=outcome.rule,
                approval=outcome.approval.id if outcome.approval else approval_id,
                **request.summary(),
            )
        )
        return outcome

    def _check(self, request: GateRequest, approval_id: str | None) -> GateOutcome:
        decision = self._decide(request)
        if decision.verdict == "deny":
            return GateOutcome("deny", decision.reason, decision.rule)
        if decision.verdict == "allow":
            return GateOutcome("allow", decision.reason, decision.rule)
        if approval_id:
            return self._with_approval(request, approval_id, decision)
        approval = Approval(
            id=self.new_id(),
            fingerprint=request.fingerprint(),
            request=request.summary(),
            reason=decision.reason,
            created=self.clock(),
        )
        self.approvals.add(approval)
        return GateOutcome("ask", decision.reason, decision.rule, approval)

    def _with_approval(
        self, request: GateRequest, approval_id: str, decision: GateDecision
    ) -> GateOutcome:
        approval = self.approvals.get(approval_id)
        if approval is None:
            return GateOutcome("deny", f"no approval {approval_id} is known here", decision.rule)
        if approval.fingerprint != request.fingerprint():
            return GateOutcome(
                "deny", f"the approval {approval_id} was given for another call", decision.rule
            )
        if approval.status == "pending":
            return GateOutcome(
                "ask", f"the approval {approval_id} is still pending", decision.rule, approval
            )
        if approval.status == "refused":
            return GateOutcome("deny", f"the approval {approval_id} was refused", decision.rule)
        if not self.approvals.use(approval_id):
            return GateOutcome(
                "deny", f"the approval {approval_id} was already used", decision.rule
            )
        return GateOutcome("allow", f"approved ({approval_id}): {approval.reason}", decision.rule)


def gate_from_config(config: Any) -> Gate:
    """The Gate a configuration describes: its policy, approvals in memory, its activity log."""
    activity: ActivityLog = (
        JsonlActivityLog(config.activity_log) if config.activity_log else InMemoryActivityLog()
    )
    return Gate(decider=ShieldDecider(config.policies, workspace=config.origin), activity=activity)


__all__ = [
    "ActivityEntry",
    "ActivityLog",
    "Approval",
    "ApprovalStore",
    "Decider",
    "Gate",
    "GateDecision",
    "GateOutcome",
    "GateRequest",
    "InMemoryActivityLog",
    "InMemoryApprovalStore",
    "JsonlActivityLog",
    "ShieldDecider",
    "gate_from_config",
]

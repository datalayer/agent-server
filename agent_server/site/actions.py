# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Request actions: a form an agent fills for the person it helps.

Beside the tools made of the site's API operations, the MCP endpoint serves
one tool for each action ``actions`` names in ``agent-server.yaml``::

    actions:
      - name: contact_sales
        title: Contact sales
        description: Ask the sales team to get back to the person.
        fields:
          - {name: email, label: Email, required: true}
          - {name: message, label: What they need, required: true}
          - {name: company, label: Company}

A call is checked against the action's fields (a required field missing, a
field the action does not name, a value that is not text or is too long: an
error the agent can act on), decided by the Gate as a ``send`` on the path
``/actions/<name>``, and on ``allow`` delivered to the address
``report.requests_url`` names, with the site key::

    POST <requests_url>
    Authorization: Bearer <site key>

    {"schema": 1, "site": "<origin>", "request_id": "<ULID>", "action": "<name>",
     "fields": {...}, "agent": "<agent family>"}

answered ``201 {"request": {"uid": ...}}``. The agent is told the reference;
with it, ``request_status`` (served whenever an action is) reads back where
the request stands and what its owner answered
(``GET <requests_url>/<uid>``). Nothing is kept on the site: a request that
could not be delivered is said so to the agent, which may call again. Each
delivery carries its own ``request_id`` (a ULID), which the receiver takes
once.
"""

from __future__ import annotations

import re
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

#: The most actions a site names, the most fields an action has, the longest value of a field.
MAX_ACTIONS = 20
MAX_FIELDS = 12
MAX_VALUE = 4000
#: The class a request is decided as, and the path a policy rule names it by.
ACTION_CLASS = "send"
ACTION_PATH = "/actions/"
#: The tool that reads a request back by its reference.
STATUS_TOOL = "request_status"
#: How long a delivery may take, in seconds: an agent waits on it.
DELIVERY_TIMEOUT = 10.0
_NAME = r"^[a-z][a-z0-9_]{1,47}$"
_REFERENCE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ActionField(_Strict):
    """One field of the form: text the agent fills."""

    name: str = Field(pattern=_NAME, description="The argument's name, as the agent writes it.")
    label: str = Field(default="", max_length=80, description="What the field is, for a person.")
    description: str = Field(default="", max_length=300, description="What to put in it.")
    required: bool = False


class RequestAction(_Strict):
    """A request an agent sends for the person it helps: a named form."""

    name: str = Field(pattern=_NAME, description="The name agents call the tool by.")
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    fields: list[ActionField] = Field(min_length=1, max_length=MAX_FIELDS)

    @model_validator(mode="after")
    def _distinct_fields(self) -> RequestAction:
        names = [field.name for field in self.fields]
        twice = sorted({name for name in names if names.count(name) > 1})
        if twice:
            raise ValueError(f"the action {self.name} names the field {twice[0]} twice")
        return self


class ActionInputRefused(ValueError):  # noqa: N818 - a refusal, said in a sentence
    pass


class DeliveryFailed(RuntimeError):  # noqa: N818 - a failure, said in a sentence
    pass


def checked_actions(actions: list[RequestAction]) -> list[RequestAction]:
    """The actions, each named once and none by the name of the status tool."""
    if len(actions) > MAX_ACTIONS:
        raise ValueError(f"at most {MAX_ACTIONS} actions")
    names = [action.name for action in actions]
    twice = sorted({name for name in names if names.count(name) > 1})
    if twice:
        raise ValueError(f"two actions are named {twice[0]}")
    if STATUS_TOOL in names:
        raise ValueError(
            f"{STATUS_TOOL} is the tool that reads a request back; name the action otherwise"
        )
    return actions


def tool_of_action(action: RequestAction) -> dict[str, Any]:
    """The MCP tool definition of a request action."""
    properties: dict[str, Any] = {}
    for field in action.fields:
        schema: dict[str, Any] = {"type": "string", "maxLength": MAX_VALUE}
        said = field.description or field.label
        if said:
            schema["description"] = said
        if field.label:
            schema["title"] = field.label
        properties[field.name] = schema
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    required = [field.name for field in action.fields if field.required]
    if required:
        input_schema["required"] = required
    return {
        "name": action.name,
        "title": action.title,
        "description": action.description
        or f"{action.title}: send this request for the person you help.",
        "inputSchema": input_schema,
        "annotations": {
            "title": action.title,
            "readOnlyHint": False,
            "destructiveHint": False,
            "openWorldHint": True,
        },
    }


def status_tool() -> dict[str, Any]:
    """The tool that reads a request back by the reference its delivery gave."""
    return {
        "name": STATUS_TOOL,
        "title": "Request status",
        "description": (
            "Where a request you sent stands (open, answered or closed) and what was "
            "answered, by the reference you were given when it was delivered."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "reference": {"type": "string", "description": "The request's reference."}
            },
            "required": ["reference"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Request status", "readOnlyHint": True, "destructiveHint": False},
    }


def filled(action: RequestAction, arguments: dict[str, Any]) -> dict[str, str]:
    """The fields as the agent filled them, or ``ActionInputRefused`` saying what to change."""
    known = {field.name: field for field in action.fields}
    unknown = sorted(set(arguments) - set(known))
    if unknown:
        raise ActionInputRefused(
            f"'{unknown[0]}' is not a field of {action.name}; its fields are {', '.join(known)}"
        )
    values: dict[str, str] = {}
    for name, field in known.items():
        value = arguments.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            if field.required:
                raise ActionInputRefused(f"the field '{name}' is required")
            continue
        if not isinstance(value, str):
            raise ActionInputRefused(f"the field '{name}' is text")
        if len(value) > MAX_VALUE:
            raise ActionInputRefused(f"the field '{name}' holds at most {MAX_VALUE} characters")
        values[name] = value.strip()
    return values


def reference_of(arguments: dict[str, Any]) -> str:
    """The reference ``request_status`` was asked about, or ``ActionInputRefused``."""
    reference = arguments.get("reference")
    if not isinstance(reference, str) or not _REFERENCE.fullmatch(reference.strip().upper()):
        raise ActionInputRefused(
            "reference is the one you were given when the request was delivered"
        )
    return reference.strip().upper()


def _said(response: httpx.Response) -> str:
    """The receiver's own sentence for a refusal, when it gives one."""
    try:
        body = response.json()
    except ValueError:
        return ""
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, dict):
        detail = detail.get("message")
    return detail if isinstance(detail, str) else ""


class Deliverer:
    """Sends a request to the address ``report.requests_url`` names, with the site key."""

    def __init__(
        self,
        url: str,
        key: str,
        origin: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = DELIVERY_TIMEOUT,
    ) -> None:
        self.url = url.rstrip("/")
        self.origin = origin
        self._key = key
        self._transport = transport
        self._timeout = timeout

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self._transport,
            timeout=self._timeout,
            follow_redirects=False,
            headers={"authorization": f"Bearer {self._key}"},
        )

    async def deliver(
        self, request_id: str, action: str, fields: dict[str, str], agent: str | None
    ) -> str:
        """Deliver one request; its reference. ``DeliveryFailed`` says why it was not."""
        payload = {
            "schema": 1,
            "site": self.origin,
            "request_id": request_id,
            "action": action,
            "fields": fields,
            "agent": agent or "unknown",
        }
        try:
            async with self._client() as client:
                response = await client.post(self.url, json=payload)
        except httpx.HTTPError:
            raise DeliveryFailed("the request could not be delivered: no answer") from None
        if response.status_code not in (200, 201):
            why = _said(response) or f"answered {response.status_code}"
            raise DeliveryFailed(f"the request could not be delivered: {why}")
        try:
            uid = response.json()["request"]["uid"]
        except (ValueError, KeyError, TypeError):
            raise DeliveryFailed(
                "the request could not be delivered: no reference came back"
            ) from None
        return str(uid)

    async def status(self, reference: str) -> dict[str, Any]:
        """Where the request stands, as its receiver says; ``DeliveryFailed`` when it does not."""
        try:
            async with self._client() as client:
                response = await client.get(f"{self.url}/{reference}")
        except httpx.HTTPError:
            raise DeliveryFailed("the request could not be read: no answer") from None
        if response.status_code == 404:
            raise DeliveryFailed("no request has that reference")
        if response.status_code != 200:
            why = _said(response) or f"answered {response.status_code}"
            raise DeliveryFailed(f"the request could not be read: {why}")
        try:
            request = response.json()["request"]
        except (ValueError, KeyError, TypeError):
            raise DeliveryFailed("the request could not be read") from None
        return request if isinstance(request, dict) else {}


__all__ = [
    "ACTION_CLASS",
    "ACTION_PATH",
    "MAX_ACTIONS",
    "MAX_FIELDS",
    "MAX_VALUE",
    "STATUS_TOOL",
    "ActionField",
    "ActionInputRefused",
    "Deliverer",
    "DeliveryFailed",
    "RequestAction",
    "checked_actions",
    "filled",
    "reference_of",
    "status_tool",
    "tool_of_action",
]

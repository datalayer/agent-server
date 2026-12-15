# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A minimal MCP endpoint: the site's API operations as tools.

JSON-RPC 2.0 over HTTP ``POST``, answered with ``application/json`` (the
Streamable HTTP transport without its event streams or sessions):
``initialize``, ``ping``, ``tools/list`` and ``tools/call``; a notification is
accepted with ``202``; any other method is ``-32601``. ``GET`` on the endpoint
is ``405``: this server opens no stream.

A ``tools/call`` is made into the operation's HTTP request (path parameters
substituted and percent-encoded, query parameters, the JSON body), decided by
the Gate, and on ``allow`` sent to the site's own app in this process. A call
the policy asks about answers ``isError`` with an ``approval_required``
content carrying the approval id; the same call with that id under
``params._meta["agent-approval"]`` (or in the ``Agent-Approval`` header) goes
on once a person has granted it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlencode

from agent_server.__version__ import __version__

from ._asgi import (
    ASGIApp,
    BodyTooLargeError,
    BufferBudget,
    BufferFullError,
    Receive,
    Scope,
    Send,
    call_app,
    header,
    read_body,
    respond,
    respond_json,
)
from .agents import agent_family
from .config import AgentServerConfig
from .gate import Gate, GateRequest
from .openapi import Operation, tool_of, toolset
from .report import Reporter, Timer, make_event

#: The protocol revisions this endpoint answers, newest first.
PROTOCOL_VERSIONS: tuple[str, ...] = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
APPROVAL_META = "agent-approval"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602


class ToolInputRefused(ValueError):  # noqa: N818 - a refusal, said in a sentence
    pass


def build_request(operation: Operation, arguments: dict[str, Any]) -> tuple[str, str, bytes]:
    """The raw path, query string and body of the operation's request for these arguments."""
    path = operation.path
    query: list[tuple[str, str]] = []
    for parameter in operation.parameters:
        name, place = parameter.get("name"), parameter.get("in")
        if place == "path":
            if name not in arguments or arguments[name] is None:
                raise ToolInputRefused(f"the path parameter '{name}' is required")
            value = _text(arguments[name])
            if not value or {".", ".."} & set(value.replace("\\", "/").split("/")):
                # "." and ".." would move the call to another address than the tool's, on a
                # site that decodes an encoded slash before it routes.
                raise ToolInputRefused(f"the path parameter '{name}' cannot be {value!r}")
            path = path.replace("{" + str(name) + "}", quote(value, safe=""))
        elif place == "query" and name in arguments and arguments[name] is not None:
            value = arguments[name]
            values = value if isinstance(value, list) else [value]
            query += [(str(name), _text(item)) for item in values]
        elif place == "query" and parameter.get("required"):
            raise ToolInputRefused(f"the query parameter '{name}' is required")
    body = b""
    if operation.request_schema is not None:
        if "body" in arguments:
            body = json.dumps(arguments["body"]).encode("utf-8")
        elif operation.body_required:
            raise ToolInputRefused("the request body ('body') is required")
    return path, urlencode(query), body


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value)


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _tool_error(text: str, structured: dict[str, Any] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": True}
    if structured is not None:
        result["structuredContent"] = structured
    return result


class McpEndpoint:
    """The MCP endpoint of one site, calling ``app`` for the tools the Gate allows."""

    def __init__(
        self,
        app: ASGIApp,
        config: AgentServerConfig,
        gate: Gate,
        identify: Callable[[Scope], str | None] | None = None,
        reporter: Reporter | None = None,
        budget: BufferBudget | None = None,
    ) -> None:
        self.app = app
        self.reporter = reporter
        self.budget = budget if budget is not None else BufferBudget(config.gate.max_buffered)
        self.config = config
        self.gate = gate
        self.identify = identify or (lambda scope: None)
        self.operations = toolset(config.openapi_document, config.api_prefix)
        self.tools = [tool_of(operation) for operation in self.operations.values()]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.reporter is None:
            await self._serve(scope, receive, send, {})
            return
        # Every call to the endpoint is an agent's: each is reported, a tool call with its
        # tool and the Gate's decision, never its arguments.
        timer = Timer()
        seen: dict[str, Any] = {}
        status = await self._serve(scope, receive, send, seen)
        self.reporter.record(
            make_event(
                "mcp.call",
                scope["path"],
                status,
                agent_family(header(scope, "user-agent")),
                ms=timer.ms(),
                tool=seen.get("tool"),
                decision=seen.get("decision"),
            )
        )

    async def _serve(self, scope: Scope, receive: Receive, send: Send, seen: dict[str, Any]) -> int:
        """Answer one request; its status. ``seen`` gets the tool called and the decision."""
        if scope["method"] != "POST":
            await respond(send, 405, b"", "text/plain", extra=[("allow", "POST")])
            return 405
        try:
            body = await read_body(receive, self.config.gate.max_body, self.budget)
        except BodyTooLargeError:
            await respond_json(send, 413, _error(None, INVALID_REQUEST, "the body is too large"))
            return 413
        except BufferFullError:
            await respond_json(
                send,
                503,
                _error(None, INVALID_REQUEST, "too many requests are waiting; try again"),
                extra=[("retry-after", "1")],
            )
            return 503
        try:
            return await self._serve_message(scope, body, send, seen)
        finally:
            self.budget.give(len(body))

    async def _serve_message(
        self, scope: Scope, body: bytes, send: Send, seen: dict[str, Any]
    ) -> int:
        try:
            message = json.loads(body or b"null")
        except Exception:
            await respond_json(send, 400, _error(None, PARSE_ERROR, "the body is not JSON"))
            return 400
        if (
            not isinstance(message, dict)
            or message.get("jsonrpc") != "2.0"
            or not isinstance(message.get("method"), str)
        ):
            await respond_json(
                send, 400, _error(None, INVALID_REQUEST, "one JSON-RPC 2.0 message is expected")
            )
            return 400
        if "id" not in message:
            # A notification (notifications/initialized, cancelled…) or a response:
            # accepted, nothing to say.
            await respond(send, 202, b"", "text/plain")
            return 202
        answer = await self._answer(scope, message, seen)
        await respond_json(send, 200, answer)
        return 200

    async def _answer(
        self, scope: Scope, message: dict[str, Any], seen: dict[str, Any]
    ) -> dict[str, Any]:
        request_id = message["id"]
        method = message["method"]
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return _error(request_id, INVALID_PARAMS, "params is an object")
        if method == "initialize":
            asked = params.get("protocolVersion")
            version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            result: dict[str, Any] = {
                "protocolVersion": version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": self.config.name, "version": __version__},
            }
            if self.config.description:
                result["instructions"] = self.config.description
            return _result(request_id, result)
        if method == "ping":
            return _result(request_id, {})
        if method == "tools/list":
            return _result(request_id, {"tools": self.tools})
        if method == "tools/call":
            return await self._call(scope, request_id, params, seen)
        return _error(
            request_id,
            METHOD_NOT_FOUND,
            f"no method {method!r} here; this server serves tools only",
        )

    async def _call(
        self, scope: Scope, request_id: Any, params: dict[str, Any], seen: dict[str, Any]
    ) -> dict[str, Any]:
        name = params.get("name")
        operation = self.operations.get(name) if isinstance(name, str) else None
        if operation is None:
            return _error(request_id, INVALID_PARAMS, f"no tool {name!r}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _result(request_id, _tool_error("arguments is an object"))
        try:
            path, query, body = build_request(operation, arguments)
        except ToolInputRefused as refused:
            return _result(request_id, _tool_error(str(refused)))
        meta = params.get("_meta") or {}
        approval_id = (meta.get(APPROVAL_META) if isinstance(meta, dict) else None) or header(
            scope, "agent-approval"
        )
        url = self.config.origin + path + (f"?{query}" if query else "")
        outcome = self.gate.check(
            GateRequest(
                channel="mcp",
                method=operation.method,
                path=path,
                url=url,
                tool=name,
                input=arguments,
                subject=self.identify(scope),
                action_class=operation.action_class,
            ),
            approval_id=approval_id,
        )
        seen["tool"] = name
        seen["decision"] = outcome.verdict
        if outcome.verdict == "ask" and outcome.approval is not None:
            structured = {
                "error": "approval_required",
                "approval": {"id": outcome.approval.id},
                "reason": outcome.reason,
            }
            return _result(
                request_id,
                _tool_error(
                    f"approval_required: {outcome.reason}. Call the tool again with the same "
                    f'arguments and _meta {{"{APPROVAL_META}": "{outcome.approval.id}"}} once a '
                    "person has granted it.",
                    structured,
                ),
            )
        if outcome.verdict != "allow":
            refusal = {"error": "denied", "reason": outcome.reason}
            return _result(request_id, _tool_error(f"denied: {outcome.reason}", refusal))
        headers = [("accept", "application/json")]
        if body:
            headers.append(("content-type", "application/json"))
        status, _, content = await call_app(
            self.app,
            origin=self.config.origin,
            method=operation.method,
            raw_path=path,
            query=query,
            body=body,
            headers=headers,
        )
        text = content.decode("utf-8", errors="replace")
        result: dict[str, Any] = {
            "content": [{"type": "text", "text": text}],
            "isError": status >= 400,
        }
        return _result(request_id, result)


__all__ = ["APPROVAL_META", "PROTOCOL_VERSIONS", "McpEndpoint", "ToolInputRefused", "build_request"]

# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The site's OpenAPI description, read into operations and MCP tools.

Each operation is classed for the policy: ``GET``, ``HEAD`` and ``OPTIONS``
read, ``DELETE`` deletes, ``POST``, ``PUT`` and ``PATCH`` write. An operation
says otherwise with ``x-agent-action`` (``read``, ``write``, ``send``,
``buy``, ``delete`` or ``execute``): a checkout that ``POST``s is a ``buy``.

An operation under the API prefix is an MCP tool: its name is the
``operationId`` (or one made from the method and path), its input the path
and query parameters and, under ``body``, the JSON request body.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import yaml

from .config import ConfigRefused

ACTION_CLASSES: tuple[str, ...] = ("read", "write", "send", "buy", "delete", "execute")
METHODS: tuple[str, ...] = ("get", "put", "post", "delete", "options", "head", "patch")
_READ_METHODS = {"GET", "HEAD", "OPTIONS"}
_WRITE_METHODS = {"POST", "PUT", "PATCH"}
#: The name an MCP tool may carry: letters, digits, ``_``, ``-`` and ``.``, 1 to 128 of them.
_TOOL_NAME_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")
_TOOL_NAME_MAX = 128


def action_class_of(method: str, operation: dict[str, Any] | None = None) -> str:
    """The class of a call: from the method, unless the operation says ``x-agent-action``."""
    if operation is not None and "x-agent-action" in operation:
        said = operation["x-agent-action"]
        if said not in ACTION_CLASSES:
            raise ConfigRefused(
                f"x-agent-action is one of {', '.join(ACTION_CLASSES)}, not {said!r} "
                f"({method.upper()} {operation.get('operationId', '')})".rstrip(" ()")
            )
        return str(said)
    method = method.upper()
    if method in _READ_METHODS:
        return "read"
    if method == "DELETE":
        return "delete"
    if method in _WRITE_METHODS:
        return "write"
    # A method HTTP does not class (TRACE, CONNECT, a WebDAV verb) is held to the strictest
    # class the policy can name short of buy: nothing unknown is read as a read.
    return "execute"


@dataclass(frozen=True)
class Operation:
    """One operation of the OpenAPI document."""

    operation_id: str
    method: str
    path: str
    summary: str | None
    parameters: tuple[dict[str, Any], ...]
    request_schema: dict[str, Any] | None
    action_class: str
    body_required: bool = False
    description: str | None = field(default=None, compare=False)

    @property
    def tool_name(self) -> str:
        return sanitize_tool_name(self.operation_id)


def load_openapi(source: str | Path | dict[str, Any]) -> dict[str, Any]:
    """An OpenAPI 3 document from a JSON or YAML file, or a mapping given inline."""
    if isinstance(source, dict):
        document = copy.deepcopy(source)
        origin = "the inline openapi document"
    else:
        path = Path(source)
        origin = str(path)
        if not path.is_file():
            raise ConfigRefused(f"{origin}: no OpenAPI file there")
        text = path.read_text(encoding="utf-8")
        try:
            document = json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
        except (json.JSONDecodeError, yaml.YAMLError) as exc:
            raise ConfigRefused(f"{origin}: not JSON or YAML ({exc.__class__.__name__})") from None
    if not isinstance(document, dict) or not str(document.get("openapi", "")).startswith("3"):
        raise ConfigRefused(f"{origin}: not an OpenAPI 3 document (no 'openapi: 3.x')")
    if not isinstance(document.get("paths", {}), dict):
        raise ConfigRefused(f"{origin}: 'paths' is a mapping")
    return document


def _pointer(document: dict[str, Any], ref: str) -> Any:
    if not ref.startswith("#/"):
        raise ConfigRefused(f"only references inside the document are read, not {ref!r}")
    node: Any = document
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            raise ConfigRefused(f"the reference {ref!r} names nothing in the document")
        node = node[part]
    return node


def _resolved(document: dict[str, Any], node: Any, seen: tuple[str, ...] = ()) -> Any:
    """``node`` with its local ``$ref``s replaced; a cycle is left as an open schema."""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            if ref in seen:
                return {}
            return _resolved(document, _pointer(document, ref), (*seen, ref))
        return {key: _resolved(document, value, seen) for key, value in node.items()}
    if isinstance(node, list):
        return [_resolved(document, item, seen) for item in node]
    return node


def base_path(document: dict[str, Any]) -> str:
    """The path of the first server URL (``/v1`` of ``https://api.example/v1``), or ``''``."""
    servers = document.get("servers") or []
    if servers and isinstance(servers[0], dict) and isinstance(servers[0].get("url"), str):
        return urlsplit(servers[0]["url"]).path.rstrip("/")
    return ""


def sanitize_tool_name(name: str) -> str:
    cleaned = _TOOL_NAME_UNSAFE.sub("_", name).strip("_") or "operation"
    return cleaned[:_TOOL_NAME_MAX]


def _generated_id(method: str, path: str) -> str:
    return sanitize_tool_name(
        f"{method.lower()}_{path.strip('/').replace('{', '').replace('}', '')}"
    )


def _json_schema(
    document: dict[str, Any], operation: dict[str, Any]
) -> tuple[dict[str, Any] | None, bool]:
    body = operation.get("requestBody")
    if body is None:
        return None, False
    body = _resolved(document, body)
    content = body.get("content") or {}
    for media, entry in content.items():
        if media.split(";")[0].strip() == "application/json" or media.endswith("+json"):
            return (entry or {}).get("schema") or {}, bool(body.get("required"))
    return None, False


def operations(document: dict[str, Any]) -> list[Operation]:
    """Every operation of the document, its path including the first server's base path."""
    prefix = base_path(document)
    found: list[Operation] = []
    for path, item in (document.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        shared = [_resolved(document, p) for p in item.get("parameters", [])]
        for method in METHODS:
            operation = item.get(method)
            if not isinstance(operation, dict):
                continue
            own = [_resolved(document, p) for p in operation.get("parameters", [])]
            # An operation's own parameter replaces a path-level one of the same name and place.
            merged = {(p.get("name"), p.get("in")): p for p in shared}
            merged.update({(p.get("name"), p.get("in")): p for p in own})
            schema, required = _json_schema(document, operation)
            full_path = prefix + path
            found.append(
                Operation(
                    operation_id=str(
                        operation.get("operationId") or _generated_id(method, full_path)
                    ),
                    method=method.upper(),
                    path=full_path,
                    summary=operation.get("summary"),
                    description=operation.get("description"),
                    parameters=tuple(merged.values()),
                    request_schema=schema,
                    body_required=required,
                    action_class=action_class_of(method, operation),
                )
            )
    return found


def under_prefix(path: str, prefix: str) -> bool:
    """Whether ``path`` is ``prefix`` or below it."""
    if prefix == "/":
        return True
    return path == prefix or path.startswith(prefix + "/")


def plain_path(path: str) -> str:
    """A path as a lenient server could read it: the form the Gate compares to its prefix.

    Percent-escapes decoded until none is left, backslashes read as slashes,
    empty and ``.`` segments dropped, ``..`` resolved, and each segment cut at
    ``;`` and stripped of trailing dots and spaces. A path that differs from its
    plain form can reach another address than it seems to, on some servers.
    """
    for _ in range(4):
        decoded = unquote(path)
        if decoded == path:
            break
        path = decoded
    segments: list[str] = []
    for segment in path.replace("\\", "/").split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            if segments:
                segments.pop()
            continue
        segment = segment.split(";", 1)[0].rstrip(". \t\x00")
        if segment:
            segments.append(segment)
    plain = "/" + "/".join(segments)
    if path.endswith("/") and plain != "/":
        plain += "/"
    return plain


def touches_prefix(path: str, prefix: str) -> bool:
    """Whether a server reading ``path`` leniently (any case or spelling) reaches ``prefix``."""
    if prefix == "/":
        return True
    lowered = prefix.lower()
    return under_prefix(path.lower(), lowered) or under_prefix(plain_path(path).lower(), lowered)


def _template(path: str) -> re.Pattern[str]:
    parts = re.split(r"(\{[^/{}]+\})", path)
    pattern = "".join("[^/]+" if part.startswith("{") else re.escape(part) for part in parts)
    return re.compile(f"^{pattern}$")


class OperationIndex:
    """Finds the operation a request is, by method and path: a literal path before a template."""

    def __init__(self, found: list[Operation]) -> None:
        ranked = sorted(found, key=lambda op: (op.path.count("{"), -len(op.path)))
        self._entries = [(op.method, _template(op.path), op) for op in ranked]

    def match(self, method: str, path: str) -> Operation | None:
        method = method.upper()
        for op_method, pattern, operation in self._entries:
            if op_method == method and pattern.match(path):
                return operation
        return None


def tool_of(operation: Operation) -> dict[str, Any]:
    """The MCP tool definition of an operation."""
    properties: dict[str, Any] = {}
    required: list[str] = []
    for parameter in operation.parameters:
        if parameter.get("in") not in ("path", "query"):
            continue  # header and cookie parameters are not the agent's to set
        name = parameter["name"]
        schema = dict(parameter.get("schema") or {"type": "string"})
        if parameter.get("description") and "description" not in schema:
            schema["description"] = parameter["description"]
        properties[name] = schema
        if parameter.get("in") == "path" or parameter.get("required"):
            required.append(name)
    if operation.request_schema is not None:
        if "body" in properties:
            raise ConfigRefused(
                f"{operation.method} {operation.path}: a parameter named 'body' and a request "
                "body; the tool's input cannot carry both"
            )
        properties["body"] = operation.request_schema
        if operation.body_required:
            required.append("body")
    input_schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        input_schema["required"] = required
    tool: dict[str, Any] = {
        "name": operation.tool_name,
        "description": operation.summary
        or operation.description
        or f"{operation.method} {operation.path}",
        "inputSchema": input_schema,
        "annotations": {
            "readOnlyHint": operation.action_class == "read",
            "destructiveHint": operation.action_class == "delete",
        },
    }
    return tool


def toolset(document: dict[str, Any] | None, api_prefix: str) -> dict[str, Operation]:
    """The operations under ``api_prefix``, by tool name; two operations of one name are refused."""
    if document is None:
        return {}
    tools: dict[str, Operation] = {}
    for operation in operations(document):
        if not under_prefix(operation.path, api_prefix):
            continue
        name = operation.tool_name
        if name in tools:
            raise ConfigRefused(
                f"two operations make the tool {name!r}; give one an operationId of its own"
            )
        tool_of(operation)  # refuses an input it could not carry
        tools[name] = operation
    return tools


__all__ = [
    "ACTION_CLASSES",
    "Operation",
    "OperationIndex",
    "action_class_of",
    "base_path",
    "load_openapi",
    "operations",
    "plain_path",
    "sanitize_tool_name",
    "tool_of",
    "toolset",
    "touches_prefix",
    "under_prefix",
]

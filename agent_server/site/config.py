# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""``agent-server.yaml``: what the Agent Server puts in front of a site.

One file names the site (``name``, ``description``, ``origin``), what is
behind it (``upstream`` in proxy mode, an OpenAPI description), the policy
that decides every call, and which addresses are served (``channels``).

The policy is required: with no policy there is nothing to decide a call by,
and the Agent Server does not start rather than let calls through. Every model
refuses a key it does not know, so a misspelt setting is a refusal, never a
setting that silently does nothing.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

from .actions import RequestAction, checked_actions
from .agents import DEFAULT_CRAWLERS_ALLOW


class ConfigRefused(ValueError):  # noqa: N818 - a refusal, said in a sentence
    """A configuration that cannot be used, said in one sentence."""


#: The request headers a proxy forwards upstream unless the operator says otherwise.
#: Credentials (``authorization``, ``cookie``) are not among them.
DEFAULT_FORWARD_HEADERS: tuple[str, ...] = (
    "accept",
    "accept-language",
    "content-type",
    "user-agent",
)

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


#: A crawler's token, as a robots.txt group names it.
_CRAWLER_TOKEN = re.compile(r"[A-Za-z0-9._-]{1,64}")
#: The most pages whose Markdown is written by hand, and the largest of them, in bytes.
MAX_MARKDOWN_PAGES = 200
MAX_MARKDOWN_PAGE = 512 * 1024


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Channels(_Strict):
    """The addresses the Agent Server serves."""

    web: bool = Field(
        default=True, description="llms.txt, robots.txt and the /.well-known documents."
    )
    api: bool = Field(
        default=True, description="Requests under api_prefix pass the Gate; /openapi.json."
    )
    mcp: bool = Field(
        default=True, description="The MCP endpoint at mcp_path, one tool per API operation."
    )


class Page(_Strict):
    """A page llms.txt links to."""

    title: str = Field(min_length=1)
    url: str = Field(min_length=1, description="Absolute, or a path on the origin.")
    description: str | None = None


class Crawlers(_Strict):
    """The AI user-agent tokens robots.txt names, and whether those denied are refused."""

    allow: list[str] = Field(default_factory=lambda: list(DEFAULT_CRAWLERS_ALLOW))
    deny: list[str] = Field(default_factory=list)
    enforce: bool = Field(
        default=False,
        description=(
            "Answer 403 to a request whose User-Agent names a token under deny, whatever it "
            "asks but robots.txt; off, robots.txt asks and the crawler decides."
        ),
    )

    @field_validator("allow", "deny")
    @classmethod
    def _tokens(cls, value: list[str]) -> list[str]:
        for token in value:
            if not _CRAWLER_TOKEN.fullmatch(token):
                raise ValueError(
                    f"{token!r} is not a User-Agent token: letters, digits, '.', '_' and '-'"
                )
        return value

    @model_validator(mode="after")
    def _not_both(self) -> Crawlers:
        both = sorted(set(self.allow) & set(self.deny))
        if both:
            raise ValueError(f"crawlers names {', '.join(both)} under both allow and deny")
        return self


class Verification(_Strict):
    """Whether an agent is who it says: checked against what its company publishes."""

    enabled: bool = Field(
        default=True,
        description=(
            "Check each request that names an agent: its signature (Web Bot Auth), the "
            "addresses its company publishes, reverse DNS. Runs only when its result is "
            "read: with reporting on, or with refuse_impersonators."
        ),
    )
    refuse_impersonators: bool = Field(
        default=False,
        description=(
            "Answer 403 to a request that names an agent and is proven not to be it, "
            "whatever it asks but robots.txt; off, it is served and reported as one."
        ),
    )
    timeout: float = Field(
        default=2.0,
        gt=0,
        le=10,
        description="The most a request waits on a check, in seconds; past it, it is unchecked.",
    )


def _http_url(value: str, what: str, *, https: bool) -> str:
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"{what} is an http(s) URL with a host, not {value!r}")
    if https and parts.scheme != "https" and parts.hostname not in _LOCAL_HOSTS:
        raise ValueError(f"{what} is the site's public https URL, not {value!r}")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise ValueError(f"{what} carries no query, fragment or credentials: {value!r}")
    return value.rstrip("/")


#: The environment variable the site key is read from unless ``report.key_env`` names another.
DEFAULT_REPORT_KEY_ENV = "DATALAYER_AGENT_SERVER_KEY"


class Report(_Strict):
    """Where the site reports what agents did, and the variable holding its key."""

    url: str = Field(description="The https address events are sent to.")
    key_env: str = Field(
        default=DEFAULT_REPORT_KEY_ENV,
        min_length=1,
        description="The environment variable holding the site key; never the key itself.",
    )
    requests_url: str | None = Field(
        default=None,
        description="The https address the requests agents send (actions) are delivered to.",
    )

    _key: str = PrivateAttr(default="")

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        return _http_url(value, "report.url", https=True)

    @field_validator("requests_url")
    @classmethod
    def _requests_url(cls, value: str | None) -> str | None:
        return None if value is None else _http_url(value, "report.requests_url", https=True)

    @model_validator(mode="after")
    def _read_key(self) -> Report:
        key = os.environ.get(self.key_env, "").strip()
        if not key:
            raise ValueError(
                f"the environment variable {self.key_env} holds no site key; set it, "
                "or remove the report block"
            )
        self._key = key
        return self

    @property
    def key(self) -> str:
        """The site key, read from ``key_env`` when the configuration was loaded."""
        return self._key

    @property
    def host(self) -> str:
        """The host events go to, as shown to a person: never the key."""
        return urlsplit(self.url).netloc


MIB = 1024 * 1024


class Timeouts(_Strict):
    """How long the proxy waits on the upstream, in seconds."""

    connect: float = Field(default=5.0, gt=0, description="To open a connection.")
    read: float = Field(default=60.0, gt=0, description="Between two pieces of the answer.")
    write: float = Field(default=60.0, gt=0, description="Between two pieces of the request.")
    total: float = Field(
        default=300.0, gt=0, description="For a whole request, from sending it to its last byte."
    )


class Proxy(_Strict):
    """How the proxy talks to the upstream, and what it lets through."""

    trusted_proxies: list[str] = Field(
        default_factory=list,
        description=(
            "The networks (CIDR) of the proxies in front of this one, whose X-Forwarded-* "
            "headers are kept; none by default, so a client cannot say who it is."
        ),
    )
    max_body: int = Field(
        default=25 * MIB, gt=0, description="The largest request body forwarded, in bytes."
    )
    timeouts: Timeouts = Field(default_factory=Timeouts)
    max_connections: int = Field(
        default=100, gt=0, description="Connections to the upstream open at once."
    )

    @field_validator("trusted_proxies")
    @classmethod
    def _networks(cls, value: list[str]) -> list[str]:
        import ipaddress

        for network in value:
            try:
                ipaddress.ip_network(network, strict=False)
            except ValueError:
                raise ValueError(f"{network!r} is not a network (CIDR) or an address") from None
        return value


class GateLimits(_Strict):
    """How much of the gated requests' bodies is held in memory."""

    max_body: int = Field(
        default=10 * MIB, gt=0, description="The largest body of one gated request, in bytes."
    )
    max_buffered: int = Field(
        default=64 * MIB,
        gt=0,
        description="All gated bodies held at once; past it a request is answered 503.",
    )


#: The largest page, in bytes of HTML, converted to Markdown for an agent.
DEFAULT_MARKDOWN_MAX_HTML = 2 * 1024 * 1024


class EnrichmentPaths(_Strict):
    """The pages enriched: globs over the path (``*`` is any run of characters)."""

    include: list[str] = Field(default_factory=lambda: ["/*"])
    exclude: list[str] = Field(default_factory=list)

    @field_validator("include", "exclude")
    @classmethod
    def _globs(cls, value: list[str]) -> list[str]:
        for pattern in value:
            if not pattern.startswith("/"):
                raise ValueError(f"a path pattern starts with '/', not {pattern!r}")
        return value


class Enrichment(_Strict):
    """Agent enrichment: an agent's embed tag added to the pages served; off unless enabled.

    The tag is given whole (``html``, as its vendor writes it), or as its parts
    (``script`` and ``element``, with ``agent`` and ``attributes``), from which
    it is written here with every attribute escaped.
    """

    enabled: bool = False
    html: str | None = Field(
        default=None, description="The tag, as given: a script and an element."
    )
    script: str | None = Field(default=None, description="The address of the tag's script (https).")
    element: str | None = Field(
        default=None, description="The custom element the script defines, as datalayer-agent."
    )
    agent: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description=(
            "The agent the tag shows: said by site check and the console; with element, "
            "written as its agent attribute."
        ),
    )
    attributes: dict[str, str] = Field(
        default_factory=dict, description="The element's other attributes."
    )
    paths: EnrichmentPaths = Field(default_factory=EnrichmentPaths)
    position: Literal["body-end"] = Field(
        default="body-end", description="Where the tag goes: before the page's last </body>."
    )
    agents: bool = Field(
        default=False,
        description="Enrich the pages agents fetch too; by default only people's browsers.",
    )
    csp: Literal["skip", "report"] = Field(
        default="skip",
        description=(
            "A page whose Content-Security-Policy stops the tag: skip leaves it as it is, "
            "report adds the tag anyway; both say the directive to add in the log, once."
        ),
    )
    max_html: int = Field(
        default=DEFAULT_MARKDOWN_MAX_HTML,
        gt=0,
        description="The largest page, in bytes, held to be enriched; a larger one is untouched.",
    )

    _tag: Any = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _read_tag(self) -> Enrichment:
        from .enrich import build_tag, read_tag

        parts = self.script is not None or self.element is not None or bool(self.attributes)
        if self.html is not None and parts:
            raise ValueError("give the tag as html, or as script and element, not both")
        if self.html is not None:
            self._tag = read_tag(self.html)
        elif parts:
            if self.script is None or self.element is None:
                raise ValueError("a tag given by its parts needs both script and element")
            if self.agent is not None and "agent" in self.attributes:
                raise ValueError("the agent is given once: as agent, or among attributes")
            named = {"agent": self.agent} if self.agent is not None else {}
            self._tag = build_tag(self.script, self.element, {**named, **self.attributes})
        elif self.enabled:
            raise ValueError("enrichment is enabled with no tag: give html, or script and element")
        return self

    @property
    def tag(self) -> Any:
        """The tag to add (``enrich.Tag``), or ``None`` when none is given."""
        return self._tag


def _prefix(value: str, what: str) -> str:
    if not value.startswith("/") or value.startswith("//"):
        raise ValueError(f"{what} is a path starting with a single '/', not {value!r}")
    return value.rstrip("/") or "/"


class AgentServerConfig(_Strict):
    """The site an Agent Server stands in front of."""

    name: str = Field(min_length=1)
    description: str = ""
    origin: str = Field(description="The site's public https URL, as agents reach it.")
    upstream: str | None = Field(
        default=None, description="The site the proxy forwards to; proxy mode only."
    )
    openapi: str | dict[str, Any] | None = Field(
        default=None,
        description="An OpenAPI 3 document: a JSON or YAML file, or the document inline.",
    )
    policy: str = Field(
        min_length=1, description="The agent-shield policy file that decides every call."
    )
    channels: Channels = Field(default_factory=Channels)
    api_prefix: str = "/api"
    mcp_path: str = "/mcp"
    pages: list[Page] = Field(default_factory=list)
    crawlers: Crawlers = Field(default_factory=Crawlers)
    verification: Verification = Field(default_factory=Verification)
    sitemap: str | None = Field(default=None, description="The sitemap URL robots.txt names.")
    forward_headers: list[str] = Field(default_factory=lambda: list(DEFAULT_FORWARD_HEADERS))
    activity_log: str | None = Field(
        default=None, description="A JSONL file every decision is appended to."
    )
    markdown: bool = Field(
        default=True,
        description="Answer a request for Markdown with the page converted from its HTML.",
    )
    markdown_max_html: int = Field(
        default=DEFAULT_MARKDOWN_MAX_HTML,
        gt=0,
        description="The largest page, in bytes of HTML, converted; a larger one is sent as HTML.",
    )
    markdown_pages: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Pages whose Markdown you wrote: the page's path, then the Markdown file sent to an "
            "agent that asks for that page, in place of the conversion."
        ),
    )
    proxy: Proxy = Field(default_factory=Proxy)
    gate: GateLimits = Field(default_factory=GateLimits)
    report: Report | None = Field(
        default=None, description="Send what agents did to a reporting address; off when absent."
    )

    enrichment: Enrichment = Field(
        default_factory=Enrichment,
        description="Agent enrichment: an agent's tag added to the pages served; off unless on.",
    )
    actions: list[RequestAction] = Field(
        default_factory=list,
        description=(
            "Request actions: forms an agent fills for the person it helps, each an MCP tool, "
            "delivered to report.requests_url."
        ),
    )

    _policies: list[Any] = PrivateAttr(default_factory=list)
    _openapi_document: dict[str, Any] | None = PrivateAttr(default=None)
    _written: dict[str, bytes] = PrivateAttr(default_factory=dict)

    @field_validator("origin")
    @classmethod
    def _origin(cls, value: str) -> str:
        return _http_url(value, "origin", https=True)

    @field_validator("upstream")
    @classmethod
    def _upstream(cls, value: str | None) -> str | None:
        return None if value is None else _http_url(value, "upstream", https=False)

    @field_validator("api_prefix")
    @classmethod
    def _api_prefix(cls, value: str) -> str:
        return _prefix(value, "api_prefix")

    @field_validator("mcp_path")
    @classmethod
    def _mcp_path(cls, value: str) -> str:
        return _prefix(value, "mcp_path")

    @field_validator("sitemap")
    @classmethod
    def _sitemap(cls, value: str | None) -> str | None:
        return None if value is None else _http_url(value, "sitemap", https=False)

    @field_validator("forward_headers")
    @classmethod
    def _forward_headers(cls, value: list[str]) -> list[str]:
        return [header.strip().lower() for header in value if header.strip()]

    @field_validator("actions")
    @classmethod
    def _actions(cls, value: list[RequestAction]) -> list[RequestAction]:
        return checked_actions(value)

    @model_validator(mode="after")
    def _actions_are_delivered(self) -> AgentServerConfig:
        if self.actions and (self.report is None or not self.report.requests_url):
            raise ValueError(
                "actions: a request is delivered to the address report.requests_url names; "
                "add it, or remove the actions"
            )
        return self

    @field_validator("markdown_pages")
    @classmethod
    def _markdown_pages(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > MAX_MARKDOWN_PAGES:
            raise ValueError(f"at most {MAX_MARKDOWN_PAGES} pages have their Markdown written")
        for path in value:
            if not path.startswith("/") or path.startswith("//") or "?" in path or "#" in path:
                raise ValueError(
                    f"a page is named by its path, starting with '/', without a query: {path!r}"
                )
        return value

    @model_validator(mode="after")
    def _read_written_markdown(self) -> AgentServerConfig:
        written: dict[str, bytes] = {}
        for path, name in self.markdown_pages.items():
            file = Path(name)
            if not file.is_file():
                raise ValueError(f"markdown_pages: no Markdown file at {name} for {path}")
            if file.stat().st_size > MAX_MARKDOWN_PAGE:
                raise ValueError(
                    f"markdown_pages: {name} is larger than {MAX_MARKDOWN_PAGE // 1024} KB"
                )
            try:
                text = file.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                raise ValueError(f"markdown_pages: {name} is not UTF-8 text") from None
            written[path] = text.encode("utf-8")
        self._written = written
        return self

    @model_validator(mode="after")
    def _read_policy_and_openapi(self) -> AgentServerConfig:
        # Imported here: openapi.py imports this module's ConfigRefused.
        from agent_shield.policy import PolicyRefused, load_policies

        from .openapi import load_openapi, toolset

        try:
            self._policies = [loaded.policy for loaded in load_policies(Path(self.policy))]
        except PolicyRefused as refused:
            raise ValueError(f"policy: {refused}") from None
        if self.openapi is not None:
            document = load_openapi(self.openapi)
            # An invalid x-agent-action, or two operations making one tool, is refused now,
            # not at the first call.
            toolset(document, self.api_prefix)
            self._openapi_document = document
        if self.api_prefix == "/" and self.channels.api:
            raise ValueError(
                "api_prefix '/' would gate every page of the site; name the API's own prefix"
            )
        return self

    @property
    def policies(self) -> list[Any]:
        """The agent-shield policy documents read from ``policy``, strictest scope first."""
        return list(self._policies)

    def written_markdown(self, path: str) -> bytes | None:
        """The Markdown written for the page at ``path`` (``markdown_pages``), or ``None``.

        ``/docs`` and ``/docs/`` name one page.
        """
        found = self._written.get(path)
        if found is None and path != "/":
            found = self._written.get(path[:-1] if path.endswith("/") else path + "/")
        return found

    @property
    def openapi_document(self) -> dict[str, Any] | None:
        """The OpenAPI document read from ``openapi``, or ``None``."""
        return self._openapi_document


def _resolve(value: Any, base: Path) -> Any:
    if isinstance(value, str) and value and not Path(value).is_absolute():
        return str((base / value).resolve())
    return value


def load_config(path: str | Path) -> AgentServerConfig:
    """Read ``agent-server.yaml``; relative file paths in it are read from the file's folder."""
    path = Path(path)
    if not path.is_file():
        raise ConfigRefused(f"{path}: no Agent Server configuration file there")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigRefused(f"{path}: not YAML ({exc.__class__.__name__})") from None
    if not isinstance(data, dict):
        raise ConfigRefused(
            f"{path}: a configuration is a mapping with a name, an origin and a policy"
        )
    base = path.resolve().parent
    for key in ("policy", "activity_log"):
        if key in data:
            data[key] = _resolve(data[key], base)
    if isinstance(data.get("openapi"), str):
        data["openapi"] = _resolve(data["openapi"], base)
    if isinstance(data.get("markdown_pages"), dict):
        data["markdown_pages"] = {
            page: _resolve(file, base) for page, file in data["markdown_pages"].items()
        }
    try:
        return AgentServerConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigRefused(f"{path}: {refusal_sentence(exc)}") from None


def refusal_sentence(exc: ValidationError) -> str:
    """The first error of a validation, as ``where: what``."""
    first = exc.errors()[0]
    where = ".".join(str(part) for part in first["loc"]) or "the configuration"
    message = first["msg"].removeprefix("Value error, ")
    return f"{where}: {message}"


__all__ = [
    "DEFAULT_CRAWLERS_ALLOW",
    "DEFAULT_FORWARD_HEADERS",
    "DEFAULT_MARKDOWN_MAX_HTML",
    "DEFAULT_REPORT_KEY_ENV",
    "MAX_MARKDOWN_PAGE",
    "MAX_MARKDOWN_PAGES",
    "AgentServerConfig",
    "Channels",
    "ConfigRefused",
    "Crawlers",
    "Enrichment",
    "EnrichmentPaths",
    "GateLimits",
    "Page",
    "Proxy",
    "Report",
    "Timeouts",
    "load_config",
    "refusal_sentence",
]

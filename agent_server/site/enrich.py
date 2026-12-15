# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Agent enrichment: the pages the Agent Server serves, with an agent's embed tag added.

With an ``enrichment`` block switched on, the proxy (and the ASGI middleware,
for the HTML the wrapped app answers) adds the configured tag once, before the
last ``</body>`` of a page. The tag is a value of the configuration: the HTML
its vendor gives (``html``), or a script address and an element built here with
their attributes escaped (``script``, ``element``, ``attributes``). Nothing of a
request is ever written into it.

What is enriched is narrow on purpose. A page is left exactly as the site
answered it unless all of this holds:

- the request is a ``GET`` without a ``Range``, for a path the ``paths`` globs
  name, that is none of the Agent Server's own addresses;
- it comes from a person's browser: not from an agent (a ``User-Agent`` naming
  an agent family, ``agents.agent_family``) and not asking for Markdown
  (``agents.wants_markdown``), unless ``agents`` is on;
- the answer is a ``200`` ``text/html``, not compressed (the request goes on
  with ``Accept-Encoding: identity``, so a site that honours it answers
  plainly; one that compresses anyway is passed on untouched), without
  ``Cache-Control: no-transform``, no larger than ``max_html``, in a charset
  that reads it back to the same bytes;
- it has a ``</body>``, holds neither the marker nor the tag already;
- its ``Content-Security-Policy`` (header or ``<meta>``) lets the tag's script
  load. The policy is never rewritten: with ``csp: skip`` the page is not
  enriched, with ``csp: report`` it is, and either way one line of the log names
  the directive to add.

An enriched answer has its ``Content-Length`` set again, loses the validators
of the bytes it no longer is (``ETag``, ``Content-MD5``, the digests,
``Accept-Ranges``), and says ``Vary: Accept, User-Agent`` when agents are not
enriched, since they are answered another page.
"""

from __future__ import annotations

import codecs
import fnmatch
import html as html_lib
import logging
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import TYPE_CHECKING
from urllib.parse import unquote, urljoin, urlsplit

from ._asgi import ASGIApp, Message, Receive, Scope, Send, header
from .agents import agent_family, wants_markdown

if TYPE_CHECKING:
    from .config import AgentServerConfig

logger = logging.getLogger("agent_server.enrichment")

#: Written before the tag: a page that holds it is never enriched again.
MARKER = "<!--agent-server:enrichment-->"
#: The largest tag a configuration gives, in characters.
MAX_TAG = 16 * 1024

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_ELEMENT = re.compile(r"^[a-z][a-z0-9._]*-[a-z0-9._-]*$")
_ATTRIBUTE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.:-]*$")
#: Elements that are a document's own, never part of a tag.
_DOCUMENT_TAGS = frozenset({"html", "head", "body", "base", "meta", "title"})
_CODE_SCHEMES = ("javascript:", "vbscript:")
_BODY_END = re.compile(r"</body\s*>", re.IGNORECASE)
_META = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_META_CHARSET = re.compile(
    rb"<meta\b[^>]*?charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:-]+)", re.IGNORECASE
)
#: The headers of the bytes the site answered, which an enriched page no longer is.
_OF_THE_ORIGINAL = frozenset(
    {
        b"content-length",
        b"etag",
        b"content-md5",
        b"digest",
        b"content-digest",
        b"repr-digest",
        b"accept-ranges",
        b"transfer-encoding",
    }
)


def _compact(value: str) -> str:
    """A value as a browser reads its scheme: without spaces and control characters."""
    return re.sub(r"[\x00-\x20]+", "", value).lower()


def script_problem(value: str) -> str | None:
    """Why an address cannot be the tag's script, in a sentence, or ``None``."""
    if _compact(value).startswith((*_CODE_SCHEMES, "data:")):
        return f"the script is an address, never code: {value!r}"
    if value.startswith("/") and not value.startswith("//"):
        return None  # a file of the site itself
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return f"the script is an https address, or a path of the site starting with '/': {value!r}"
    if parts.scheme != "https" and parts.hostname not in _LOCAL_HOSTS:
        return f"the script is loaded over https (plain http on localhost only): {value!r}"
    if parts.username or parts.password:
        return f"the script's address carries no credentials: {value!r}"
    return None


@dataclass(frozen=True)
class Tag:
    """The HTML added to a page, and what a Content-Security-Policy must let through for it."""

    html: str
    #: The addresses of its scripts, as written.
    scripts: tuple[str, ...]
    #: Whether it holds code written in the page (a ``<script>`` without ``src``).
    inline: bool
    #: Its custom elements (``datalayer-agent``): a page holding one already has the tag.
    elements: tuple[str, ...]


class _TagReader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scripts: list[str] = []
        self.elements: list[str] = []
        self.inline = False
        self.seen = 0
        self.problem: str | None = None

    def _refuse(self, sentence: str) -> None:
        if self.problem is None:
            self.problem = sentence

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        self.seen += 1
        if tag in _DOCUMENT_TAGS:
            self._refuse(f"<{tag}> is the page's own: the tag is a script and an element")
        values = {name.lower(): value or "" for name, value in attrs}
        for name, value in values.items():
            if name.startswith("on"):
                self._refuse(f"{name} is code in an attribute: put the code in the script")
            if _compact(value).startswith(_CODE_SCHEMES):
                self._refuse(f"{name} holds code, not an address: {value!r}")
        if tag == "script":
            if values.get("src"):
                problem = script_problem(values["src"])
                if problem:
                    self._refuse(problem)
                self.scripts.append(values["src"])
            else:
                self.inline = True
        elif "-" in tag and tag not in self.elements:
            self.elements.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in _DOCUMENT_TAGS:
            self._refuse(f"</{tag.lower()}> is the page's own: the tag is a script and an element")


def read_tag(html: str) -> Tag:
    """The tag a configuration gives as HTML, checked; ``ValueError`` in a sentence otherwise."""
    text = html.strip()
    if not text:
        raise ValueError("html is the tag to add: a script and an element")
    if len(text) > MAX_TAG:
        raise ValueError(f"html is at most {MAX_TAG} characters")
    if MARKER in text or "<!--" in text:
        raise ValueError("html holds no comment: the Agent Server writes its own marker")
    reader = _TagReader()
    reader.feed(text)
    reader.close()
    if reader.problem:
        raise ValueError(reader.problem)
    if not reader.seen:
        raise ValueError("html holds no element: the tag is a script and an element")
    return Tag(text, tuple(reader.scripts), reader.inline, tuple(reader.elements))


def build_tag(script: str, element: str, attributes: dict[str, str]) -> Tag:
    """The tag made of a script's address and an element, every attribute escaped."""
    problem = script_problem(script)
    if problem:
        raise ValueError(problem)
    if not _ELEMENT.match(element):
        raise ValueError(
            f"element is a custom element's name, lower-case with a hyphen: {element!r}"
        )
    written = []
    for name, value in attributes.items():
        if not _ATTRIBUTE.match(name):
            raise ValueError(f"{name!r} is not an attribute's name")
        if name.lower().startswith("on"):
            raise ValueError(f"{name} is code in an attribute: put the code in the script")
        if _compact(value).startswith(_CODE_SCHEMES):
            raise ValueError(f"{name} holds code, not a value: {value!r}")
        written.append(f' {name}="{html_lib.escape(value, quote=True)}"')
    text = (
        f'<script src="{html_lib.escape(script, quote=True)}" async></script>\n'
        f"<{element}{''.join(written)}></{element}>"
    )
    if len(text) > MAX_TAG:
        raise ValueError(f"the tag is at most {MAX_TAG} characters")
    return Tag(text, (script,), False, (element,))


# -- Content-Security-Policy -------------------------------------------------


@dataclass(frozen=True)
class CspRefusal:
    """The directive of a page's policy that stops the tag, and what to add to it."""

    directive: str
    add: str

    def sentence(self) -> str:
        return f"add {self.add} to {self.directive}"


def _policies(values: list[str]) -> list[dict[str, list[str]]]:
    policies = []
    for value in values:
        for policy in value.split(","):
            directives: dict[str, list[str]] = {}
            for part in policy.split(";"):
                tokens = part.split()
                if tokens:
                    directives.setdefault(tokens[0].lower(), tokens[1:])
            if directives:
                policies.append(directives)
    return policies


def _default_port(scheme: str) -> int:
    return 443 if scheme in ("https", "wss") else 80


def _host_source_allows(source: str, url: str, page_scheme: str) -> bool:  # noqa: C901
    """Whether a host source (``[scheme://]host[:port][/path]``) names ``url``."""
    target = urlsplit(url)
    scheme, _, rest = source.partition("://") if "://" in source else ("", "", source)
    location, slash, path = rest.partition("/")
    host, _, port = (
        location.rpartition(":") if re.search(r":(\d+|\*)$", location) else (location, "", "")
    )
    host = host.lower()
    name = (target.hostname or "").lower()
    if scheme:
        if scheme.lower() != target.scheme and not (
            scheme.lower() == "http" and target.scheme == "https"
        ):
            return False
    elif target.scheme not in (page_scheme, "https"):
        return False
    if host.startswith("*."):
        if not name.endswith(host[1:]):
            return False
    elif host != "*" and host != name:
        return False
    actual = target.port or _default_port(target.scheme)
    if port == "*":
        pass
    elif port:
        if int(port) != actual:
            return False
    elif actual != _default_port(target.scheme):
        return False
    if slash and path:
        wanted = "/" + unquote(path)
        got = unquote(target.path or "/")
        return got.startswith(wanted) if wanted.endswith("/") else got == wanted
    return True


def _allows(sources: list[str], url: str, origin: str) -> bool:  # noqa: C901
    """Whether a source list lets a script at ``url`` load in a page of ``origin``."""
    lowered = [source.lower() for source in sources]
    if "'strict-dynamic'" in lowered:
        return False  # only a nonce or a hash then counts, and the tag carries neither
    target, page = urlsplit(url), urlsplit(origin)
    for source, low in zip(sources, lowered, strict=True):
        if low == "'none'":
            continue
        if low == "*":
            if target.scheme in ("http", "https"):
                return True
        elif low == "'self'":
            same = (
                target.scheme,
                target.hostname,
                target.port or _default_port(target.scheme),
            ) == (
                page.scheme,
                page.hostname,
                page.port or _default_port(page.scheme),
            )
            if same:
                return True
        elif low.startswith("'"):
            continue  # a nonce, a hash, or a keyword that is not about addresses
        elif low.endswith(":") and "/" not in low:
            if low[:-1] == target.scheme or (low == "http:" and target.scheme == "https"):
                return True
        elif _host_source_allows(source, url, page.scheme):
            return True
    return False


def _script_origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def csp_refusal(values: list[str], tag: Tag, origin: str) -> CspRefusal | None:
    """What in the page's policies (each header's or ``<meta>``'s value) stops the tag, or ``None``.

    Every policy must let it through. The scripts are checked against
    ``script-src-elem``, else ``script-src``, else ``default-src``; code written
    in the tag needs ``'unsafe-inline'`` there, with no nonce and no hash (which
    switch it off). A policy that lets scripts through by nonce or hash alone is
    one the tag does not pass: it carries neither.
    """
    for policy in _policies(values):
        if "sandbox" in policy and "allow-scripts" not in [s.lower() for s in policy["sandbox"]]:
            return CspRefusal("sandbox", "allow-scripts")
        directive = next(
            (name for name in ("script-src-elem", "script-src", "default-src") if name in policy),
            None,
        )
        if directive is None:
            continue
        sources = policy[directive]
        for script in tag.scripts:
            absolute = urljoin(origin + "/", script)
            if not _allows(sources, absolute, origin):
                return CspRefusal(directive, _script_origin(absolute))
        if tag.inline:
            lowered = [source.lower() for source in sources]
            guarded = any(
                low.startswith(("'nonce-", "'sha256-", "'sha384-", "'sha512-"))
                or low == "'strict-dynamic'"
                for low in lowered
            )
            if "'unsafe-inline'" not in lowered or guarded:
                return CspRefusal(directive, "'unsafe-inline' (without a nonce or a hash)")
    return None


class _MetaReader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.policies: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name.lower(): value or "" for name, value in attrs}
        if values.get("http-equiv", "").strip().lower() == "content-security-policy":
            self.policies.append(values.get("content", ""))

    handle_startendtag = handle_starttag


def meta_policies(text: str) -> list[str]:
    """The policies a page states in ``<meta http-equiv="Content-Security-Policy">``."""
    reader = _MetaReader()
    for found in _META.finditer(text):
        if "content-security-policy" in found.group(0).lower():
            reader.feed(found.group(0))
    return reader.policies


# -- the page ----------------------------------------------------------------


def _values(headers: list[tuple[bytes, bytes]], name: bytes) -> list[str]:
    return [value.decode("latin-1") for key, value in headers if key.lower() == name]


def _first(headers: list[tuple[bytes, bytes]], name: bytes) -> str:
    found = _values(headers, name)
    return found[0] if found else ""


def charset_of(content_type: str, body: bytes) -> str:
    """The page's charset: the header's, else its mark's, else its ``<meta>``'s, else UTF-8."""
    for parameter in content_type.split(";")[1:]:
        name, _, value = parameter.partition("=")
        if name.strip().lower() == "charset" and value.strip():
            return value.strip().strip("\"'")
    if body.startswith(codecs.BOM_UTF8):
        return "utf-8"
    if body.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    found = _META_CHARSET.search(body[:2048])
    if found:
        return found.group(1).decode("ascii", "replace")
    return "utf-8"


def _with_vary(
    headers: list[tuple[bytes, bytes]], names: tuple[str, ...]
) -> list[tuple[bytes, bytes]]:
    said: set[str] = set()
    for value in _values(headers, b"vary"):
        said |= {part.strip().lower() for part in value.split(",")}
    if "*" in said:
        return headers
    missing = [name for name in names if name.lower() not in said]
    if not missing:
        return headers
    return [*headers, (b"vary", ", ".join(missing).encode("latin-1"))]


class Enricher:
    """Adds the configuration's tag to the pages a site answers; see the module's words."""

    def __init__(self, config: AgentServerConfig) -> None:
        enrichment = config.enrichment
        self.origin = config.origin
        self.tag: Tag = enrichment.tag
        self.include = list(enrichment.paths.include)
        self.exclude = list(enrichment.paths.exclude)
        self.agents = enrichment.agents
        self.csp = enrichment.csp
        self.max_html = enrichment.max_html
        self.inserted = MARKER + self.tag.html + "\n"
        from .discovery import served_documents

        self._own = set(served_documents(config))
        self._mcp = config.mcp_path if config.channels.mcp else None
        self._api = config.api_prefix if config.channels.api else None
        self._present = [
            re.compile(rf"<{re.escape(element)}[\s>/]", re.IGNORECASE)
            for element in self.tag.elements
        ]
        self._said: set[str] = set()

    # -- which requests -----------------------------------------------------

    def names(self, path: str) -> bool:
        """Whether ``paths`` names a path, and it is none of the Agent Server's own."""
        if path in self._own or path == self._mcp:
            return False
        if self._api and (path == self._api or path.startswith(self._api + "/")):
            return False
        if not any(fnmatch.fnmatchcase(path, pattern) for pattern in self.include):
            return False
        return not any(fnmatch.fnmatchcase(path, pattern) for pattern in self.exclude)

    @staticmethod
    def from_agent(scope: Scope) -> bool:
        """An agent's request: its ``User-Agent`` names a family, or it asks for Markdown."""
        return agent_family(header(scope, "user-agent")) is not None or wants_markdown(
            header(scope, "accept")
        )

    async def __call__(self, app: ASGIApp, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["method"].upper() != "GET"
            or header(scope, "range") is not None
            or not self.names(scope["path"])
        ):
            await app(scope, receive, send)
            return
        enrich = self.agents or not self.from_agent(scope)
        inner = scope
        if enrich:
            # Asked uncompressed: a compressed page cannot be read, and is never guessed at.
            inner = dict(scope)
            inner["headers"] = [
                (key, value)
                for key, value in scope.get("headers") or []
                if key.lower() != b"accept-encoding"
            ] + [(b"accept-encoding", b"identity")]
        await app(inner, receive, _Answer(self, send, scope["path"], enrich))

    # -- which answers ------------------------------------------------------

    def _say(self, key: str, sentence: str) -> None:
        """One line of the log for each thing worth saying, once."""
        if key in self._said or len(self._said) >= 200:
            return
        self._said.add(key)
        logger.warning("enrichment: %s", sentence)

    @staticmethod
    def is_page(status: int, headers: list[tuple[bytes, bytes]]) -> bool:
        content_type = _first(headers, b"content-type")
        return status == 200 and content_type.split(";", 1)[0].strip().lower() == "text/html"

    def holds(self, headers: list[tuple[bytes, bytes]], path: str) -> bool:
        """Whether a ``200`` HTML answer is one to read: plain, whole, not too large."""
        encoding = _first(headers, b"content-encoding").strip().lower()
        if encoding not in ("", "identity"):
            self._say(
                f"encoding:{encoding}",
                f"{path} is answered compressed ({encoding}) though asked plain; pages "
                "answered so are not enriched",
            )
            return False
        if _first(headers, b"content-range"):
            return False
        cache_control = ",".join(_values(headers, b"cache-control")).lower()
        if "no-transform" in cache_control:
            self._say(
                "no-transform",
                f"{path} says Cache-Control: no-transform; pages that say so are not enriched",
            )
            return False
        declared = _first(headers, b"content-length")
        if declared.isdigit() and int(declared) > self.max_html:
            self._too_large(path)
            return False
        return True

    def _too_large(self, path: str) -> None:
        self._say(
            "too-large",
            f"{path} is larger than enrichment.max_html ({self.max_html} bytes); pages that "
            "large are not enriched",
        )

    def enriched(self, body: bytes, headers: list[tuple[bytes, bytes]], path: str) -> bytes | None:
        """The page with the tag before its last ``</body>``, or ``None`` to leave it as it is."""
        charset = charset_of(_first(headers, b"content-type"), body)
        try:
            codec = codecs.lookup(charset).name
            text = body.decode(codec)
            if text.encode(codec) != body:
                raise UnicodeError
        except (LookupError, UnicodeError):
            self._say(
                f"charset:{charset.lower()}",
                f"{path} does not read as {charset}; pages that do not read are not enriched",
            )
            return None
        if MARKER in text:
            return None
        if any(script in text for script in self.tag.scripts) or any(
            pattern.search(text) for pattern in self._present
        ):
            return None
        ends = list(_BODY_END.finditer(text))
        if not ends:
            return None
        policies = _values(headers, b"content-security-policy") + meta_policies(text)
        refusal = csp_refusal(policies, self.tag, self.origin)
        if refusal is not None:
            added = self.csp == "report"
            self._say(
                f"csp:{refusal.directive}:{refusal.add}",
                f"{path} is {'enriched, but' if added else 'not enriched:'} its "
                f"Content-Security-Policy stops the tag ({refusal.directive}); "
                f"{refusal.sentence()} in the site's policy",
            )
            if not added:
                return None
        at = ends[-1].start()
        return (text[:at] + self.inserted + text[at:]).encode(codec, "xmlcharrefreplace")

    def vary(self, headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
        """An agent is answered another page than a person: said to the caches in between."""
        return headers if self.agents else _with_vary(headers, ("Accept", "User-Agent"))


class _Answer:
    """A ``send`` that holds a page to enrich it, and passes on everything else as it comes."""

    def __init__(self, enricher: Enricher, send: Send, path: str, enrich: bool) -> None:
        self._enricher = enricher
        self._send = send
        self._path = path
        self._enrich = enrich
        self._mode = "waiting"  # then "holding" or "passing"
        self._start: Message = {}
        self._headers: list[tuple[bytes, bytes]] = []
        self._chunks: list[bytes] = []
        self._size = 0

    async def __call__(self, message: Message) -> None:
        kind = message["type"]
        if kind == "http.response.start":
            self._start = message
            self._headers = list(message.get("headers") or [])
            if not self._enricher.is_page(int(message["status"]), self._headers):
                self._mode = "passing"
                await self._send(message)
            elif self._enrich and self._enricher.holds(self._headers, self._path):
                self._mode = "holding"
            else:
                await self._pass_start()
        elif kind == "http.response.body" and self._mode == "holding":
            await self._hold(message)
        elif self._mode == "passing":
            await self._send(message)

    async def _pass_start(self) -> None:
        self._mode = "passing"
        await self._send({**self._start, "headers": self._enricher.vary(self._headers)})

    async def _hold(self, message: Message) -> None:
        body = message.get("body", b"")
        more = bool(message.get("more_body", False))
        self._chunks.append(body)
        self._size += len(body)
        if self._size > self._enricher.max_html:
            # Too large to read: what was held, then the rest as it comes, untouched.
            self._enricher._too_large(self._path)
            held, self._chunks = b"".join(self._chunks), []
            await self._pass_start()
            await self._send({"type": "http.response.body", "body": held, "more_body": more})
            return
        if more:
            return
        page = b"".join(self._chunks)
        self._chunks = []
        enriched = self._enricher.enriched(page, self._headers, self._path)
        if enriched is None:
            await self._pass_start()
            await self._send({"type": "http.response.body", "body": page, "more_body": False})
            return
        headers = [(k, v) for k, v in self._headers if k.lower() not in _OF_THE_ORIGINAL]
        headers.append((b"content-length", str(len(enriched)).encode()))
        self._mode = "passing"
        await self._send({**self._start, "headers": self._enricher.vary(headers)})
        await self._send({"type": "http.response.body", "body": enriched, "more_body": False})


__all__ = [
    "MARKER",
    "MAX_TAG",
    "CspRefusal",
    "Enricher",
    "Tag",
    "build_tag",
    "charset_of",
    "csp_refusal",
    "meta_policies",
    "read_tag",
    "script_problem",
]

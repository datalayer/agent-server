# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Whether a request comes from the agent it says it is.

A ``User-Agent`` is what a caller says. Three proofs are checked here, each
against what the agent's company itself publishes:

- ``signature``: Web Bot Auth, an HTTP Message Signature (RFC 9421, tag
  ``web-bot-auth``) made with a key of the directory the signer publishes at
  ``/.well-known/http-message-signatures-directory``. Ed25519 only;
- ``address``: the request comes from an address in the ranges the company
  publishes for that agent, as a JSON file;
- ``dns``: forward-confirmed reverse DNS: the address has a name under the
  company's documented domain, and that name has that address.

The outcome is one of three:

- ``verified``: a proof holds;
- ``impersonator``: the request names an agent, and a proof that could be
  checked says it is not that agent's (a signature that does not verify
  under the signer's keys, an address outside ranges the company says are
  all of its agent's);
- ``unchecked``: nothing is published to check against, or the check could
  not be made (the file did not load, the name did not resolve in time, the
  caller's address is not known). Never a guess: a check that fails to run
  calls nobody an impersonator.

**What is fetched, and from where.** Only the addresses of ``RANGES`` and
``SIGNERS`` below, over https, at hosts of that list alone
(``ALLOWED_HOSTS``). Nothing of a request chooses an address: a
``Signature-Agent`` header is read as a name looked up in ``SIGNERS``, never
as a URL to fetch. A host must resolve to public addresses only, the
connection is made to the address that was checked (the certificate is still
the host's), no redirect is followed, and an answer is bounded in time
(``FETCH_SECONDS``) and size (``FETCH_BYTES``). What was fetched is kept for
``RANGES_TTL`` or ``KEYS_TTL`` and fetched again in the background; a file
that stops loading is used for ``STALE_FOR`` more, then no longer.

**The caller's address** is the connection's. Behind proxies it is read
from ``X-Forwarded-For`` only when the connection comes from one of
``proxy.trusted_proxies``: the first address, from the right, that is not a
trusted proxy's. From anyone else the header is not read. An address that is
not a public one (a proxy not named as trusted, a test on localhost) is
checked against nothing.

A request never waits more than ``verification.timeout`` seconds on a
check, and no failure here ever reaches a request: a check that fails is
``unchecked``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import ipaddress
import json
import logging
import re
import socket
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

import httpx

from agent_server.__version__ import __version__

from ._asgi import Scope, header
from .agents import AGENT_FAMILIES, agent_family
from .config import AgentServerConfig

log = logging.getLogger("agent_server.verification")

Outcome = Literal["verified", "impersonator", "unchecked"]
Method = Literal["signature", "address", "dns"]

#: Where a request's identity is kept in its ASGI scope, once checked.
IDENTITY_KEY = "agent_server.identity"


@dataclass(frozen=True)
class Identity:
    """What a check found of one request."""

    outcome: Outcome = "unchecked"
    #: The proof that decided it; ``None`` while unchecked.
    method: Method | None = None
    #: The agent a signature proved, for a request whose ``User-Agent`` names none.
    agent: str | None = None
    #: Why, for a log or a test: never reported.
    why: str = ""


UNCHECKED = Identity()


def identity_of(scope: Scope) -> Identity | None:
    """The identity checked for a request; ``None`` when verification is off."""
    found = scope.get(IDENTITY_KEY)
    return found if isinstance(found, Identity) else None


# --- what each company publishes ---------------------------------------------------------------


@dataclass(frozen=True)
class Ranges:
    """The addresses a company publishes for an agent."""

    url: str
    #: The company says these are all the addresses its agent fetches from: one outside
    #: is not its agent. ``False``: an address in the file is its agent, one outside
    #: proves nothing.
    exhaustive: bool = True
    #: Domains its addresses resolve back to (forward-confirmed reverse DNS).
    dns: tuple[str, ...] = ()


#: The published ranges, by the token of the ``User-Agent``. Each address is the one the
#: company's own documentation names.
RANGES: dict[str, Ranges] = {
    # https://developers.openai.com/api/docs/bots
    "GPTBot": Ranges("https://openai.com/gptbot.json"),
    "OAI-SearchBot": Ranges("https://openai.com/searchbot.json"),
    "ChatGPT-User": Ranges("https://openai.com/chatgpt-user.json"),
    # https://support.claude.com/en/articles/8896518: an address on the list is Anthropic's;
    # the article does not say the list holds every address its agents fetch from.
    "ClaudeBot": Ranges("https://claude.com/crawling/bots.json", exhaustive=False),
    "Claude-SearchBot": Ranges("https://claude.com/crawling/bots.json", exhaustive=False),
    "Claude-User": Ranges("https://claude.com/crawling/bots.json", exhaustive=False),
    # https://docs.perplexity.ai/guides/bots
    "PerplexityBot": Ranges("https://www.perplexity.ai/perplexitybot.json"),
    "Perplexity-User": Ranges("https://www.perplexity.ai/perplexity-user.json"),
    # https://commoncrawl.org/faq: dedicated ranges, with reverse DNS for IPv4.
    "CCBot": Ranges("https://index.commoncrawl.org/ccbot.json", dns=("crawl.commoncrawl.org",)),
    # https://developer.amazon.com/amazonbot
    "Amazonbot": Ranges("https://amzndevresources.com/amazonbot/amazonbot-ip-addresses.json"),
    # https://docs.mistral.ai/robots
    "MistralAI-User": Ranges("https://mistral.ai/mistralai-user-ips.json"),
    # https://duckduckgo.com/duckduckgo-help-pages/results/duckassistbot
    "DuckAssistBot": Ranges("https://duckduckgo.com/duckassistbot.json"),
}


@dataclass(frozen=True)
class Signer:
    """A company that signs its agent's requests (Web Bot Auth)."""

    operator: str
    #: The name its requests are reported under when their ``User-Agent`` names no agent.
    agent: str
    directory: str


#: The signers known, by what their requests say in ``Signature-Agent``.
SIGNERS: dict[str, Signer] = {
    # https://developers.openai.com/commerce/agent-access
    "https://chatgpt.com": Signer(
        "OpenAI",
        "ChatGPT-Agent",
        "https://chatgpt.com/.well-known/http-message-signatures-directory",
    ),
}

#: The only hosts anything is fetched from.
ALLOWED_HOSTS: frozenset[str] = frozenset(
    urlsplit(url).hostname or ""
    for url in [
        *(ranges.url for ranges in RANGES.values()),
        *(s.directory for s in SIGNERS.values()),
    ]
)

_OPERATOR_OF = {family.token: family.operator for family in AGENT_FAMILIES}


def methods_of(token: str) -> tuple[Method, ...]:
    """The proofs that can be checked for an agent, by its token; none when nothing is published."""
    found: list[Method] = []
    if any(signer.operator == _OPERATOR_OF.get(token) for signer in SIGNERS.values()):
        found.append("signature")
    ranges = RANGES.get(token)
    if ranges is not None:
        found.append("address")
        if ranges.dns:
            found.append("dns")
    return tuple(found)


# --- limits ------------------------------------------------------------------------------------

FETCH_SECONDS = 5.0
FETCH_BYTES = 1024 * 1024
RANGES_TTL = 24 * 3600.0
KEYS_TTL = 3600.0
#: How long a file that no longer loads is still used, past its time.
STALE_FOR = 7 * 24 * 3600.0
#: How long a fetch that failed is not tried again.
RETRY_AFTER = 300.0
#: A key the directory does not hold has it fetched again, at most this often.
KEYS_REFRESH_AT_MOST = 300.0
MAX_PREFIXES = 20_000
MAX_KEYS = 32
#: A network wider than this in a ranges file is not believed.
WIDEST_V4, WIDEST_V6 = 8, 16
MAX_SIGNATURE_HEADER = 4096
#: A signature lives a day at most, and a clock may differ by a minute.
MAX_SIGNATURE_LIFE = 24 * 3600
CLOCK_SKEW = 60
DNS_SECONDS = 2.0
DNS_AT_ONCE = 8
DECISIONS_KEPT = 4096
DECISION_TTL = 600.0

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def _address(text: str | None) -> Address | None:
    if not text:
        return None
    try:
        address = ipaddress.ip_address(text.strip().strip("[]"))
    except ValueError:
        return None
    mapped = getattr(address, "ipv4_mapped", None)
    return mapped if mapped is not None else address


# --- the caller's address ----------------------------------------------------------------------


def client_address(scope: Scope, trusted: Sequence[Network]) -> Address | None:
    """The public address a request comes from, or ``None`` when it is not known.

    The connection's own, unless the connection is a trusted proxy's: then the
    first address of ``X-Forwarded-For``, from the right, that is not a trusted
    proxy's. A header an untrusted peer sends is never read.
    """
    client = scope.get("client")
    peer = _address(client[0] if client else None)
    if peer is None:
        return None
    found: Address | None = peer
    if any(peer in network for network in trusted):
        found = None
        given = ",".join(
            value.decode("latin-1")
            for key, value in scope.get("headers") or []
            if key.lower() == b"x-forwarded-for"
        )
        for hop in reversed([part for part in given.split(",") if part.strip()]):
            address = _address(hop)
            if address is None:
                return None  # a chain that cannot be read names nobody
            if not any(address in network for network in trusted):
                found = address
                break
    if found is None or not found.is_global:
        return None
    return found


# --- fetching what is published ----------------------------------------------------------------


class FetchRefused(Exception):  # noqa: N818 - a refusal, said in a sentence
    """A published file was not fetched, or not believed."""


Resolve = Callable[[str], Awaitable[list[str]]]


async def _resolve(host: str) -> list[str]:
    loop = asyncio.get_running_loop()
    found = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [str(item[4][0]) for item in found]


class Fetcher:
    """Fetches one of the published files: an allowed host, https, a public address, bounded."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        resolve: Resolve | None = None,
        seconds: float = FETCH_SECONDS,
        max_bytes: int = FETCH_BYTES,
    ) -> None:
        self._client = client
        self._owns_client = client is None
        self._resolve = resolve or _resolve
        self.seconds = seconds
        self.max_bytes = max_bytes

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            # No proxy of the environment: the connection goes to the address that was checked.
            self._client = httpx.AsyncClient(
                timeout=self.seconds, follow_redirects=False, trust_env=False
            )
        return self._client

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def json(self, url: str) -> Any:
        """The JSON a published address answers, or ``FetchRefused``."""
        try:
            return await asyncio.wait_for(self._json(url), timeout=self.seconds)
        except asyncio.TimeoutError:
            raise FetchRefused(f"{urlsplit(url).hostname} did not answer in time") from None
        except (httpx.HTTPError, OSError, ValueError) as error:
            host = urlsplit(url).hostname
            raise FetchRefused(f"{host} could not be read ({error.__class__.__name__})") from None

    async def _json(self, url: str) -> Any:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or host not in ALLOWED_HOSTS:
            raise FetchRefused(f"{url!r} is not one of the published addresses")
        if parts.username or parts.password or parts.port not in (None, 443) or parts.fragment:
            raise FetchRefused(f"{url!r} is not one of the published addresses")
        addresses = [_address(text) for text in await self._resolve(host)]
        if not addresses or any(address is None or not address.is_global for address in addresses):
            raise FetchRefused(f"{host} does not resolve to public addresses only")
        # IPv4 first: many servers have no IPv6 way out.
        chosen = sorted((a for a in addresses if a is not None), key=lambda a: a.version)[0]
        literal = f"[{chosen}]" if chosen.version == 6 else str(chosen)
        target = f"https://{literal}{parts.path or '/'}" + (
            f"?{parts.query}" if parts.query else ""
        )
        request = self._http().build_request(
            "GET",
            target,
            headers={
                "host": host,
                "accept": "application/json",
                "accept-encoding": "identity",
                "user-agent": f"datalayer-agent-server/{__version__}",
            },
            # The certificate asked for, and checked, is the host's: the address only says
            # where the connection goes.
            extensions={"sni_hostname": host},
        )
        response = await self._http().send(request, stream=True, follow_redirects=False)
        try:
            if response.status_code != 200:
                raise FetchRefused(f"{host} answered {response.status_code}")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > self.max_bytes:
                    raise FetchRefused(f"{host} answered more than {self.max_bytes} bytes")
        finally:
            await response.aclose()
        return json.loads(bytes(body))


def networks_of(document: Any) -> list[Network]:
    """The networks of a ranges file (``{"prefixes": [{"ipv4Prefix": …} | {"ipv6Prefix": …}]}``).

    ``FetchRefused`` for a file that is not one, holds none, or holds too many;
    an entry that is not a network, or one wider than any company's, is left out.
    """
    prefixes = document.get("prefixes") if isinstance(document, dict) else None
    if not isinstance(prefixes, list) or len(prefixes) > MAX_PREFIXES:
        raise FetchRefused("not a file of published ranges")
    found: list[Network] = []
    for entry in prefixes:
        if not isinstance(entry, dict):
            continue
        for name in ("ipv4Prefix", "ipv6Prefix"):
            text = entry.get(name)
            if not isinstance(text, str):
                continue
            try:
                network = ipaddress.ip_network(text.strip(), strict=False)
            except ValueError:
                continue
            widest = WIDEST_V4 if network.version == 4 else WIDEST_V6
            if network.prefixlen >= widest and network.is_global:
                found.append(network)
    if not found:
        raise FetchRefused("a file of published ranges that names none")
    return found


def thumbprint(x: str) -> str:
    """The JWK SHA-256 thumbprint of an Ed25519 public key (RFC 7638, RFC 8037 A.3)."""
    canonical = json.dumps({"crv": "Ed25519", "kty": "OKP", "x": x}, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _unpadded(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def keys_of(document: Any, now: float) -> dict[str, bytes]:
    """A key directory's Ed25519 keys in their time, by thumbprint; ``FetchRefused`` if none."""
    keys = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(keys, list) or len(keys) > MAX_KEYS:
        raise FetchRefused("not a key directory")
    found: dict[str, bytes] = {}
    for key in keys:
        if not isinstance(key, dict) or key.get("kty") != "OKP" or key.get("crv") != "Ed25519":
            continue
        x = key.get("x")
        if not isinstance(x, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", x):
            continue
        not_before, expires = key.get("nbf"), key.get("exp")
        if isinstance(not_before, (int, float)) and now + CLOCK_SKEW < not_before:
            continue
        if isinstance(expires, (int, float)) and now - CLOCK_SKEW > expires:
            continue
        try:
            raw = _unpadded(x)
        except (ValueError, binascii.Error):
            continue
        if len(raw) == 32:
            found[thumbprint(x)] = raw
    if not found:
        raise FetchRefused("a key directory with no Ed25519 key in its time")
    return found


class _Published:
    """One published file, read by ``parse``: kept, refreshed, never fetched twice at once."""

    def __init__(
        self,
        url: str,
        fetcher: Fetcher,
        parse: Callable[[Any], Any],
        ttl: float,
        clock: Callable[[], float],
    ) -> None:
        self.url = url
        self._fetcher = fetcher
        self._parse = parse
        self._ttl = ttl
        self._clock = clock
        self.value: Any = None
        self.loaded_at: float | None = None
        self.failed_at: float | None = None
        self.error: str | None = None
        self._task: asyncio.Task[None] | None = None

    def _usable(self, now: float) -> bool:
        return self.loaded_at is not None and now - self.loaded_at < self._ttl + STALE_FOR

    def _refresh(self) -> asyncio.Task[None]:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._load())
        return self._task

    async def _load(self) -> None:
        try:
            self.value = self._parse(await self._fetcher.json(self.url))
        except FetchRefused as refused:
            first = self.error is None
            self.failed_at, self.error = self._clock(), str(refused)
            if first:
                log.warning("Verification: %s: %s; checked again later.", self.url, refused)
        except Exception:  # a file that reads in a way nobody foresaw is a file not read
            self.failed_at, self.error = self._clock(), "could not be read"
            log.exception("Verification: %s could not be read.", self.url)
        else:
            self.loaded_at, self.failed_at, self.error = self._clock(), None, None

    async def get(self, *, again: bool = False) -> Any:
        """The file's value, or ``None`` when it is not to be had now.

        Kept and in its time: as kept. Past its time: as kept, while it is fetched
        again in the background. Never loaded: fetched now, unless that just failed.
        ``again`` asks for a fresh copy now (a key the kept directory does not hold).
        """
        now = self._clock()
        failed_lately = self.failed_at is not None and now - self.failed_at < RETRY_AFTER
        if self._usable(now) and not again:
            if (
                self.loaded_at is not None
                and now - self.loaded_at >= self._ttl
                and not failed_lately
            ):
                self._refresh()
            return self.value
        if failed_lately and (self._task is None or self._task.done()):
            return self.value if self._usable(now) else None
        # Shielded: the request that waits may give up, the fetch goes on for the next one.
        await asyncio.shield(self._refresh())
        return self.value if self._usable(self._clock()) else None

    def status(self) -> dict[str, Any]:
        return {"url": self.url, "loaded": self.loaded_at is not None, "error": self.error}

    async def close(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task


# --- reverse DNS -------------------------------------------------------------------------------


class Resolver(Protocol):
    async def names(self, address: str) -> list[str]:
        """The names an address resolves back to; none when it has none."""
        ...

    async def addresses(self, name: str) -> list[str]:
        """The addresses a name resolves to."""
        ...


class SystemResolver:
    """The machine's own resolver, asked on a few threads of its own.

    A lookup that outlives its time keeps its thread until the resolver gives
    up: with ``DNS_AT_ONCE`` threads, a slow resolver delays these lookups
    alone, never the application's.
    """

    def __init__(self) -> None:
        self._threads = ThreadPoolExecutor(
            max_workers=DNS_AT_ONCE, thread_name_prefix="agent-server-dns"
        )

    async def names(self, address: str) -> list[str]:
        loop = asyncio.get_running_loop()
        try:
            name, aliases, _ = await loop.run_in_executor(
                self._threads, socket.gethostbyaddr, address
            )
        except socket.herror:
            return []  # the address has no name
        return [name, *aliases]

    async def addresses(self, name: str) -> list[str]:
        loop = asyncio.get_running_loop()
        try:
            found = await loop.run_in_executor(
                self._threads, lambda: socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)
            )
        except socket.gaierror as error:
            if error.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)):
                return []
            raise
        return [str(item[4][0]) for item in found]

    def close(self) -> None:
        self._threads.shutdown(wait=False, cancel_futures=True)


def _under(name: str, domains: Sequence[str]) -> bool:
    plain = name.rstrip(".").lower()
    return any(plain.endswith("." + domain) for domain in domains)


# --- HTTP Message Signatures (RFC 9421), as Web Bot Auth uses them -----------------------------

WEB_BOT_AUTH = "web-bot-auth"
_KEY = r"[a-z*][a-z0-9_.*-]*"
_PARAM = re.compile(rf';({_KEY})(?:=("(?:[^"\\]|\\.)*"|[^;"\s]+))?')
_COMPONENT = re.compile(rf'"([^"\\\s]+)"((?:;{_KEY}(?:=(?:"[^"\\]*"|[^;"\s]+))?)*)')


class _Unreadable(Exception):  # noqa: N818 - a refusal, said in a sentence
    """Signature headers that cannot be read, or that say what is not supported here."""


def _members(value: str) -> dict[str, str]:  # noqa: C901
    """A Dictionary header's members, each as the text after its ``=``."""
    found: dict[str, str] = {}
    start, depth, quoted, index = 0, 0, False, 0
    pieces: list[str] = []
    while index < len(value):
        char = value[index]
        if quoted:
            if char == "\\":
                index += 1
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            pieces.append(value[start:index])
            start = index + 1
        index += 1
    if quoted or depth != 0:
        raise _Unreadable("a header that does not close what it opens")
    pieces.append(value[start:])
    for piece in pieces:
        name, equals, rest = piece.strip().partition("=")
        if not equals or not re.fullmatch(_KEY, name):
            raise _Unreadable("a header that is not a dictionary")
        found.setdefault(name, rest.strip())
    return found


def _parameters(text: str) -> dict[str, Any]:
    found: dict[str, Any] = {}
    position = 0
    for match in _PARAM.finditer(text):
        if match.start() != position:
            raise _Unreadable("parameters that cannot be read")
        position = match.end()
        raw = match.group(2)
        if raw is None:
            found[match.group(1)] = True
        elif raw.startswith('"'):
            found[match.group(1)] = re.sub(r"\\(.)", r"\1", raw[1:-1])
        elif re.fullmatch(r"-?\d{1,15}", raw):
            found[match.group(1)] = int(raw)
        else:
            found[match.group(1)] = raw
    if position != len(text):
        raise _Unreadable("parameters that cannot be read")
    return found


@dataclass(frozen=True)
class _Signed:
    """One signature of a request, as its headers give it."""

    label: str
    #: The covered components: the name, its parameters, and the item as it was written.
    components: tuple[tuple[str, dict[str, Any], str], ...]
    parameters: dict[str, Any]
    #: The inner list and its parameters as written: the last line of the signature base.
    written: str
    signature: bytes


def read_signature(signature_input: str, signature: str) -> _Signed | None:  # noqa: C901
    """The Web Bot Auth signature a request carries, or ``None`` when it carries none.

    ``_Unreadable`` for headers that cannot be read.
    """
    if len(signature_input) > MAX_SIGNATURE_HEADER or len(signature) > MAX_SIGNATURE_HEADER:
        raise _Unreadable("signature headers too long to read")
    for label, written in _members(signature_input).items():
        if not written.startswith("("):
            continue
        close = written.find(")")
        if close < 0:
            raise _Unreadable("covered components that do not close")
        parameters = _parameters(written[close + 1 :])
        if parameters.get("tag") != WEB_BOT_AUTH:
            continue
        inner = written[1:close].strip()
        components: list[tuple[str, dict[str, Any], str]] = []
        position = 0
        for match in _COMPONENT.finditer(inner):
            if inner[position : match.start()].strip():
                raise _Unreadable("covered components that cannot be read")
            position = match.end()
            components.append((match.group(1), _parameters(match.group(2)), match.group(0)))
        if inner[position:].strip() or not components:
            raise _Unreadable("covered components that cannot be read")
        raw = _members(signature).get(label, "")
        if not (raw.startswith(":") and raw.endswith(":") and len(raw) > 2):
            raise _Unreadable("no signature under the label of its input")
        try:
            made = base64.b64decode(raw[1:-1], validate=True)
        except (ValueError, binascii.Error):
            raise _Unreadable("a signature that is not base64") from None
        return _Signed(label, tuple(components), parameters, written, made)
    return None


def signer_named(value: str | None, key: str) -> str | None:
    """The signer ``Signature-Agent`` names for a signature, as it is looked up, or ``None``.

    The header is a Dictionary whose member ``key`` (the one the signature
    covers, else the signature's label) names the signer, or, as first
    written, one String for every signature.
    """
    if not value or len(value) > MAX_SIGNATURE_HEADER:
        return None
    written = value.strip()
    if not written.startswith('"'):
        try:
            written = _members(written).get(key, "")
        except _Unreadable:
            return None
    match = re.match(r'"([^"\\]*)"', written)
    if match is None:
        return None
    return match.group(1).strip().rstrip("/").lower()


def signature_base(  # noqa: C901
    signed: _Signed,
    *,
    method: str,
    scheme: str,
    authority: str,
    path: str,
    query: str,
    headers: Callable[[str], str | None],
) -> bytes:
    """The bytes a signature was made over (RFC 9421, 2.5), for a request as it would be signed.

    ``_Unreadable`` for a component this does not derive, or a header the request lacks.
    """
    lines: list[str] = []
    for name, parameters, written in signed.components:
        if not name.startswith("@"):
            found = headers(name)
            if found is None:
                raise _Unreadable(f"the header {name} is covered and absent")
            value = found.strip()
            if parameters:
                # One member of a Dictionary header, as `"signature-agent";key="sig1"`.
                member = parameters.get("key")
                if set(parameters) != {"key"} or not isinstance(member, str):
                    raise _Unreadable(f"the header {name} is covered in a way not derived here")
                value = _members(value).get(member, "")
                if not value:
                    raise _Unreadable(f"the header {name} has no member {member}")
        elif parameters:
            raise _Unreadable(f"the component {name} with parameters is not derived here")
        elif name == "@authority":
            value = authority
        elif name == "@method":
            value = method.upper()
        elif name == "@scheme":
            value = scheme
        elif name == "@path":
            value = path or "/"
        elif name == "@query":
            value = "?" + query
        elif name == "@target-uri":
            value = f"{scheme}://{authority}{path or '/'}" + (f"?{query}" if query else "")
        else:
            raise _Unreadable(f"the component {name} is not derived here")
        lines.append(f"{written}: {value}")
    lines.append(f'"@signature-params": {signed.written}')
    return "\n".join(lines).encode("utf-8")


def _verifies(key: bytes, signature: bytes, base: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        Ed25519PublicKey.from_public_bytes(key).verify(signature, base)
    except (InvalidSignature, ValueError):
        return False
    return True


def _authority(netloc: str, scheme: str) -> str:
    """A host and port as a signature covers them: lower case, the scheme's own port left out."""
    plain = netloc.strip().lower()
    port = {"https": ":443", "http": ":80"}.get(scheme, "")
    return plain[: -len(port)] if port and plain.endswith(port) else plain


# --- the verifier ------------------------------------------------------------------------------


class Verifier:
    """Checks each request that names an agent, or carries a known signer's signature."""

    def __init__(
        self,
        config: AgentServerConfig,
        *,
        fetcher: Fetcher | None = None,
        resolver: Resolver | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        origin = urlsplit(config.origin)
        self.scheme = origin.scheme
        self.authority = _authority(origin.netloc, origin.scheme)
        self.trusted = [
            ipaddress.ip_network(network, strict=False) for network in config.proxy.trusted_proxies
        ]
        self.timeout = config.verification.timeout
        self.refuses = config.verification.refuse_impersonators
        self._fetcher = fetcher if fetcher is not None else Fetcher()
        self._resolver = resolver if resolver is not None else SystemResolver()
        self._clock = clock
        self._ranges: dict[str, _Published] = {}
        self._keys: dict[str, _Published] = {}
        self._asked: dict[str, float] = {}
        self._decided: OrderedDict[tuple[str, str], tuple[float, Identity]] = OrderedDict()
        self._lookups = 0
        self._said: set[str] = set()

    # -- what the middleware calls ----------------------------------------------------------

    async def check(self, scope: Scope) -> Identity:
        """The identity of one request. Never raises, never waits past ``timeout``."""
        family = agent_family(header(scope, "user-agent"))
        signed = header(scope, "signature-input")
        if family is None and (signed is None or WEB_BOT_AUTH not in signed):
            return UNCHECKED
        try:
            return await asyncio.wait_for(self._check(scope, family), timeout=self.timeout)
        except asyncio.TimeoutError:
            return Identity(why="the check took too long")
        except Exception:  # a check that fails calls nobody anything
            if "failed" not in self._said:
                self._said.add("failed")
                log.exception("Verification failed on a request; it is reported unchecked.")
            return Identity(why="the check failed")

    async def _check(self, scope: Scope, family: str | None) -> Identity:
        signed = await self._by_signature(scope, family)
        if signed is not None and signed.outcome != "unchecked":
            return signed
        if family is None:
            return signed or UNCHECKED
        ranges = RANGES.get(family)
        if ranges is None:
            return Identity(why=f"nothing is published to check {family} against")
        address = client_address(scope, self.trusted)
        if address is None:
            return Identity(why="the caller's address is not known")
        key = (family, str(address))
        kept = self._decided.get(key)
        if kept is not None and self._clock() - kept[0] < DECISION_TTL:
            self._decided.move_to_end(key)
            return kept[1]
        found = await self._by_address(family, ranges, address)
        if found.outcome != "unchecked":
            self._decided[key] = (self._clock(), found)
            while len(self._decided) > DECISIONS_KEPT:
                self._decided.popitem(last=False)
        return found

    # -- by signature -----------------------------------------------------------------------

    def _published(
        self, held: dict[str, _Published], url: str, parse: Any, ttl: float
    ) -> _Published:
        if url not in held:
            held[url] = _Published(url, self._fetcher, parse, ttl, self._clock)
        return held[url]

    async def _keys_of(self, signer: Signer, keyid: str) -> dict[str, bytes] | None:
        published = self._published(
            self._keys,
            signer.directory,
            lambda document: keys_of(document, self._clock()),
            KEYS_TTL,
        )
        keys = await published.get()
        if keys is not None and keyid not in keys:
            # A key the kept directory does not hold may be a new one: read again, not too often.
            now = self._clock()
            if now - self._asked.get(signer.directory, 0.0) >= KEYS_REFRESH_AT_MOST:
                self._asked[signer.directory] = now
                keys = await published.get(again=True)
        return keys

    async def _by_signature(  # noqa: C901
        self, scope: Scope, family: str | None
    ) -> Identity | None:
        """What a request's signature says, or ``None`` when it carries none of a known signer."""
        signature_input = header(scope, "signature-input")
        signature = header(scope, "signature")
        if not signature_input or not signature or WEB_BOT_AUTH not in signature_input:
            return None
        try:
            signed = read_signature(signature_input, signature)
        except _Unreadable as unreadable:
            return Identity(why=str(unreadable))
        if signed is None:
            return None
        covered = {name: parameters for name, parameters, _ in signed.components}
        if not {"@authority", "@target-uri"} & set(covered) or "signature-agent" not in covered:
            return Identity(why="a signature that covers neither where it goes nor who signs")
        member = covered["signature-agent"].get("key")
        named = signer_named(
            header(scope, "signature-agent"), member if isinstance(member, str) else signed.label
        )
        if named is None:
            return Identity(why="a signature that names no signer")
        # Looked up, never fetched: what a request says chooses no address.
        signer = SIGNERS.get(named)
        if signer is None:
            return Identity(why="a signer this list does not know")
        if family is not None and _OPERATOR_OF.get(family) != signer.operator:
            # Signed by one company, named as another's agent: the name is not what was proven.
            return Identity(why="signed by another company than the User-Agent names")
        parameters = signed.parameters
        keyid, created, expires = (parameters.get(name) for name in ("keyid", "created", "expires"))
        if (
            not isinstance(keyid, str)
            or not isinstance(created, int)
            or not isinstance(expires, int)
        ):
            return Identity(why="a signature without keyid, created and expires")
        if parameters.get("alg", "ed25519") != "ed25519" or len(signed.signature) != 64:
            return Identity(why="a signature that is not Ed25519")
        now = self._clock()
        if not (created - CLOCK_SKEW <= now <= expires + CLOCK_SKEW):
            return Identity(why="a signature out of its time")
        if expires - created > MAX_SIGNATURE_LIFE:
            return Identity(why="a signature that lives more than a day")
        keys = await self._keys_of(signer, keyid)
        if keys is None:
            return Identity(why=f"the keys of {signer.operator} could not be read")
        agent = family or signer.agent
        key = keys.get(keyid)
        if key is None:
            return Identity("impersonator", "signature", agent, f"not a key of {signer.operator}")

        def base(authority: str) -> bytes:
            return signature_base(
                signed,
                method=scope["method"],
                scheme=self.scheme,
                authority=authority,
                path=(scope.get("raw_path") or b"").decode("latin-1").split("?", 1)[0]
                or scope["path"],
                query=scope.get("query_string", b"").decode("latin-1"),
                headers=lambda name: header(scope, name),
            )

        try:
            if _verifies(key, signed.signature, base(self.authority)):
                return Identity("verified", "signature", agent, f"signed by {signer.operator}")
            asked = _authority(header(scope, "host") or "", self.scheme)
            if asked and asked != self.authority and _verifies(key, signed.signature, base(asked)):
                # A true signature, made for another host than this site's: proof of nothing here.
                return Identity(why="signed for another host")
        except _Unreadable as unreadable:
            return Identity(why=str(unreadable))
        return Identity("impersonator", "signature", agent, "the signature does not verify")

    # -- by address -------------------------------------------------------------------------

    async def _by_address(self, family: str, ranges: Ranges, address: Address) -> Identity:
        published = self._published(self._ranges, ranges.url, networks_of, RANGES_TTL)
        networks: list[Network] | None = await published.get()
        if networks is not None and any(
            address in network for network in networks if network.version == address.version
        ):
            return Identity("verified", "address", why=f"in the ranges of {family}")
        named: bool | None = None
        if ranges.dns and address.version == 4:
            named = await self._by_name(address, ranges.dns)
            if named:
                return Identity("verified", "dns", why=f"resolves under {ranges.dns[0]}")
        if networks is None:
            if named is False:
                return Identity("impersonator", "dns", why=f"no name under {ranges.dns[0]}")
            return Identity(why=f"the ranges of {family} could not be read")
        if not ranges.exhaustive:
            return Identity(why=f"outside ranges that are not said to be all of {family}'s")
        if ranges.dns and address.version == 4 and named is None:
            return Identity(why="its name could not be resolved")
        return Identity("impersonator", "address", why=f"outside the ranges of {family}")

    async def _by_name(self, address: Address, domains: Sequence[str]) -> bool | None:
        """Forward-confirmed reverse DNS: ``None`` when it could not be asked."""
        if self._lookups >= DNS_AT_ONCE:
            return None
        self._lookups += 1
        try:
            names = await asyncio.wait_for(self._resolver.names(str(address)), DNS_SECONDS)
            for name in names:
                # Only a name under the company's own domain is resolved: its zone answers.
                if not _under(name, domains):
                    continue
                forward = await asyncio.wait_for(
                    self._resolver.addresses(name.rstrip(".")), DNS_SECONDS
                )
                if any(_address(found) == address for found in forward):
                    return True
            return False
        except (asyncio.TimeoutError, OSError):
            return None
        finally:
            self._lookups -= 1

    # -- for a console, and stopping --------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "on": True,
            "refuses": self.refuses,
            "ranges": [published.status() for published in self._ranges.values()],
            "keys": [published.status() for published in self._keys.values()],
        }

    async def close(self) -> None:
        for published in [*self._ranges.values(), *self._keys.values()]:
            await published.close()
        await self._fetcher.close()
        if isinstance(self._resolver, SystemResolver):
            self._resolver.close()


def verifier_from_config(config: AgentServerConfig, *, reporting: bool) -> Verifier | None:
    """The verifier a configuration asks for, or ``None``.

    None when ``verification.enabled`` is off, and none when nothing would read
    what it finds: no reporting, and impersonators not refused.
    """
    verification = config.verification
    if not verification.enabled or not (reporting or verification.refuse_impersonators):
        return None
    return Verifier(config)


__all__ = [
    "ALLOWED_HOSTS",
    "IDENTITY_KEY",
    "RANGES",
    "SIGNERS",
    "UNCHECKED",
    "FetchRefused",
    "Fetcher",
    "Identity",
    "Ranges",
    "Resolver",
    "Signer",
    "SystemResolver",
    "Verifier",
    "client_address",
    "identity_of",
    "keys_of",
    "methods_of",
    "networks_of",
    "read_signature",
    "signature_base",
    "signer_named",
    "thumbprint",
    "verifier_from_config",
]

# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Whether a request comes from the agent it names: by signature, by address, by name.

Nothing here reaches the network: the published files come from a fetcher that
answers what a test gives it, names from a resolver that does the same.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from agent_server.site import verify
from agent_server.site.agents import AGENT_FAMILIES
from agent_server.site.middleware import AgentServerMiddleware
from agent_server.site.report import Reporter, make_event, without_identity
from agent_server.site.verify import (
    ALLOWED_HOSTS,
    RANGES,
    SIGNERS,
    Fetcher,
    FetchRefused,
    Identity,
    Verifier,
    client_address,
    keys_of,
    methods_of,
    networks_of,
    thumbprint,
    verifier_from_config,
)

GPTBOT = "Mozilla/5.0 AppleWebKit/537.36 (compatible; GPTBot/1.2; +https://openai.com/gptbot)"
CLAUDEBOT = "Mozilla/5.0 (compatible; ClaudeBot/1.0; +claudebot@anthropic.com)"
CCBOT = "CCBot/2.0 (https://commoncrawl.org/faq/)"
BYTESPIDER = "Mozilla/5.0 (compatible; Bytespider; spider-feedback@bytedance.com)"
BROWSER = "Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0"

GPTBOT_RANGES = {"prefixes": [{"ipv4Prefix": "20.125.66.80/28"}, {"ipv6Prefix": "2603:1030::/48"}]}
INSIDE, OUTSIDE = "20.125.66.81", "203.0.113.7"
OUTSIDE_PUBLIC = "8.8.4.4"
CHATGPT = "https://chatgpt.com"
DIRECTORY = SIGNERS[CHATGPT].directory


class Published:
    """A fetcher that answers what it is given, and remembers what it was asked."""

    def __init__(self, documents: dict[str, Any] | None = None) -> None:
        self.documents: dict[str, Any] = dict(documents or {})
        self.asked: list[str] = []
        self.wait = 0.0

    async def json(self, url: str) -> Any:
        self.asked.append(url)
        if self.wait:
            await asyncio.sleep(self.wait)
        found = self.documents.get(url, FetchRefused("not there"))
        if isinstance(found, Exception):
            raise found
        return found

    async def close(self) -> None:
        return None


class Names:
    """A resolver that answers what it is given."""

    def __init__(self, back: dict[str, list[str]], forth: dict[str, list[str]]) -> None:
        self.back, self.forth = back, forth
        self.asked: list[str] = []
        self.wait = 0.0

    async def names(self, address: str) -> list[str]:
        self.asked.append(address)
        if self.wait:
            await asyncio.sleep(self.wait)
        return self.back.get(address, [])

    async def addresses(self, name: str) -> list[str]:
        self.asked.append(name)
        return self.forth.get(name, [])


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def scope_of(
    user_agent: str | None = None,
    *,
    client: str | None = INSIDE,
    path: str = "/tea",
    headers: dict[str, str] | None = None,
    method: str = "GET",
) -> dict[str, Any]:
    given = {"host": "shop.example", **(headers or {})}
    if user_agent is not None:
        given["user-agent"] = user_agent
    return {
        "type": "http",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in given.items()],
        "client": (client, 4711) if client else None,
    }


def verifier_of(config, published: Published | None = None, **options: Any) -> Verifier:
    return Verifier(config, fetcher=published or Published(), **options)  # type: ignore[arg-type]


# -- what is published ----------------------------------------------------------


def test_every_agent_with_a_proof_is_one_the_list_knows_and_every_address_is_https() -> None:
    known = {family.token for family in AGENT_FAMILIES}
    assert set(RANGES) <= known
    for ranges in RANGES.values():
        assert ranges.url.startswith("https://")
    for signer in SIGNERS.values():
        assert signer.directory.startswith("https://")
        assert signer.directory.endswith("/.well-known/http-message-signatures-directory")
    assert methods_of("GPTBot") == ("signature", "address")
    assert methods_of("ClaudeBot") == ("address",)
    assert methods_of("CCBot") == ("address", "dns")
    # Nothing is published for these: they are never called verified, never impersonators.
    for token in ("Bytespider", "meta-externalagent", "cohere-ai", "Google-Extended", "NewBot"):
        assert methods_of(token) == ()


def test_a_ranges_file_is_read_and_one_that_names_nothing_is_refused() -> None:
    read = networks_of(
        {
            "creationTime": "2026-12-11T00:00:00",
            "prefixes": [
                {"ipv4Prefix": "20.125.66.80/28"},
                {"ipv4Prefix": "100.24.149.244"},  # an address alone, as one company writes it
                {"ipv6Prefix": "2600:1f28:365:8000::/56"},
                {"ipv4Prefix": "0.0.0.0/0"},  # wider than any company's: not believed
                {"ipv4Prefix": "10.0.0.0/24"},  # not a public network
                {"ipv4Prefix": "not a network"},
                "nor this",
            ],
        }
    )
    assert [str(network) for network in read] == [
        "20.125.66.80/28",
        "100.24.149.244/32",
        "2600:1f28:365:8000::/56",
    ]
    for document in ({"prefixes": []}, {"prefixes": [{"ipv4Prefix": "0.0.0.0/0"}]}, [], {"p": 1}):
        with pytest.raises(FetchRefused):
            networks_of(document)


def test_a_key_is_named_by_its_thumbprint_and_read_in_its_time() -> None:
    # The Ed25519 test key of RFC 9421 (B.1.4), and its thumbprint as Web Bot Auth writes it.
    x = "JrQLj5P_89iXES9-vFgrIy29clF9CC_oPPsw3c5D0bs"
    assert thumbprint(x) == "poqkLGiymh_W0uP6PZFw-dvez3QJT5SolqXBCW38r0U"
    key = {"kty": "OKP", "crv": "Ed25519", "x": x}
    assert list(keys_of({"keys": [key]}, 1000.0)) == [thumbprint(x)]
    assert list(keys_of({"keys": [{**key, "nbf": 500, "exp": 2000}]}, 1000.0)) == [thumbprint(x)]
    for stale in ({**key, "exp": 100}, {**key, "nbf": 5000}, {**key, "kty": "RSA"}, {"kty": "OKP"}):
        with pytest.raises(FetchRefused):
            keys_of({"keys": [stale]}, 1000.0)
    with pytest.raises(FetchRefused):
        keys_of({"keys": [key] * 100}, 1000.0)


# -- fetching: only the published addresses, only public ones, bounded ----------


def fetcher_of(handler, addresses: list[str] | None = None, **options: Any):
    seen: list[httpx.Request] = []
    resolved: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    async def resolve(host: str) -> list[str]:
        resolved.append(host)
        return addresses if addresses is not None else ["104.18.33.45"]

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer), follow_redirects=False)
    return Fetcher(client=client, resolve=resolve, **options), seen, resolved


async def test_a_published_file_is_fetched_at_the_address_that_was_checked() -> None:
    fetcher, seen, resolved = fetcher_of(lambda request: httpx.Response(200, json=GPTBOT_RANGES))
    assert await fetcher.json("https://openai.com/gptbot.json") == GPTBOT_RANGES
    assert resolved == ["openai.com"]
    # The connection goes to the address resolved and checked; the name is still the host's.
    assert str(seen[0].url) == "https://104.18.33.45/gptbot.json"
    assert seen[0].headers["host"] == "openai.com"
    assert seen[0].extensions["sni_hostname"] == "openai.com"


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/gptbot.json",
        "http://openai.com/gptbot.json",
        "https://169.254.169.254/latest/meta-data/",
        "https://openai.com:8443/gptbot.json",
        "https://openai.com@evil.example/gptbot.json",
        "https://user:pw@openai.com/gptbot.json",
        "https://localhost/gptbot.json",
        "file:///etc/passwd",
        "data:application/json,{}",
    ],
)
async def test_an_address_that_is_not_a_published_one_is_never_fetched(url: str) -> None:
    fetcher, seen, resolved = fetcher_of(lambda request: httpx.Response(200, json={}))
    with pytest.raises(FetchRefused):
        await fetcher.json(url)
    assert seen == [] and resolved == []


@pytest.mark.parametrize(
    "addresses",
    [
        ["127.0.0.1"],
        ["10.0.0.8"],
        ["169.254.169.254"],
        ["104.18.33.45", "192.168.1.1"],
        ["::1"],
        [],
    ],
)
async def test_a_host_that_resolves_inside_is_not_fetched(addresses: list[str]) -> None:
    fetcher, seen, _ = fetcher_of(
        lambda request: httpx.Response(200, json=GPTBOT_RANGES), addresses
    )
    with pytest.raises(FetchRefused, match="public"):
        await fetcher.json("https://openai.com/gptbot.json")
    assert seen == []


async def test_a_redirect_an_error_too_much_or_too_slow_is_not_read() -> None:
    redirect, seen, _ = fetcher_of(
        lambda request: httpx.Response(302, headers={"location": "http://169.254.169.254/"})
    )
    with pytest.raises(FetchRefused, match="302"):
        await redirect.json("https://openai.com/gptbot.json")
    assert len(seen) == 1  # the redirect was not followed

    large, _, _ = fetcher_of(
        lambda request: httpx.Response(200, content=b"[" + b"1," * 5000 + b"1]"), max_bytes=1000
    )
    with pytest.raises(FetchRefused, match="more than"):
        await large.json("https://openai.com/gptbot.json")

    broken, _, _ = fetcher_of(lambda request: httpx.Response(200, content=b"<html>"))
    with pytest.raises(FetchRefused):
        await broken.json("https://openai.com/gptbot.json")

    async def never(host: str) -> list[str]:
        await asyncio.sleep(5)
        return []

    slow = Fetcher(resolve=never, seconds=0.05)
    with pytest.raises(FetchRefused, match="in time"):
        await slow.json("https://openai.com/gptbot.json")


# -- the caller's address -------------------------------------------------------


def networks(*texts: str):
    import ipaddress

    return [ipaddress.ip_network(text) for text in texts]


def test_the_address_is_the_connections_and_a_forwarded_header_is_not_believed() -> None:
    spoofed = scope_of(client=OUTSIDE_PUBLIC, headers={"x-forwarded-for": INSIDE})
    # No trusted proxy: whatever the caller sends, its address is the connection's.
    assert str(client_address(spoofed, [])) == OUTSIDE_PUBLIC
    # A proxy that is not the one named is not believed either.
    assert str(client_address(spoofed, networks("10.0.0.0/8"))) == OUTSIDE_PUBLIC


def test_behind_a_trusted_proxy_the_address_is_the_first_one_it_did_not_add() -> None:
    trusted = networks("10.0.0.0/8", "127.0.0.1/32")
    behind = scope_of(client="10.0.0.2", headers={"x-forwarded-for": f"{INSIDE}"})
    assert str(client_address(behind, trusted)) == INSIDE
    # What the caller wrote before the proxy's own entry is the caller's word: not read.
    chained = scope_of(
        client="127.0.0.1", headers={"x-forwarded-for": f"{INSIDE}, {OUTSIDE_PUBLIC}, 10.0.0.9"}
    )
    assert str(client_address(chained, trusted)) == OUTSIDE_PUBLIC
    # A chain of proxies alone, no header, or one that cannot be read: nobody is named.
    assert (
        client_address(
            scope_of(client="10.0.0.2", headers={"x-forwarded-for": "10.0.0.3"}), trusted
        )
        is None
    )
    assert client_address(scope_of(client="10.0.0.2"), trusted) is None
    unreadable = scope_of(client="10.0.0.2", headers={"x-forwarded-for": f"{INSIDE}, unknown"})
    assert client_address(unreadable, trusted) is None


def test_an_address_that_is_not_public_names_nobody() -> None:
    for inside in ("127.0.0.1", "10.1.2.3", "192.168.0.4", "::1", "169.254.1.1"):
        assert client_address(scope_of(client=inside), []) is None
    assert client_address(scope_of(client=None), []) is None
    assert str(client_address(scope_of(client=f"::ffff:{INSIDE}"), [])) == INSIDE


# -- by address -----------------------------------------------------------------


async def test_an_agent_from_its_published_addresses_is_verified(config) -> None:
    published = Published({RANGES["GPTBot"].url: GPTBOT_RANGES})
    verifier = verifier_of(config, published)
    found = await verifier.check(scope_of(GPTBOT, client=INSIDE))
    assert (found.outcome, found.method) == ("verified", "address")
    again = await verifier.check(scope_of(GPTBOT, client="2603:1030::7"))
    assert (again.outcome, again.method) == ("verified", "address")
    # The file was fetched once for both.
    assert published.asked == [RANGES["GPTBot"].url]
    await verifier.close()


async def test_an_agent_named_from_elsewhere_is_an_impersonator(config) -> None:
    verifier = verifier_of(config, Published({RANGES["GPTBot"].url: GPTBOT_RANGES}))
    found = await verifier.check(scope_of(GPTBOT, client=OUTSIDE_PUBLIC))
    assert (found.outcome, found.method) == ("impersonator", "address")
    await verifier.close()


async def test_outside_ranges_not_said_to_be_complete_proves_nothing(config) -> None:
    url = RANGES["ClaudeBot"].url
    verifier = verifier_of(
        config, Published({url: {"prefixes": [{"ipv4Prefix": "216.73.216.0/22"}]}})
    )
    inside = await verifier.check(scope_of(CLAUDEBOT, client="216.73.216.9"))
    assert (inside.outcome, inside.method) == ("verified", "address")
    outside = await verifier.check(scope_of(CLAUDEBOT, client=OUTSIDE_PUBLIC))
    assert (outside.outcome, outside.method) == ("unchecked", None)
    await verifier.close()


async def test_a_file_that_does_not_load_calls_nobody_an_impersonator(config) -> None:
    clock = Clock()
    published = Published({RANGES["GPTBot"].url: FetchRefused("openai.com answered 503")})
    verifier = verifier_of(config, published, clock=clock)
    for _ in range(3):
        found = await verifier.check(scope_of(GPTBOT, client=OUTSIDE_PUBLIC))
        assert found.outcome == "unchecked" and found.method is None
    # Asked once: a fetch that failed is not tried again at every request.
    assert len(published.asked) == 1
    clock.now += verify.RETRY_AFTER + 1
    published.documents[RANGES["GPTBot"].url] = GPTBOT_RANGES
    assert (await verifier.check(scope_of(GPTBOT, client=OUTSIDE_PUBLIC))).outcome == "impersonator"
    assert len(published.asked) == 2
    await verifier.close()


async def test_ranges_are_kept_refreshed_and_dropped_when_too_old(config) -> None:
    clock = Clock()
    url = RANGES["GPTBot"].url
    published = Published({url: GPTBOT_RANGES})
    verifier = verifier_of(config, published, clock=clock)
    assert (await verifier.check(scope_of(GPTBOT, client=INSIDE))).outcome == "verified"
    # Past their time, the kept ranges still answer while the file is fetched again.
    clock.now += verify.RANGES_TTL + 1
    published.documents[url] = {"prefixes": [{"ipv4Prefix": "52.230.152.0/24"}]}
    assert (await verifier.check(scope_of(GPTBOT, client="20.125.66.82"))).outcome == "verified"
    await asyncio.sleep(0.01)
    assert len(published.asked) == 2
    moved = await verifier.check(scope_of(GPTBOT, client="52.230.152.7"))
    assert moved.outcome == "verified"
    # A file that stops loading is used a week more, then nobody is called anything by it.
    published.documents[url] = FetchRefused("gone")
    clock.now += verify.RANGES_TTL + verify.STALE_FOR + 10
    gone = await verifier.check(scope_of(GPTBOT, client="198.51.100.200"))
    assert gone.outcome == "unchecked"
    await verifier.close()


async def test_what_nothing_is_published_for_is_unchecked_and_fetches_nothing(config) -> None:
    published = Published()
    resolver = Names({}, {})
    verifier = verifier_of(config, published, resolver=resolver)
    for user_agent in (BYTESPIDER, BROWSER, "SomeNewBot/1.0", None):
        found = await verifier.check(scope_of(user_agent, client=OUTSIDE_PUBLIC))
        assert found.outcome == "unchecked" and found.method is None
    # An agent whose address is not known (a proxy not named as trusted) is checked against nothing.
    assert (await verifier.check(scope_of(GPTBOT, client="10.0.0.5"))).outcome == "unchecked"
    assert published.asked == [] and resolver.asked == []
    await verifier.close()


async def test_a_check_never_waits_past_its_time_and_never_raises(make_config) -> None:
    config = make_config(verification={"timeout": 0.05})
    published = Published({RANGES["GPTBot"].url: GPTBOT_RANGES})
    published.wait = 0.3
    verifier = verifier_of(config, published)
    started = time.monotonic()
    slow = await verifier.check(scope_of(GPTBOT, client=INSIDE))
    assert slow.outcome == "unchecked" and time.monotonic() - started < 0.25
    # The fetch went on for the next request.
    await asyncio.sleep(0.4)
    assert (await verifier.check(scope_of(GPTBOT, client=INSIDE))).outcome == "verified"

    class Broken:
        async def json(self, url: str) -> Any:
            raise RuntimeError("nobody foresaw this")

        async def close(self) -> None:
            return None

    broken = Verifier(config, fetcher=Broken())  # type: ignore[arg-type]
    assert (await broken.check(scope_of(GPTBOT, client=INSIDE))).outcome == "unchecked"
    await verifier.close()
    await broken.close()


# -- by name (forward-confirmed reverse DNS) ------------------------------------


CC_RANGES = {"prefixes": [{"ipv6Prefix": "2600:1f28:365:8000::/56"}]}
CC_ADDRESS = "18.97.14.84"
CC_NAME = "18-97-14-84.crawl.commoncrawl.org"


async def test_an_address_whose_name_is_the_companys_and_points_back_is_verified(config) -> None:
    resolver = Names({CC_ADDRESS: [CC_NAME + "."]}, {CC_NAME: [CC_ADDRESS]})
    verifier = verifier_of(config, Published({RANGES["CCBot"].url: CC_RANGES}), resolver=resolver)
    found = await verifier.check(scope_of(CCBOT, client=CC_ADDRESS))
    assert (found.outcome, found.method) == ("verified", "dns")
    await verifier.close()


@pytest.mark.parametrize(
    ("back", "forth"),
    [
        # No name at all.
        ({}, {}),
        # A name of the company's that does not point back: anyone writes their own reverse zone.
        ({OUTSIDE_PUBLIC: [CC_NAME]}, {CC_NAME: [CC_ADDRESS]}),
        # Names that only look like the company's.
        ({OUTSIDE_PUBLIC: ["x.crawl.commoncrawl.org.evil.example"]}, {}),
        (
            {OUTSIDE_PUBLIC: ["evilcrawl.commoncrawl.org"]},
            {"evilcrawl.commoncrawl.org": [OUTSIDE_PUBLIC]},
        ),
    ],
)
async def test_a_name_that_proves_nothing_makes_an_impersonator(config, back, forth) -> None:
    resolver = Names(back, forth)
    verifier = verifier_of(config, Published({RANGES["CCBot"].url: CC_RANGES}), resolver=resolver)
    found = await verifier.check(scope_of(CCBOT, client=OUTSIDE_PUBLIC))
    assert found.outcome == "impersonator"
    # A name outside the company's domain is never resolved forward.
    assert all(asked == OUTSIDE_PUBLIC or asked == CC_NAME for asked in resolver.asked)
    await verifier.close()


async def test_a_name_that_does_not_resolve_in_time_is_unchecked(config, monkeypatch) -> None:
    monkeypatch.setattr(verify, "DNS_SECONDS", 0.05)
    resolver = Names({}, {})
    resolver.wait = 0.5
    verifier = verifier_of(config, Published({RANGES["CCBot"].url: CC_RANGES}), resolver=resolver)
    found = await verifier.check(scope_of(CCBOT, client=OUTSIDE_PUBLIC))
    assert found.outcome == "unchecked"
    await verifier.close()


# -- by signature (Web Bot Auth) ------------------------------------------------


class Signing:
    """A signer with one key, and the directory it publishes."""

    def __init__(self) -> None:
        self.key = Ed25519PrivateKey.generate()
        raw = self.key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.x = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
        self.keyid = thumbprint(self.x)
        self.directory = {"keys": [{"kty": "OKP", "crv": "Ed25519", "x": self.x, "use": "sig"}]}

    def headers(
        self,
        *,
        now: float,
        authority: str = "shop.example",
        agent: str = CHATGPT,
        legacy: bool = False,
        keyid: str | None = None,
        created: int | None = None,
        expires: int | None = None,
        tag: str = "web-bot-auth",
    ) -> dict[str, str]:
        made = int(now) - 5 if created is None else created
        until = made + 300 if expires is None else expires
        covered = '"signature-agent"' if legacy else '"signature-agent";key="sig1"'
        agent_header = f'"{agent}"' if legacy else f'sig1="{agent}"'
        written = (
            f'("@authority" {covered});created={made};expires={until}'
            f';keyid="{keyid or self.keyid}";alg="ed25519";tag="{tag}"'
        )
        base = f'"@authority": {authority}\n{covered}: "{agent}"\n"@signature-params": {written}'
        signature = base64.b64encode(self.key.sign(base.encode())).decode()
        return {
            "signature-agent": agent_header,
            "signature-input": f"sig1={written}",
            "signature": f"sig1=:{signature}:",
        }


@pytest.fixture
def signing() -> Signing:
    return Signing()


def test_the_signature_base_is_the_one_of_rfc_9421() -> None:
    # RFC 9421, B.2.6: an Ed25519 signature over a request, with the key of B.1.4.
    signature_input = (
        'sig-b26=("date" "@method" "@path" "@authority" "content-type" "content-length")'
        ';created=1618884473;keyid="test-key-ed25519";tag="web-bot-auth"'
    )
    signed = verify.read_signature(signature_input, "sig-b26=:AAAA:")
    assert signed is not None
    sent = {
        "date": "Tue, 20 Apr 2021 02:07:55 GMT",
        "content-type": "application/json",
        "content-length": "18",
    }
    base = verify.signature_base(
        signed,
        method="post",
        scheme="https",
        authority="example.com",
        path="/foo",
        query="param=Value&Pet=dog",
        headers=sent.get,
    )
    assert base.decode() == (
        '"date": Tue, 20 Apr 2021 02:07:55 GMT\n'
        '"@method": POST\n'
        '"@path": /foo\n'
        '"@authority": example.com\n'
        '"content-type": application/json\n'
        '"content-length": 18\n'
        '"@signature-params": ("date" "@method" "@path" "@authority" "content-type" '
        '"content-length");created=1618884473;keyid="test-key-ed25519";tag="web-bot-auth"'
    )
    # The signature the RFC gives for that base, without the tag this test added to be read.
    rfc_base = base.decode().replace(';tag="web-bot-auth"', "").encode()
    rfc_signature = base64.b64decode(
        "wqcAqbmYJ2ji2glfAMaRy4gruYYnx2nEFN2HN6jrnDnQCK1u02Gb04v9EDgwUPiu4A0w6vuQv5lIp5WPpBKRCw=="
    )
    key = base64.urlsafe_b64decode("JrQLj5P_89iXES9-vFgrIy29clF9CC_oPPsw3c5D0bs=")
    assert verify._verifies(key, rfc_signature, rfc_base)
    assert not verify._verifies(key, rfc_signature, base)


@pytest.mark.parametrize("legacy", [False, True])
async def test_a_request_signed_by_a_known_signer_is_verified(config, signing, legacy) -> None:
    clock = Clock()
    published = Published({DIRECTORY: signing.directory})
    verifier = verifier_of(config, published, clock=clock)
    headers = signing.headers(now=clock.now, legacy=legacy)
    # Whatever its address and whatever its User-Agent says of a browser: the signature proves it.
    found = await verifier.check(scope_of(BROWSER, client=OUTSIDE_PUBLIC, headers=headers))
    assert (found.outcome, found.method, found.agent) == ("verified", "signature", "ChatGPT-Agent")
    named = await verifier.check(
        scope_of("Mozilla/5.0 (compatible; ChatGPT-User/1.0)", client=None, headers=headers)
    )
    assert (named.outcome, named.method, named.agent) == ("verified", "signature", "ChatGPT-User")
    assert published.asked == [DIRECTORY]
    await verifier.close()


async def test_a_signature_that_does_not_verify_is_an_impersonators(config, signing) -> None:
    clock = Clock()
    verifier = verifier_of(config, Published({DIRECTORY: signing.directory}), clock=clock)
    headers = signing.headers(now=clock.now)
    # Signed for this site, sent with another path covered? No: tampered outright.
    forged = dict(headers)
    forged["signature"] = "sig1=:" + base64.b64encode(b"\x01" * 64).decode() + ":"
    found = await verifier.check(scope_of(BROWSER, headers=forged))
    assert (found.outcome, found.method) == ("impersonator", "signature")
    # Someone else's key, under the signer's name.
    other = Signing()
    stolen_name = other.headers(now=clock.now)
    found = await verifier.check(scope_of(BROWSER, headers=stolen_name))
    assert (found.outcome, found.method) == ("impersonator", "signature")
    await verifier.close()


async def test_a_new_key_is_looked_for_once_not_at_every_request(config, signing) -> None:
    clock = Clock()
    published = Published({DIRECTORY: signing.directory})
    verifier = verifier_of(config, published, clock=clock)
    assert (
        await verifier.check(scope_of(headers=signing.headers(now=clock.now)))
    ).outcome == "verified"
    rotated = Signing()
    for _ in range(5):
        found = await verifier.check(scope_of(headers=rotated.headers(now=clock.now)))
        assert found.outcome == "impersonator"
    # The directory was read once more for the key it did not hold, not five times.
    assert len(published.asked) == 2
    published.documents[DIRECTORY] = rotated.directory
    clock.now += verify.KEYS_REFRESH_AT_MOST + 1
    found = await verifier.check(scope_of(headers=rotated.headers(now=clock.now)))
    assert found.outcome == "verified"
    await verifier.close()


async def test_a_true_signature_out_of_its_time_or_for_another_host_proves_nothing(
    config, signing
) -> None:
    clock = Clock()
    verifier = verifier_of(config, Published({DIRECTORY: signing.directory}), clock=clock)
    now = int(clock.now)
    expired = signing.headers(now=clock.now, created=now - 4000, expires=now - 3000)
    early = signing.headers(now=clock.now, created=now + 3000, expires=now + 4000)
    long = signing.headers(now=clock.now, created=now - 5, expires=now + 30 * 24 * 3600)
    # A request signed for another site and sent here again, with that site's name as Host.
    elsewhere = signing.headers(now=clock.now, authority="other.example")
    untagged = signing.headers(now=clock.now, tag="something-else")
    for headers in (expired, early, long, {**elsewhere, "host": "other.example"}, untagged):
        found = await verifier.check(scope_of(BROWSER, client=OUTSIDE_PUBLIC, headers=headers))
        assert found.outcome == "unchecked", headers
    # Sent here under this site's own name, the signature for another host does not verify.
    replayed = await verifier.check(scope_of(BROWSER, headers=elsewhere))
    assert replayed.outcome == "impersonator"
    await verifier.close()


@pytest.mark.parametrize(
    "agent",
    [
        "https://evil.example",
        "https://169.254.169.254/latest/meta-data",
        "http://localhost:8080",
        "https://chatgpt.com.evil.example",
        "https://chatgpt.com@evil.example",
        "data:application/http-message-signatures-directory+json,{}",
        "file:///etc/passwd",
    ],
)
async def test_what_signature_agent_says_is_never_fetched(config, signing, agent: str) -> None:
    clock = Clock()
    published = Published({DIRECTORY: signing.directory})
    verifier = verifier_of(config, published, clock=clock)
    for legacy in (False, True):
        headers = signing.headers(now=clock.now, agent=agent, legacy=legacy)
        found = await verifier.check(scope_of(BROWSER, client=OUTSIDE_PUBLIC, headers=headers))
        assert found.outcome == "unchecked"
    # Not the address the request named, and no other either: the signer is not a known one.
    assert published.asked == []
    await verifier.close()


async def test_signature_headers_that_cannot_be_read_are_unchecked(config, signing) -> None:
    clock = Clock()
    published = Published({DIRECTORY: FetchRefused("down")})
    verifier = verifier_of(config, published, clock=clock)
    good = signing.headers(now=clock.now)
    # The signer's keys could not be read: nobody is called an impersonator.
    assert (await verifier.check(scope_of(BROWSER, headers=good))).outcome == "unchecked"
    for broken in (
        {**good, "signature-input": 'sig1=("@authority";tag="web-bot-auth"'},
        {**good, "signature-input": "web-bot-auth" + "x" * 5000},
        {**good, "signature": "sig1=:not base64!:"},
        {**good, "signature": "other=:AAAA:"},
        {
            **good,
            "signature-input": 'sig1=("@query-param";name="a" "signature-agent")'
            ';created=1;expires=2;keyid="k";tag="web-bot-auth"',
        },
        {"signature-input": good["signature-input"], "signature": good["signature"]},
    ):
        assert (await verifier.check(scope_of(BROWSER, headers=broken))).outcome == "unchecked"
    await verifier.close()


async def test_signed_by_one_company_and_named_as_anothers_is_checked_as_named(
    config, signing
) -> None:
    clock = Clock()
    url = RANGES["ClaudeBot"].url
    published = Published(
        {DIRECTORY: signing.directory, url: {"prefixes": [{"ipv4Prefix": "216.73.216.0/22"}]}}
    )
    verifier = verifier_of(config, published, clock=clock)
    headers = signing.headers(now=clock.now)
    found = await verifier.check(scope_of(CLAUDEBOT, client=OUTSIDE_PUBLIC, headers=headers))
    # The signature is not Anthropic's: the name ClaudeBot is not proven by it.
    assert found.outcome == "unchecked"
    await verifier.close()


# -- in the middleware ----------------------------------------------------------


class Recorder:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def record(self, event: dict[str, Any]) -> None:
        self.events.append(event)


def make_site() -> tuple[Starlette, list[Request]]:
    seen: list[Request] = []

    async def page(request: Request) -> Response:
        seen.append(request)
        return HTMLResponse("<!doctype html><title>Shop</title><body><h1>Tea</h1></body>")

    return Starlette(routes=[Route("/{path:path}", page, methods=["GET", "HEAD", "POST"])]), seen


def client_of(app, address: str) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(address, 4711))
    return httpx.AsyncClient(transport=transport, base_url="https://shop.example")


async def test_each_event_says_what_was_found_and_how(make_config, signing) -> None:
    site, _ = make_site()
    recorder = Recorder()
    config = make_config()
    clock = Clock()
    verifier = verifier_of(
        config,
        Published({RANGES["GPTBot"].url: GPTBOT_RANGES, DIRECTORY: signing.directory}),
        clock=clock,
    )
    app = AgentServerMiddleware(site, config, reporter=recorder, verifier=verifier)  # type: ignore[arg-type]
    async with client_of(app, INSIDE) as client:
        assert (await client.get("/tea", headers={"user-agent": GPTBOT})).status_code == 200
        await client.get("/tea", headers={"user-agent": BYTESPIDER})
        await client.get("/tea", headers={"user-agent": BROWSER})  # a person: no event
        await client.get("/tea", headers={"user-agent": BROWSER, **signing.headers(now=clock.now)})
    async with client_of(app, OUTSIDE_PUBLIC) as client:
        assert (await client.get("/tea", headers={"user-agent": GPTBOT})).status_code == 200
        await client.post("/mcp", headers={"user-agent": GPTBOT}, json={})
    said = [
        (e["kind"], e["agent"], e["verified"], e.get("identity"), e.get("method"))
        for e in recorder.events
    ]
    assert said == [
        ("page.read", "GPTBot", True, "verified", "address"),
        ("page.read", "Bytespider", False, "unchecked", None),
        ("page.read", "ChatGPT-Agent", True, "verified", "signature"),
        ("page.read", "GPTBot", False, "impersonator", "address"),
        ("mcp.call", "GPTBot", False, "impersonator", "address"),
    ]
    # Never an address, a header or a signature in an event.
    assert INSIDE not in json.dumps(recorder.events) and "sig1" not in json.dumps(recorder.events)
    assert all(
        set(e)
        <= {
            "at",
            "kind",
            "path",
            "status",
            "agent",
            "verified",
            "identity",
            "method",
            "markdown",
            "ms",
        }
        for e in recorder.events
    )
    await verifier.close()


async def test_an_impersonator_is_served_unless_the_site_refuses_them(make_config) -> None:
    published = Published({RANGES["GPTBot"].url: GPTBOT_RANGES})
    site, seen = make_site()
    served = make_config()
    app = AgentServerMiddleware(
        site, served, reporter=Recorder(), verifier=verifier_of(served, published)
    )  # type: ignore[arg-type]
    async with client_of(app, OUTSIDE_PUBLIC) as client:
        assert (await client.get("/tea", headers={"user-agent": GPTBOT})).status_code == 200
    assert len(seen) == 1

    site, seen = make_site()
    recorder = Recorder()
    refusing = make_config(verification={"refuse_impersonators": True})
    verifier = verifier_of(refusing, published)
    app = AgentServerMiddleware(site, refusing, reporter=recorder, verifier=verifier)  # type: ignore[arg-type]
    async with client_of(app, OUTSIDE_PUBLIC) as client:
        for path in ("/tea", "/tea.md", "/llms.txt", "/api/products", "/mcp"):
            refused = await client.get(path, headers={"user-agent": GPTBOT})
            assert refused.status_code == 403 and "GPTBot" in refused.text, path
        assert (await client.head("/tea", headers={"user-agent": GPTBOT})).text == ""
        robots = await client.get("/robots.txt", headers={"user-agent": GPTBOT})
        assert robots.status_code == 200
        # A person, and an agent nothing is published for, are served.
        assert (await client.get("/tea", headers={"user-agent": BROWSER})).status_code == 200
        assert (await client.get("/tea", headers={"user-agent": BYTESPIDER})).status_code == 200
    assert len(seen) == 2
    async with client_of(app, INSIDE) as client:
        assert (await client.get("/tea", headers={"user-agent": GPTBOT})).status_code == 200
    refusals = [event for event in recorder.events if event["kind"] == "agent.refused"]
    assert len(refusals) == 6
    assert refusals[0] == {
        "at": refusals[0]["at"],
        "kind": "agent.refused",
        "path": "/tea",
        "status": 403,
        "agent": "GPTBot",
        "verified": False,
        "identity": "impersonator",
        "method": "address",
        "ms": refusals[0]["ms"],
    }
    await verifier.close()


async def test_a_check_that_cannot_be_made_refuses_nobody(make_config) -> None:
    site, seen = make_site()
    config = make_config(verification={"refuse_impersonators": True})
    # The ranges do not load; the keys neither.
    verifier = verifier_of(config, Published())
    app = AgentServerMiddleware(site, config, verifier=verifier)  # type: ignore[arg-type]
    async with client_of(app, OUTSIDE_PUBLIC) as client:
        assert (await client.get("/tea", headers={"user-agent": GPTBOT})).status_code == 200
    # Behind a proxy that is not named as trusted, every agent comes from the proxy's address.
    async with client_of(app, "10.0.0.2") as client:
        assert (await client.get("/tea", headers={"user-agent": GPTBOT})).status_code == 200

    class Raising(Verifier):
        async def _check(self, scope, family):
            raise RuntimeError("nobody foresaw this")

    broken = Raising(config, fetcher=Published())  # type: ignore[arg-type]
    app = AgentServerMiddleware(site, config, verifier=broken)
    async with client_of(app, OUTSIDE_PUBLIC) as client:
        assert (await client.get("/tea", headers={"user-agent": GPTBOT})).status_code == 200
    assert len(seen) == 3
    await verifier.close()
    await broken.close()


async def test_a_forwarded_address_counts_only_from_a_trusted_proxy(make_config) -> None:
    published = Published({RANGES["GPTBot"].url: GPTBOT_RANGES})
    site, _ = make_site()
    claims = {"user-agent": GPTBOT, "x-forwarded-for": INSIDE}

    # No proxy is trusted: a caller that writes an OpenAI address in the header is not believed.
    alone = make_config(verification={"refuse_impersonators": True})
    verifier = verifier_of(alone, published)
    app = AgentServerMiddleware(site, alone, verifier=verifier)  # type: ignore[arg-type]
    async with client_of(app, OUTSIDE_PUBLIC) as client:
        assert (await client.get("/tea", headers=claims)).status_code == 403
    await verifier.close()

    # Behind a trusted proxy, the address it adds is the caller's; what the caller wrote is not.
    behind = make_config(
        verification={"refuse_impersonators": True}, proxy={"trusted_proxies": ["10.0.0.0/8"]}
    )
    verifier = verifier_of(behind, published)
    app = AgentServerMiddleware(site, behind, verifier=verifier)  # type: ignore[arg-type]
    async with client_of(app, "10.0.0.2") as client:
        assert (await client.get("/tea", headers=claims)).status_code == 200
        spoofed = {"user-agent": GPTBOT, "x-forwarded-for": f"{INSIDE}, {OUTSIDE_PUBLIC}"}
        assert (await client.get("/tea", headers=spoofed)).status_code == 403
    # The same header from a peer that is not the trusted proxy is not read.
    async with client_of(app, OUTSIDE_PUBLIC) as client:
        assert (await client.get("/tea", headers=claims)).status_code == 403
    await verifier.close()


def test_verification_runs_only_when_something_reads_it(make_config, monkeypatch) -> None:
    assert verifier_from_config(make_config(), reporting=False) is None
    assert verifier_from_config(make_config(), reporting=True) is not None
    refusing = make_config(verification={"refuse_impersonators": True})
    assert verifier_from_config(refusing, reporting=False) is not None
    off = make_config(verification={"enabled": False, "refuse_impersonators": True})
    assert verifier_from_config(off, reporting=True) is None
    site, _ = make_site()
    assert AgentServerMiddleware(site, make_config()).verifier is None
    for bad in ({"timeout": 0}, {"timeout": 60}, {"refuse": True}):
        with pytest.raises(ValueError):
            make_config(verification=bad)


# -- reporting to a receiver that does not take identity yet ---------------------


class Receiver:
    """A reporting address: an old one refuses the fields it does not know."""

    def __init__(self, *, takes_identity: bool) -> None:
        self.takes_identity = takes_identity
        self.bodies: list[dict[str, Any]] = []

    async def receive(self, request: Request) -> Response:
        body = await request.json()
        self.bodies.append(body)
        if not self.takes_identity:
            if any("identity" in event or "method" in event for event in body["events"]):
                return JSONResponse(
                    {"detail": "events.0.identity: Extra inputs are not permitted"}, 422
                )
            return JSONResponse({"accepted": len(body["events"])}, 202)
        return JSONResponse({"accepted": len(body["events"]), "identity": True}, 202)

    def app(self) -> Starlette:
        return Starlette(routes=[Route("/events", self.receive, methods=["POST"])])


def test_an_event_without_identity_is_what_an_older_receiver_takes() -> None:
    verified = make_event(
        "page.read", "/p", 200, "GPTBot", ms=1, identity=Identity("verified", "address")
    )
    assert verified["verified"] is True and verified["identity"] == "verified"
    assert verified["method"] == "address"
    unchecked = make_event("page.read", "/p", 200, "GPTBot", ms=1, identity=Identity())
    assert unchecked["identity"] == "unchecked" and "method" not in unchecked
    # Verification off: the event is the one of the releases before.
    plain = make_event("page.read", "/p", 200, "GPTBot", ms=1)
    assert set(plain) == {"at", "kind", "path", "status", "agent", "verified", "ms", "markdown"} - {
        "markdown"
    }
    assert without_identity([verified]) == [
        {k: v for k, v in verified.items() if k not in ("identity", "method")}
    ]


async def test_an_older_receiver_gets_the_same_batch_without_identity_and_loses_nothing(
    make_config, monkeypatch
) -> None:
    monkeypatch.setenv("DATALAYER_AGENT_SERVER_KEY", "dlsk_" + "a" * 40)
    config = make_config(report={"url": "https://receiver.example/events"})
    receiver = Receiver(takes_identity=False)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=receiver.app()))
    reporter = Reporter(config.report, config.origin, client=client, interval=60)
    found = Identity("impersonator", "address")
    reporter.record(make_event("page.read", "/a", 200, "GPTBot", ms=1, identity=found))
    assert await reporter._send_one() is True
    # Refused whole with the fields, taken at once without them, under the same batch id.
    assert [("identity" in body["events"][0]) for body in receiver.bodies] == [True, False]
    assert receiver.bodies[0]["batch_id"] == receiver.bodies[1]["batch_id"]
    assert reporter.plain is True and reporter.sent == 1 and reporter.dropped == 0
    # From then on a batch goes once, without the fields.
    reporter.record(make_event("page.read", "/b", 200, "GPTBot", ms=1, identity=found))
    assert await reporter._send_one() is True
    assert len(receiver.bodies) == 3 and "identity" not in receiver.bodies[2]["events"][0]
    assert receiver.bodies[2]["events"][0]["verified"] is False
    # The receiver is updated: its answer says so, and the next batch carries the fields again.
    receiver.takes_identity = True
    reporter.record(make_event("page.read", "/c", 200, "GPTBot", ms=1, identity=found))
    assert await reporter._send_one() is True
    assert reporter.plain is False
    reporter.record(make_event("page.read", "/d", 200, "GPTBot", ms=1, identity=found))
    assert await reporter._send_one() is True
    assert receiver.bodies[-1]["events"][0]["identity"] == "impersonator"
    assert reporter.sent == 4 and reporter.dropped == 0
    await reporter.close()


async def test_a_batch_refused_for_another_reason_is_still_dropped(
    make_config, monkeypatch
) -> None:
    monkeypatch.setenv("DATALAYER_AGENT_SERVER_KEY", "dlsk_" + "a" * 40)
    config = make_config(report={"url": "https://receiver.example/events"})
    calls: list[dict[str, Any]] = []

    def refuse(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(422, json={"detail": "events.0.at: within the last 48 hours."})

    client = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    reporter = Reporter(config.report, config.origin, client=client, interval=60)
    reporter.record(make_event("page.read", "/a", 200, "GPTBot", ms=1, identity=Identity()))
    assert await reporter._send_one() is True
    # Tried with and without; refused both ways, it is dropped, and the receiver is not
    # taken for an older one.
    assert len(calls) == 2 and reporter.dropped == 1 and reporter.plain is False
    await reporter.close()


def test_only_the_published_hosts_are_ever_fetched() -> None:
    assert ALLOWED_HOSTS == {
        "openai.com",
        "chatgpt.com",
        "claude.com",
        "www.perplexity.ai",
        "index.commoncrawl.org",
        "amzndevresources.com",
        "mistral.ai",
        "duckduckgo.com",
    }

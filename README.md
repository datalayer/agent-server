<!--
  ~ Copyright (c) 2025-2026 Datalayer, Inc.
  ~
  ~ BSD 3-Clause License
-->

[![Datalayer](https://images.datalayer.io/legacy/datalayer-25.svg)](https://datalayer.ai)

[![Become a Sponsor](https://img.shields.io/static/v1?label=Become%20a%20Sponsor&message=%E2%9D%A4&logo=GitHub&style=flat&color=1ABC9C)](https://github.com/sponsors/datalayer)

# 🤖 🛎️ Agent Server

[![PyPI - Version](https://img.shields.io/pypi/v/datalayer_agent_server)](https://pypi.org/project/datalayer_agent_server)

## Put an Agent Server in front of your site

The Agent Server is put in front of the website and the API you already have, without rebuilding them. It gives AI agents a way to find your site, read it, and call your API, and it decides every call an agent makes by your policy.

- **Discovery**: it serves `llms.txt`, a `robots.txt` naming the AI crawlers you let in, an API catalog (RFC 9727) and an MCP server card.
- **Accessibility**: it publishes your OpenAPI description at `/openapi.json`, pointed at your public address.
- **Usability**: it turns each operation of your API into an MCP tool, at `/mcp`.
- **The Gate**: every request under your API prefix, and every MCP tool call, is decided by an [agent-shield](https://pypi.org/project/datalayer-agent-shield/) policy before it reaches your site: allow, ask a person for an approval, or deny. Every decision is recorded; refused calls and pending approvals are counted.
- **Markdown for agents**: an agent that asks for Markdown (`Accept: text/markdown`, or the page's address with `.md` added) gets your page converted from its HTML. People get the page as it is.
- **Reporting** (optional): what AI agents read and call on your site can be sent, as small events, to a reporting address you name. Nothing is sent unless you configure it.
- **Agent enrichment** (optional): the Agent Server enriches the pages it serves with your agent, adding its embed tag before `</body>` of the pages people fetch. Off unless you switch it on.

Your own pages are never gated: only requests under the API prefix are.

### Install

```bash
pip install datalayer_agent_server
```

### The commands: `agent-server …` or `agent server …`

The package installs the `agent-server` command. Installed beside the `agent` CLI, the same commands also appear as `agent server …`, and beside the Datalayer CLI as `datalayer agent-server …`: nothing to configure, the package announces itself to those CLIs when it is installed.

```bash
agent-server site check --config agent-server.yaml
agent server site check --config agent-server.yaml      # the same command
agent --help                                             # lists: server  Put an agent server in front of your website and API.
```

### Two ways to run it

**As a middleware inside your own app** (any ASGI app: FastAPI, Starlette…):

```python
from fastapi import FastAPI

from agent_server.site import AgentServerMiddleware, load_config

app = FastAPI()
app.add_middleware(AgentServerMiddleware, config=load_config("agent-server.yaml"))
```

**As a proxy in front of your site**, whatever it is built with:

```bash
agent-server site check --config agent-server.yaml   # what it will serve, or why the file is refused
agent-server proxy --config agent-server.yaml        # listens on 0.0.0.0:8770, forwards to `upstream`
agent server proxy --config agent-server.yaml        # the same, from the `agent` CLI
```

The proxy can also be run with uvicorn: `AGENT_SERVER_CONFIG=agent-server.yaml uvicorn --factory agent_server.site.proxy:app_from_env --no-proxy-headers` (without `--no-proxy-headers`, uvicorn would take the caller's address from `X-Forwarded-For` itself, before the proxy decides whom to believe).

### `agent-server.yaml`

```yaml
name: Acme Shop
description: Tea and coffee, delivered in Belgium.
# Your public address, as agents reach it.
origin: https://shop.example.com
# Proxy mode only: the site the Agent Server forwards to.
upstream: http://127.0.0.1:8000
# Optional: your OpenAPI 3 description (JSON or YAML), read from this file's folder.
openapi: openapi.yaml
# Required: no policy, no start.
policy: policy.yaml
channels:
  web: true   # llms.txt, robots.txt, /.well-known/…, /openapi.json
  api: true   # requests under api_prefix pass the Gate
  mcp: true   # the MCP endpoint at mcp_path
api_prefix: /api
mcp_path: /mcp
pages:
  - title: Catalogue
    url: /products
    description: Every tea and coffee we sell, with prices.
  - title: Delivery
    url: /delivery
# Without `crawlers`, robots.txt lets in the AI search and assistant fetchers
# (OAI-SearchBot, ChatGPT-User, Claude-SearchBot, Claude-User, PerplexityBot,
# Perplexity-User, meta-externalfetcher, MistralAI-User, DuckAssistBot).
crawlers:
  allow: [OAI-SearchBot, ChatGPT-User, Claude-SearchBot, Claude-User, PerplexityBot, Perplexity-User]
  deny: [GPTBot, CCBot]
  enforce: false             # true: a request naming a denied crawler is answered 403 (robots.txt stays readable)
# Optional: Markdown you wrote yourself for a page, sent to agents in place of
# its conversion (files beside this one).
markdown_pages:
  /pricing: pricing.md
sitemap: https://shop.example.com/sitemap.xml
# The request headers the proxy forwards. Credentials (authorization, cookie)
# are not forwarded unless you list them here.
forward_headers: [accept, accept-language, content-type, user-agent]
# Optional: every decision appended to this file, one JSON object a line.
activity_log: activity.jsonl
# The proxy's limits (these are the defaults).
proxy:
  trusted_proxies: []        # CIDRs of proxies in front of this one; none: X-Forwarded-* replaced
  max_body: 26214400         # 25 MiB: a larger request body is answered 413
  max_connections: 100       # connections to the upstream open at once
  timeouts: {connect: 5, read: 60, write: 60, total: 300}   # seconds
# The Gate's limits on the bodies it reads (these are the defaults).
gate:
  max_body: 10485760         # 10 MiB: one gated body; larger is answered 413
  max_buffered: 67108864     # 64 MiB: all gated bodies held at once; past it, 503
# Pages as Markdown for the agents that ask (on unless set to false), up to
# this many bytes of HTML; a larger page is sent as HTML.
markdown: true
markdown_max_html: 2097152
# Optional: report what AI agents do on the site. The key is read from the
# environment variable named here, never written in this file.
report:
  url: https://reports.example.com/api/ai-agents/v1/server/site-events
  key_env: DATALAYER_AGENT_SERVER_KEY
# Optional: agent enrichment, off unless enabled (see Agent enrichment below).
enrichment:
  enabled: false
```

Every key is checked: a key the file does not know, a missing policy, or a policy file that cannot be read stops the Agent Server with one sentence naming the file.

`openapi.yaml` (excerpt): an operation may say what kind of action it is with `x-agent-action` (`read`, `write`, `send`, `buy`, `delete` or `execute`). Without it, `GET`, `HEAD` and `OPTIONS` are `read`, `DELETE` is `delete`, and `POST`, `PUT` and `PATCH` are `write`.

```yaml
openapi: 3.1.0
info: {title: Acme Shop, version: "1"}
paths:
  /api/products:
    get:
      operationId: listProducts
      summary: List the products
      parameters:
        - {name: q, in: query, schema: {type: string}}
  /api/orders/{id}/refund:
    post:
      operationId: refundOrder
      summary: Refund an order
      x-agent-action: buy
      parameters:
        - {name: id, in: path, required: true, schema: {type: string}}
```

`policy.yaml`, an agent-shield policy: the first rule that matches decides; a call no rule names is asked about.

```yaml
scope: organization
rules:
  - name: refunds
    decision: ask
    classes: [buy]
    reason: a person approves every refund
  - name: no-deletes
    decision: deny
    classes: [delete]
    reason: orders are cancelled by our staff
  - name: reading
    decision: allow
    classes: [read]
  - name: orders
    decision: allow
    classes: [write]
    paths: ["/api/orders"]
```

A rule's `paths` are globs on the HTTP path, so they match an API call and the MCP tool call made of the same operation alike.

### What is served where

| Path | Served when | What it is |
| --- | --- | --- |
| `/llms.txt` | `web` | The site's name and description, its pages, and the agent addresses ([llmstxt.org](https://llmstxt.org)). |
| `/robots.txt` | `web` | One group for the crawlers allowed, one for those denied, and the sitemap if set. |
| `/.well-known/api-catalog` | `web` and `api` | RFC 9727 linkset: the API and its description. |
| `/.well-known/mcp/server-card.json` | `web` and `mcp` | The MCP endpoint, its transport and its tools. |
| `/openapi.json` | `web`, `api` and `openapi` set | Your OpenAPI description, its server set to `origin`. |
| `mcp_path` (`/mcp`) | `mcp` | The MCP endpoint: one tool per operation under `api_prefix`. |
| everything under `api_prefix` (`/api`) | `api` | Your API, behind the Gate. |
| a page asked for as Markdown, or its address with `.md` added | `markdown` | The page converted from its HTML, for agents. |
| a page a person fetches | `enrichment.enabled` | Your page, with your agent's embed tag added before `</body>`. |
| everything else | always | Your site, untouched. |

The discovery documents replace any your site serves at the same paths (your own `robots.txt` included) while `web` is on. A channel switched off is not served: its paths reach your site as they would without the Agent Server, and with `api` off, requests under `api_prefix` are not gated. A WebSocket under `api_prefix` is closed while `api` is on.

An address that could reach your API when read leniently, but is not written plainly (`/API/orders`, `//api/orders`, `/x/../api/orders`, `/api;x/orders`, `/api./orders`, encoded dots or slashes), is answered `400` with the plain address to call: the Gate decides the address your site serves, never another spelling of it.

### What the proxy sends upstream

The caller's address goes upstream as `X-Forwarded-For` and `Forwarded`, with your public scheme and host as `X-Forwarded-Proto` and `X-Forwarded-Host`; what a caller sends under those names is replaced, unless it comes from one of `proxy.trusted_proxies`. A redirect your site sends to its own internal address is made one to your public address; a cookie whose `Domain` names the internal host is sent without that `Domain` (so it stays on the public host, not on every subdomain). Request bodies, the time a request takes and the connections open to the upstream are bounded (`proxy.*`, `gate.*`): `413`, `503` or `504` past them.

### Markdown for agents

A request for one of your pages that ranks `text/markdown` above `text/html` in its `Accept` header, or that asks for the page's address with `.md` added (`/products.md` for `/products`, `/index.html.md` for `/`), is answered with the page converted to Markdown (`Content-Type: text/markdown; charset=utf-8`, `Vary: Accept`). The headings, paragraphs, links (made absolute), lists, tables, quotes and code are kept; scripts, styles, forms, the navigation, the banner and the footer are dropped, and only `<main>` is kept when the page has one. Only `200` HTML answers are converted, up to `markdown_max_html`; anything else is passed on as it is. Your own `.md` files are served as they are. The API, the MCP endpoint and the discovery documents are never converted. `llms.txt` links your pages by their `.md` address. `markdown: false` turns it off.

```bash
curl -H 'Accept: text/markdown' https://shop.example.com/products
```

### Agent enrichment

With an `enrichment` block switched on, the Agent Server enriches the pages it serves with your agent: it adds the agent's embed tag (a script and an element) once, before `</body>`, in the proxy and in the middleware alike.

```yaml
enrichment:
  enabled: true
  html: |
    <script src="https://agents.example.com/embed/agent.js" async></script>
    <example-agent agent="01JABCDEFGHJKMNPQRSTVWXYZ0"></example-agent>
  agent: Shop assistant            # said by `site check` and the console
  paths: {include: ["/*"], exclude: ["/checkout/*"]}
  agents: false                    # true: the pages agents fetch are enriched too
  csp: skip                        # or report
```

The tag is given as `html`, or as `script`, `element`, `agent` and `attributes`, which the Agent Server writes with every attribute escaped. It is checked when the file is read (an `https` script, no `javascript:` address, no `on…` attribute, at most 16,384 characters), and nothing of a request is ever written into it.

Only a `GET` for a path named by `paths`, from a person's browser (not a known AI agent's `User-Agent`, not a request for Markdown), answered `200` as uncompressed `text/html` with a `</body>`, is enriched. The upstream is asked with `Accept-Encoding: identity`; a compressed answer is never decoded or touched. `HEAD`, `Range` requests, redirects, `304`, error pages, pages larger than `enrichment.max_html`, pages that say `Cache-Control: no-transform`, pages that already hold the tag, and the Agent Server's own addresses are passed on as they are. An enriched page gets its new `Content-Length`, loses `ETag`, `Content-MD5` and `Accept-Ranges`, and says `Vary: Accept, User-Agent`.

A page's Content-Security-Policy is never rewritten: when it would stop the script, the page is not enriched (`csp: skip`) and one line of the log names the directive to add. See [Agent enrichment](https://agent-server.datalayer.tech/enrichment) for the Content-Security-Policy rules, caches and CDNs, and how to check it with `curl`.

### Reporting what agents do

With a `report` block, the Agent Server sends what AI agents did on your site to the `url` it names, with the site key (`dlsk_…`) from the environment variable `DATALAYER_AGENT_SERVER_KEY`, or the one `key_env` names (a block whose variable is not set stops the server with a sentence saying so). Each request an AI agent makes, and every call under the API prefix and to the MCP endpoint, becomes one event:

```json
{"at": "2026-12-15T05:15:04.228Z", "kind": "page.read", "path": "/products", "status": 200,
 "agent": "GPTBot", "verified": true, "identity": "verified", "method": "address",
 "markdown": false, "ms": 4}
```

`kind` is `page.read`, `file.served`, `api.call`, `mcp.call` or `agent.refused`; an API or MCP call carries the policy's `decision`, an MCP call its `tool`. `identity` says whether the request comes from the agent it names (`verified`, `impersonator` or `unchecked`) and `method` by which proof (`signature`: Web Bot Auth; `address`: the addresses its company publishes; `dns`: reverse DNS): see [Verified agents](https://agent-server.datalayer.tech/verification). With `verification.refuse_impersonators`, an impersonator is answered `403`. An event never carries a query string, a request or response body, a header, an IP address, a cookie, a user identifier or a tool's arguments. People's page views are never reported. A request is an AI agent's when its `User-Agent` names a known AI agent family (`agent_server/site/agents.py`: GPTBot, ChatGPT-User, ClaudeBot, PerplexityBot…), when it asks for Markdown, or when it calls the MCP endpoint. Events are sent in the background, in batches; a failure to report is logged and never slows or breaks a request. A refused key (`401`, `403`) is tried again every 15 minutes and said once in the log; events older than 2 days are not sent, and a retried batch keeps its `batch_id` so it is counted once. See [Reporting](https://agent-server.datalayer.tech/reporting) for the request and the delivery rules.

### How a decision reads

An allowed call reaches your site and its answer comes back as it is.

A call the policy asks about is answered `403`:

```json
{"error": "approval_required", "approval": {"id": "mwtB7oDDtKAMNs0LQcb4LjpV"},
 "reason": "POST (/api/orders/1/refund): ask me first — organization rule 'refunds' (a person approves every refund)"}
```

Once a person has granted the approval, the agent sends the same call again with the header `Agent-Approval: mwtB7oDDtKAMNs0LQcb4LjpV`. It goes through once. The approval holds for that call only: the same method, URL, body (or tool and arguments) and caller. Retried before it is granted, the answer is still `approval_required`; refused, or used already, the call is denied.

A denied call is answered `403`:

```json
{"error": "denied", "reason": "DELETE (/api/orders/1): leave it to me — organization rule 'no-deletes' (orders are cancelled by our staff)"}
```

Over MCP, the same three answers are tool results: the site's answer as text (`isError` when its status is 400 or more), or `isError` with a `structuredContent` of `{"error": "approval_required", "approval": {"id": …}, "reason": …}` or `{"error": "denied", "reason": …}`. The retry carries the approval id in the call's `_meta` (`{"agent-approval": "<id>"}`) or in the `Agent-Approval` header.

If the policy cannot be evaluated, the call is denied with the reason `the decision failed`: the Gate never lets a call through because it could not decide it.

Approvals are granted or refused from [the console](#the-console), or from Python, on the Gate the middleware holds:

```python
middleware = AgentServerMiddleware(app, config=load_config("agent-server.yaml"))
for approval in middleware.gate.approvals.pending():
    print(approval.id, approval.request, approval.reason)
middleware.gate.approvals.grant("mwtB7oDDtKAMNs0LQcb4LjpV")
print(middleware.gate.counts())  # {'allow': 12, 'ask': 1, 'deny': 3, 'pending': 0}
```

The activity log records, for every decision: the time, the channel, the method, the path (not the query), the tool and the names of its arguments (not their values), the caller, the action class, the verdict, the reason and the rule. It never records header values or request bodies.

### Who is calling

The Agent Server does not read or verify tokens. Pass `identify`, a function from the ASGI scope to the caller's identity (or `None` for an anonymous caller); the identity is given to the policy as an `agent` subject and recorded:

```python
app.add_middleware(AgentServerMiddleware, config=config, identify=lambda scope: my_verified_caller(scope))
```

### The console

The console is a page for the operator of one Agent Server. It shows:

- **Overview**: the site's name, its public address and the upstream it forwards to, which channels are on, and four figures: calls allowed, calls held for a person, calls refused, approvals waiting;
- **Approvals**: each call waiting for a person (the method and path or the tool, the caller, the names of its arguments, how long it has waited, the policy's reason) with **Grant** and **Refuse**, then the approvals decided recently;
- **Actions**: each operation under the API prefix, as an MCP tool, with its method, path and class, and what the policy decides for it now. These answers are read from the policy: they are not calls, they are not recorded, and they make no approval;
- **Addresses**: each discovery document, the MCP endpoint and the API, each a link with a copy button;
- **Activity**: the last decisions, newest first, with the time, the channel, the call, the verdict and its reason.

The page reads the server again every few seconds while its tab is shown. Its colours follow the system's light or dark mode.

Start it beside the proxy, on another port:

```bash
agent-server proxy --config agent-server.yaml --console-port 8771
# Console on http://localhost:8771/ (never on the public site)
```

The console is a separate server in the same process, sharing the proxy's Gate: the approvals you grant there are the ones the proxy honours. It is never served on the public site: nothing under the proxy's address reaches it. Without `--console-port` there is no console.

It listens on `127.0.0.1` by default (`agent-server site check` says so) and then answers only requests addressed to this machine by name (`localhost`, `127.0.0.1`, `[::1]`). To reach it from another machine, bind it elsewhere with `--console-host` and give it a token, with `--console-token` or `AGENT_SERVER_CONSOLE_TOKEN`; without a token the command stops with a sentence saying so. With a token, every request carries it: `Authorization: Bearer <token>` for the JSON routes, or open `http://<host>:8771/?token=<token>` once in a browser, which sets an HttpOnly, SameSite=Strict cookie and loads the page again without the token in the address. Grant and refuse are `POST` only, and a `POST` from another site is refused. The console speaks plain HTTP: put it behind TLS if it leaves the machine.

Its JSON routes, for scripts:

| Route | What it answers |
| --- | --- |
| `GET /api/state` | The site, its channels, documents and addresses, the actions with what the policy decides for each, the counts, whether pages are served as Markdown, agent enrichment (`enrichment`: on or off, the agent, the pages), and reporting's status (`reporting`: on or off, the host, the last delivery, the events sent, dropped and waiting), which the page shows too. |
| `GET /api/approvals` | The pending approvals, newest first, then the recently decided ones. |
| `POST /api/approvals/{id}/grant` | Grants a pending approval (`409` if it was already decided, `404` if unknown). |
| `POST /api/approvals/{id}/refuse` | Refuses it. |
| `GET /api/activity?limit=100` | The last decisions, newest first. |

With the middleware, serve the console yourself, on a port of its own, over the same Gate:

```python
import uvicorn

from agent_server.site import AgentServerMiddleware, create_console_app, gate_from_config, load_config

config = load_config("agent-server.yaml")
gate = gate_from_config(config)
app.add_middleware(AgentServerMiddleware, config=config, gate=gate)
console = create_console_app(config, gate)  # local only; token="…", local_only=False to open it
# run `console` with uvicorn on 127.0.0.1:8771, beside your app
```

The Docker image runs the proxy without a console.

### Not yet

- No Node.js middleware: Python (ASGI) and the proxy only.
- No A2A address in this layer.
- Approvals and the activity counts are held in memory and are lost when the process stops; only the activity log can be kept, as a JSONL file (`activity_log`). The console grants and refuses approvals, but it shows only what this process holds.
- The console has one token for everyone who uses it: no accounts, no record of who granted what.
- No payments.
- The MCP endpoint serves tools only, as JSON responses over HTTP `POST`: no sessions, no event streams, no resources or prompts. Tool calls reach your API without the caller's credentials.
- No token verification: bring your own `identify`.
- The policy's `limits` are not counted across calls.
- A request body under `api_prefix` is read whole before it is decided, up to `gate.max_body` (10 MiB); a larger one is answered `413`.
- An agent's identity is checked only for the agents whose company publishes something to check against, and only Ed25519 signatures are verified ([Verified agents](https://agent-server.datalayer.tech/verification)).

## TypeScript client

`src/client` is a typed, framework-free client of Agent Server on Datalayer
(the traffic of your published agents and what callers came for; your
websites with their keys, DNS proof, configuration, reporting and agent
enrichment; the tools, permissions, approvals and signed receipts of the
Shield; the activity, the audit and the policy; tool approvals), for a
browser, Node, an Electron main process or a VS Code extension host. It is the `client` entry
of the `@datalayer/agent-server` package on npm, which has no dependency:

```bash
npm install @datalayer/agent-server
```

```ts
import { readSites, listApprovals, resolveApproval } from '@datalayer/agent-server/client';

const client = { baseUrl: 'https://<your Datalayer address>', getToken: () => token };
const { sites } = await readSites(client);
const waiting = await listApprovals(client, { status: 'pending' });
```

Each function takes `{ baseUrl, token | getToken, fetch? }` first; a refusal
throws `ServerRefused` with the service's sentence. See
[TypeScript client](https://agent-server.datalayer.tech/client).

## Development

```bash
pip install -e ".[test]"
python -m pytest tests -q

npm install && npm run build     # the console, into agent_server/static
npm run build:lib                # the TypeScript client, src/client into lib/client
npm test                         # the client's tests
```

The console is a React page (`src/console.tsx`) built into one script that the Python package ships and its console server serves, the server's state injected in the page as JSON. A wheel or an sdist is refused without it; an editable install is not, and the console's page then says what to run.

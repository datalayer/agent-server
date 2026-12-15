/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * A business's own website behind Agent Server on Datalayer: the website
 * (its domain proven by a DNS TXT record), the keys its Agent Server reports
 * with, what agents read and called there, the live check of the files the
 * Agent Server serves, its generated configuration, and its agent enrichment
 * (the agent whose embed tag its Agent Server adds to its pages).
 *
 * Everything a website reports (a path, an agent's name, a tool) was sent by
 * a server Datalayer does not run: it is read here as text, and a link to a
 * page is only ever built on the website's own proven origin (`pageLink`).
 */

import { serverRequest, type ServerClientOptions } from './http.js';

export type SiteState = 'unproven' | 'proven' | 'lapsed';

/** One of the business's websites. */
export type Site = {
  uid: string;
  origin: string;
  host: string;
  state: SiteState;
  /** Why it is not proven, or why it lapsed; `''` when proven. */
  reason: string;
  /** The TXT record its owner publishes to prove the domain. */
  record: { type: string; name: string; value: string };
  createdAt: string;
  provenAt: string;
  checkedAt: string;
  lastEventAt: string;
  /** Proven, with an event in the last 7 days. */
  connected: boolean;
};

export type SiteKey = { uid: string; name: string; state: 'active' | 'revoked'; createdAt: string; lastUsedAt: string; revokedAt: string };

/** A key just made: its record, and the key itself, said this once. */
export type CreatedKey = { key: SiteKey; secret: string; keyEnv: string };

/** A page agents read: `errors` are those of its reads the website answered with an error (a status of 400 or more). */
export type PageRead = { path: string; reads: number; markdown: number; verified: number; errors: number; agents: { agent: string; reads: number }[] };

/** Calls by what the gate decided; `undecided` never reached it (an MCP `initialize`, an address refused first). */
export type Decisions = { allow: number; ask: number; deny: number; undecided: number };

/** What agents did on a website over a period, as the service counts it from its Agent Server's reports. */
export type SiteReads = {
  site: Site;
  days: number;
  since: string;
  until: string;
  perDay: { day: string; requests: number; pages: number; files: number; api: number; mcp: number }[];
  totals: { requests: number; verified: number; errors: number };
  pages: PageRead[];
  files: { path: string; served: number }[];
  calls: { api: Decisions; mcp: Decisions };
  tools: ({ tool: string } & Decisions)[];
  agents: { agent: string; requests: number }[];
};

export type LiveKind = 'llms_txt' | 'robots_txt' | 'api_catalog' | 'mcp_server_card' | 'openapi';
export type LiveState = 'live' | 'missing' | 'unreachable';
export type LiveFile = { kind: LiveKind; path: string; state: LiveState; status: number; says: string };
/** Whether the website's home page came back with the agent's tag; `null` while no agent is chosen. */
export type LiveEnrichmentState = 'served' | 'missing' | 'other' | 'unreachable' | 'unchecked' | 'off';
export type LiveEnrichment = { state: LiveEnrichmentState; path: string; says: string };
export type SiteLive = { origin: string; checkedAt: string; files: LiveFile[]; lastEventAt: string; enrichment: LiveEnrichment | null };

export type ServingMode = 'middleware' | 'proxy';
export type SiteConfig = {
  mode: ServingMode;
  keyEnv: string;
  eventsUrl: string;
  files: { name: string; content: string }[];
  /** What the file's enrichment block was made from. */
  enrichment: SiteEnrichment;
};

/** The pages enriched: globs over the path, `*` any run of characters. */
export type EnrichmentPaths = { include: string[]; exclude: string[] };

export type EnrichmentWarningCode = 'agent_unpublished' | 'agent_paused' | 'origin_not_allowed' | 'agent_not_public';
export type EnrichmentWarning = { code: EnrichmentWarningCode | string; message: string };

/** `none`: no agent chosen; `off`: chosen, turned off; `on`; `paused` and `unpublished`: the agent no longer serves. */
export type EnrichmentState = 'none' | 'off' | 'on' | 'paused' | 'unpublished';

/**
 * A website's agent enrichment, as the service answers it: the agent chosen
 * (one of the person's own, published as Embedded), whether the generated
 * file carries its tag (`serves`), and what its owner should know.
 */
export type SiteEnrichment = {
  enabled: boolean;
  deploymentUid: string;
  paths: EnrichmentPaths;
  state: EnrichmentState;
  serves: boolean;
  /** The agent as it stands now; `null` when none is chosen or it is no longer published. */
  agent: { deploymentUid: string; agentUid: string; name: string; state: string; allowedOrigins: string[]; originAllowed: boolean } | null;
  warnings: EnrichmentWarning[];
};

// --- reading the service's answers ----------------------------------------------------------

const count = (value: unknown): number => (Number.isFinite(Number(value)) && Number(value) > 0 ? Math.trunc(Number(value)) : 0);
const text = (value: unknown): string => (typeof value === 'string' ? value : '');
const record = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
const list = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);
const decisions = (value: unknown): Decisions => {
  const said = record(value);
  return { allow: count(said.allow), ask: count(said.ask), deny: count(said.deny), undecided: count(said.undecided) };
};

const SITE_STATES: readonly SiteState[] = ['unproven', 'proven', 'lapsed'];

/** A website as the service answers it; one without its uid or its origin is refused. */
export function siteOf(raw: unknown): Site {
  const said = record(raw);
  const origin = text(said.origin);
  if (!text(said.uid) || !/^https:\/\/[a-z0-9.-]+$/.test(origin)) {
    throw new Error('Agent Server answered a website without its address.');
  }
  const proof = record(said.record);
  return {
    uid: text(said.uid),
    origin,
    host: text(said.host),
    state: SITE_STATES.includes(said.state as SiteState) ? (said.state as SiteState) : 'unproven',
    reason: text(said.reason),
    record: { type: text(proof.type), name: text(proof.name), value: text(proof.value) },
    createdAt: text(said.created_at),
    provenAt: text(said.proven_at),
    checkedAt: text(said.checked_at),
    lastEventAt: text(said.last_event_at),
    connected: said.connected === true
  };
}

export function sitesOf(raw: Record<string, unknown>): { sites: Site[]; connected: boolean } {
  if (!Array.isArray(raw.sites)) {
    throw new Error('Agent Server answered the websites without them.');
  }
  return { sites: raw.sites.map(siteOf), connected: raw.connected === true };
}

export function siteKeyOf(raw: unknown): SiteKey {
  const said = record(raw);
  return {
    uid: text(said.uid),
    name: text(said.name),
    state: said.state === 'revoked' ? 'revoked' : 'active',
    createdAt: text(said.created_at),
    lastUsedAt: text(said.last_used_at),
    revokedAt: text(said.revoked_at)
  };
}

export function createdKeyOf(raw: Record<string, unknown>): CreatedKey {
  const secret = text(raw.secret);
  if (!secret) {
    throw new Error('Agent Server made the key but did not say it.');
  }
  return { key: siteKeyOf(raw.key), secret, keyEnv: text(raw.key_env) };
}

export function siteReadsOf(raw: Record<string, unknown>): SiteReads {
  if (!Array.isArray(raw.per_day) || !Array.isArray(raw.pages)) {
    throw new Error('Agent Server answered what agents did without its days.');
  }
  const totals = record(raw.totals);
  const calls = record(raw.calls);
  return {
    site: siteOf(raw.site),
    days: count(raw.days),
    since: text(raw.since),
    until: text(raw.until),
    perDay: raw.per_day.map(item => {
      const said = record(item);
      return { day: text(said.day), requests: count(said.requests), pages: count(said.pages), files: count(said.files), api: count(said.api), mcp: count(said.mcp) };
    }),
    totals: { requests: count(totals.requests), verified: count(totals.verified), errors: count(totals.errors) },
    pages: raw.pages.map(item => {
      const said = record(item);
      return {
        path: text(said.path),
        reads: count(said.reads),
        markdown: count(said.markdown),
        verified: count(said.verified),
        errors: count(said.errors),
        agents: list(said.agents).map(agent => ({ agent: text(record(agent).agent), reads: count(record(agent).reads) }))
      };
    }),
    files: list(raw.files).map(item => ({ path: text(record(item).path), served: count(record(item).served) })),
    calls: { api: decisions(calls.api), mcp: decisions(calls.mcp) },
    tools: list(raw.tools).map(item => ({ tool: text(record(item).tool), ...decisions(item) })),
    agents: list(raw.agents).map(item => ({ agent: text(record(item).agent), requests: count(record(item).requests) }))
  };
}

/**
 * The pages agents asked for that the website answered with an error, the
 * most asked first: what agents look for and do not get, so its owner knows
 * what to write or to repair.
 */
export const unansweredPagesOf = (reads: Pick<SiteReads, 'pages'>): PageRead[] =>
  reads.pages.filter(page => page.errors > 0).sort((a, b) => b.errors - a.errors || a.path.localeCompare(b.path));

const LIVE_KINDS: readonly LiveKind[] = ['llms_txt', 'robots_txt', 'api_catalog', 'mcp_server_card', 'openapi'];
const LIVE_STATES: readonly LiveState[] = ['live', 'missing', 'unreachable'];

export function siteLiveOf(raw: Record<string, unknown>): SiteLive {
  if (!Array.isArray(raw.files)) {
    throw new Error('Agent Server answered the check without its files.');
  }
  return {
    origin: text(raw.origin),
    checkedAt: text(raw.checked_at),
    lastEventAt: text(raw.last_event_at),
    enrichment: liveEnrichmentOf(raw.enrichment),
    files: raw.files
      .map(record)
      .filter(file => LIVE_KINDS.includes(file.kind as LiveKind) && LIVE_STATES.includes(file.state as LiveState))
      .map(file => ({ kind: file.kind as LiveKind, path: text(file.path), state: file.state as LiveState, status: count(file.status), says: text(file.says) }))
  };
}

export function siteConfigOf(raw: Record<string, unknown>): SiteConfig {
  const files = list(raw.files).map(item => ({ name: text(record(item).name), content: text(record(item).content) }));
  if (!files.some(file => file.name === 'agent-server.yaml' && file.content)) {
    throw new Error('Agent Server answered the configuration without its file.');
  }
  return {
    mode: raw.mode === 'proxy' ? 'proxy' : 'middleware',
    keyEnv: text(raw.key_env),
    eventsUrl: text(raw.events_url),
    files,
    enrichment: siteEnrichmentOf(raw.enrichment)
  };
}

const LIVE_ENRICHMENT_STATES: readonly LiveEnrichmentState[] = ['served', 'missing', 'other', 'unreachable', 'unchecked', 'off'];

function liveEnrichmentOf(raw: unknown): LiveEnrichment | null {
  const said = record(raw);
  return LIVE_ENRICHMENT_STATES.includes(said.state as LiveEnrichmentState)
    ? { state: said.state as LiveEnrichmentState, path: text(said.path), says: text(said.says) }
    : null;
}

const ENRICHMENT_STATES: readonly EnrichmentState[] = ['none', 'off', 'on', 'paused', 'unpublished'];
const strings = (value: unknown): string[] => list(value).filter((item): item is string => typeof item === 'string' && item !== '');

/** A website's agent enrichment as the service answers it; an answer without one is none chosen. */
export function siteEnrichmentOf(raw: unknown): SiteEnrichment {
  const said = record(raw);
  const paths = record(said.paths);
  const agent = record(said.agent);
  const include = strings(paths.include);
  return {
    enabled: said.enabled === true,
    deploymentUid: text(said.deployment_uid),
    paths: { include: include.length ? include : ['/*'], exclude: strings(paths.exclude) },
    state: ENRICHMENT_STATES.includes(said.state as EnrichmentState) ? (said.state as EnrichmentState) : 'none',
    serves: said.serves === true,
    agent: text(agent.deployment_uid)
      ? {
          deploymentUid: text(agent.deployment_uid),
          agentUid: text(agent.agent_uid),
          name: text(agent.name),
          state: text(agent.state),
          allowedOrigins: strings(agent.allowed_origins),
          originAllowed: agent.origin_allowed === true
        }
      : null,
    warnings: list(said.warnings)
      .map(record)
      .filter(warning => text(warning.code) && text(warning.message))
      .map(warning => ({ code: text(warning.code), message: text(warning.message) }))
  };
}

// --- pure readers ----------------------------------------------------------------------------

/** The paths typed in a box, one per line. */
export const pathsOf = (typed: string): string[] =>
  Array.from(
    new Set(
      typed
        .split(/\r?\n/)
        .map(line => line.trim())
        .filter(Boolean)
    )
  );

/** What is wrong with the paths, in a sentence, or `''`: as the service and the Agent Server check them. */
export function pathsProblem(paths: readonly string[]): string {
  if (paths.length > 20) {
    return 'Give at most 20 paths.';
  }
  const bad = paths.find(path => !/^\/[\x21-\x7e]*$/.test(path) || path.length > 200);
  return bad ? `“${bad}” is not a path: it starts with / and holds no space, as /docs/*.` : '';
}

/**
 * The allowed websites of an agent with one more: what the one-click fix
 * sends to the deployment, the person's own act. Nothing is removed.
 */
export const originsWith = (allowed: readonly string[], origin: string): string[] => (allowed.includes(origin) ? [...allowed] : [...allowed, origin]);

/**
 * The address of a page agents read, on the website's own proven origin, or
 * `''`: a reported path is never trusted to say where it leads, so the link is
 * built on the origin and given only when it stays there.
 */
export function pageLink(origin: string, path: string): string {
  if (!/^https:\/\/[a-z0-9.-]+$/.test(origin) || !path.startsWith('/') || path.startsWith('//') || /[\\\s]/.test(path)) {
    return '';
  }
  try {
    const url = new URL(path, `${origin}/`);
    return url.origin === origin && url.protocol === 'https:' ? url.href : '';
  } catch {
    return '';
  }
}

/**
 * Whether the business has a website connected, as a set-up step means
 * it: a proven website that sent an event in the last 7 days. The service says
 * it per website (`connected`) and in all; this reads the websites again
 * against the clock, for a page left open.
 */
export function websiteConnected(sites: readonly Pick<Site, 'state' | 'lastEventAt'>[], now = Date.now()): boolean {
  return sites.some(site => {
    const at = Date.parse(site.lastEventAt);
    return site.state === 'proven' && Number.isFinite(at) && now - at <= 7 * 24 * 3600 * 1000;
  });
}

// --- the routes ------------------------------------------------------------------------------

const id = encodeURIComponent;

/** The websites' routes, under `SERVER_BASE_PATH`. */
export const SITE_PATHS = {
  sites: '/sites',
  site: (uid: string): string => `/sites/${id(uid)}`,
  check: (uid: string): string => `/sites/${id(uid)}/check`,
  keys: (uid: string): string => `/sites/${id(uid)}/keys`,
  key: (uid: string, keyUid: string): string => `/sites/${id(uid)}/keys/${id(keyUid)}`,
  reads: (uid: string): string => `/sites/${id(uid)}/reads`,
  live: (uid: string): string => `/sites/${id(uid)}/live`,
  config: (uid: string): string => `/sites/${id(uid)}/config`,
  enrichment: (uid: string): string => `/sites/${id(uid)}/enrichment`
} as const;

const ask = (client: ServerClientOptions, path: string, failure: string, method = 'GET', body?: unknown, query?: Record<string, string | number>) =>
  serverRequest<Record<string, unknown>>(client, path, { method, body, query, failure });

/** The caller's websites, and whether one of them is connected (proven, an event in the last 7 days). */
export async function readSites(client: ServerClientOptions): Promise<{ sites: Site[]; connected: boolean }> {
  return sitesOf(record(await ask(client, SITE_PATHS.sites, 'Your websites could not be read')));
}

/** One website, its proof checked again when it is due. */
export async function readSite(client: ServerClientOptions, uid: string): Promise<Site> {
  return siteOf(record(await ask(client, SITE_PATHS.site(uid), 'Your website could not be read')).site);
}

/** Add a website by its public address (`https://`, then its name). */
export async function addSite(client: ServerClientOptions, origin: string): Promise<Site> {
  return siteOf(record(await ask(client, SITE_PATHS.sites, 'The website could not be added', 'POST', { origin })).site);
}

export async function removeSite(client: ServerClientOptions, uid: string): Promise<void> {
  await ask(client, SITE_PATHS.site(uid), 'The website could not be removed', 'DELETE');
}

/** Its DNS TXT record, checked now. */
export async function checkSite(client: ServerClientOptions, uid: string): Promise<Site> {
  return siteOf(record(await ask(client, SITE_PATHS.check(uid), 'The domain could not be checked', 'POST', {})).site);
}

export async function readSiteKeys(client: ServerClientOptions, uid: string): Promise<SiteKey[]> {
  return list(record(await ask(client, SITE_PATHS.keys(uid), 'The keys could not be read')).keys).map(siteKeyOf);
}

/** Make a site key: its secret is said this once. */
export async function createSiteKey(client: ServerClientOptions, uid: string, name: string): Promise<CreatedKey> {
  return createdKeyOf(record(await ask(client, SITE_PATHS.keys(uid), 'The key could not be created', 'POST', { name })));
}

/** Revoke a site key: what reports with it is refused from then on. */
export async function revokeSiteKey(client: ServerClientOptions, uid: string, keyUid: string): Promise<SiteKey> {
  return siteKeyOf(record(await ask(client, SITE_PATHS.key(uid, keyUid), 'The key could not be revoked', 'DELETE')).key);
}

/** What agents did on the website over the last `days` days. */
export async function readSiteReads(client: ServerClientOptions, uid: string, days = 7): Promise<SiteReads> {
  const answer = await ask(client, SITE_PATHS.reads(uid), 'What agents did on your website could not be read', 'GET', undefined, {
    days: Math.trunc(days)
  });
  return siteReadsOf(record(answer));
}

/** Each file the Agent Server serves, read now at the website. */
export async function readSiteLive(client: ServerClientOptions, uid: string): Promise<SiteLive> {
  return siteLiveOf(record(await ask(client, SITE_PATHS.live(uid), 'Your website could not be checked')));
}

/** The generated configuration (`agent-server.yaml` and what goes beside it), for the middleware or the proxy. */
export async function readSiteConfig(client: ServerClientOptions, uid: string, mode: ServingMode): Promise<SiteConfig> {
  return siteConfigOf(record(await ask(client, SITE_PATHS.config(uid), 'The configuration could not be made', 'GET', undefined, { mode })));
}

/** What a website's agent enrichment yields now: the agent chosen, whether its tag is served, the warnings. */
export async function readSiteEnrichment(client: ServerClientOptions, uid: string): Promise<SiteEnrichment> {
  return siteEnrichmentOf(record(await ask(client, SITE_PATHS.enrichment(uid), 'Your agent enrichment could not be read')).enrichment);
}

/**
 * Choose the agent a website's pages are enriched with (the uid of one of the
 * caller's own Embedded deployments), or none (`''`), and the paths.
 */
export async function setSiteEnrichment(
  client: ServerClientOptions,
  uid: string,
  chosen: { deploymentUid: string; paths: EnrichmentPaths }
): Promise<SiteEnrichment> {
  const body = { deployment_uid: chosen.deploymentUid, enabled: Boolean(chosen.deploymentUid), paths: chosen.paths };
  return siteEnrichmentOf(
    record(await ask(client, SITE_PATHS.enrichment(uid), 'Your agent enrichment could not be saved', 'PUT', body)).enrichment
  );
}

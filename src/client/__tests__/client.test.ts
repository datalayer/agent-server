/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import { describe, expect, it } from 'vitest';
import {
  acknowledgeAlert,
  addSite,
  approveTool,
  approveToolApproval,
  checkSite,
  countPendingToolApprovals,
  createSiteKey,
  discoveryOf,
  exportAudit,
  intentRowsOf,
  listAlerts,
  listApprovals,
  listReceipts,
  listToolApprovals,
  listTools,
  markToolApprovalRead,
  originsWith,
  pageLink,
  pathsOf,
  pathsProblem,
  readActivity,
  readAudit,
  readDiscovery,
  readOrganizationOverview,
  readOrganizationUsage,
  readPermissions,
  readPolicy,
  readReceiptKeys,
  readServerTraffic,
  readSite,
  readSiteConfig,
  readSiteEnrichment,
  readSiteKeys,
  readSiteLive,
  readSiteReads,
  readSites,
  readTelemetry,
  readToolApproval,
  refusalOf,
  rejectToolApproval,
  removeSite,
  resolveApproval,
  revokeSiteKey,
  ServerRefused,
  serverTrafficOf,
  serverUrl,
  setPermission,
  setSiteEnrichment,
  siteConfigOf,
  siteEnrichmentOf,
  siteLiveOf,
  reportsOf,
  siteOf,
  siteReadsOf,
  sitesOf,
  stoppedIntentsOf,
  totalTurns,
  turnsADay,
  unansweredPagesOf,
  verifyReceipts,
  viaRowsOf,
  websiteConnected
} from '../index';

type Asked = { url: string; method: string; headers: Record<string, string>; body: unknown };

/** A `fetch` that answers what it is told and keeps what it was asked. */
function fake(answer: unknown, status = 200, headers: Record<string, string> = {}) {
  const asked: Asked[] = [];
  const fetch = (async (url: string, init: RequestInit = {}) => {
    asked.push({
      url,
      method: init.method ?? 'GET',
      headers: init.headers as Record<string, string>,
      body: typeof init.body === 'string' ? JSON.parse(init.body) : init.body
    });
    return new Response(typeof answer === 'string' ? answer : JSON.stringify(answer), { status, headers });
  }) as unknown as typeof globalThis.fetch;
  return { asked, client: { baseUrl: 'https://agents.example/', token: 't0', fetch } };
}

const path = (asked: Asked | undefined): string => (asked?.url ?? '').split('/api/ai-agents/v1')[1] ?? '';

const SITE = {
  uid: 's1',
  origin: 'https://shop.example',
  host: 'shop.example',
  state: 'proven',
  reason: '',
  record: { type: 'TXT', name: '_datalayer.shop.example', value: 'datalayer-site=abc' },
  created_at: '2026-12-01T00:00:00Z',
  proven_at: '2026-12-01T00:05:00Z',
  checked_at: '2026-12-14T00:00:00Z',
  last_event_at: '2026-12-14T10:00:00Z',
  connected: true
};

const ENRICHMENT = {
  enabled: true,
  deployment_uid: 'd1',
  paths: { include: ['/*'], exclude: ['/checkout/*'] },
  state: 'on',
  serves: true,
  agent: { deployment_uid: 'd1', agent_uid: 'a1', name: 'Helper', state: 'live', allowed_origins: ['https://shop.example'], origin_allowed: true },
  warnings: [{ code: 'origin_not_allowed', message: 'Allow it first.' }, { code: '', message: 'dropped' }]
};

describe('the address and the token', () => {
  it('asks under /api/ai-agents/v1/server, with a query that leaves empty values out', () => {
    expect(serverUrl('https://agents.example//', '/receipts', { level: 'team', team: 't1', org: '', tool: undefined, limit: 20, cursor: null })).toBe(
      'https://agents.example/api/ai-agents/v1/server/receipts?level=team&team=t1&limit=20'
    );
  });

  it('sends the token as a bearer, renewed when a reader is given', async () => {
    const { asked, client } = fake({ sites: [], connected: false });
    await readSites(client);
    await readSites({ ...client, getToken: () => 'fresh' });
    await readSites({ baseUrl: client.baseUrl, fetch: client.fetch });
    expect(asked.map(one => one.headers)).toEqual([{ Authorization: 'Bearer t0' }, { Authorization: 'Bearer fresh' }, {}]);
  });

  it('refuses to ask without an address', async () => {
    await expect(readSites({ baseUrl: '', token: 't' })).rejects.toThrow('Agent Server has no address');
  });
});

describe('refusals', () => {
  it('says the service’s sentence: a detail, a detail’s message, a message, else the status', () => {
    expect(refusalOf(403, { detail: 'Only its owner.' })).toBe('Only its owner.');
    expect(refusalOf(429, { detail: { code: 'too_many_sites', message: 'Your plan connects 3 websites.' } })).toBe('Your plan connects 3 websites.');
    expect(refusalOf(400, { message: 'No.' })).toBe('No.');
    expect(refusalOf(502, null)).toBe('Agent Server did not answer (502). Try again in a moment.');
  });

  it('throws ServerRefused with the status, the code and what could not be done', async () => {
    const { client } = fake({ detail: { code: 'too_many_sites', message: 'Your plan connects 3 websites.' } }, 429);
    const refused = await addSite(client, 'https://shop.example').catch(error => error);
    expect(refused).toBeInstanceOf(ServerRefused);
    expect(refused.message).toBe('The website could not be added: Your plan connects 3 websites.');
    expect(refused.status).toBe(429);
    expect(refused.code).toBe('too_many_sites');
  });

  it('reads a success that says it failed as a refusal', async () => {
    const { client } = fake({ success: false, detail: 'Not yours.' });
    await expect(readServerTraffic(client)).rejects.toThrow('The traffic of your agents could not be read: Not yours.');
  });

  it('says a Shield refusal as the service says it', async () => {
    const { client } = fake({ detail: 'Only an owner changes an organization’s permissions.' }, 403);
    await expect(setPermission(client, { level: 'organization', subject: 'o1', tool: 'send', decision: 'deny' })).rejects.toThrow(
      'Only an owner changes an organization’s permissions.'
    );
  });
});

describe('traffic and agent files', () => {
  const TRAFFIC = {
    success: true,
    days: 30,
    since: '2026-11-15',
    until: '2026-12-14',
    per_day: [{ day: '2026-12-13', turns: 3 }, { day: '2026-12-14', turns: '4' }],
    last_7: { turns: 7, sessions: 2, stopped: 1, refused: -3 },
    agents: [{ deployment_uid: 'd1', slug: 'helper', name: 'Helper', target: 'hosted', turns: 7, sessions: 2 }],
    latest: [{ at: '2026-12-14T15:02:00Z', title: 'Price', turns: 2, deployment_uid: 'd1', slug: 'helper', name: 'Helper' }],
    by_via: [{ via: 'unknown', turns: 9 }, { via: 'mcp', turns: 2, per_day: [{ day: '2026-12-14', turns: 2 }] }, { via: 'a2a', turns: 0 }],
    visitors: { turns: 5, conversations: 2, stopped: 0 },
    feedback: { worked: 3, partly: 1 },
    intents: [{ operation: '(other)', turns: 9 }, { operation: 'search', turns: 2 }, { operation: '', turns: 4 }, { operation: 'quote', turns: 0 }]
  };

  it('asks the days, whole, and one agent when named', async () => {
    const { asked, client } = fake(TRAFFIC);
    await readServerTraffic(client, 30.7);
    await readServerTraffic(client, 7, 'd 1');
    await readServerTraffic(client, 90, '', 90.2);
    expect(asked.map(path)).toEqual(['/server/traffic?days=30', '/server/traffic?days=7&deployment_uid=d+1', '/server/traffic?days=90&recent_days=90']);
    expect(asked[0]?.headers).toEqual({ Authorization: 'Bearer t0' });
  });

  it('reads the counts as whole numbers that are never negative, and drops an unnamed operation', () => {
    const traffic = serverTrafficOf(TRAFFIC);
    expect(traffic.last7).toEqual({ turns: 7, sessions: 2, stopped: 1, refused: 0 });
    expect(turnsADay(traffic)).toEqual([3, 4]);
    expect(totalTurns(traffic)).toBe(7);
    expect(traffic.feedback).toEqual({ worked: 3, partly: 1, failed: 0 });
    expect(traffic.intents.map(intent => intent.operation)).toEqual(['(other)', 'search', 'quote']);
    expect(intentRowsOf(traffic).map(intent => intent.operation)).toEqual(['search', '(other)']);
    expect(viaRowsOf(traffic).map(via => via.via)).toEqual(['mcp', 'unknown']);
    expect(traffic.agents[0]).toMatchObject({ deploymentUid: 'd1', stopped: 0, refused: 0 });
  });

  it('reads the recent window, who called each operation and whose each report is, when the service says them', () => {
    const before = serverTrafficOf(TRAFFIC);
    expect([before.recentDays, before.detailed]).toEqual([7, false]);
    expect(before.feedbackBy).toEqual({ agents: [], ways: [] });
    expect(before.intents[1]).toEqual({ operation: 'search', turns: 2, stopped: 0, ways: [], agents: [] });
    const traffic = serverTrafficOf({
      ...TRAFFIC,
      recent_days: 30,
      intents: [
        {
          operation: 'search',
          turns: 6,
          stopped: 2,
          ways: [{ via: 'mcp', turns: 4 }, { via: 'api', turns: 2 }, { via: '', turns: 9 }, { via: 'web', turns: 0 }],
          agents: [{ deployment_uid: 'd1', slug: 'helper', name: 'Helper', turns: 6 }, { deployment_uid: 'd2', turns: 0 }]
        },
        { operation: 'quote', turns: 3, stopped: 5 }
      ],
      feedback_by: {
        agents: [{ deployment_uid: 'd1', slug: 'helper', name: 'Helper', worked: 3, partly: 1 }],
        ways: [{ via: 'mcp', worked: 3, partly: 1, failed: -1 }, { worked: 2 }]
      }
    });
    expect([traffic.recentDays, traffic.detailed]).toEqual([30, true]);
    expect(traffic.intents[0]).toEqual({
      operation: 'search',
      turns: 6,
      stopped: 2,
      ways: [{ via: 'mcp', turns: 4 }, { via: 'api', turns: 2 }],
      agents: [{ deploymentUid: 'd1', slug: 'helper', name: 'Helper', turns: 6 }]
    });
    expect(stoppedIntentsOf(traffic).map(intent => [intent.operation, intent.stopped])).toEqual([['quote', 5], ['search', 2]]);
    expect(traffic.feedbackBy.agents).toEqual([{ deploymentUid: 'd1', slug: 'helper', name: 'Helper', worked: 3, partly: 1, failed: 0 }]);
    expect(traffic.feedbackBy.ways).toEqual([{ via: 'mcp', worked: 3, partly: 1, failed: 0 }]);
    expect(reportsOf(traffic.feedbackBy.ways[0]!)).toBe(4);
  });

  it('refuses a traffic answer without its days', () => {
    expect(() => serverTrafficOf({ until: '2026-12-14' })).toThrow('Agent Server answered the traffic without its days.');
  });

  it('reads an agent’s files, and drops a file of a kind or state it does not know', async () => {
    const { asked, client } = fake({
      success: true,
      deployment_uid: 'd1',
      slug: 'helper',
      answering: true,
      checked_at: '2026-12-14T00:00:00Z',
      files: [
        { kind: 'agent_card', url: 'https://helper.example/.well-known/agent-card.json', state: 'served', status: 200, says: '' },
        { kind: 'other', url: 'x', state: 'served' },
        { kind: 'openapi', url: 'x', state: 'gone' }
      ]
    });
    const discovery = await readDiscovery(client, 'd/1');
    expect(path(asked[0])).toBe('/server/discovery/d%2F1');
    expect(discovery.files.map(file => file.kind)).toEqual(['agent_card']);
    expect(() => discoveryOf({})).toThrow('Agent Server answered the agent files without them.');
  });
});

describe('websites', () => {
  it('reads them, one, and whether one is connected', async () => {
    const { asked, client } = fake({ sites: [SITE], connected: true, site: SITE });
    const read = await readSites(client);
    expect(read.connected).toBe(true);
    expect(read.sites[0]).toMatchObject({ uid: 's1', provenAt: '2026-12-01T00:05:00Z', lastEventAt: '2026-12-14T10:00:00Z', connected: true });
    expect((await readSite(client, 's1')).host).toBe('shop.example');
    expect(asked.map(path)).toEqual(['/server/sites', '/server/sites/s1']);
  });

  it('refuses a website without its uid or with an address that is no https origin', () => {
    expect(() => siteOf({ ...SITE, uid: '' })).toThrow('Agent Server answered a website without its address.');
    expect(() => siteOf({ ...SITE, origin: 'https://shop.example/path' })).toThrow();
    expect(() => siteOf({ ...SITE, origin: 'javascript:alert(1)' })).toThrow();
    expect(() => sitesOf({})).toThrow('Agent Server answered the websites without them.');
    expect(siteOf({ ...SITE, state: 'odd' }).state).toBe('unproven');
  });

  it('adds, checks and removes', async () => {
    const { asked, client } = fake({ site: SITE, removed: 's1' }, 201);
    await addSite(client, 'https://shop.example');
    await checkSite(client, 's1');
    await removeSite(client, 's1');
    expect(asked.map(one => [one.method, path(one), one.body])).toEqual([
      ['POST', '/server/sites', { origin: 'https://shop.example' }],
      ['POST', '/server/sites/s1/check', {}],
      ['DELETE', '/server/sites/s1', undefined]
    ]);
    expect(asked[0]?.headers).toEqual({ Authorization: 'Bearer t0', 'Content-Type': 'application/json' });
  });

  it('reads, makes and revokes keys: the secret is said once, and its absence refused', async () => {
    const key = { uid: 'k1', name: 'prod', state: 'active', created_at: '2026-12-01T00:00:00Z' };
    const { asked, client } = fake({ keys: [key], key: { ...key, state: 'revoked' }, secret: 'dlsk_once', key_env: 'DATALAYER_AGENT_SERVER_KEY' }, 201);
    expect(await readSiteKeys(client, 's1')).toEqual([{ uid: 'k1', name: 'prod', state: 'active', createdAt: '2026-12-01T00:00:00Z', lastUsedAt: '', revokedAt: '' }]);
    const created = await createSiteKey(client, 's1', 'prod');
    expect(created.secret).toBe('dlsk_once');
    expect(created.keyEnv).toBe('DATALAYER_AGENT_SERVER_KEY');
    expect((await revokeSiteKey(client, 's1', 'k 1')).state).toBe('revoked');
    expect(asked.map(one => [one.method, path(one), one.body])).toEqual([
      ['GET', '/server/sites/s1/keys', undefined],
      ['POST', '/server/sites/s1/keys', { name: 'prod' }],
      ['DELETE', '/server/sites/s1/keys/k%201', undefined]
    ]);
    await expect(createSiteKey(fake({ key }).client, 's1', 'prod')).rejects.toThrow('Agent Server made the key but did not say it.');
  });

  it('reads what agents did, as text and whole counts', async () => {
    const reads = {
      site: SITE,
      days: 7,
      since: '2026-12-08',
      until: '2026-12-14',
      per_day: [{ day: '2026-12-14', requests: 5, pages: 3, files: 1, api: 1, mcp: 0 }],
      totals: { requests: 5, verified: 0, errors: 1 },
      pages: [{ path: '/<script>', reads: 3, markdown: 2, verified: 0, agents: [{ agent: 'ChatGPT-User', reads: 3 }] }],
      files: [{ path: '/llms.txt', served: 1 }],
      calls: { api: { allow: 1, ask: 0, deny: 0 }, mcp: {} },
      tools: [{ tool: 'search', allow: 2, deny: 1 }],
      agents: [{ agent: 'ChatGPT-User', requests: 5 }]
    };
    const { asked, client } = fake(reads);
    const read = await readSiteReads(client, 's1', 7.9);
    expect(path(asked[0])).toBe('/server/sites/s1/reads?days=7');
    expect(read.pages[0]?.path).toBe('/<script>');
    expect(read.calls).toEqual({ api: { allow: 1, ask: 0, deny: 0, undecided: 0 }, mcp: { allow: 0, ask: 0, deny: 0, undecided: 0 } });
    expect(read.tools).toEqual([{ tool: 'search', allow: 2, ask: 0, deny: 1, undecided: 0 }]);
    expect(() => siteReadsOf({ site: SITE })).toThrow('Agent Server answered what agents did without its days.');
  });

  it('says the pages agents asked for that the website answered with an error, the most first', () => {
    const page = (path: string, reads: number, errors?: number) => ({ path, reads, markdown: 0, verified: 0, errors, agents: [] });
    const reads = siteReadsOf({ site: SITE, days: 7, per_day: [], pages: [page('/products', 9, 1), page('/returns', 4, 4), page('/about', 3), page('/a', 2, 1)] });
    expect(reads.pages.map(read => read.errors)).toEqual([1, 4, 0, 1]);
    expect(unansweredPagesOf(reads).map(read => [read.path, read.errors])).toEqual([['/returns', 4], ['/a', 1], ['/products', 1]]);
  });

  it('reads the live check and the generated configuration', async () => {
    const live = {
      origin: 'https://shop.example',
      checked_at: '2026-12-14T00:00:00Z',
      last_event_at: '',
      enrichment: { state: 'served', path: '/', says: '' },
      files: [{ kind: 'llms_txt', path: '/llms.txt', state: 'live', status: 200, says: '' }, { kind: 'unknown', state: 'live' }]
    };
    const read = await readSiteLive(fake(live).client, 's1');
    expect(read.files.map(file => file.kind)).toEqual(['llms_txt']);
    expect(read.enrichment).toEqual({ state: 'served', path: '/', says: '' });
    expect(siteLiveOf({ ...live, enrichment: { state: 'odd' } }).enrichment).toBeNull();
    expect(() => siteLiveOf({})).toThrow('Agent Server answered the check without its files.');

    const config = { mode: 'proxy', key_env: 'DATALAYER_AGENT_SERVER_KEY', events_url: 'https://agents.example/e', files: [{ name: 'agent-server.yaml', content: 'origin: x' }], enrichment: ENRICHMENT };
    const { asked, client } = fake(config);
    const made = await readSiteConfig(client, 's1', 'proxy');
    expect(path(asked[0])).toBe('/server/sites/s1/config?mode=proxy');
    expect(made.mode).toBe('proxy');
    expect(made.enrichment.agent?.name).toBe('Helper');
    expect(() => siteConfigOf({ files: [{ name: 'policy.yaml', content: 'x' }] })).toThrow('Agent Server answered the configuration without its file.');
  });

  it('reads and sets the agent enrichment', async () => {
    const { asked, client } = fake({ site: SITE, enrichment: ENRICHMENT });
    const read = await readSiteEnrichment(client, 's1');
    expect(read).toMatchObject({ enabled: true, deploymentUid: 'd1', state: 'on', serves: true });
    expect(read.agent).toEqual({ deploymentUid: 'd1', agentUid: 'a1', name: 'Helper', state: 'live', allowedOrigins: ['https://shop.example'], originAllowed: true });
    expect(read.warnings).toEqual([{ code: 'origin_not_allowed', message: 'Allow it first.' }]);
    await setSiteEnrichment(client, 's1', { deploymentUid: 'd1', paths: { include: ['/docs/*'], exclude: [] } });
    await setSiteEnrichment(client, 's1', { deploymentUid: '', paths: { include: ['/*'], exclude: [] } });
    expect(asked.slice(1).map(one => [one.method, path(one), one.body])).toEqual([
      ['PUT', '/server/sites/s1/enrichment', { deployment_uid: 'd1', enabled: true, paths: { include: ['/docs/*'], exclude: [] } }],
      ['PUT', '/server/sites/s1/enrichment', { deployment_uid: '', enabled: false, paths: { include: ['/*'], exclude: [] } }]
    ]);
    expect(siteEnrichmentOf(undefined)).toEqual({ enabled: false, deploymentUid: '', paths: { include: ['/*'], exclude: [] }, state: 'none', serves: false, agent: null, warnings: [] });
  });

  it('checks typed paths, adds an origin once, and links a page only on the website’s own origin', () => {
    expect(pathsOf(' /docs/* \n\n/docs/*\r\n/blog/*')).toEqual(['/docs/*', '/blog/*']);
    expect(pathsProblem(['/docs/*'])).toBe('');
    expect(pathsProblem(['docs'])).toContain('is not a path');
    expect(pathsProblem(Array.from({ length: 21 }, (_, at) => `/p${at}`))).toBe('Give at most 20 paths.');
    expect(originsWith(['https://a.example'], 'https://a.example')).toEqual(['https://a.example']);
    expect(originsWith(['https://a.example'], 'https://b.example')).toEqual(['https://a.example', 'https://b.example']);
    expect(pageLink('https://shop.example', '/pricing')).toBe('https://shop.example/pricing');
    expect(pageLink('https://shop.example', '//evil.example/x')).toBe('');
    expect(pageLink('https://shop.example', 'javascript:alert(1)')).toBe('');
    expect(pageLink('http://shop.example', '/pricing')).toBe('');
  });

  it('says a website connected when proven with an event in the last 7 days', () => {
    const now = Date.parse('2026-12-14T12:00:00Z');
    expect(websiteConnected([{ state: 'proven', lastEventAt: '2026-12-10T00:00:00Z' }], now)).toBe(true);
    expect(websiteConnected([{ state: 'proven', lastEventAt: '2026-12-01T00:00:00Z' }], now)).toBe(false);
    expect(websiteConnected([{ state: 'lapsed', lastEventAt: '2026-12-14T00:00:00Z' }], now)).toBe(false);
    expect(websiteConnected([{ state: 'proven', lastEventAt: '' }], now)).toBe(false);
  });
});

describe('the Shield', () => {
  it('lists the tools and approves one by its fingerprint', async () => {
    const { asked, client } = fake({ items: [], changeable: null, approvalSubject: 'u1', sourcesError: null, evaluatedAt: 'now' });
    expect((await listTools(client)).items).toEqual([]);
    await listTools(client, { sources: false });
    await approveTool(client, 'files/delete', 'sha256:abc');
    expect(asked.map(one => [one.method, path(one), one.body])).toEqual([
      ['GET', '/server/tools', undefined],
      ['GET', '/server/tools?sources=false', undefined],
      ['POST', '/server/tools/files%2Fdelete/approve', { digest: 'sha256:abc' }]
    ]);
    await expect(listTools(fake({}).client)).rejects.toThrow('Agent Server answered the tools without them.');
  });

  it('reads a level’s permissions and sets one tool’s', async () => {
    const { asked, client } = fake({ level: 'personal', subject: 'u1', version: 3, tools: [], allowlist: null, mayChange: true });
    await readPermissions(client);
    await readPermissions(client, 'team', 't1');
    await setPermission(client, { level: 'team', subject: 't1', tool: 'mail send', decision: 'ask' });
    await setPermission(client, { level: 'personal', subject: 'u1', tool: 'search', decision: 'inherit' });
    expect(asked.map(one => [one.method, path(one), one.body])).toEqual([
      ['GET', '/server/permissions?level=personal', undefined],
      ['GET', '/server/permissions?level=team&subject=t1', undefined],
      ['PUT', '/server/permissions/team/t1/mail%20send', { decision: 'ask' }],
      ['PUT', '/server/permissions/personal/u1/search', { decision: 'inherit' }]
    ]);
  });

  it('lists the receipts as they are signed, verifies them and reads their keys', async () => {
    const receipt = { id: 'r1', seq: 1, session: 's', decision: 'ALLOW', hash: 'h', at: 'now', receipt: { snake_case: 'as signed' } };
    const { asked, client } = fake({ items: [receipt], next_cursor: null, ok: true, receipts: 1, head: 'h', keys: {}, problems: [] });
    const listed = await listReceipts(client, { level: 'organization', org: 'o1', decision: 'DENY', source: '', limit: 20 });
    expect(listed.items[0]?.receipt).toEqual({ snake_case: 'as signed' });
    await verifyReceipts(client, { agent: 'a1', log: 'l1' }, { level: 'personal' });
    await readReceiptKeys(client, 'a1');
    await readReceiptKeys(client);
    expect(asked.map(one => [one.method, path(one), one.body])).toEqual([
      ['GET', '/server/receipts?level=organization&org=o1&decision=DENY&limit=20', undefined],
      ['POST', '/server/receipts/verify', { agent: 'a1', log: 'l1', level: 'personal' }],
      ['GET', '/server/keys?agent=a1', undefined],
      ['GET', '/server/keys', undefined]
    ]);
  });

  it('lists the approvals and settles one', async () => {
    const { asked, client } = fake({ items: [{ id: 'h1', status: 'pending' }], next_cursor: null });
    expect((await listApprovals(client, { status: 'pending' })).items).toHaveLength(1);
    await resolveApproval(client, 'h/1', 'allow', 'Checked with the buyer.');
    await resolveApproval(client, 'h1', 'deny');
    expect(asked.map(one => [one.method, path(one), one.body])).toEqual([
      ['GET', '/server/approvals?status=pending', undefined],
      ['POST', '/server/approvals/h%2F1/resolve', { outcome: 'allow', note: 'Checked with the buyer.' }],
      ['POST', '/server/approvals/h1/resolve', { outcome: 'deny', note: '' }]
    ]);
    await expect(listApprovals(fake({ holds: [] }).client)).rejects.toThrow('Agent Server answered the approvals without them.');
  });

  it('reads the counts over a period', async () => {
    const { asked, client } = fake({ level: 'personal', total: 0, counts: {}, series: [] });
    await readTelemetry(client, { level: 'personal', since: '2026-12-07T00:00:00.000Z', bucket: 'day' });
    expect(path(asked[0])).toBe('/server/telemetry?level=personal&since=2026-12-07T00%3A00%3A00.000Z&bucket=day');
  });
});

describe('the records', () => {
  it('reads the activity, the policy and an organization’s overview and usage', async () => {
    const { asked, client } = fake({ any: 'document' });
    expect(await readActivity(client)).toEqual({ any: 'document' });
    await readActivity(client, { org: 'o1' });
    await readPolicy(client, { org: 'o1', agent: 'client-1' });
    await readOrganizationOverview(client, 'o 1', { team: 't1' });
    await readOrganizationUsage(client, 'o1');
    expect(asked.map(path)).toEqual([
      '/server/activity',
      '/server/activity?org=o1',
      '/server/policy?org=o1&agent=client-1',
      '/server/organizations/o%201/overview?team=t1',
      '/server/organizations/o1/usage'
    ]);
    await expect(readActivity(fake([]).client)).rejects.toThrow('Agent Server answered the activity without it.');
  });

  it('pages the audit ledger and exports it as a file', async () => {
    const { asked, client } = fake({ items: [{ tool: 'search' }], next_cursor: 'c2', retention_days: 90 });
    const page = await readAudit(client, { tool: 'search', method: 'pap.*' }, { cursor: 'c1', limit: 50 });
    expect(page.next_cursor).toBe('c2');
    expect(path(asked[0])).toBe('/server/audit?tool=search&method=pap.*&cursor=c1&limit=50');
    const exported = fake('a,b\n1,2\n', 200, { 'content-type': 'text/csv', 'content-disposition': 'attachment; filename="audit-2026-12-14.csv"' });
    const file = await exportAudit(exported.client, { org: 'o1' }, 'csv');
    expect(path(exported.asked[0])).toBe('/server/audit?org=o1&export=csv');
    expect(file.name).toBe('audit-2026-12-14.csv');
    expect(file.mediaType).toBe('text/csv');
    expect(await file.blob.text()).toBe('a,b\n1,2\n');
    await expect(exportAudit(fake({ detail: 'export is jsonl or csv' }, 400).client)).rejects.toThrow('export is jsonl or csv');
  });

  it('lists the alerts and acknowledges one', async () => {
    const { asked, client } = fake({ items: [{ uid: 'al1' }], uid: 'al1' });
    expect(await listAlerts(client, { org: 'o1', unacknowledged: true })).toEqual([{ uid: 'al1' }]);
    await listAlerts(client);
    await acknowledgeAlert(client, 'al1');
    expect(asked.map(one => [one.method, path(one)])).toEqual([
      ['GET', '/server/alerts?org=o1&unacknowledged=true'],
      ['GET', '/server/alerts'],
      ['POST', '/server/alerts/al1/acknowledge']
    ]);
  });
});

describe('tool approvals', () => {
  const approval = { id: 'ap1', agent_id: 'a1', tool_name: 'send_mail', status: 'pending', read: false, note: null };

  it('lists them, counts those pending and reads one', async () => {
    const { asked, client } = fake({ success: true, total: 4, approvals: [approval], count: 2, ...approval });
    expect(await listToolApprovals(client, { status: 'pending', agent_id: 'a1', limit: 10 })).toEqual({ approvals: [approval], total: 4 });
    expect(await countPendingToolApprovals(client)).toBe(2);
    expect((await readToolApproval(client, 'ap1')).tool_name).toBe('send_mail');
    expect(asked.map(path)).toEqual(['/tool-approvals?status=pending&agent_id=a1&limit=10', '/tool-approvals/pending/count', '/tool-approvals/ap1']);
  });

  it('approves and rejects with a note and nothing else, and marks read or unread', async () => {
    const { asked, client } = fake({ success: true, approval: { ...approval, status: 'approved' } });
    expect((await approveToolApproval(client, 'ap1', 'Fine.')).status).toBe('approved');
    await rejectToolApproval(client, 'ap1');
    await markToolApprovalRead(client, 'ap1');
    await markToolApprovalRead(client, 'ap1', false);
    expect(asked.map(one => [one.method, path(one), one.body])).toEqual([
      ['POST', '/tool-approvals/ap1/approve', { note: 'Fine.' }],
      ['POST', '/tool-approvals/ap1/reject', {}],
      ['POST', '/tool-approvals/ap1/mark-read', undefined],
      ['POST', '/tool-approvals/ap1/mark-unread', undefined]
    ]);
  });

  it('says why a decision is refused', async () => {
    const { client } = fake({ detail: 'The person it waits on decides it.' }, 403);
    const refused = await approveToolApproval(client, 'ap1').catch(error => error);
    expect(refused).toBeInstanceOf(ServerRefused);
    expect(refused.status).toBe(403);
    expect(refused.message).toBe('The person it waits on decides it.');
  });
});

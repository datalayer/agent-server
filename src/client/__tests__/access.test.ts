/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import { describe, expect, it } from 'vitest';
import {
  accessAppliedOf,
  accessFiguresOf,
  accessHeadline,
  accessWithAgent,
  accessWithEnforce,
  accessWithImpersonators,
  accessWithoutAgent,
  accessWithPurpose,
  agentTokenProblem,
  impersonatorsSeen,
  operatorsOf,
  pagePathProblem,
  readAccessApplied,
  readAccessFigures,
  readSiteAccess,
  readSitePage,
  readWrittenPages,
  removePageMarkdown,
  ServerRefused,
  setSiteAccess,
  siteAccessOf,
  sitePageOf,
  uncheckedOf,
  writePageMarkdown,
  type SiteAccess
} from '../index.js';

type Call = { url: string; method: string; body: unknown; authorization: string };

/** A client whose `fetch` answers from a table and keeps what it was asked. */
function clientOf(answer: (call: Call) => { status?: number; body: unknown }) {
  const calls: Call[] = [];
  const fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const call: Call = {
      url: String(input),
      method: init?.method ?? 'GET',
      body: typeof init?.body === 'string' ? JSON.parse(init.body) : undefined,
      authorization: (init?.headers as Record<string, string>)?.Authorization ?? ''
    };
    calls.push(call);
    const { status = 200, body } = answer(call);
    return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  }) as typeof globalThis.fetch;
  return { client: { baseUrl: 'https://run.example', token: 'person', fetch }, calls };
}

const family = (token: string, operator: string, purpose: string, decision = 'allow', more: Record<string, unknown> = {}) => ({
  token,
  operator,
  purpose,
  decision,
  named: false,
  known: true,
  robots_only: false,
  ...more
});

const RAW = {
  access: { purposes: { user: 'allow', search: 'allow', training: 'deny' }, agents: { ClaudeBot: 'allow', SomeNewBot: 'deny' }, enforce: true, refuse_impersonators: false, set: true },
  families: [
    family('GPTBot', 'OpenAI', 'training', 'deny', { verified_by: ['signature', 'address', 'whois'] }),
    family('OAI-SearchBot', 'OpenAI', 'search'),
    family('ChatGPT-User', 'OpenAI', 'user'),
    family('ClaudeBot', 'Anthropic', 'training', 'allow', { named: true }),
    family('Claude-User', 'Anthropic', 'user'),
    family('Google-Extended', 'Google', 'training', 'deny', { robots_only: true }),
    family('SomeNewBot', '', '', 'deny', { named: true, known: false })
  ],
  crawlers: { allow: ['OAI-SearchBot', 'ChatGPT-User', 'ClaudeBot', 'Claude-User'], deny: ['GPTBot', 'Google-Extended', 'SomeNewBot'], enforce: true },
  verification: { methods: ['signature', 'address', 'dns'], refuse_impersonators: false, since: '0.0.8' }
};

const ACCESS: SiteAccess = siteAccessOf(RAW);

describe('which agents may read a website', () => {
  it('reads the setting, every agent it speaks of and the block it makes', () => {
    expect(ACCESS.access).toEqual({
      purposes: { user: 'allow', search: 'allow', training: 'deny' },
      agents: { ClaudeBot: 'allow', SomeNewBot: 'deny' },
      enforce: true,
      refuseImpersonators: false,
      set: true
    });
    expect(ACCESS.families[5]).toEqual({
      token: 'Google-Extended',
      operator: 'Google',
      purpose: 'training',
      decision: 'deny',
      named: false,
      known: true,
      robotsOnly: true,
      verifiedBy: []
    });
    // The proofs the Agent Server can check for an agent: only those this client knows.
    expect(ACCESS.families[0]!.verifiedBy).toEqual(['signature', 'address']);
    expect(ACCESS.families[6]).toMatchObject({ token: 'SomeNewBot', purpose: '', known: false, named: true });
    expect(ACCESS.crawlers.deny).toEqual(['GPTBot', 'Google-Extended', 'SomeNewBot']);
    expect(ACCESS.verification).toEqual({ methods: ['signature', 'address', 'dns'], since: '0.0.8' });
    // A service of before says `none`, and nothing of impersonators: no proof, a setting it does not know.
    const before = siteAccessOf({ ...RAW, access: { purposes: {}, agents: {}, enforce: false, set: false }, verification: 'none' });
    expect(before.verification).toEqual({ methods: [], since: '' });
    expect(before.access.refuseImpersonators).toBeNull();
    expect(() => siteAccessOf({ access: {} })).toThrow('without its agents');
  });

  it('groups the known agents by company and purpose', () => {
    const operators = operatorsOf(ACCESS.families);
    expect(operators.map(item => item.operator)).toEqual(['OpenAI', 'Anthropic', 'Google']);
    expect(operators[0]!.byPurpose.training?.token).toBe('GPTBot');
    expect(operators[0]!.byPurpose.search?.token).toBe('OAI-SearchBot');
    expect(operators[1]!.byPurpose.search).toBeUndefined();
  });

  it('names an agent only while it differs from its purpose', () => {
    // GPTBot follows training (refused): allowing it names it; refusing it again forgets the name.
    const allowed = accessWithAgent(ACCESS, 'GPTBot', 'allow');
    expect(allowed.agents).toEqual({ ClaudeBot: 'allow', GPTBot: 'allow', SomeNewBot: 'deny' });
    expect(accessWithAgent(ACCESS, 'ClaudeBot', 'deny').agents).toEqual({ SomeNewBot: 'deny' });
    // An agent the list does not know has no purpose to follow: it stays named.
    expect(accessWithAgent(ACCESS, 'SomeNewBot', 'allow').agents.SomeNewBot).toBe('allow');
    expect(accessWithoutAgent(ACCESS, 'SomeNewBot').agents).toEqual({ ClaudeBot: 'allow' });
    // A whole purpose switched: its agents follow it again, the others are kept.
    const training = accessWithPurpose(ACCESS, 'training', 'allow');
    expect(training.purposes).toEqual({ user: 'allow', search: 'allow', training: 'allow' });
    expect(training.agents).toEqual({ SomeNewBot: 'deny' });
    expect(training.enforce).toBe(true);
    // Nothing of the setting read is changed.
    expect(ACCESS.access.agents).toEqual({ ClaudeBot: 'allow', SomeNewBot: 'deny' });
  });

  it('says the rule in one sentence', () => {
    const all = siteAccessOf({ ...RAW, families: RAW.families.map(item => ({ ...item, decision: 'allow' })) });
    expect(accessHeadline(all, 'shop.example.com')).toBe('Every AI agent may read shop.example.com.');
    const none = siteAccessOf({ ...RAW, families: RAW.families.map(item => ({ ...item, decision: 'deny' })) });
    expect(accessHeadline(none, 'shop.example.com')).toBe('No AI agent may read shop.example.com.');
    // Training is not refused whole (ClaudeBot is allowed): its agents refused are counted.
    expect(accessHeadline(ACCESS, 'shop.example.com')).toBe('AI agents may read shop.example.com, except 3 agents.');
    const whole = siteAccessOf({ ...RAW, families: RAW.families.map(item => (item.token === 'ClaudeBot' ? { ...item, decision: 'deny' } : item)) });
    expect(accessHeadline(whole, 'shop.example.com')).toBe(
      'AI agents may read shop.example.com, except those collecting pages for training and 1 other agent.'
    );
  });

  it('checks an agent token as the service does', () => {
    expect(agentTokenProblem('GPTBot')).toBe('');
    expect(agentTokenProblem('meta-externalagent')).toBe('');
    expect(agentTokenProblem('GPT Bot')).not.toBe('');
    expect(agentTokenProblem('')).not.toBe('');
    expect(agentTokenProblem('x'.repeat(65))).not.toBe('');
  });

  it('reads the figures, and says when refusals are not counted', () => {
    const now = accessFiguresOf({ days: 7, totals: { requests: 12, verified: 0, refused: 3 }, agents: [{ agent: 'GPTBot', requests: 3, refused: 3 }] });
    expect(now).toEqual({
      days: 7,
      requests: 12,
      refused: 3,
      verified: null,
      impersonators: null,
      checked: null,
      verifiedBy: { signature: 0, address: 0, dns: 0 },
      agents: [{ agent: 'GPTBot', requests: 3, refused: 3, verified: null, impersonators: null, checked: null }]
    });
    // A service that does not count refusals answers none: never a zero passed off as counted.
    const before = accessFiguresOf({ days: 7, totals: { requests: 12, verified: 0 }, agents: [{ agent: 'GPTBot', requests: 3 }] });
    expect(before.refused).toBeNull();
    expect(before.agents[0]!.refused).toBeNull();
  });

  it('reads who was verified and who was an impersonator, and says when nobody checked', () => {
    const checked = accessFiguresOf({
      days: 7,
      totals: { requests: 10, verified: 5, refused: 1, impersonators: 3, checked: 10 },
      verified_by: { signature: 1, address: 3, dns: 1 },
      agents: [
        { agent: 'GPTBot', requests: 6, refused: 1, verified: 3, impersonators: 2, checked: 6 },
        { agent: 'ChatGPT-User', requests: 2, refused: 0, verified: 0, impersonators: 1, checked: 2 },
        { agent: 'Bytespider', requests: 2, refused: 0, verified: 0, impersonators: 0, checked: 2 }
      ]
    });
    expect([checked.verified, checked.impersonators, checked.checked]).toEqual([5, 3, 10]);
    expect(checked.verifiedBy).toEqual({ signature: 1, address: 3, dns: 1 });
    expect(checked.agents[0]).toEqual({ agent: 'GPTBot', requests: 6, refused: 1, verified: 3, impersonators: 2, checked: 6 });
    expect(uncheckedOf(checked)).toBe(2);
    expect(impersonatorsSeen(checked)).toEqual([
      { agent: 'GPTBot', impersonators: 2, requests: 6 },
      { agent: 'ChatGPT-User', impersonators: 1, requests: 2 }
    ]);
    // An Agent Server that checks nobody (none of its events said what it found): never a zero
    // passed off as "no impersonator".
    const unchecked = accessFiguresOf({
      days: 7,
      totals: { requests: 4, verified: 0, refused: 0, impersonators: 0, checked: 0 },
      agents: [{ agent: 'GPTBot', requests: 4, refused: 0, verified: 0, impersonators: 0, checked: 0 }]
    });
    expect([unchecked.verified, unchecked.impersonators, unchecked.checked]).toEqual([null, null, null]);
    expect(unchecked.agents[0]!.impersonators).toBeNull();
    expect(uncheckedOf(unchecked)).toBeNull();
    expect(impersonatorsSeen(unchecked)).toEqual([]);
  });

  it('refuses impersonators only on a service that knows the setting', async () => {
    const { client, calls } = clientOf(() => ({ body: RAW }));
    await setSiteAccess(client, '01SITE', accessWithImpersonators(ACCESS, true));
    expect(calls[0]!.body).toEqual({
      purposes: { user: 'allow', search: 'allow', training: 'deny' },
      agents: { ClaudeBot: 'allow', SomeNewBot: 'deny' },
      enforce: true,
      refuse_impersonators: true
    });
    // Every other change carries the setting along as it stands.
    const kept = siteAccessOf({ ...RAW, access: { ...RAW.access, refuse_impersonators: true } });
    expect(accessWithAgent(kept, 'GPTBot', 'allow').refuseImpersonators).toBe(true);
    expect(accessWithPurpose(kept, 'search', 'deny').refuseImpersonators).toBe(true);
    expect(accessWithoutAgent(kept, 'ClaudeBot').refuseImpersonators).toBe(true);
    expect(accessWithEnforce(kept, false)).toMatchObject({ enforce: false, refuseImpersonators: true });
    expect(accessWithEnforce(ACCESS, false).agents).toEqual({ ClaudeBot: 'allow', SomeNewBot: 'deny' });
    // A service of before would refuse a change that names it: it is left out.
    const before = siteAccessOf({ ...RAW, access: { purposes: {}, agents: {}, enforce: false, set: false } });
    await setSiteAccess(client, '01SITE', accessWithPurpose(before, 'training', 'deny'));
    expect(Object.keys(calls[1]!.body as object).sort()).toEqual(['agents', 'enforce', 'purposes']);
  });

  it('asks the service at its routes, as the person', async () => {
    const { client, calls } = clientOf(call => {
      if (call.url.includes('/access/applied')) {
        return { body: { state: 'differs', path: '/robots.txt', checked_at: '2026-12-15T10:00:00Z', differs: ['GPTBot'], says: 'Not yet.' } };
      }
      if (call.url.includes('/reads')) {
        return { body: { days: 7, totals: { requests: 2 }, agents: [] } };
      }
      return { body: RAW };
    });
    expect((await readSiteAccess(client, '01SITE')).access.set).toBe(true);
    await setSiteAccess(client, '01SITE', accessWithPurpose(ACCESS, 'search', 'deny'));
    expect(await readAccessApplied(client, '01SITE')).toEqual({ state: 'differs', path: '/robots.txt', checkedAt: '2026-12-15T10:00:00Z', differs: ['GPTBot'], says: 'Not yet.' });
    expect((await readAccessFigures(client, '01SITE', 7)).requests).toBe(2);
    expect(calls.map(call => `${call.method} ${call.url.replace('https://run.example/api/ai-agents/v1/server', '')}`)).toEqual([
      'GET /sites/01SITE/access',
      'PUT /sites/01SITE/access',
      'GET /sites/01SITE/access/applied',
      'GET /sites/01SITE/reads?days=7'
    ]);
    expect(calls[1]!.body).toEqual({
      purposes: { user: 'allow', search: 'deny', training: 'deny' },
      agents: { ClaudeBot: 'allow', SomeNewBot: 'deny' },
      enforce: true,
      refuse_impersonators: false
    });
    expect(calls.every(call => call.authorization === 'Bearer person')).toBe(true);
    expect(() => accessAppliedOf({ state: 'perhaps' })).toThrow();
  });

  it('says the service’s sentence when it refuses, and its status when the route is not there', async () => {
    const refused = clientOf(() => ({ status: 422, body: { detail: { code: 'access_agent_invalid', message: 'An agent is named by its token.' } } }));
    await expect(setSiteAccess(refused.client, '01SITE', accessWithAgent(ACCESS, 'GPTBot', 'allow'))).rejects.toMatchObject({
      status: 422,
      code: 'access_agent_invalid',
      message: 'Which agents may read your website could not be saved: An agent is named by its token.'
    });
    const absent = clientOf(() => ({ status: 404, body: { detail: 'Not Found' } }));
    const error = await readSiteAccess(absent.client, '01SITE').catch(caught => caught);
    expect(error).toBeInstanceOf(ServerRefused);
    expect(error.status).toBe(404);
  });
});

describe('one page, as people and as agents get it', () => {
  const PAGE = {
    path: '/pricing',
    url: 'https://shop.example.com/pricing',
    markdown_url: 'https://shop.example.com/pricing.md',
    checked_at: '2026-12-15T10:00:00Z',
    people: { state: 'page', status: 200, title: 'Prices', bytes: 4200, words: 12, tokens: 1050, drawn: true },
    agents: { state: 'markdown', status: 200, markdown: true, text: '# Prices\n', truncated: false, bytes: 9, words: 1, tokens: 3 },
    readability: { level: 'partly', notes: [{ code: 'markdown_thin', message: 'Little to read.' }, { code: 'x' }] },
    written: { path: '/pricing', bytes: 9, updated_at: '2026-12-15T09:00:00Z', markdown: '# Prices\n', served: true }
  };

  it('reads what was read, and what its owner wrote', () => {
    const page = sitePageOf(PAGE);
    expect(page.markdownUrl).toBe('https://shop.example.com/pricing.md');
    expect(page.people).toEqual({ state: 'page', status: 200, title: 'Prices', bytes: 4200, words: 12, tokens: 1050, drawn: true });
    expect(page.agents.text).toBe('# Prices\n');
    expect(page.readability).toEqual({ level: 'partly', notes: [{ code: 'markdown_thin', message: 'Little to read.' }] });
    expect(page.written).toEqual({ path: '/pricing', bytes: 9, updatedAt: '2026-12-15T09:00:00Z', markdown: '# Prices\n', served: true });
    expect(sitePageOf({ ...PAGE, written: null }).written).toBeNull();
    expect(() => sitePageOf({ ...PAGE, people: { state: 'perhaps' } })).toThrow('without what it read');
  });

  it('checks a path as the service does', () => {
    expect(pagePathProblem('/')).toBe('');
    expect(pagePathProblem('/docs/intro')).toBe('');
    for (const bad of ['pricing', '//evil.example.com', '/a?b=1', '/a#b', '/a b', '/a\\b', `/${'x'.repeat(600)}`]) {
      expect(pagePathProblem(bad)).not.toBe('');
    }
  });

  it('reads a page, writes its Markdown and removes it at the service’s routes', async () => {
    const { client, calls } = clientOf(call => {
      if (call.url.includes('/page?')) {
        return { body: PAGE };
      }
      if (call.method === 'PUT') {
        return { body: { page: { path: '/pricing', bytes: 12, updated_at: '2026-12-15T11:00:00Z', markdown: '# Prices\n\nx\n' } } };
      }
      if (call.method === 'DELETE') {
        return { body: { removed: '/pricing' } };
      }
      return { body: { pages: [{ path: '/pricing', bytes: 12, updated_at: '2026-12-15T11:00:00Z' }], limit: 50, max_bytes: 204800 } };
    });
    expect((await readSitePage(client, '01SITE', '/pricing')).path).toBe('/pricing');
    expect(await writePageMarkdown(client, '01SITE', '/pricing', '# Prices\n\nx\n')).toEqual({ path: '/pricing', bytes: 12, updatedAt: '2026-12-15T11:00:00Z' });
    expect(await readWrittenPages(client, '01SITE')).toEqual({ pages: [{ path: '/pricing', bytes: 12, updatedAt: '2026-12-15T11:00:00Z' }], limit: 50, maxBytes: 204800 });
    await removePageMarkdown(client, '01SITE', '/pricing');
    expect(calls.map(call => `${call.method} ${call.url.replace('https://run.example/api/ai-agents/v1/server', '')}`)).toEqual([
      'GET /sites/01SITE/page?path=%2Fpricing',
      'PUT /sites/01SITE/markdown',
      'GET /sites/01SITE/markdown',
      'DELETE /sites/01SITE/markdown?path=%2Fpricing'
    ]);
    expect(calls[1]!.body).toEqual({ path: '/pricing', markdown: '# Prices\n\nx\n' });
  });
});

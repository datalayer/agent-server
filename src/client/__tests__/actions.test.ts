/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import { describe, expect, it } from 'vitest';
import {
  actionInputSchema,
  actionNameOf,
  actionsProblem,
  fieldsProblem,
  readRequests,
  readSiteActions,
  removeRequest,
  requestActionOf,
  ServerRefused,
  setSiteActions,
  settleRequest,
  siteRequestOf,
  siteRequestsOf,
  tryRequestAction,
  type RequestAction
} from '../index.js';

type Asked = { url: string; method: string; body: unknown };

function fake(answer: unknown, status = 200) {
  const asked: Asked[] = [];
  const fetch = (async (url: string, init: RequestInit = {}) => {
    asked.push({ url, method: init.method ?? 'GET', body: typeof init.body === 'string' ? JSON.parse(init.body) : init.body });
    return new Response(JSON.stringify(answer), { status });
  }) as unknown as typeof globalThis.fetch;
  return { asked, client: { baseUrl: 'https://agents.example/', token: 't0', fetch } };
}

const path = (asked: Asked | undefined): string => (asked?.url ?? '').split('/api/ai-agents/v1')[1] ?? '';

const CONTACT: RequestAction = {
  name: 'contact_sales',
  title: 'Contact sales',
  description: 'Ask the sales team to get back to the person.',
  fields: [
    { name: 'email', label: 'Email', description: '', required: true },
    { name: 'message', label: 'What they need', description: 'In their words.', required: true },
    { name: 'company', label: '', description: '', required: false }
  ],
  enabled: true
};

const REQUEST = {
  uid: '01JZ0000000000000000000001',
  site_uid: 's1',
  host: 'shop.example',
  action: 'contact_sales',
  title: 'Contact sales',
  fields: { email: 'ada@example.com', message: 'A quote', seats: 40 },
  agent: 'ChatGPT-User',
  state: 'open',
  answer: '',
  test: false,
  created_at: '2026-12-15T10:00:00Z',
  settled_at: null
};

describe('request actions', () => {
  it('names an action from its title, as agents can call it', () => {
    expect(actionNameOf('Contact sales')).toBe('contact_sales');
    expect(actionNameOf('  Demander un devis ! ')).toBe('demander_un_devis');
    expect(actionNameOf('24/7 support')).toBe('a_24_7_support');
    expect(actionNameOf('?')).toBe('');
    expect(actionNameOf('x'.repeat(80))).toHaveLength(48);
  });

  it('says what is wrong with the actions, as the service would', () => {
    expect(actionsProblem([CONTACT])).toBe('');
    expect(actionsProblem([CONTACT, CONTACT])).toMatch(/Two actions are named contact_sales/);
    expect(actionsProblem([{ ...CONTACT, name: 'Contact Sales' }])).toMatch(/not a name agents can call/);
    expect(actionsProblem([{ ...CONTACT, name: 'request_status' }])).toMatch(/reads a request back/);
    expect(actionsProblem([{ ...CONTACT, title: ' ' }])).toBe('An action has a title.');
    expect(actionsProblem([{ ...CONTACT, fields: [] }])).toMatch(/has no field/);
    expect(actionsProblem([{ ...CONTACT, fields: [CONTACT.fields[0]!, CONTACT.fields[0]!] }])).toMatch(/names the field email twice/);
    expect(actionsProblem(Array.from({ length: 11 }, (_, index) => ({ ...CONTACT, name: `a_${index}` })))).toMatch(/at most 10/);
  });

  it('says what is wrong with the fields as filled', () => {
    expect(fieldsProblem(CONTACT, { email: 'ada@example.com', message: 'A quote' })).toBe('');
    expect(fieldsProblem(CONTACT, { email: 'ada@example.com', message: '  ' })).toBe('What they need is required.');
    expect(fieldsProblem(CONTACT, { email: 'a', message: 'm', company: 'x'.repeat(4001) })).toBe('company holds at most 4000 characters.');
  });

  it('writes the input schema an agent sees', () => {
    expect(actionInputSchema(CONTACT)).toEqual({
      type: 'object',
      properties: {
        email: { type: 'string', maxLength: 4000, description: 'Email', title: 'Email' },
        message: { type: 'string', maxLength: 4000, description: 'In their words.', title: 'What they need' },
        company: { type: 'string', maxLength: 4000 }
      },
      additionalProperties: false,
      required: ['email', 'message']
    });
  });

  it('reads an action as the service answers it, and refuses one without its name', () => {
    expect(requestActionOf({ name: 'ask_quote', fields: [{ name: 'email', required: true }] })).toEqual({
      name: 'ask_quote',
      title: 'ask_quote',
      description: '',
      fields: [{ name: 'email', label: '', description: '', required: true }],
      enabled: true
    });
    expect(requestActionOf({ ...CONTACT, enabled: false }).enabled).toBe(false);
    expect(() => requestActionOf({ title: 'No name' })).toThrow(/without its name/);
  });

  it('reads and keeps the actions of a website', async () => {
    const read = fake({ actions: [CONTACT] });
    expect(await readSiteActions(read.client, 's/1')).toEqual([CONTACT]);
    expect(path(read.asked[0])).toBe('/server/sites/s%2F1/actions');
    const kept = fake({ actions: [CONTACT] });
    expect(await setSiteActions(kept.client, 's1', [CONTACT])).toEqual([CONTACT]);
    expect([kept.asked[0]!.method, path(kept.asked[0]!), kept.asked[0]!.body]).toEqual(['PUT', '/server/sites/s1/actions', { actions: [CONTACT] }]);
  });

  it('throws the service’s sentence and its code when the actions are refused', async () => {
    const { client } = fake({ detail: { code: 'actions_too_many', message: 'A website has at most 10 request actions.' } }, 422);
    const refused = await setSiteActions(client, 's1', []).catch(error => error);
    expect(refused).toBeInstanceOf(ServerRefused);
    expect([refused.status, refused.code, refused.message]).toEqual([422, 'actions_too_many', 'The actions could not be kept: A website has at most 10 request actions.']);
  });

  it('says a service that has no such route yet with its status', async () => {
    const { client } = fake({ detail: 'Not Found' }, 404);
    const refused = await readRequests(client).catch(error => error);
    expect([refused.status, refused.message]).toEqual([404, 'Your requests could not be read: Not Found']);
  });
});

describe('requests', () => {
  it('reads a request as text, whatever an agent sent', () => {
    const request = siteRequestOf(REQUEST);
    expect(request.fields).toEqual({ email: 'ada@example.com', message: 'A quote', seats: '40' });
    expect([request.siteUid, request.createdAt, request.settledAt, request.state, request.test]).toEqual(['s1', '2026-12-15T10:00:00Z', '', 'open', false]);
    expect(siteRequestOf({ ...REQUEST, state: 'lost' }).state).toBe('open');
    expect(() => siteRequestOf({ action: 'x' })).toThrow(/without its reference/);
  });

  it('counts those that wait when the service does not', () => {
    expect(siteRequestsOf({ requests: [REQUEST, { ...REQUEST, uid: 'r2', state: 'closed' }] }).open).toBe(1);
    expect(siteRequestsOf({ requests: [], open: 3 }).open).toBe(3);
    expect(siteRequestsOf(null)).toEqual({ requests: [], open: 0 });
  });

  it('reads the requests, of one website and one state when named', async () => {
    const all = fake({ requests: [REQUEST], open: 1 });
    expect((await readRequests(all.client)).requests[0]!.uid).toBe(REQUEST.uid);
    expect(path(all.asked[0])).toBe('/server/requests');
    const some = fake({ requests: [], open: 0 });
    await readRequests(some.client, { siteUid: 's1', state: 'answered' });
    expect(path(some.asked[0])).toBe('/server/requests?site=s1&state=answered');
  });

  it('answers, closes, opens again and removes a request', async () => {
    const answered = fake({ request: { ...REQUEST, state: 'answered', answer: 'We wrote to Ada.' } });
    expect((await settleRequest(answered.client, REQUEST.uid, 'answered', 'We wrote to Ada.')).answer).toBe('We wrote to Ada.');
    expect([answered.asked[0]!.method, path(answered.asked[0]!), answered.asked[0]!.body]).toEqual([
      'POST',
      `/server/requests/${REQUEST.uid}/settle`,
      { state: 'answered', answer: 'We wrote to Ada.' }
    ]);
    const closed = fake({ request: { ...REQUEST, state: 'closed' } });
    await settleRequest(closed.client, REQUEST.uid, 'closed');
    expect(closed.asked[0]!.body).toEqual({ state: 'closed' });
    const removed = fake({ removed: REQUEST.uid });
    await removeRequest(removed.client, REQUEST.uid);
    expect([removed.asked[0]!.method, path(removed.asked[0]!)]).toEqual(['DELETE', `/server/requests/${REQUEST.uid}`]);
  });

  it('sends a test request through an action', async () => {
    const tried = fake({ request: { ...REQUEST, test: true, agent: 'you (a test)' } }, 201);
    const request = await tryRequestAction(tried.client, 's1', 'contact_sales', { email: 'a@example.com' });
    expect(request.test).toBe(true);
    expect([tried.asked[0]!.method, path(tried.asked[0]!), tried.asked[0]!.body]).toEqual([
      'POST',
      '/server/sites/s1/actions/contact_sales/try',
      { fields: { email: 'a@example.com' } }
    ]);
  });
});

/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * A website's request actions, and the requests agents send through them.
 *
 * A request action is a named form (contact sales, a support request, a
 * quote, a call to book): the website's Agent Server serves it as an MCP tool,
 * an agent fills its fields for the person it helps, and what it sends waits
 * for the website's owner on Datalayer, who answers or closes it. The agent
 * reads the answer back with the reference it was given.
 *
 * What a request holds was written by an agent Datalayer does not run: it is
 * read here as text and only ever shown as text.
 */

import { serverRequest, type ServerClientOptions } from './http.js';

/** One field of the form: text the agent fills. */
export type ActionField = { name: string; label: string; description: string; required: boolean };

/** A request action as its owner keeps it. */
export type RequestAction = {
  /** The name agents call the tool by. */
  name: string;
  title: string;
  description: string;
  fields: ActionField[];
  /** On: in the website's generated configuration, so served once its Agent Server runs with it. */
  enabled: boolean;
};

export type RequestState = 'open' | 'answered' | 'closed';

/** A request an agent sent through an action. */
export type SiteRequest = {
  /** Its reference: what the agent was given, and reads it back by. */
  uid: string;
  siteUid: string;
  /** The website's host; `''` when the website is gone. */
  host: string;
  action: string;
  /** The action's title when the request was sent. */
  title: string;
  fields: Record<string, string>;
  /** The agent family that sent it, as its website's Agent Server named it. */
  agent: string;
  state: RequestState;
  /** What its owner answered: the agent reads it back. */
  answer: string;
  /** Sent by the owner, to try the action. */
  test: boolean;
  createdAt: string;
  settledAt: string;
};

/** The owner's requests, those that wait first, and how many wait in all. */
export type SiteRequests = { requests: SiteRequest[]; open: number };

// --- what the service and the Agent Server both hold an action to ----------------------------

export const ACTIONS_PER_SITE = 10;
export const FIELDS_PER_ACTION = 12;
/** The longest value of a field, in characters. */
export const FIELD_VALUE_CHARS = 4000;
export const ANSWER_CHARS = 2000;
/** The tool the Agent Server serves beside the actions, which reads a request back. */
export const REQUEST_STATUS_TOOL = 'request_status';
const NAME = /^[a-z][a-z0-9_]{1,47}$/;

/** A name agents can call, from a title: `Contact sales` is `contact_sales`. */
export function actionNameOf(title: string): string {
  const name = title
    .toLowerCase()
    .normalize('NFKD')
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .replace(/^([^a-z])/, 'a_$1')
    .slice(0, 48)
    .replace(/_+$/, '');
  return name.length >= 2 ? name : '';
}

/** What is wrong with a website's actions, in a sentence, or `''`: as the service checks them. */
export function actionsProblem(actions: readonly RequestAction[]): string {
  if (actions.length > ACTIONS_PER_SITE) {
    return `A website has at most ${ACTIONS_PER_SITE} request actions.`;
  }
  const seen = new Set<string>();
  for (const action of actions) {
    if (!action.title.trim()) {
      return 'An action has a title.';
    }
    if (!NAME.test(action.name)) {
      return `“${action.name}” is not a name agents can call: lowercase letters, digits and _, starting with a letter, 2 to 48 of them.`;
    }
    if (action.name === REQUEST_STATUS_TOOL) {
      return `${REQUEST_STATUS_TOOL} is the tool that reads a request back: name the action otherwise.`;
    }
    if (seen.has(action.name)) {
      return `Two actions are named ${action.name}: agents call each by its own name.`;
    }
    seen.add(action.name);
    if (!action.fields.length) {
      return `${action.title} has no field: an agent has nothing to fill.`;
    }
    if (action.fields.length > FIELDS_PER_ACTION) {
      return `${action.title} has more than ${FIELDS_PER_ACTION} fields.`;
    }
    const fields = new Set<string>();
    for (const field of action.fields) {
      if (!NAME.test(field.name)) {
        return `“${field.name}” is not a field name: lowercase letters, digits and _, starting with a letter.`;
      }
      if (fields.has(field.name)) {
        return `${action.title} names the field ${field.name} twice.`;
      }
      fields.add(field.name);
    }
  }
  return '';
}

/** What is wrong with the fields as filled, in a sentence, or `''`: as a request is checked. */
export function fieldsProblem(action: Pick<RequestAction, 'fields'>, filled: Record<string, string>): string {
  for (const field of action.fields) {
    const value = (filled[field.name] ?? '').trim();
    if (field.required && !value) {
      return `${field.label || field.name} is required.`;
    }
    if (value.length > FIELD_VALUE_CHARS) {
      return `${field.label || field.name} holds at most ${FIELD_VALUE_CHARS} characters.`;
    }
  }
  return '';
}

/** The input schema an agent sees for the action's tool, as the Agent Server writes it. */
export function actionInputSchema(action: Pick<RequestAction, 'fields'>): Record<string, unknown> {
  const properties: Record<string, unknown> = {};
  for (const field of action.fields) {
    properties[field.name] = {
      type: 'string',
      maxLength: FIELD_VALUE_CHARS,
      ...(field.description || field.label ? { description: field.description || field.label } : {}),
      ...(field.label ? { title: field.label } : {})
    };
  }
  const required = action.fields.filter(field => field.required).map(field => field.name);
  return { type: 'object', properties, additionalProperties: false, ...(required.length ? { required } : {}) };
}

// --- reading the service's answers ----------------------------------------------------------

const text = (value: unknown): string => (typeof value === 'string' ? value : '');
const record = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
const list = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);

/** An action as the service answers it; one without its name is refused. */
export function requestActionOf(raw: unknown): RequestAction {
  const said = record(raw);
  if (!text(said.name)) {
    throw new Error('Agent Server answered an action without its name.');
  }
  return {
    name: text(said.name),
    title: text(said.title) || text(said.name),
    description: text(said.description),
    fields: list(said.fields).map(item => {
      const field = record(item);
      return { name: text(field.name), label: text(field.label), description: text(field.description), required: field.required === true };
    }),
    enabled: said.enabled !== false
  };
}

const STATES: readonly RequestState[] = ['open', 'answered', 'closed'];

/** A request as the service answers it; one without its reference is refused. */
export function siteRequestOf(raw: unknown): SiteRequest {
  const said = record(raw);
  if (!text(said.uid)) {
    throw new Error('Agent Server answered a request without its reference.');
  }
  const fields: Record<string, string> = {};
  for (const [name, value] of Object.entries(record(said.fields))) {
    fields[name] = typeof value === 'string' ? value : JSON.stringify(value);
  }
  return {
    uid: text(said.uid),
    siteUid: text(said.site_uid),
    host: text(said.host),
    action: text(said.action),
    title: text(said.title) || text(said.action),
    fields,
    agent: text(said.agent),
    state: STATES.includes(said.state as RequestState) ? (said.state as RequestState) : 'open',
    answer: text(said.answer),
    test: said.test === true,
    createdAt: text(said.created_at),
    settledAt: text(said.settled_at)
  };
}

export function siteRequestsOf(raw: unknown): SiteRequests {
  const said = record(raw);
  const requests = list(said.requests).map(siteRequestOf);
  const open = Number(said.open);
  return { requests, open: Number.isFinite(open) && open >= 0 ? Math.trunc(open) : requests.filter(request => request.state === 'open').length };
}

// --- the routes ------------------------------------------------------------------------------

const id = encodeURIComponent;

/** The actions' and the requests' routes, under `SERVER_BASE_PATH`. */
export const ACTION_PATHS = {
  actions: (siteUid: string): string => `/sites/${id(siteUid)}/actions`,
  try: (siteUid: string, name: string): string => `/sites/${id(siteUid)}/actions/${id(name)}/try`,
  requests: '/requests',
  settle: (uid: string): string => `/requests/${id(uid)}/settle`,
  request: (uid: string): string => `/requests/${id(uid)}`
} as const;

const ask = (client: ServerClientOptions, path: string, failure: string, method = 'GET', body?: unknown, query?: Record<string, string>) =>
  serverRequest<Record<string, unknown>>(client, path, { method, body, query, failure });

/** A website's request actions, in the order their owner keeps them. */
export async function readSiteActions(client: ServerClientOptions, siteUid: string): Promise<RequestAction[]> {
  return list(record(await ask(client, ACTION_PATHS.actions(siteUid), 'The actions could not be read')).actions).map(requestActionOf);
}

/** Keep a website's request actions as given: the whole list. */
export async function setSiteActions(client: ServerClientOptions, siteUid: string, actions: readonly RequestAction[]): Promise<RequestAction[]> {
  const answer = await ask(client, ACTION_PATHS.actions(siteUid), 'The actions could not be kept', 'PUT', { actions });
  return list(record(answer).actions).map(requestActionOf);
}

/** Send a request through one of the caller's own actions, to see how it lands: marked as a test. */
export async function tryRequestAction(client: ServerClientOptions, siteUid: string, name: string, fields: Record<string, string>): Promise<SiteRequest> {
  return siteRequestOf(record(await ask(client, ACTION_PATHS.try(siteUid, name), 'The request could not be sent', 'POST', { fields })).request);
}

/** The caller's requests, those that wait first; of one website, in one state, when named. */
export async function readRequests(client: ServerClientOptions, filter: { siteUid?: string; state?: RequestState } = {}): Promise<SiteRequests> {
  return siteRequestsOf(
    await ask(client, ACTION_PATHS.requests, 'Your requests could not be read', 'GET', undefined, { site: filter.siteUid ?? '', state: filter.state ?? '' })
  );
}

/** Answer a request (the agent reads the answer back), close it, or open it again. */
export async function settleRequest(client: ServerClientOptions, uid: string, state: RequestState, answer?: string): Promise<SiteRequest> {
  const body = answer === undefined ? { state } : { state, answer };
  return siteRequestOf(record(await ask(client, ACTION_PATHS.settle(uid), 'The request could not be changed', 'POST', body)).request);
}

export async function removeRequest(client: ServerClientOptions, uid: string): Promise<void> {
  await ask(client, ACTION_PATHS.request(uid), 'The request could not be removed', 'DELETE');
}

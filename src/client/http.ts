/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * How the client asks Agent Server on Datalayer: one address, the caller's
 * token on every request, JSON both ways, and a refusal thrown with the
 * service's own sentence. No framework, no DOM: it runs in a browser, in
 * Node (an Electron main process, a VS Code extension host) and in a worker.
 */

/** Where Agent Server answers and who asks. */
export type ServerClientOptions = {
  /** The origin of the Datalayer service that serves Agent Server, e.g. `https://example.datalayer.run`. */
  baseUrl: string;
  /** The caller's token. */
  token?: string;
  /** The caller's token, read at each request: for a token that is renewed. Read instead of `token` when given. */
  getToken?: () => string | undefined | Promise<string | undefined>;
  /** The `fetch` to ask with; the platform's own when absent. */
  fetch?: typeof fetch;
};

/** The path every route of Agent Server is under. */
export const SERVER_BASE_PATH = '/api/ai-agents/v1/server';

/** A query string's values; an empty, `null` or `undefined` one is left out. */
export type ServerQuery = Record<string, string | number | boolean | undefined | null>;

const searchOf = (query: ServerQuery): string => {
  const parameters = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined && value !== null && value !== '') {
      parameters.set(key, String(value));
    }
  }
  const search = parameters.toString();
  return search ? `?${search}` : '';
};

/** The address of a path on the service, with its query string. */
export const serviceUrl = (baseUrl: string, path: string, query: ServerQuery = {}): string =>
  `${baseUrl.replace(/\/+$/, '')}${path}${searchOf(query)}`;

/** The address of one of Agent Server's routes, with its query string. */
export const serverUrl = (baseUrl: string, suffix: string, query: ServerQuery = {}): string =>
  serviceUrl(baseUrl, `${SERVER_BASE_PATH}${suffix}`, query);

/**
 * The sentence an answer that is not a success says: the service's `detail`
 * (a sentence, or a record with its `message`), else its `message`, else its
 * status.
 */
export function refusalOf(status: number, body: unknown): string {
  const said = body && typeof body === 'object' ? (body as { detail?: unknown; message?: unknown }) : {};
  if (typeof said.detail === 'string' && said.detail) {
    return said.detail;
  }
  const detail = said.detail && typeof said.detail === 'object' ? (said.detail as { message?: unknown }) : {};
  if (typeof detail.message === 'string' && detail.message) {
    return detail.message;
  }
  if (typeof said.message === 'string' && said.message) {
    return said.message;
  }
  return `Agent Server did not answer (${status}). Try again in a moment.`;
}

/** A refusal's code, when the service gives one (`detail.code`); `''` otherwise. */
export function refusalCodeOf(body: unknown): string {
  const detail = body && typeof body === 'object' ? (body as { detail?: unknown }).detail : undefined;
  const code = detail && typeof detail === 'object' ? (detail as { code?: unknown }).code : undefined;
  return typeof code === 'string' ? code : '';
}

/**
 * An answer that is not a success: its status, its body as it came, its code
 * when the service gives one, and its sentence as the message (after what
 * could not be done, when the call names it).
 */
export class ServerRefused extends Error {
  readonly status: number;
  readonly body: unknown;
  readonly code: string;

  constructor(status: number, body: unknown, failure = '') {
    const sentence = refusalOf(status, body);
    super(failure ? `${failure}: ${sentence}` : sentence);
    this.name = 'ServerRefused';
    this.status = status;
    this.body = body;
    this.code = refusalCodeOf(body);
    Object.setPrototypeOf(this, ServerRefused.prototype);
  }
}

export type ServerRequestInit = {
  method?: string;
  body?: unknown;
  query?: ServerQuery;
  /** What could not be done, said before the service's sentence when it refuses. */
  failure?: string;
};

/** A request to a path of the service, answered as the platform's `Response`: the token set, a JSON body written. */
export async function serviceFetch(client: ServerClientOptions, path: string, init: ServerRequestInit = {}): Promise<Response> {
  if (!client.baseUrl) {
    throw new Error('Agent Server has no address: give the client its baseUrl.');
  }
  const token = client.getToken ? await client.getToken() : client.token;
  const ask = client.fetch ?? globalThis.fetch;
  return ask(serviceUrl(client.baseUrl, path, init.query), {
    method: init.method ?? 'GET',
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(init.body === undefined ? {} : { 'Content-Type': 'application/json' })
    },
    ...(init.body === undefined ? {} : { body: JSON.stringify(init.body) })
  });
}

/** A request to a path of the service answered in JSON; a refusal throws {@link ServerRefused}. */
export async function serviceRequest<T = unknown>(client: ServerClientOptions, path: string, init: ServerRequestInit = {}): Promise<T> {
  const response = await serviceFetch(client, path, init);
  const body: unknown = await response.json().catch(() => null);
  if (!response.ok || (body !== null && typeof body === 'object' && (body as { success?: unknown }).success === false)) {
    throw new ServerRefused(response.status, body, init.failure);
  }
  return body as T;
}

/** A request to one of Agent Server's routes, answered as the platform's `Response`. */
export const serverFetch = (client: ServerClientOptions, suffix: string, init: ServerRequestInit = {}): Promise<Response> =>
  serviceFetch(client, `${SERVER_BASE_PATH}${suffix}`, init);

/** A request to one of Agent Server's routes answered in JSON; a refusal throws {@link ServerRefused}. */
export const serverRequest = <T = unknown>(client: ServerClientOptions, suffix: string, init: ServerRequestInit = {}): Promise<T> =>
  serviceRequest<T>(client, `${SERVER_BASE_PATH}${suffix}`, init);

/** A JSON answer read as a record; anything else is an empty one. */
export const recordOf = (value: unknown): Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};

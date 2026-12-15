/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * What Agent Server on Datalayer recorded: the activity (clients, sessions,
 * last calls, today's counts), the audit ledger, the policy in force rule by
 * rule, the alerts that fired, and an organization's overview and usage.
 *
 * These answers are deep documents the service owns: they are given as the
 * service writes them (their keys are its own), with the envelope checked.
 */

import { recordOf, ServerRefused, serverFetch, serverRequest, type ServerClientOptions } from './http.js';

/** A document as the service writes it. */
export type ServerDocument = Record<string, unknown>;

const id = encodeURIComponent;

/** The records' routes, under `SERVER_BASE_PATH`. */
export const RECORD_PATHS = {
  activity: '/activity',
  audit: '/audit',
  policy: '/policy',
  alerts: '/alerts',
  acknowledgeAlert: (alertUid: string): string => `/alerts/${id(alertUid)}/acknowledge`,
  organizationOverview: (org: string): string => `/organizations/${id(org)}/overview`,
  organizationUsage: (org: string): string => `/organizations/${id(org)}/usage`
} as const;

const documentOf = (answer: unknown, what: string): ServerDocument => {
  if (answer === null || typeof answer !== 'object' || Array.isArray(answer)) {
    throw new Error(`Agent Server answered ${what} without it.`);
  }
  return answer as ServerDocument;
};

/**
 * What is going on for the caller: their clients, sessions, open tasks, last
 * calls and today's counts. With `org`, the organization's, for one of its
 * owners or security auditors (refused with 403 otherwise).
 */
export async function readActivity(client: ServerClientOptions, options: { org?: string } = {}): Promise<ServerDocument> {
  return documentOf(await serverRequest(client, RECORD_PATHS.activity, { query: { org: options.org } }), 'the activity');
}

/** What is asked of the audit ledger; `method` takes a family, as `pap.*`. */
export type AuditFilters = {
  org?: string;
  team?: string;
  user?: string;
  client?: string;
  credential?: string;
  agent?: string;
  tool?: string;
  method?: string;
  decision?: string;
  outcome?: string;
  notebook?: string;
  source?: string;
  task?: string;
  trace_id?: string;
  since?: string;
  until?: string;
};

/** A page of the audit rows the caller may read, newest first, with how long rows are held. */
export type AuditPage = { items: ServerDocument[]; next_cursor: string | null; retention_days: number };

/** A page of the audit ledger: the caller's own rows, or an organization's with `org` for whoever may read it. */
export async function readAudit(
  client: ServerClientOptions,
  filters: AuditFilters = {},
  page: { cursor?: string; limit?: number } = {}
): Promise<AuditPage> {
  const answer = await serverRequest<AuditPage>(client, RECORD_PATHS.audit, { query: { ...filters, ...page } });
  if (!Array.isArray(recordOf(answer).items)) {
    throw new Error('Agent Server answered the audit without its rows.');
  }
  return answer;
}

/** The current filter of the audit ledger as a file (JSON lines or CSV), bounded by the service. */
export async function exportAudit(
  client: ServerClientOptions,
  filters: AuditFilters = {},
  format: 'jsonl' | 'csv' = 'jsonl'
): Promise<{ name: string; mediaType: string; blob: Blob }> {
  const response = await serverFetch(client, RECORD_PATHS.audit, { query: { ...filters, export: format } });
  if (!response.ok) {
    throw new ServerRefused(response.status, await response.json().catch(() => null));
  }
  const named = /filename="([^"]+)"/.exec(response.headers.get('content-disposition') ?? '');
  return { name: named?.[1] ?? `audit.${format}`, mediaType: response.headers.get('content-type') ?? '', blob: await response.blob() };
}

/**
 * The policy in force for the caller's token, rule by rule, with the layer
 * that decided each. `org` previews an organization's for one of its owners
 * or security auditors; `agent` only labels the answer with that client id.
 */
export async function readPolicy(
  client: ServerClientOptions,
  options: { org?: string; team?: string; agent?: string } = {}
): Promise<ServerDocument> {
  return documentOf(await serverRequest(client, RECORD_PATHS.policy, { query: { ...options } }), 'the policy');
}

/** The alert rules that fired, for an organization's owners and security auditors. */
export async function listAlerts(
  client: ServerClientOptions,
  options: { org?: string; scope?: string; unacknowledged?: boolean } = {}
): Promise<ServerDocument[]> {
  const answer = await serverRequest(client, RECORD_PATHS.alerts, {
    query: { org: options.org, scope: options.scope, unacknowledged: options.unacknowledged || undefined }
  });
  const items = recordOf(answer).items;
  if (!Array.isArray(items)) {
    throw new Error('Agent Server answered the alerts without them.');
  }
  return items as ServerDocument[];
}

/** Mark one alert as seen. */
export async function acknowledgeAlert(client: ServerClientOptions, alertUid: string): Promise<ServerDocument> {
  return documentOf(await serverRequest(client, RECORD_PATHS.acknowledgeAlert(alertUid), { method: 'POST' }), 'the alert');
}

/** An organization's agents, runs, refusals and compliance today; a team's with `team`. */
export async function readOrganizationOverview(client: ServerClientOptions, org: string, options: { team?: string } = {}): Promise<ServerDocument> {
  return documentOf(
    await serverRequest(client, RECORD_PATHS.organizationOverview(org), { query: { team: options.team } }),
    'the overview'
  );
}

/** An organization's spend, running sandboxes and per-minute cap against its quotas; a team's with `team`. */
export async function readOrganizationUsage(client: ServerClientOptions, org: string, options: { team?: string } = {}): Promise<ServerDocument> {
  return documentOf(await serverRequest(client, RECORD_PATHS.organizationUsage(org), { query: { team: options.team } }), 'the usage');
}

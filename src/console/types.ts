/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/** What the console's server answers (agent_server/site/console.py). */

export type Verdict = 'allow' | 'ask' | 'deny';

export type Counts = {
  allow: number;
  ask: number;
  deny: number;
  pending: number;
};

export type Action = {
  tool: string;
  method: string;
  path: string;
  summary: string | null;
  actionClass: string;
  decision: Verdict;
  reason: string;
  rule: string | null;
};

/** Whether what agents do is reported, and how it goes (never the key). */
export type Reporting =
  | { on: false }
  | {
      on: true;
      target: string;
      lastDelivery: string | null;
      lastStatus: number | null;
      lastError: string | null;
      sent: number;
      dropped: number;
      waiting: number;
    };

/** Agent enrichment: whether pages are enriched with an agent's tag, which agent, which pages. */
export type Enrichment =
  | { on: false }
  | {
      on: true;
      agent: string | null;
      include: string[];
      exclude: string[];
      agents: boolean;
      csp: 'skip' | 'report';
    };

export type State = {
  name: string;
  description: string;
  origin: string;
  upstream: string | null;
  channels: { web: boolean; api: boolean; mcp: boolean };
  documents: { path: string; url: string }[];
  addresses: { kind: 'mcp' | 'api'; url: string }[];
  actions: Action[];
  counts: Counts;
  markdown: boolean;
  enrichment: Enrichment;
  reporting: Reporting;
  version: string;
  now: string;
};

export type CallSummary = {
  channel: 'api' | 'mcp';
  method: string;
  path: string;
  tool: string | null;
  input_keys: string[];
  subject: string | null;
  action_class: string;
};

export type Approval = {
  id: string;
  request: CallSummary;
  reason: string;
  created: string;
  status: 'pending' | 'granted' | 'refused' | 'used';
  decided: string | null;
};

export type Approvals = {
  pending: Approval[];
  recent: Approval[];
  now: string;
};

export type ActivityEntry = CallSummary & {
  time: string;
  verdict: Verdict;
  reason: string;
  rule: string | null;
  approval: string | null;
};

export type Activity = {
  entries: ActivityEntry[];
  now: string;
};

/** The page's first data, embedded by the server. */
export type Page = {
  state: State;
  approvals: Approvals;
  activity: Activity;
};

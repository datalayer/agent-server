/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The Shield of Agent Server on Datalayer: the tools a caller reaches with
 * each one's decision, the per-tool permissions of a level (personal, team,
 * organization), the signed receipts of every decision (AARM), their keys,
 * the calls held for a person (approvals) and the counts over time.
 *
 * The answers are read as the service writes them, without case conversion:
 * a receipt is a signed document, a count is keyed by a tool's own name, and
 * converting either would change what it says.
 */

import { recordOf, serverRequest, type ServerClientOptions } from './http.js';

/** Whose records and rules: a person's own, a team's, an organization's. */
export type ShieldLevel = 'personal' | 'team' | 'organization';
/** What a level says of one tool; `inherit` clears the level's word. */
export type ToolDecision = 'allow' | 'ask' | 'deny';
export type ToolDecisionChoice = ToolDecision | 'inherit';
/** AARM's five decisions, as a receipt says them. */
export type AarmDecision = 'ALLOW' | 'DENY' | 'MODIFY' | 'STEP_UP' | 'DEFER';

export interface ShieldToolVerdict {
  decision: ToolDecision;
  /** The layer that decided: `organization`, `team`, `personal` or `platform`. */
  layer: string;
  rule: string;
  detail: string;
  subject?: string;
  document?: string;
}

export interface ShieldTool {
  name: string;
  title: string;
  description?: string;
  server: string;
  /** `builtin` for the gateway's own tools, else where it was borrowed from. */
  origin: string;
  toolset?: string | null;
  sourceUid?: string | null;
  annotations?: Record<string, unknown>;
  inputSchema?: unknown;
  actionClass: string;
  derivation: string;
  detail: string;
  unclassified: boolean;
  labels: string[];
  fingerprint: string;
  approvedFingerprint?: string | null;
  approvedBy?: string | null;
  changedSinceApproved: boolean;
  decision: ShieldToolVerdict;
  mayChange: boolean;
}

export interface ShieldToolInventory {
  items: ShieldTool[];
  /** The level this caller may write, when there is one. */
  changeable: { level: ShieldLevel; subject: string } | null;
  approvalSubject: string;
  sourcesError: string | null;
  evaluatedAt: string;
}

export interface ShieldToolPermission {
  tool: string;
  decision: ToolDecision;
  rule: string;
}

export interface ShieldToolPermissions {
  level: ShieldLevel;
  subject: string;
  version: number | null;
  tools: ShieldToolPermission[];
  allowlist: string[] | null;
  /** What the level says of every tool marked destructive. */
  destructive?: string | null;
  mayChange: boolean;
}

export interface ShieldScope {
  level?: ShieldLevel;
  org?: string;
  team?: string;
}

export interface ShieldReceiptFilters extends ShieldScope {
  session?: string;
  agent?: string;
  tool?: string;
  decision?: AarmDecision | '';
  /** Who signed: the gateway, or an agent's own runtime; both when empty. */
  source?: ShieldReceiptSource | '';
  /** One run of an agent's runtime. */
  log?: string;
  since?: string;
  until?: string;
  cursor?: string;
  limit?: number;
}

/** Who signed a receipt: Datalayer's gateway, or the agent's own runtime. */
export type ShieldReceiptSource = 'gateway' | 'runtime';

/** What a verification reads: a conversation, one run of an agent, or an agent whole. */
export type ShieldVerifyTarget =
  { session: string } | { agent: string; log: string } | { agent: string };

export interface ShieldReceipt {
  id: string;
  /** Who signed it; the gateway when absent. */
  source?: ShieldReceiptSource;
  /** The run it belongs to, for a receipt an agent's runtime signed. */
  log?: string | null;
  seq: number;
  session: string;
  decision: AarmDecision;
  reason?: string;
  tool?: string;
  actionClass?: string;
  server?: string | null;
  agent?: string;
  keyId?: string;
  hash: string;
  parent?: string | null;
  at: string;
  orgUid?: string | null;
  teamUid?: string | null;
  userUid?: string | null;
  clientId?: string | null;
  traceId?: string | null;
  /** The signed document, whole, as it verifies. */
  receipt: Record<string, unknown>;
}

export interface ShieldReceiptList {
  items: ShieldReceipt[];
  next_cursor: string | null;
}

export interface ShieldVerification {
  session?: string;
  agent?: string;
  log?: string;
  fromSeq?: number;
  toSeq?: number | null;
  /** How many chains were read, when an agent is verified whole. */
  chains?: number;
  /** Chains were left out: the agent has more than one reading takes. */
  truncated?: boolean;
  ok: boolean;
  receipts: number;
  head: string | null;
  keys: string[];
  problems: string[];
}

/** How a hold was settled, as the gateway keeps it on the hold. */
export interface ShieldResolution {
  outcome: 'allow' | 'deny';
  /** `user:<uid>`, a role a policy names, `organization_owner:<uid>`, or `shield` when time ran out. */
  by: string;
  /** `person` (a step-up), `resolver` (a deferral), `api` (an agent's own), `timeout`. */
  method: string;
  at: string;
  note?: string;
}

/** A hold as the gateway answers it (`aarm_gateway.hold_json`). */
export interface ShieldHold {
  id: string;
  /** `defer` (someone outside the conversation settles it) or `step_up` (its person). */
  kind?: string;
  /** `pending`, then `resolved`, `claimed` or `consumed` once settled. */
  status?: string;
  tool?: string;
  title?: string;
  reason?: string | null;
  session?: string;
  orgUid?: string | null;
  teamUid?: string | null;
  userUid?: string | null;
  clientId?: string | null;
  /** The agent that asked, as its verified token names it (gateway 0.1.9); none for a person's own call. */
  agentUid?: string | null;
  /** Its name, when the agent asked with its own token. */
  agentName?: string | null;
  /** Who may settle it, as its policy names them. */
  resolvers?: string[];
  createdAt?: string;
  expiresAt?: string;
  resolution?: ShieldResolution | null;
  [key: string]: unknown;
}

export interface ShieldHoldList {
  items: ShieldHold[];
  next_cursor: string | null;
}

export type ShieldTelemetryBucket = 'hour' | 'day';

export interface ShieldTelemetry {
  level: ShieldLevel;
  orgUid: string | null;
  teamUid: string | null;
  userUid: string | null;
  since: string | null;
  until: string | null;
  bucket: ShieldTelemetryBucket;
  total: number;
  /** By `decision`, `tool`, `server` and `agent`: a name to its count. */
  counts: Record<string, Record<string, number>>;
  series: Array<{ bucket: string; decisions: Record<string, number> }>;
}


/**
 * A changed tool permission, as Agent Server answers it: stored now, and
 * decided with by every MCP gateway within `effectiveWithinSeconds` (each
 * gateway keeps a policy it read for that long).
 */
export interface ShieldToolPermissionChange {
  level: ShieldLevel;
  subject: string;
  tool: string;
  decision: ToolDecisionChoice;
  version: number | null;
  applied: boolean;
  effectiveWithinSeconds: number;
  /** In a sentence, e.g. "applied; every gateway decides with it within 30 s". */
  effective: string;
  gatewayCacheDropped: boolean;
}

// --- the routes ------------------------------------------------------------------------------

const id = encodeURIComponent;

/** The Shield's routes, under `SERVER_BASE_PATH`. */
export const SHIELD_PATHS = {
  tools: '/tools',
  approveTool: (tool: string): string => `/tools/${id(tool)}/approve`,
  permissions: '/permissions',
  permission: (level: ShieldLevel, subject: string, tool: string): string => `/permissions/${id(level)}/${id(subject)}/${id(tool)}`,
  receipts: '/receipts',
  verifyReceipts: '/receipts/verify',
  keys: '/keys',
  approvals: '/approvals',
  resolveApproval: (holdId: string): string => `/approvals/${id(holdId)}/resolve`,
  telemetry: '/telemetry',
  purchasing: (organizationUid: string): string => `/purchasing/${id(organizationUid)}`
} as const;

/** A page of items; an answer without its items is refused. */
function pageOf<T extends { items: unknown[] }>(answer: unknown, what: string): T {
  if (!Array.isArray(recordOf(answer).items)) {
    throw new Error(`Agent Server answered ${what} without them.`);
  }
  return answer as T;
}

/** Every tool the caller reaches, discovered now, with what the Shield makes of it; `sources: false` leaves the connected sources' tools out. */
export async function listTools(client: ServerClientOptions, options: { sources?: boolean } = {}): Promise<ShieldToolInventory> {
  return pageOf<ShieldToolInventory>(await serverRequest(client, SHIELD_PATHS.tools, { query: { sources: options.sources } }), 'the tools');
}

/** Approve a tool's definition as it is now, by its fingerprint: a changed tool stops being asked about. */
export const approveTool = (client: ServerClientOptions, tool: string, digest: string): Promise<unknown> =>
  serverRequest(client, SHIELD_PATHS.approveTool(tool), { method: 'POST', body: { digest } });

/** One level's own word on each tool, as its document holds it; the caller's own subject when none is named. */
export const readPermissions = (client: ServerClientOptions, level: ShieldLevel = 'personal', subject = ''): Promise<ShieldToolPermissions> =>
  serverRequest<ShieldToolPermissions>(client, SHIELD_PATHS.permissions, { query: { level, subject } });

/** Allow, ask about or deny one tool at one level; `inherit` clears the level's word. */
export const setPermission = (
  client: ServerClientOptions,
  change: { level: ShieldLevel; subject: string; tool: string; decision: ToolDecisionChoice }
): Promise<ShieldToolPermissionChange> =>
  serverRequest<ShieldToolPermissionChange>(client, SHIELD_PATHS.permission(change.level, change.subject, change.tool), {
    method: 'PUT',
    body: { decision: change.decision }
  });

/** The signed receipts, newest first, filtered and paged. */
export async function listReceipts(client: ServerClientOptions, filters: ShieldReceiptFilters = {}): Promise<ShieldReceiptList> {
  return pageOf<ShieldReceiptList>(await serverRequest(client, SHIELD_PATHS.receipts, { query: { ...filters } }), 'the receipts');
}

/** Receipts verified by the service: hashes, signatures, chain. */
export const verifyReceipts = (
  client: ServerClientOptions,
  target: ShieldVerifyTarget,
  scope: ShieldScope & { fromSeq?: number; toSeq?: number } = {}
): Promise<ShieldVerification> =>
  serverRequest<ShieldVerification>(client, SHIELD_PATHS.verifyReceipts, { method: 'POST', body: { ...target, ...scope } });

/** The public keys an agent's receipts verify with, a key's id to its base64url; the caller's own agent when none is named. */
export interface ShieldKeys {
  agent: string;
  algorithm: string;
  keys: Record<string, string>;
}

export const readReceiptKeys = (client: ServerClientOptions, agent = ''): Promise<ShieldKeys> =>
  serverRequest<ShieldKeys>(client, SHIELD_PATHS.keys, { query: { agent } });

/** What is asked of the approvals: a scope, a status (`pending`…), a kind (`defer`, `step_up`), a page. */
export type ShieldApprovalFilters = ShieldScope & { status?: string; kind?: string; cursor?: string; limit?: number };

/** The calls held for a person (deferrals and step-ups), newest first. */
export async function listApprovals(client: ServerClientOptions, filters: ShieldApprovalFilters = {}): Promise<ShieldHoldList> {
  return pageOf<ShieldHoldList>(await serverRequest(client, SHIELD_PATHS.approvals, { query: { ...filters } }), 'the approvals');
}

/**
 * Settle one held call: allow or deny it, with a note. A step-up is settled by
 * the hold's owner, a deferral by a resolver its policy names or the
 * organization's owner; the agent that asked never settles its own.
 */
export const resolveApproval = (client: ServerClientOptions, holdId: string, outcome: 'allow' | 'deny', note = ''): Promise<unknown> =>
  serverRequest(client, SHIELD_PATHS.resolveApproval(holdId), { method: 'POST', body: { outcome, note } });

/** What is asked of the counts: a scope, a range, a bucket and who wrote the receipts counted. */
export type ShieldTelemetryFilters = ShieldScope & { since?: string; until?: string; bucket?: ShieldTelemetryBucket; source?: ShieldReceiptSource | '' };

/** How many decisions, by decision, tool, server and agent, and over time. */
export const readTelemetry = (client: ServerClientOptions, filters: ShieldTelemetryFilters = {}): Promise<ShieldTelemetry> =>
  serverRequest<ShieldTelemetry>(client, SHIELD_PATHS.telemetry, { query: { ...filters } });

// --- purchasing --------------------------------------------------------------------------------

/** A purchasing budget: `amount` in minor units, per period, counted per person or for the whole organization. */
export interface PurchasingBudget {
  amount: number;
  currency: string;
  period: 'day' | 'week' | 'month';
  counted: 'person' | 'organization';
}

/** Which suppliers an agent may buy from: any, or only the listed domains (one domain is "just one supplier"). */
export type PurchasingSuppliers = { allowed: 'any' } | { allowed: 'listed'; domains: string[] };

/**
 * An organization's `purchasing` rule, as IAM keeps it in its MCP policy: a
 * budget, suppliers, or both. With no budget, `within_budget` and
 * `over_budget` do not apply; no `suppliers` is any supplier.
 */
export interface PurchasingPolicy {
  budget?: PurchasingBudget;
  suppliers?: PurchasingSuppliers;
  within_budget?: 'ask' | 'allow';
  over_budget?: 'refuse' | 'ask_owner';
}

/** What a purchase became, as the person sees it. */
export type PurchaseStatus = 'supplier_not_approved' | 'over_the_budget' | 'waiting_for_the_person' | 'bought' | 'declined';

/** One person's (or the organization's) spending in the period, in minor units. */
export interface PurchasingSpent {
  subject: string;
  name?: string;
  amount: number;
  currency: string;
}

/** One purchase asked by an agent for a person. */
export interface PurchasingOrder {
  at: string;
  who: string;
  who_name?: string;
  merchant: string;
  amount: number;
  currency: string;
  status: PurchaseStatus;
  summary?: string;
  decided_by?: 'policy' | 'person' | 'owner';
}

/** What an organization's owner reads of its purchasing. */
export interface PurchasingReading {
  policy: PurchasingPolicy | null;
  period: { start: string; end: string };
  spent: PurchasingSpent[];
  purchases: PurchasingOrder[];
}

/** An organization's purchasing policy, this period's spending and who ordered what: for its owners only. */
export const readPurchasing = (client: ServerClientOptions, organizationUid: string): Promise<PurchasingReading> =>
  serverRequest<PurchasingReading>(client, SHIELD_PATHS.purchasing(organizationUid));

/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * What reaches a business's published agents on Datalayer: the traffic the
 * service counts from the session events (requests a day, the ways they
 * came, what callers came for, how they said it went), and the files one
 * hosted agent serves, each read now by the service.
 */

import { serverRequest, type ServerClientOptions } from './http.js';

export type ViaTraffic = { via: string; turns: number; perDay: { day: string; turns: number }[] };

export type VisitorTraffic = { turns: number; conversations: number; stopped: number };

export type FeedbackKey = 'worked' | 'partly' | 'failed';

/**
 * What callers came for: an operation of an agent's own definition, its
 * requests of the recent window, those of them that stopped, the ways it was
 * called and which of the business's agents it was called on, each the most
 * first. The ways and the agents are empty when the service does not say them
 * (`ServerTraffic.detailed`).
 */
export type Intent = {
  operation: string;
  turns: number;
  stopped: number;
  ways: { via: string; turns: number }[];
  agents: { deploymentUid: string; slug: string; name: string; turns: number }[];
};

export type FeedbackCounts = Record<FeedbackKey, number>;

/** How signed-in callers said their task went, by agent and by the way they came: those with a report alone. */
export type FeedbackBy = {
  agents: (FeedbackCounts & { deploymentUid: string; slug: string; name: string })[];
  ways: (FeedbackCounts & { via: string })[];
};

/** The recent window when the service does not say it: seven days. */
export const RECENT_DAYS = 7;

/** Where a runtime counts the operations it did not name (agent-runtimes' `OTHER_OPERATION`). */
export const OTHER_OPERATION = '(other)';

export type TrafficCounts = { turns: number; sessions: number; stopped: number; refused: number };

export type AgentTraffic = TrafficCounts & { deploymentUid: string; slug: string; name: string; target: string };

/** A conversation lately: its session's `name` and the agent's (`agentName`). */
export type Conversation = { at: string; name: string; turns: number; deploymentUid: string; slug: string; agentName: string };

/** What reached the business's published agents, as the service counts it (`GET …/server/traffic`). */
export type ServerTraffic = {
  days: number;
  /**
   * How many days the recent window is: what `last7`, `agents`, `latest`,
   * the turns of `byVia`, `visitors`, `feedback` and `intents` are counted
   * over. Seven unless another was asked and the service took it.
   */
  recentDays: number;
  /**
   * Whether the service says the recent window, and with it who called each
   * operation and whose each report is (`Intent.ways`, `Intent.agents`,
   * `feedbackBy`). `false` for a service that does not yet: its window is
   * seven days whatever was asked.
   */
  detailed: boolean;
  since: string;
  until: string;
  /** Turns a day, oldest first. */
  perDay: { day: string; turns: number }[];
  last7: TrafficCounts;
  agents: AgentTraffic[];
  latest: Conversation[];
  /** The ways the requests came, those with any in the period, in the service’s order. */
  byVia: ViaTraffic[];
  /** Signed-out visitors, the last 7 days. */
  visitors: VisitorTraffic;
  /** How signed-in callers said their task went, the last 7 days. */
  feedback: FeedbackCounts;
  /** The same reports, by agent and by the way the caller came. */
  feedbackBy: FeedbackBy;
  /**
   * What callers came for, the last 7 days: the operations called over MCP,
   * the API, the web page or by a personal agent, the most called first.
   * Chat, A2A and editor turns are in none.
   */
  intents: Intent[];
};

const count = (value: unknown): number => (Number.isFinite(Number(value)) && Number(value) > 0 ? Math.trunc(Number(value)) : 0);
const text = (value: unknown): string => (typeof value === 'string' ? value : '');
const record = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};

const list = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);

const feedbackOf = (raw: unknown): FeedbackCounts => {
  const said = record(raw);
  return { worked: count(said.worked), partly: count(said.partly), failed: count(said.failed) };
};

const countsOf = (raw: unknown): TrafficCounts => {
  const said = record(raw);
  return { turns: count(said.turns), sessions: count(said.sessions), stopped: count(said.stopped), refused: count(said.refused) };
};

/** The answer, read; one without its days is refused rather than drawn as nothing. */
export function serverTrafficOf(raw: Record<string, unknown>): ServerTraffic {
  if (!Array.isArray(raw.per_day) || typeof raw.until !== 'string') {
    throw new Error('Agent Server answered the traffic without its days.');
  }
  const detailed = count(raw.recent_days) > 0;
  const feedbackBy = record(raw.feedback_by);
  return {
    days: count(raw.days),
    recentDays: detailed ? count(raw.recent_days) : RECENT_DAYS,
    detailed,
    since: text(raw.since),
    until: raw.until,
    perDay: (raw.per_day as unknown[]).map(item => ({ day: text(record(item).day), turns: count(record(item).turns) })),
    last7: countsOf(raw.last_7),
    agents: (Array.isArray(raw.agents) ? raw.agents : []).map(item => {
      const said = record(item);
      return {
        ...countsOf(said),
        deploymentUid: text(said.deployment_uid),
        slug: text(said.slug),
        name: text(said.name),
        target: text(said.target)
      };
    }),
    latest: (Array.isArray(raw.latest) ? raw.latest : []).map(item => {
      const said = record(item);
      return {
        at: text(said.at),
        name: text(said.name),
        turns: count(said.turns),
        deploymentUid: text(said.deployment_uid),
        slug: text(said.slug),
        agentName: text(said.agent_name)
      };
    }),
    byVia: (Array.isArray(raw.by_via) ? raw.by_via : []).map(item => {
      const said = record(item);
      return {
        via: text(said.via),
        turns: count(said.turns),
        perDay: (Array.isArray(said.per_day) ? said.per_day : []).map(day => ({ day: text(record(day).day), turns: count(record(day).turns) }))
      };
    }),
    visitors: (() => {
      const said = record(raw.visitors);
      return { turns: count(said.turns), conversations: count(said.conversations), stopped: count(said.stopped) };
    })(),
    feedback: feedbackOf(raw.feedback),
    feedbackBy: {
      agents: list(feedbackBy.agents).map(item => {
        const said = record(item);
        return { deploymentUid: text(said.deployment_uid), slug: text(said.slug), name: text(said.name), ...feedbackOf(said) };
      }),
      ways: list(feedbackBy.ways)
        .map(item => ({ via: text(record(item).via), ...feedbackOf(item) }))
        .filter(way => way.via !== '')
    },
    intents: list(raw.intents)
      .map(item => {
        const said = record(item);
        return {
          operation: text(said.operation),
          turns: count(said.turns),
          stopped: count(said.stopped),
          ways: list(said.ways)
            .map(way => ({ via: text(record(way).via), turns: count(record(way).turns) }))
            .filter(way => way.via !== '' && way.turns > 0),
          agents: list(said.agents)
            .map(agent => {
              const of = record(agent);
              return { deploymentUid: text(of.deployment_uid), slug: text(of.slug), name: text(of.name), turns: count(of.turns) };
            })
            .filter(agent => agent.turns > 0)
        };
      })
      .filter(intent => intent.operation !== '')
  };
}

/** What callers came for, as the page lists it: those with a request, the most called first, the unnamed rest last. */
export const intentRowsOf = (traffic: Pick<ServerTraffic, 'intents'>): Intent[] =>
  traffic.intents
    .filter(intent => intent.turns > 0)
    .sort((a, b) => Number(a.operation === OTHER_OPERATION) - Number(b.operation === OTHER_OPERATION) || b.turns - a.turns);

/** The operations with a request that stopped, the most stopped first: what did not work, by its name. */
export const stoppedIntentsOf = (traffic: Pick<ServerTraffic, 'intents'>): Intent[] =>
  traffic.intents.filter(intent => intent.stopped > 0).sort((a, b) => b.stopped - a.stopped || b.turns - a.turns);

/** The reports in all. */
export const reportsOf = (counts: FeedbackCounts): number => counts.worked + counts.partly + counts.failed;

/** The ways with a request in the last 7 days, the most first, those not recorded last. */
export const viaRowsOf = (traffic: ServerTraffic): ViaTraffic[] =>
  traffic.byVia
    .filter(item => item.turns > 0)
    .sort((a, b) => Number(a.via === 'unknown') - Number(b.via === 'unknown') || b.turns - a.turns);

/** The turns a day, as the chart draws them. */
export const turnsADay = (traffic: ServerTraffic): number[] => traffic.perDay.map(day => day.turns);

/** The turns of the whole period. */
export const totalTurns = (traffic: ServerTraffic): number => traffic.perDay.reduce((sum, day) => sum + day.turns, 0);

// --- agent files -----------------------------------------------------------------------------

export type DiscoveryKind = 'agent_card' | 'openapi' | 'poppy';

export type DiscoveryFileState = 'served' | 'answered' | 'unreachable' | 'off';

export type DiscoveryFile = { kind: DiscoveryKind; url: string; state: DiscoveryFileState; status: number; says: string };

export type Discovery = { deploymentUid: string; slug: string; answering: boolean; checkedAt: string; files: DiscoveryFile[] };

const KINDS: readonly DiscoveryKind[] = ['agent_card', 'openapi', 'poppy'];
const STATES: readonly DiscoveryFileState[] = ['served', 'answered', 'unreachable', 'off'];

/** The reading of the files (`GET …/server/discovery/{uid}`); a file of a kind it does not say is dropped. */
export function discoveryOf(raw: Record<string, unknown>): Discovery {
  if (!Array.isArray(raw.files)) {
    throw new Error('Agent Server answered the agent files without them.');
  }
  return {
    deploymentUid: text(raw.deployment_uid),
    slug: text(raw.slug),
    answering: raw.answering === true,
    checkedAt: text(raw.checked_at),
    files: (raw.files as unknown[])
      .map(record)
      .filter(file => KINDS.includes(file.kind as DiscoveryKind) && STATES.includes(file.state as DiscoveryFileState))
      .map(file => ({
        kind: file.kind as DiscoveryKind,
        url: text(file.url),
        state: file.state as DiscoveryFileState,
        status: count(file.status),
        says: text(file.says)
      }))
  };
}

// --- the routes ------------------------------------------------------------------------------

/** The routes of the traffic and the agent files, under `SERVER_BASE_PATH`. */
export const REACH_PATHS = {
  traffic: '/traffic',
  discovery: (deploymentUid: string): string => `/discovery/${encodeURIComponent(deploymentUid)}`
} as const;

/**
 * What reached the caller's published agents over the last `days` days (7 to
 * 90); one agent's when its deployment is named. `recentDays` asks the recent
 * window (from 1 day to `days`; seven when not asked): the answer says the one
 * it counted over (`ServerTraffic.recentDays`).
 */
export async function readServerTraffic(client: ServerClientOptions, days = 30, deploymentUid = '', recentDays?: number): Promise<ServerTraffic> {
  const answer = await serverRequest<Record<string, unknown>>(client, REACH_PATHS.traffic, {
    query: { days: Math.trunc(days), deployment_uid: deploymentUid, recent_days: recentDays === undefined ? undefined : Math.trunc(recentDays) },
    failure: 'The traffic of your agents could not be read'
  });
  return serverTrafficOf(record(answer));
}

/** The files one of the caller's hosted agents serves, each read now by the service. */
export async function readDiscovery(client: ServerClientOptions, deploymentUid: string): Promise<Discovery> {
  const answer = await serverRequest<Record<string, unknown>>(client, REACH_PATHS.discovery(deploymentUid), {
    failure: 'Your agent’s files could not be read'
  });
  return discoveryOf(record(answer));
}

/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * Which AI agents may read a website behind Agent Server, and what they are
 * given to read.
 *
 * **Access.** For each purpose an AI agent fetches for (`user`: answering a
 * person now; `search`: indexing for an AI search engine; `training`:
 * collecting pages to train models) the owner allows or refuses the agents of
 * that purpose, and may say otherwise for one agent, named by the token of its
 * `User-Agent`. The setting becomes the `crawlers` block of the website's
 * generated `agent-server.yaml`: what its `robots.txt` says, and, enforced,
 * a 403 to an agent refused. It applies once the website's Agent Server runs
 * with that file (`readAccessApplied` reads it at the website).
 *
 * An agent is known by what its `User-Agent` says, and the Agent Server checks
 * that claim against what the agent's company publishes: a signature (Web Bot
 * Auth), the addresses it publishes for that agent, reverse DNS. Each agent
 * carries the proofs that can be checked for it (`verifiedBy`; none when its
 * company publishes nothing), the figures say how many requests were verified
 * and how many came from an impersonator (`null` while nothing checked them:
 * an Agent Server or a service of before), and the owner may have
 * impersonators refused (`refuseImpersonators`).
 *
 * **Pages.** One page read now as people get it and as agents get it
 * (`readSitePage`), and the Markdown its owner writes for it
 * (`writePageMarkdown`), which the Agent Server sends in place of its own
 * conversion once it runs with the generated configuration.
 *
 * What a website answers (a page's title, its Markdown) comes from a server
 * Datalayer does not run: it is read here as text and only ever shown as text.
 */

import { serverRequest, type ServerClientOptions } from './http.js';

// --- access -----------------------------------------------------------------------------------

export type AgentPurpose = 'user' | 'search' | 'training';
export type AccessDecision = 'allow' | 'deny';

/** The purposes, in the order a page lists them. */
export const AGENT_PURPOSES: readonly AgentPurpose[] = ['user', 'search', 'training'];

/** Which agents may read a website, as its owner set it; `set` is false while nothing was. */
export type AccessSetting = {
  purposes: Record<AgentPurpose, AccessDecision>;
  /** The agents named one by one, by the token of their `User-Agent`. */
  agents: Record<string, AccessDecision>;
  /** Whether an agent refused is answered 403, or only asked by `robots.txt`. */
  enforce: boolean;
  /**
   * Whether a request proven not to be the agent it names is answered 403;
   * `null` for a service that does not know the setting.
   */
  refuseImpersonators: boolean | null;
  set: boolean;
};

/** A proof of who an agent is: its signature, an address its company publishes, reverse DNS. */
export type VerificationMethod = 'signature' | 'address' | 'dns';

/** The proofs, in the order a page lists them. */
export const VERIFICATION_METHODS: readonly VerificationMethod[] = ['signature', 'address', 'dns'];

/** One agent the setting speaks of: a known one, or one its owner named. */
export type AgentFamily = {
  token: string;
  /** The company behind it; `''` for an agent the list does not know. */
  operator: string;
  purpose: AgentPurpose | '';
  /** What the setting says of it: its own word, else its purpose's. */
  decision: AccessDecision;
  /** Named one by one by the owner. */
  named: boolean;
  known: boolean;
  /** A `robots.txt` name no request carries: it can be asked, never refused. */
  robotsOnly: boolean;
  /** The proofs the Agent Server can check for it; none when its company publishes nothing. */
  verifiedBy: VerificationMethod[];
};

export type SiteAccess = {
  access: AccessSetting;
  families: AgentFamily[];
  /** The `crawlers` block the setting makes in the generated configuration. */
  crawlers: { allow: string[]; deny: string[]; enforce: boolean };
  /**
   * How the Agent Server checks who an agent is: the proofs it knows (none for
   * a service of before), and the first Agent Server release that checks.
   */
  verification: { methods: VerificationMethod[]; since: string };
};

/**
 * What is sent to set it: the whole setting. `refuseImpersonators` is left
 * out for a service that does not know it (it would refuse the whole change).
 */
export type AccessChange = Pick<AccessSetting, 'purposes' | 'agents' | 'enforce'> & { refuseImpersonators?: boolean };

export type AppliedState = 'applied' | 'differs' | 'missing' | 'unreachable';
/** Whether the website's `robots.txt` says, now, what the setting says. */
export type AccessApplied = { state: AppliedState; path: string; checkedAt: string; differs: string[]; says: string };

/** What was found of who called, for one agent or for all: `null` while nothing checked. */
export type IdentityFigures = {
  /** The requests whose agent proved who it is. */
  verified: number | null;
  /** The requests that named an agent and were proven not to be it. */
  impersonators: number | null;
  /** The requests the Agent Server checked at all: verified, impersonator, or nothing to check against. */
  checked: number | null;
};

/**
 * What a website's Agent Server reported of the agents over a period.
 * `refused` is `null` when the service does not count refusals yet;
 * `verified`, `impersonators` and `checked` are `null` when nothing checked
 * who called: a service that does not count it, or an Agent Server that does
 * not check (none of its events said what it found).
 */
export type AccessFigures = IdentityFigures & {
  days: number;
  requests: number;
  refused: number | null;
  /** The verified requests, by the proof that decided each. */
  verifiedBy: Record<VerificationMethod, number>;
  agents: ({ agent: string; requests: number; refused: number | null } & IdentityFigures)[];
};

const count = (value: unknown): number => (Number.isFinite(Number(value)) && Number(value) > 0 ? Math.trunc(Number(value)) : 0);
const counted = (value: unknown): number | null => (value === undefined || value === null ? null : count(value));
const text = (value: unknown): string => (typeof value === 'string' ? value : '');
const record = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
const list = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);
const strings = (value: unknown): string[] => list(value).filter((item): item is string => typeof item === 'string' && item !== '');
const decisionOf = (value: unknown): AccessDecision => (value === 'deny' ? 'deny' : 'allow');
const purposeOf = (value: unknown): AgentPurpose | '' => (AGENT_PURPOSES.includes(value as AgentPurpose) ? (value as AgentPurpose) : '');
const methodsOf = (value: unknown): VerificationMethod[] =>
  VERIFICATION_METHODS.filter(method => list(value).includes(method));

/** A website's access as the service answers it; an answer without its agents is refused. */
export function siteAccessOf(raw: unknown): SiteAccess {
  const said = record(raw);
  if (!Array.isArray(said.families)) {
    throw new Error('Agent Server answered the access without its agents.');
  }
  const access = record(said.access);
  const purposes = record(access.purposes);
  const crawlers = record(said.crawlers);
  return {
    access: {
      purposes: { user: decisionOf(purposes.user), search: decisionOf(purposes.search), training: decisionOf(purposes.training) },
      agents: Object.fromEntries(
        Object.entries(record(access.agents))
          .filter(([, decision]) => decision === 'allow' || decision === 'deny')
          .map(([token, decision]) => [token, decision as AccessDecision])
      ),
      enforce: access.enforce === true,
      refuseImpersonators: typeof access.refuse_impersonators === 'boolean' ? access.refuse_impersonators : null,
      set: access.set === true
    },
    families: said.families
      .map(record)
      .filter(family => text(family.token))
      .map(family => ({
        token: text(family.token),
        operator: text(family.operator),
        purpose: purposeOf(family.purpose),
        decision: decisionOf(family.decision),
        named: family.named === true,
        known: family.known === true,
        robotsOnly: family.robots_only === true,
        verifiedBy: methodsOf(family.verified_by)
      })),
    crawlers: { allow: strings(crawlers.allow), deny: strings(crawlers.deny), enforce: crawlers.enforce === true },
    verification: { methods: methodsOf(record(said.verification).methods), since: text(record(said.verification).since) }
  };
}

const APPLIED_STATES: readonly AppliedState[] = ['applied', 'differs', 'missing', 'unreachable'];

export function accessAppliedOf(raw: unknown): AccessApplied {
  const said = record(raw);
  if (!APPLIED_STATES.includes(said.state as AppliedState)) {
    throw new Error('Agent Server answered the check without what it found.');
  }
  return { state: said.state as AppliedState, path: text(said.path), checkedAt: text(said.checked_at), differs: strings(said.differs), says: text(said.says) };
}

/** The figures of the agents, read from what the service counts of a website's reports. */
export function accessFiguresOf(raw: unknown): AccessFigures {
  const said = record(raw);
  const totals = record(said.totals);
  const by = record(said.verified_by);
  // Nothing checked who called: a service that does not count it, or no event that said so.
  const checking = count(totals.checked) > 0;
  const found = (of: Record<string, unknown>): IdentityFigures =>
    checking
      ? { verified: count(of.verified), impersonators: count(of.impersonators), checked: count(of.checked) }
      : { verified: null, impersonators: null, checked: null };
  return {
    days: count(said.days),
    requests: count(totals.requests),
    refused: counted(totals.refused),
    ...found(totals),
    verifiedBy: { signature: count(by.signature), address: count(by.address), dns: count(by.dns) },
    agents: list(said.agents).map(item => ({
      agent: text(record(item).agent),
      requests: count(record(item).requests),
      refused: counted(record(item).refused),
      ...found(record(item))
    }))
  };
}

// --- pure readers of the access ---------------------------------------------------------------

/** The known agents of one company, by the purpose each fetches for. */
export type OperatorAgents = { operator: string; byPurpose: Partial<Record<AgentPurpose, AgentFamily>> };

/** The known agents grouped by company, in the order the list names them. */
export function operatorsOf(families: readonly AgentFamily[]): OperatorAgents[] {
  const found: OperatorAgents[] = [];
  for (const family of families) {
    if (!family.known || !family.purpose) {
      continue;
    }
    let group = found.find(item => item.operator === family.operator);
    if (!group) {
      group = { operator: family.operator, byPurpose: {} };
      found.push(group);
    }
    group.byPurpose[family.purpose] = family;
  }
  return found;
}

/** What a change carries of impersonators: the setting as it stands, nothing for a service that does not know it. */
const impersonatorsOf = (access: SiteAccess): Pick<AccessChange, 'refuseImpersonators'> =>
  access.access.refuseImpersonators === null ? {} : { refuseImpersonators: access.access.refuseImpersonators };

/** The agents that named themselves and were proven not to be who they said, the most seen first. */
export const impersonatorsSeen = (figures: Pick<AccessFigures, 'agents'>): { agent: string; impersonators: number; requests: number }[] =>
  figures.agents
    .filter(agent => (agent.impersonators ?? 0) > 0)
    .map(agent => ({ agent: agent.agent, impersonators: agent.impersonators ?? 0, requests: agent.requests }))
    .sort((one, other) => other.impersonators - one.impersonators || one.agent.localeCompare(other.agent));

/** The requests that were checked and neither verified nor an impersonator's: nothing to check them against, or a check that could not be made. */
export const uncheckedOf = (figures: IdentityFigures & { requests: number }): number | null =>
  figures.checked === null ? null : Math.max(0, figures.requests - (figures.verified ?? 0) - (figures.impersonators ?? 0));

/** The setting with a refusal enforced (answered 403) or only asked by `robots.txt`. */
export function accessWithEnforce(access: SiteAccess, enforce: boolean): AccessChange {
  const { purposes, agents } = access.access;
  return { purposes: { ...purposes }, agents: { ...agents }, enforce, ...impersonatorsOf(access) };
}

/** The setting with impersonators refused or served. Only for a service that knows the setting. */
export function accessWithImpersonators(access: SiteAccess, refuse: boolean): AccessChange {
  const { purposes, agents, enforce } = access.access;
  return { purposes: { ...purposes }, agents: { ...agents }, enforce, refuseImpersonators: refuse };
}

const purposeOfToken = (families: readonly AgentFamily[], token: string): AgentPurpose | '' =>
  families.find(family => family.token === token)?.purpose ?? '';

/**
 * The setting with one agent allowed or refused. An agent whose purpose says
 * the same already is no longer named: it follows its purpose again.
 */
export function accessWithAgent(access: SiteAccess, token: string, decision: AccessDecision): AccessChange {
  const { purposes, agents, enforce } = access.access;
  const next = { ...agents };
  const purpose = purposeOfToken(access.families, token);
  if (purpose && purposes[purpose] === decision) {
    delete next[token];
  } else {
    next[token] = decision;
  }
  return { purposes: { ...purposes }, agents: next, enforce, ...impersonatorsOf(access) };
}

/**
 * The setting with a whole purpose allowed or refused. The agents of that
 * purpose named one by one follow it again: the switch says what it does.
 */
export function accessWithPurpose(access: SiteAccess, purpose: AgentPurpose, decision: AccessDecision): AccessChange {
  const { purposes, agents, enforce } = access.access;
  const next = Object.fromEntries(Object.entries(agents).filter(([token]) => purposeOfToken(access.families, token) !== purpose));
  return { purposes: { ...purposes, [purpose]: decision }, agents: next, enforce, ...impersonatorsOf(access) };
}

/** The setting with one agent no longer named: it follows its purpose, or is forgotten. */
export function accessWithoutAgent(access: SiteAccess, token: string): AccessChange {
  const { purposes, agents, enforce } = access.access;
  const next = { ...agents };
  delete next[token];
  return { purposes: { ...purposes }, agents: next, enforce, ...impersonatorsOf(access) };
}

/** What is wrong with an agent's token, in a sentence, or `''`: as the service checks it. */
export function agentTokenProblem(token: string): string {
  return /^[A-Za-z0-9._-]{1,64}$/.test(token) ? '' : 'Name the agent by the token of its User-Agent: letters, digits, ".", "_" and "-", as GPTBot.';
}

/** The rule as it stands, in one sentence: who may read the website. */
export function accessHeadline(access: SiteAccess, host: string): string {
  const refused = access.families.filter(family => family.decision === 'deny');
  if (refused.length === 0) {
    return `Every AI agent may read ${host}.`;
  }
  if (refused.length === access.families.length) {
    return `No AI agent may read ${host}.`;
  }
  const whole = AGENT_PURPOSES.filter(purpose => {
    const ofPurpose = access.families.filter(family => family.purpose === purpose);
    return ofPurpose.length > 0 && ofPurpose.every(family => family.decision === 'deny');
  });
  const others = refused.filter(family => !whole.includes(family.purpose as AgentPurpose)).length;
  const said = [
    ...whole.map(purpose => PURPOSE_NAMES[purpose]),
    ...(others ? [`${others}${whole.length ? ' other' : ''} ${others === 1 ? 'agent' : 'agents'}`] : [])
  ];
  return `AI agents may read ${host}, except ${said.join(' and ')}.`;
}

const PURPOSE_NAMES: Record<AgentPurpose, string> = {
  user: 'those answering a person',
  search: 'those indexing for search',
  training: 'those collecting pages for training'
};

// --- one page ---------------------------------------------------------------------------------

/** `page`: a web page came back; `other`: another answer (an error, a file); `unreachable`: none. */
export type PeopleState = 'page' | 'other' | 'unreachable';
/** `markdown`: Markdown came back; `html`: the page as it is; `other`: another answer; `unreachable`: none. */
export type AgentsState = 'markdown' | 'html' | 'other' | 'unreachable';
export type ReadabilityLevel = 'clear' | 'partly' | 'hard' | 'unknown';

/** The Markdown its owner wrote for a page. */
export type WrittenPage = { path: string; bytes: number; updatedAt: string };

/** One page of a website, read now as people get it and as agents get it. */
export type SitePage = {
  path: string;
  url: string;
  /** The address of the page's Markdown, as the Agent Server serves it. */
  markdownUrl: string;
  checkedAt: string;
  people: { state: PeopleState; status: number; title: string; bytes: number; words: number; tokens: number; /** Almost no text in its HTML. */ drawn: boolean };
  agents: { state: AgentsState; status: number; text: string; truncated: boolean; bytes: number; words: number; tokens: number };
  readability: { level: ReadabilityLevel; notes: { code: string; message: string }[] };
  /** What its owner wrote for it, and whether the website sends it now; `null` when nothing is written. */
  written: (WrittenPage & { markdown: string; served: boolean }) | null;
};

const PEOPLE_STATES: readonly PeopleState[] = ['page', 'other', 'unreachable'];
const AGENTS_STATES: readonly AgentsState[] = ['markdown', 'html', 'other', 'unreachable'];
const LEVELS: readonly ReadabilityLevel[] = ['clear', 'partly', 'hard', 'unknown'];

export function writtenPageOf(raw: unknown): WrittenPage {
  const said = record(raw);
  return { path: text(said.path), bytes: count(said.bytes), updatedAt: text(said.updated_at) };
}

export function sitePageOf(raw: unknown): SitePage {
  const said = record(raw);
  const people = record(said.people);
  const agents = record(said.agents);
  const readability = record(said.readability);
  if (!text(said.path) || !PEOPLE_STATES.includes(people.state as PeopleState) || !AGENTS_STATES.includes(agents.state as AgentsState)) {
    throw new Error('Agent Server answered the page without what it read.');
  }
  const written = record(said.written);
  return {
    path: text(said.path),
    url: text(said.url),
    markdownUrl: text(said.markdown_url),
    checkedAt: text(said.checked_at),
    people: {
      state: people.state as PeopleState,
      status: count(people.status),
      title: text(people.title),
      bytes: count(people.bytes),
      words: count(people.words),
      tokens: count(people.tokens),
      drawn: people.drawn === true
    },
    agents: {
      state: agents.state as AgentsState,
      status: count(agents.status),
      text: text(agents.text),
      truncated: agents.truncated === true,
      bytes: count(agents.bytes),
      words: count(agents.words),
      tokens: count(agents.tokens)
    },
    readability: {
      level: LEVELS.includes(readability.level as ReadabilityLevel) ? (readability.level as ReadabilityLevel) : 'unknown',
      notes: list(readability.notes)
        .map(record)
        .filter(note => text(note.message))
        .map(note => ({ code: text(note.code), message: text(note.message) }))
    },
    written: text(written.path) ? { ...writtenPageOf(written), markdown: text(written.markdown), served: written.served === true } : null
  };
}

/** What is wrong with a page's path, in a sentence, or `''`: as the service checks it. */
export function pagePathProblem(path: string): string {
  return /^\/[\x21-\x7e]*$/.test(path) && !path.startsWith('//') && !/[?#\\]/.test(path) && path.length <= 512
    ? ''
    : 'Name the page by its path, as /pricing: it starts with / and holds no space and no query.';
}

/** The pages whose Markdown was written, and how many a website may have. */
export type WrittenPages = { pages: WrittenPage[]; limit: number; maxBytes: number };

export function writtenPagesOf(raw: unknown): WrittenPages {
  const said = record(raw);
  return { pages: list(said.pages).map(writtenPageOf), limit: count(said.limit), maxBytes: count(said.max_bytes) };
}

// --- the routes -------------------------------------------------------------------------------

const id = encodeURIComponent;

/** The routes of a website's access and pages, under `SERVER_BASE_PATH`. */
export const ACCESS_PATHS = {
  access: (uid: string): string => `/sites/${id(uid)}/access`,
  applied: (uid: string): string => `/sites/${id(uid)}/access/applied`,
  reads: (uid: string): string => `/sites/${id(uid)}/reads`,
  page: (uid: string): string => `/sites/${id(uid)}/page`,
  markdown: (uid: string): string => `/sites/${id(uid)}/markdown`
} as const;

const ask = (client: ServerClientOptions, path: string, failure: string, method = 'GET', body?: unknown, query?: Record<string, string | number>) =>
  serverRequest<Record<string, unknown>>(client, path, { method, body, query, failure });

/** Which AI agents may read a website. */
export async function readSiteAccess(client: ServerClientOptions, uid: string): Promise<SiteAccess> {
  return siteAccessOf(await ask(client, ACCESS_PATHS.access(uid), 'Which agents may read your website could not be read'));
}

/** Set which AI agents may read a website: the whole setting. It is in the website's next generated configuration. */
export async function setSiteAccess(client: ServerClientOptions, uid: string, change: AccessChange): Promise<SiteAccess> {
  const { refuseImpersonators, ...rest } = change;
  const body = typeof refuseImpersonators === 'boolean' ? { ...rest, refuse_impersonators: refuseImpersonators } : rest;
  return siteAccessOf(await ask(client, ACCESS_PATHS.access(uid), 'Which agents may read your website could not be saved', 'PUT', body));
}

/** Whether the website's `robots.txt` says the setting, read now at the website. */
export async function readAccessApplied(client: ServerClientOptions, uid: string): Promise<AccessApplied> {
  return accessAppliedOf(await ask(client, ACCESS_PATHS.applied(uid), 'Your website could not be checked'));
}

/** What the website's Agent Server reported of the agents over the last `days` days. */
export async function readAccessFigures(client: ServerClientOptions, uid: string, days = 7): Promise<AccessFigures> {
  return accessFiguresOf(
    await ask(client, ACCESS_PATHS.reads(uid), 'What agents did on your website could not be read', 'GET', undefined, { days: Math.trunc(days) })
  );
}

/** One page of a website, read now as people and as agents get it. */
export async function readSitePage(client: ServerClientOptions, uid: string, path: string): Promise<SitePage> {
  return sitePageOf(await ask(client, ACCESS_PATHS.page(uid), 'The page could not be read', 'GET', undefined, { path }));
}

/** The pages of a website whose Markdown its owner wrote. */
export async function readWrittenPages(client: ServerClientOptions, uid: string): Promise<WrittenPages> {
  return writtenPagesOf(await ask(client, ACCESS_PATHS.markdown(uid), 'The pages you wrote could not be read'));
}

/** Write, or correct, the Markdown agents get for a page. */
export async function writePageMarkdown(client: ServerClientOptions, uid: string, path: string, markdown: string): Promise<WrittenPage> {
  return writtenPageOf(record(await ask(client, ACCESS_PATHS.markdown(uid), 'The Markdown could not be saved', 'PUT', { path, markdown })).page);
}

/** Forget the Markdown written for a page: agents get its conversion again. */
export async function removePageMarkdown(client: ServerClientOptions, uid: string, path: string): Promise<void> {
  await ask(client, ACCESS_PATHS.markdown(uid), 'The Markdown could not be removed', 'DELETE', undefined, { path });
}

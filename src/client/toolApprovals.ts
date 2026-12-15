/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * Tool approvals on Datalayer: what an agent asked a person before running a
 * tool, listed, read, approved or rejected. The person an approval waits on
 * decides it, and nobody else: who decided is written by the service from the
 * caller's token, never from the request.
 */

import { recordOf, serviceRequest, type ServerClientOptions } from './http.js';

/** The path the tool approvals are under. */
export const TOOL_APPROVALS_BASE_PATH = '/api/ai-agents/v1/tool-approvals';

/** An approval as the service keeps it; its other fields are the service's own. */
export interface ToolApproval {
  id: string;
  agent_id?: string;
  tool_name?: string;
  tool_args?: Record<string, unknown>;
  /** `pending`, then `approved`, `rejected` or `expired`. */
  status?: string;
  note?: string | null;
  /** Whether the person it waits on marked it read. */
  read?: boolean;
  [key: string]: unknown;
}

export type ToolApprovalFilters = { agent_id?: string; status?: string; tool_name?: string; limit?: number; offset?: number };

const id = encodeURIComponent;

const approvalOf = (answer: unknown): ToolApproval => {
  const approval = recordOf(answer).approval;
  if (typeof recordOf(approval).id !== 'string') {
    throw new Error('The service answered the approval without it.');
  }
  return approval as ToolApproval;
};

/** The caller's tool approvals, newest first, with how many there are in all. */
export async function listToolApprovals(
  client: ServerClientOptions,
  filters: ToolApprovalFilters = {}
): Promise<{ approvals: ToolApproval[]; total: number }> {
  const answer = recordOf(await serviceRequest(client, TOOL_APPROVALS_BASE_PATH, { query: { ...filters } }));
  if (!Array.isArray(answer.approvals)) {
    throw new Error('The service answered the approvals without them.');
  }
  return { approvals: answer.approvals as ToolApproval[], total: typeof answer.total === 'number' ? answer.total : answer.approvals.length };
}

/** How many tool approvals wait for the caller. */
export async function countPendingToolApprovals(client: ServerClientOptions): Promise<number> {
  const count = recordOf(await serviceRequest(client, `${TOOL_APPROVALS_BASE_PATH}/pending/count`)).count;
  if (typeof count !== 'number') {
    throw new Error('The service answered the pending approvals without their count.');
  }
  return count;
}

/** One tool approval, as the service keeps it (answered without an envelope). */
export async function readToolApproval(client: ServerClientOptions, approvalId: string): Promise<ToolApproval> {
  return approvalOf({ approval: await serviceRequest(client, `${TOOL_APPROVALS_BASE_PATH}/${id(approvalId)}`) });
}

/** Approve a pending tool request, with an optional note; the run waiting on it is told. */
export async function approveToolApproval(client: ServerClientOptions, approvalId: string, note?: string): Promise<ToolApproval> {
  return approvalOf(
    await serviceRequest(client, `${TOOL_APPROVALS_BASE_PATH}/${id(approvalId)}/approve`, { method: 'POST', body: note ? { note } : {} })
  );
}

/** Reject a pending tool request, with an optional note; the run waiting on it is told. */
export async function rejectToolApproval(client: ServerClientOptions, approvalId: string, note?: string): Promise<ToolApproval> {
  return approvalOf(
    await serviceRequest(client, `${TOOL_APPROVALS_BASE_PATH}/${id(approvalId)}/reject`, { method: 'POST', body: note ? { note } : {} })
  );
}

/** Mark a tool approval read, or unread. */
export async function markToolApprovalRead(client: ServerClientOptions, approvalId: string, read = true): Promise<ToolApproval> {
  return approvalOf(
    await serviceRequest(client, `${TOOL_APPROVALS_BASE_PATH}/${id(approvalId)}/${read ? 'mark-read' : 'mark-unread'}`, { method: 'POST' })
  );
}

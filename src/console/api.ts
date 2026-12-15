/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import type { Activity, Approval, Approvals, Page, State } from './types';

/** Every few seconds, while the tab is shown. */
export const POLL_MS = 4000;

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    credentials: 'same-origin',
    headers: { Accept: 'application/json' },
    ...init,
  });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(
      body?.reason || `The console answered ${response.status}.`,
    );
  }
  return body as T;
}

export const readState = () => json<State>('/api/state');
export const readApprovals = () => json<Approvals>('/api/approvals');
export const readActivity = () => json<Activity>('/api/activity?limit=100');

/** Grants or refuses an approval; the approval as it now stands. */
export async function answer(
  id: string,
  verb: 'grant' | 'refuse',
): Promise<Approval> {
  const body = await json<{ approval: Approval }>(
    `/api/approvals/${encodeURIComponent(id)}/${verb}`,
    { method: 'POST' },
  );
  return body.approval;
}

/**
 * The console's data, read again every few seconds; paused while the tab is
 * hidden, read at once when it is shown again.
 */
export function useConsole(initial: Page) {
  const [page, setPage] = useState<Page>(initial);
  const [problem, setProblem] = useState('');
  const [updated, setUpdated] = useState(() => new Date());
  const busy = useRef(false);

  const refresh = useCallback(async () => {
    if (busy.current) return;
    busy.current = true;
    try {
      const [state, approvals, activity] = await Promise.all([
        readState(),
        readApprovals(),
        readActivity(),
      ]);
      setPage({ state, approvals, activity });
      setProblem('');
      setUpdated(new Date());
    } catch (error) {
      setProblem(
        error instanceof Error
          ? error.message
          : 'The console could not be read.',
      );
    } finally {
      busy.current = false;
    }
  }, []);

  useEffect(() => {
    let timer: number | undefined;
    const start = () => {
      window.clearInterval(timer);
      timer = window.setInterval(refresh, POLL_MS);
    };
    const onVisibility = () => {
      if (document.hidden) {
        window.clearInterval(timer);
      } else {
        refresh();
        start();
      }
    };
    if (!document.hidden) start();
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [refresh]);

  return { page, problem, updated, refresh };
}

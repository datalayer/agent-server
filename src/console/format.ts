/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import type { CallSummary } from './types';

/** "3 s", "4 min", "2 h 5 min", "3 days": how long since `from`, on the server's clock. */
export function waited(from: string, now: string): string {
  const seconds = Math.max(
    0,
    Math.round((Date.parse(now) - Date.parse(from)) / 1000),
  );
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours} h ${minutes % 60} min`;
  return `${Math.floor(hours / 24)} days`;
}

/** A time of day, or a date and a time when it is not today. */
export function when(iso: string): string {
  const date = new Date(iso);
  const today = new Date().toDateString() === date.toDateString();
  return today
    ? date.toLocaleTimeString()
    : `${date.toLocaleDateString()} ${date.toLocaleTimeString()}`;
}

/** What a call was: the tool, or the method and path. */
export function callName(call: CallSummary): string {
  return call.tool
    ? `${call.tool} (${call.method} ${call.path})`
    : `${call.method} ${call.path}`;
}

/** The caller, or "anonymous". */
export function caller(subject: string | null): string {
  return subject ?? 'anonymous';
}

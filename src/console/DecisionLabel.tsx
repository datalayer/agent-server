/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import { Label } from '@primer/react';
import type { Verdict } from './types';

/** The words of each verdict: a label says it in words, never in colour alone. */
export const VERDICT_WORDS: Record<Verdict, string> = {
  allow: 'Allowed',
  ask: 'Asks a person',
  deny: 'Refused',
};

const VARIANT = {
  allow: 'success',
  ask: 'attention',
  deny: 'danger',
} as const;

export function DecisionLabel({ verdict }: { verdict: Verdict }) {
  return <Label variant={VARIANT[verdict]}>{VERDICT_WORDS[verdict]}</Label>;
}

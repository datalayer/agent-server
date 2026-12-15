/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import { useState } from 'react';
import { Button, Label, Spinner, Text } from '@primer/react';
import { CheckIcon, XIcon } from '@primer/octicons-react';
import { Box, Card } from '@datalayer/primer-addons';
import { answer } from './api';
import { callName, caller, waited, when } from './format';
import { Empty, Section, Table } from './Section';
import type { Approval, Approvals as ApprovalsData } from './types';

const STATUS_WORDS: Record<Approval['status'], string> = {
  pending: 'Waiting',
  granted: 'Granted, not used yet',
  refused: 'Refused',
  used: 'Granted and used',
};

/** What happened, said where the buttons were. */
type Answered = { approval: Approval; sentence: string; failed: boolean };

function Pending({
  approval,
  now,
  answered,
  onAnswer,
}: {
  approval: Approval;
  now: string;
  answered: Answered | undefined;
  onAnswer: (approval: Approval, verb: 'grant' | 'refuse') => Promise<void>;
}) {
  const [busy, setBusy] = useState<'grant' | 'refuse' | null>(null);
  const call = approval.request;
  const act = async (verb: 'grant' | 'refuse') => {
    setBusy(verb);
    await onAnswer(approval, verb);
    setBusy(null);
  };
  return (
    <Card as="li" border shadow="none" p={3} sx={{ listStyle: 'none' }}>
      <Text sx={{ display: 'block', fontFamily: 'mono', fontSize: 1, wordBreak: 'break-all' }}>
        {callName(call)}
      </Text>
      <Text as="p" sx={{ color: 'fg.muted', fontSize: 1, m: 0, mt: 1 }}>
        Caller: {caller(call.subject)} · over {call.channel === 'mcp' ? 'MCP' : 'the API'} · class{' '}
        {call.action_class} · arguments:{' '}
        {call.input_keys.length ? call.input_keys.join(', ') : 'none named'} · waiting for{' '}
        {waited(approval.created, now)}
      </Text>
      <Text as="p" sx={{ fontSize: 1, m: 0, mt: 1 }}>
        {approval.reason}
      </Text>
      <Box mt={2} role="status" aria-live="polite">
        {answered ? (
          <Text sx={{ fontSize: 1, color: answered.failed ? 'danger.fg' : 'fg.default' }}>
            {answered.sentence}
          </Text>
        ) : (
          <Box display="flex" flexWrap="wrap" sx={{ gap: 2 }}>
            <Button
              variant="primary"
              leadingVisual={busy === 'grant' ? Spinner : CheckIcon}
              disabled={busy !== null}
              onClick={() => act('grant')}
            >
              Grant
            </Button>
            <Button
              variant="danger"
              leadingVisual={busy === 'refuse' ? Spinner : XIcon}
              disabled={busy !== null}
              onClick={() => act('refuse')}
            >
              Refuse
            </Button>
          </Box>
        )}
      </Box>
    </Card>
  );
}

export function Approvals({
  approvals,
  onChange,
}: {
  approvals: ApprovalsData;
  onChange: () => void;
}) {
  const [answered, setAnswered] = useState<Record<string, Answered>>({});

  const onAnswer = async (approval: Approval, verb: 'grant' | 'refuse') => {
    try {
      const now = await answer(approval.id, verb);
      const sentence =
        verb === 'grant'
          ? 'Granted. The same call, sent again with its approval id, goes through once.'
          : 'Refused. The same call, sent again with its approval id, is denied.';
      setAnswered(all => ({ ...all, [approval.id]: { approval: now, sentence, failed: false } }));
      onChange();
    } catch (error) {
      const sentence = error instanceof Error ? error.message : 'The answer was not taken.';
      setAnswered(all => ({ ...all, [approval.id]: { approval, sentence, failed: true } }));
    }
  };

  // An approval just answered stays where it was, its result said in place.
  const shown = new Map<string, Approval>();
  for (const item of Object.values(answered)) shown.set(item.approval.id, item.approval);
  for (const item of approvals.pending) shown.set(item.id, item);
  const pending = [...shown.values()].sort((a, b) => b.created.localeCompare(a.created));
  const recent = approvals.recent.filter(item => !answered[item.id]);

  return (
    <Section id="approvals" title="Approvals">
      {pending.length === 0 ? (
        <Empty>
          No call is waiting. A call the policy answers with "ask" waits here until you grant or
          refuse it.
        </Empty>
      ) : (
        <Box as="ul" display="flex" flexDirection="column" sx={{ gap: 2, p: 0, m: 0 }}>
          {pending.map(item => (
            <Pending
              key={item.id}
              approval={item}
              now={approvals.now}
              answered={answered[item.id]}
              onAnswer={onAnswer}
            />
          ))}
        </Box>
      )}
      <Text as="h3" sx={{ fontSize: 2, fontWeight: 600, m: 0, mt: 2 }}>
        Recently decided
      </Text>
      {recent.length === 0 ? (
        <Empty>Approvals you grant or refuse are listed here, the last decided first.</Empty>
      ) : (
        <Table label="Recently decided approvals">
          <thead>
            <tr>
              <th scope="col">Decided</th>
              <th scope="col">Call</th>
              <th scope="col">Caller</th>
              <th scope="col">Status</th>
            </tr>
          </thead>
          <tbody>
            {recent.map(item => (
              <tr key={item.id}>
                <td>{item.decided ? when(item.decided) : ''}</td>
                <td>
                  <code>{callName(item.request)}</code>
                </td>
                <td>{caller(item.request.subject)}</td>
                <td>
                  <Label variant={item.status === 'refused' ? 'danger' : 'success'}>
                    {STATUS_WORDS[item.status]}
                  </Label>
                </td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </Section>
  );
}

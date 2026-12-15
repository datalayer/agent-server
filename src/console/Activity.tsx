/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import { Text } from '@primer/react';
import { DecisionLabel } from './DecisionLabel';
import { callName, caller, when } from './format';
import { Empty, Section, Table } from './Section';
import type { Activity as ActivityData } from './types';

export function Activity({ activity }: { activity: ActivityData }) {
  return (
    <Section id="activity" title="Activity">
      {activity.entries.length === 0 ? (
        <Empty>
          No call decided yet. Each API call under the prefix and each MCP tool call is listed here,
          the newest first, with its verdict and its reason.
        </Empty>
      ) : (
        <Table label="Activity, newest first">
          <thead>
            <tr>
              <th scope="col">Time</th>
              <th scope="col">Channel</th>
              <th scope="col">Call</th>
              <th scope="col">Caller</th>
              <th scope="col">Verdict</th>
              <th scope="col">Reason</th>
            </tr>
          </thead>
          <tbody>
            {activity.entries.map((entry, index) => (
              <tr key={`${entry.time}-${index}`}>
                <td style={{ whiteSpace: 'nowrap' }}>{when(entry.time)}</td>
                <td>{entry.channel === 'mcp' ? 'MCP' : 'API'}</td>
                <td>
                  <code>{callName(entry)}</code>
                </td>
                <td>{caller(entry.subject)}</td>
                <td>
                  <DecisionLabel verdict={entry.verdict} />
                </td>
                <td>
                  <Text sx={{ fontSize: 0 }}>{entry.reason}</Text>
                </td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </Section>
  );
}

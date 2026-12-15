/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import { Text } from '@primer/react';
import { DecisionLabel } from './DecisionLabel';
import { Empty, Section, Table } from './Section';
import type { State } from './types';

export function Actions({ state }: { state: State }) {
  return (
    <Section id="actions" title="Actions">
      <Text as="p" sx={{ color: 'fg.muted', fontSize: 1, m: 0 }}>
        Each operation under the API prefix, as an MCP tool, and what the policy decides for it now.
        These answers are read from the policy; they are not calls and are not recorded.
      </Text>
      {state.actions.length === 0 ? (
        <Empty>
          No action yet. Name an OpenAPI description (`openapi`) in agent-server.yaml: each of its
          operations under the API prefix is listed here.
        </Empty>
      ) : (
        <Table label="Actions and their decisions">
          <thead>
            <tr>
              <th scope="col">Tool</th>
              <th scope="col">Method and path</th>
              <th scope="col">Class</th>
              <th scope="col">Decision</th>
            </tr>
          </thead>
          <tbody>
            {state.actions.map(action => (
              <tr key={action.tool}>
                <td>
                  <code>{action.tool}</code>
                  {action.summary && (
                    <Text sx={{ display: 'block', color: 'fg.muted', fontSize: 0 }}>
                      {action.summary}
                    </Text>
                  )}
                </td>
                <td>
                  <code>
                    {action.method} {action.path}
                  </code>
                </td>
                <td>{action.actionClass}</td>
                <td>
                  <DecisionLabel verdict={action.decision} />
                  <Text sx={{ display: 'block', color: 'fg.muted', fontSize: 0, mt: 1 }}>
                    {action.reason}
                  </Text>
                </td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </Section>
  );
}

/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import { Label, Text } from '@primer/react';
import { Box, Card } from '@datalayer/primer-addons';
import { when } from './format';
import { Section } from './Section';
import type { State } from './types';

function Figure({ value, label }: { value: number; label: string }) {
  return (
    <Card border shadow="none" variant="subtle" p={3} sx={{ flex: '1 1 140px' }}>
      <Text sx={{ display: 'block', fontSize: 4, fontWeight: 600, lineHeight: 1.1 }}>
        {value}
      </Text>
      <Text sx={{ display: 'block', color: 'fg.muted', fontSize: 1 }}>{label}</Text>
    </Card>
  );
}

/** Markdown for agents, agent enrichment, and whether what agents do is reported, where, and how it goes. */
export function Reporting({ state }: { state: State }) {
  const { reporting, enrichment } = state;
  return (
    <Section id="reporting" title="Markdown and reporting">
      <Box as="ul" display="flex" flexWrap="wrap" sx={{ gap: 2, listStyle: 'none', p: 0, m: 0 }}>
        <li>
          <Label variant={state.markdown ? 'success' : 'secondary'}>
            Markdown for agents: {state.markdown ? 'on' : 'off'}
          </Label>
        </li>
        <li>
          <Label variant={enrichment.on ? 'success' : 'secondary'}>
            Agent enrichment: {enrichment.on ? 'on' : 'off'}
          </Label>
        </li>
        <li>
          <Label variant={reporting.on ? 'success' : 'secondary'}>
            Reporting: {reporting.on ? 'on' : 'off'}
          </Label>
        </li>
      </Box>
      {enrichment.on && (
        <Text as="p" sx={{ m: 0 }}>
          The pages{' '}
          <Text sx={{ fontFamily: 'mono', fontSize: 1 }}>{enrichment.include.join(', ')}</Text>
          {enrichment.exclude.length > 0 && (
            <>
              {' except '}
              <Text sx={{ fontFamily: 'mono', fontSize: 1 }}>{enrichment.exclude.join(', ')}</Text>
            </>
          )}{' '}
          are enriched with {enrichment.agent ? `the agent ${enrichment.agent}` : 'the configured tag'},
          for {enrichment.agents ? 'people and agents' : "people's browsers only"}. A page whose
          Content-Security-Policy stops the tag is {enrichment.csp === 'skip' ? 'left as it is' : 'enriched anyway'},
          and the log names the directive to add.
        </Text>
      )}
      {reporting.on ? (
        <>
          <Text as="p" sx={{ m: 0 }}>
            What agents read and call is sent to{' '}
            <Text sx={{ fontFamily: 'mono', fontSize: 1 }}>{reporting.target}</Text>
            {reporting.lastDelivery
              ? `, last delivered at ${when(reporting.lastDelivery)}.`
              : ', nothing delivered yet.'}
          </Text>
          {reporting.lastError && (
            <Text as="p" sx={{ m: 0, color: 'danger.fg' }}>
              Last failure: {reporting.lastError}. The events wait and are sent again.
            </Text>
          )}
          <Box display="flex" flexWrap="wrap" sx={{ gap: 3 }}>
            <Figure value={reporting.sent} label="events sent" />
            <Figure value={reporting.waiting} label="events waiting" />
            <Figure value={reporting.dropped} label="events dropped" />
          </Box>
        </>
      ) : (
        <Text as="p" sx={{ color: 'fg.muted', m: 0 }}>
          What agents do is not reported. Add a report block to agent-server.yaml to send it to a
          reporting address.
        </Text>
      )}
    </Section>
  );
}

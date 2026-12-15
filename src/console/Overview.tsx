/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import { Label, Link, Text } from '@primer/react';
import { Box, Card } from '@datalayer/primer-addons';
import { Section } from './Section';
import type { State } from './types';

const CHANNELS: { key: keyof State['channels']; name: string }[] = [
  { key: 'web', name: 'Web documents' },
  { key: 'api', name: 'API' },
  { key: 'mcp', name: 'MCP' },
];

function Figure({ value, label }: { value: number; label: string }) {
  return (
    <Card border shadow="none" variant="subtle" p={3} sx={{ flex: '1 1 140px' }}>
      <Text sx={{ display: 'block', fontSize: 5, fontWeight: 600, lineHeight: 1.1 }}>
        {value}
      </Text>
      <Text sx={{ display: 'block', color: 'fg.muted', fontSize: 1 }}>{label}</Text>
    </Card>
  );
}

export function Overview({ state }: { state: State }) {
  const { counts } = state;
  return (
    <Section id="overview" title="Overview">
      <Box>
        <Text as="p" sx={{ m: 0, fontSize: 2 }}>
          <Link href={state.origin} target="_blank" rel="noreferrer">
            {state.origin}
          </Link>
          {state.upstream ? (
            <>
              {' → '}
              <Text sx={{ fontFamily: 'mono', fontSize: 1 }}>{state.upstream}</Text>
            </>
          ) : (
            <Text sx={{ color: 'fg.muted' }}> (inside the site's own app)</Text>
          )}
        </Text>
        {state.description && (
          <Text as="p" sx={{ color: 'fg.muted', m: 0, mt: 1 }}>
            {state.description}
          </Text>
        )}
      </Box>
      <Box as="ul" display="flex" flexWrap="wrap" sx={{ gap: 2, listStyle: 'none', p: 0, m: 0 }}>
        {CHANNELS.map(channel => (
          <li key={channel.key}>
            <Label variant={state.channels[channel.key] ? 'success' : 'secondary'}>
              {channel.name}: {state.channels[channel.key] ? 'on' : 'off'}
            </Label>
          </li>
        ))}
      </Box>
      <Box display="flex" flexWrap="wrap" sx={{ gap: 3 }}>
        <Figure value={counts.allow} label="calls allowed" />
        <Figure value={counts.ask} label="calls held for a person" />
        <Figure value={counts.deny} label="calls refused" />
        <Figure value={counts.pending} label="approvals waiting" />
      </Box>
    </Section>
  );
}

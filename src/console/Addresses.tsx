/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import { Link, Text } from '@primer/react';
import { Box } from '@datalayer/primer-addons';
import { CopyButton } from './CopyButton';
import { Empty, Section } from './Section';
import type { State } from './types';

const DOCUMENT_NAMES: Record<string, string> = {
  '/llms.txt': 'llms.txt',
  '/robots.txt': 'robots.txt',
  '/.well-known/api-catalog': 'API catalog',
  '/.well-known/mcp/server-card.json': 'MCP server card',
  '/openapi.json': 'OpenAPI description',
};

const ADDRESS_NAMES = { mcp: 'MCP endpoint', api: 'API (gated)' };

function Address({ name, url }: { name: string; url: string }) {
  return (
    <Box
      as="li"
      display="flex"
      alignItems="center"
      flexWrap="wrap"
      sx={{ gap: 2, listStyle: 'none' }}
    >
      <Text sx={{ minWidth: 180, fontWeight: 600 }}>{name}</Text>
      <Link href={url} target="_blank" rel="noreferrer" sx={{ wordBreak: 'break-all' }}>
        {url}
      </Link>
      <CopyButton text={url} size="small" variant="invisible" label={`Copy the address of ${name}`}>
        Copy
      </CopyButton>
    </Box>
  );
}

export function Addresses({ state }: { state: State }) {
  const empty = state.documents.length === 0 && state.addresses.length === 0;
  return (
    <Section id="addresses" title="Addresses">
      {empty ? (
        <Empty>
          Every channel is off. Turn on web, api or mcp under `channels` in agent-server.yaml to
          serve their addresses.
        </Empty>
      ) : (
        <Box as="ul" display="flex" flexDirection="column" sx={{ gap: 2, p: 0, m: 0 }}>
          {state.addresses.map(address => (
            <Address key={address.url} name={ADDRESS_NAMES[address.kind]} url={address.url} />
          ))}
          {state.documents.map(document => (
            <Address
              key={document.url}
              name={DOCUMENT_NAMES[document.path] ?? document.path}
              url={document.url}
            />
          ))}
        </Box>
      )}
    </Section>
  );
}

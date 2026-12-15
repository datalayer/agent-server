/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import type { ReactNode } from 'react';
import { Text } from '@primer/react';
import { Box, Card } from '@datalayer/primer-addons';

/** One section of the console: a card with its heading. */
export function Section({
  id,
  title,
  children,
}: {
  id: string;
  title: string;
  children: ReactNode;
}) {
  return (
    <Card
      as="section"
      aria-labelledby={`${id}-title`}
      border
      shadow="none"
      p={4}
    >
      <Text
        as="h2"
        id={`${id}-title`}
        sx={{ fontSize: 3, fontWeight: 600, m: 0, mb: 3 }}
      >
        {title}
      </Text>
      <Box display="flex" flexDirection="column" sx={{ gap: 3 }}>
        {children}
      </Box>
    </Card>
  );
}

/** What a section shows when there is nothing yet: what would fill it. */
export function Empty({ children }: { children: ReactNode }) {
  return (
    <Text as="p" sx={{ color: 'fg.muted', m: 0 }}>
      {children}
    </Text>
  );
}

/** A table that scrolls inside its own frame on a narrow screen, reachable by the keyboard. */
export function Table({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <Box
      role="region"
      aria-label={label}
      tabIndex={0}
      sx={{
        overflowX: 'auto',
        '&:focus-visible': {
          outline: '2px solid',
          outlineColor: 'accent.fg',
        },
      }}
    >
      <Box
        as="table"
        sx={{
          width: '100%',
          borderCollapse: 'collapse',
          fontSize: 1,
          'th, td': {
            textAlign: 'left',
            verticalAlign: 'top',
            px: 2,
            py: 2,
            borderBottom: '1px solid',
            borderColor: 'border.muted',
          },
          th: { color: 'fg.muted', fontWeight: 600, whiteSpace: 'nowrap' },
          code: { fontSize: 0 },
        }}
      >
        {children}
      </Box>
    </Box>
  );
}

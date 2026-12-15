/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

/**
 * The console of one Agent Server.
 *
 * Built into one script (`agent_server/static/console.agent-server.js`) that
 * the console's server serves beside a page carrying the server's state as
 * JSON, as agent-ready's web report is; then read again every few seconds.
 */

import { createRoot } from 'react-dom/client';
import { Flash, Text } from '@primer/react';
import {
  Box,
  DatalayerLogoText,
  DatalayerThemeProvider,
  createThemeStore,
  themeConfigs,
  useSystemColorMode,
} from '@datalayer/primer-addons';
import { AppearanceControls } from '@datalayer/primer-addons/lib/components/appearance';
import { useConsole } from './console/api';
import { Actions } from './console/Actions';
import { Activity } from './console/Activity';
import { Addresses } from './console/Addresses';
import { Approvals } from './console/Approvals';
import { Overview } from './console/Overview';
import { Reporting } from './console/Reporting';
import type { Page } from './console/types';

// Metal, following the system's color mode, as agent-ready's report.
const useConsoleThemeStore = createThemeStore('datalayer-agent-server-theme-v1', {
  colorMode: 'auto',
  theme: 'metal',
});

const readPage = (): Page | null => {
  try {
    const script = document.getElementById('agent-server-console-data');
    const page = JSON.parse(script?.textContent || 'null') as Page | null;
    return page && page.state && page.approvals && page.activity ? page : null;
  } catch {
    return null;
  }
};

function ConsoleApp({ initial }: { initial: Page }) {
  const { page, problem, updated, refresh } = useConsole(initial);
  const { colorMode, theme: themeVariant } = useConsoleThemeStore();
  const systemMode = useSystemColorMode();
  const logoMode = colorMode === 'auto' ? systemMode : colorMode;
  const cfg = themeConfigs[themeVariant];
  const { state, approvals, activity } = page;

  return (
    <DatalayerThemeProvider
      colorMode={colorMode}
      theme={cfg.primerTheme}
      themeStyles={cfg.themeStyles}
    >
      <Box minHeight="100vh" bg="canvas.subtle" color="fg.default">
        <Box as="main" maxWidth={1120} mx="auto" px={[3, 4]} py={4}>
          <Box
            as="header"
            display="flex"
            alignItems="center"
            justifyContent="space-between"
            flexWrap="wrap"
            mb={4}
            sx={{ gap: 3 }}
          >
            <Box display="flex" alignItems="center" flexWrap="wrap" sx={{ gap: 3 }}>
              <DatalayerLogoText
                size={24}
                inverse
                variant={themeVariant}
                colorMode={logoMode}
              />
              <Text sx={{ color: 'fg.muted' }}>Agent Server console</Text>
              <Text as="h1" sx={{ fontSize: 3, fontWeight: 600, m: 0 }}>
                {state.name}
              </Text>
            </Box>
            <AppearanceControls layout="inline" useStore={useConsoleThemeStore} />
          </Box>

          {problem && (
            <Flash variant="danger" sx={{ mb: 3 }}>
              {problem}
            </Flash>
          )}

          <Box display="flex" flexDirection="column" sx={{ gap: 4 }}>
            <Overview state={state} />
            <Approvals approvals={approvals} onChange={refresh} />
            <Actions state={state} />
            <Addresses state={state} />
            <Reporting state={state} />
            <Activity activity={activity} />
          </Box>

          <Text as="p" sx={{ color: 'fg.muted', fontSize: 0, m: 0, mt: 4 }}>
            Read again every few seconds while this tab is shown; last read at{' '}
            {updated.toLocaleTimeString()}. Approvals and counts are held in the server's memory
            and start again when it restarts. This console is never served on the public site.
            Agent Server {state.version}, by Datalayer.
          </Text>
        </Box>
      </Box>
    </DatalayerThemeProvider>
  );
}

const rootElement = document.getElementById('root');
const page = readPage();
if (rootElement && page) {
  createRoot(rootElement).render(<ConsoleApp initial={page} />);
} else if (rootElement) {
  rootElement.textContent =
    'This page has no state to show. Open the console again from `agent-server proxy --console-port`.';
}

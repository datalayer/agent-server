/*
 * Copyright (c) 2025-2026 Datalayer, Inc.
 *
 * BSD 3-Clause License
 */

import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';
import { treatAsCommonjs } from 'vite-plugin-treat-umd-as-commonjs';

/**
 * The console, as one script and one stylesheet in `agent_server/static`,
 * which the Python package ships and the console's server serves: the same
 * way agent-ready builds its web report.
 */
export default defineConfig({
  plugins: [
    react(),
    treatAsCommonjs(),
    {
      name: 'raw-css-as-string',
      enforce: 'pre',
      async resolveId(source, importer) {
        if (source.endsWith('.raw.css') && !source.includes('?raw')) {
          const resolved = await this.resolve(source + '?raw', importer, {
            skipSelf: true,
          });
          if (resolved) return resolved.id;
        }
        return null;
      },
    },
    {
      name: 'fix-text-query',
      enforce: 'pre',
      async resolveId(source, importer) {
        if (source.includes('?text')) {
          const fixed = source.replace('?text', '?raw');
          const resolved = await this.resolve(fixed, importer, {
            skipSelf: true,
          });
          return resolved ? resolved.id : fixed;
        }
        return null;
      },
    },
  ],
  define: {
    global: 'globalThis',
    __webpack_public_path__: '""',
  },
  assetsInclude: ['**/*.raw.css'],
  build: {
    outDir: 'agent_server/static',
    emptyOutDir: true,
    cssCodeSplit: false,
    sourcemap: false,
    commonjsOptions: {
      transformMixedEsModules: true,
    },
    lib: {
      entry: 'src/console.tsx',
      name: 'AgentServerConsole',
      formats: ['iife'],
      fileName: () => 'console.agent-server.js',
      cssFileName: 'agent-server',
    },
    rollupOptions: {
      output: {
        inlineDynamicImports: true,
      },
    },
  },
});

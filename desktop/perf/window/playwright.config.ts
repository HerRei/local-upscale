import { defineConfig } from '@playwright/test';
import { fileURLToPath } from 'node:url';
import e2e from '../../playwright.config';

export default defineConfig({
  ...e2e,
  testDir: '.',
  testMatch: 'window.perf.ts',
  fullyParallel: false,
  workers: 1,
  repeatEach: 5,
  timeout: 60_000,
  outputDir: process.env.LOCALSR_WINDOW_PERF_OUT ?? '../../test-results/window-perf',
  projects: e2e.projects?.filter(({ name }) => name === 'chromium-1440'),
  use: { ...e2e.use, trace: 'off' },
  webServer:
    e2e.webServer && !Array.isArray(e2e.webServer)
      ? {
          ...e2e.webServer,
          cwd: fileURLToPath(new URL('../..', import.meta.url)),
          reuseExistingServer: false,
        }
      : e2e.webServer,
});

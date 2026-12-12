import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from '@playwright/test';
import { devPort } from '../../dev-port';

// Window audit (U1). WebKit, the engine of the macOS app; mocked host only. Output goes to
// perf/u1/out (or U1_OUT). The port follows the per-checkout rule of the e2e suite, offset by 500
// so both can run at once.
const port = devPort(500);
const out = process.env.U1_OUT ?? join(dirname(fileURLToPath(import.meta.url)), 'out');

export default defineConfig({
  testDir: '.',
  testMatch: '*.u1.ts',
  fullyParallel: true,
  workers: Number(process.env.U1_WORKERS ?? 3),
  retries: 0,
  outputDir: join(out, 'test-results'),
  timeout: 120_000,
  reporter: [['list']],
  expect: { timeout: 10_000 },
  use: {
    baseURL: `http://localhost:${port}`,
    browserName: (process.env.U1_BROWSER ?? 'webkit') as 'webkit' | 'chromium',
    colorScheme: 'dark',
    locale: 'en-US',
    timezoneId: 'Europe/Zurich',
    reducedMotion: 'reduce',
    serviceWorkers: 'block',
    deviceScaleFactor: 1,
    viewport: { width: 1280, height: 800 },
  },
  webServer: {
    command: `npx vite --port ${port} --strictPort --host localhost`,
    cwd: '../..',
    url: `http://localhost:${port}`,
    reuseExistingServer: true,
    timeout: 90_000,
  },
});

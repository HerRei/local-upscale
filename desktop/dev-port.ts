import { createHash } from 'node:crypto';

/**
 * Dev-server port shared by the Playwright configs. LOCALSR_E2E_PORT overrides it, CI uses a
 * fixed port, and otherwise each checkout gets its own port from its path, so two worktrees
 * running tests at once never reuse each other's server (reuseExistingServer). `offset` keeps
 * two suites of one checkout (e2e and the u1 audit) on different ports.
 */
export function devPort(offset = 0): number {
  const ownPort = 1500 + (createHash('sha1').update(process.cwd()).digest().readUInt16BE(0) % 400);
  return Number(process.env.LOCALSR_E2E_PORT ?? (process.env.CI ? 1430 : ownPort)) + offset;
}

// @vitest-environment jsdom

import { afterEach, describe, expect, it, vi } from 'vitest';

afterEach(() => {
  vi.unstubAllEnvs();
  vi.resetModules();
});

describe('devdiagGate', () => {
  it('is a no-op when VITE_LOCALSR_DEVDIAG is not 1', async () => {
    vi.stubEnv('VITE_LOCALSR_DEVDIAG', '');
    const gate = await import('./devdiagGate');
    expect(gate.isDevDiagEnabled()).toBe(false);
    gate.devdiagRecord('noop', 'test', { count: 1 });
    expect(await gate.devdiagSnapshot()).toBeNull();
    expect(await gate.devdiagReport()).toBeNull();
  });

  it('loads the devdiag module when VITE_LOCALSR_DEVDIAG is 1', async () => {
    vi.stubEnv('VITE_LOCALSR_DEVDIAG', '1');
    const gate = await import('./devdiagGate');
    expect(gate.isDevDiagEnabled()).toBe(true);
    gate.devdiagRecord('startup', 'gate-test', { ok: true });
    const snap = await gate.devdiagSnapshot();
    expect(snap).not.toBeNull();
    expect(snap?.events.some((event) => event.id === 'gate-test')).toBe(true);
    const rep = await gate.devdiagReport();
    expect(rep).not.toBeNull();
    expect(rep?.marker).toBe('__LOCALSR_DEVDIAG__');
  });
});

import type { DevDiagReport, DevDiagScalar, DevDiagSnapshot } from './devdiag/types';

type DevDiagModule = typeof import('./devdiag/index');

let modulePromise: Promise<DevDiagModule> | null = null;

function loadDevDiag(): Promise<DevDiagModule> | null {
  if (import.meta.env.VITE_LOCALSR_DEVDIAG === '1') {
    modulePromise ??= import('./devdiag/index');
    return modulePromise;
  }
  return null;
}

export function isDevDiagEnabled(): boolean {
  return import.meta.env.VITE_LOCALSR_DEVDIAG === '1';
}

export function devdiagRecord(
  kind: string,
  id: string,
  fields: Record<string, DevDiagScalar> = {},
): void {
  if (import.meta.env.VITE_LOCALSR_DEVDIAG === '1') {
    void loadDevDiag()?.then((mod) => {
      mod.record(kind, id, fields);
    });
  }
}

export async function devdiagSnapshot(): Promise<DevDiagSnapshot | null> {
  if (import.meta.env.VITE_LOCALSR_DEVDIAG === '1') {
    const mod = await loadDevDiag();
    return mod ? mod.snapshot() : null;
  }
  return null;
}

export async function devdiagReport(): Promise<DevDiagReport | null> {
  if (import.meta.env.VITE_LOCALSR_DEVDIAG === '1') {
    const mod = await loadDevDiag();
    return mod ? mod.report() : null;
  }
  return null;
}

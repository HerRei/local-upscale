import type { AppSnapshot, BuildEdition } from './types';

type Build = AppSnapshot['build'];

/**
 * Resolve the edition identifier from BuildInfo.
 * Falls back to `'windows-arm'` when legacy callers pass `{ arch: 'arm64', labs: true }`
 * without an explicit `edition` field.
 */
export function buildEdition(build: Build | null | undefined): BuildEdition | null {
  if (!build) return null;
  if (build.edition) return build.edition;
  if (build.labs && build.arch === 'arm64') return 'windows-arm';
  return null;
}

export function isIntelMacEdition(build: Build | null | undefined): boolean {
  return buildEdition(build) === 'macos-intel';
}

export function isWindowsArmLabsEdition(build: Build | null | undefined): boolean {
  return buildEdition(build) === 'windows-arm' && Boolean(build?.labs);
}

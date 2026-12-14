import { get, writable } from 'svelte/store';
import { systemPlatform } from './platform';

/** What every `Copy details` payload starts with: the app, the system and the engine in use. */
export interface ErrorContext {
  version: string;
  engine: string;
}

const EMPTY: ErrorContext = { version: '', engine: '' };

export const errorContext = writable<ErrorContext>({ ...EMPTY });

/** App.svelte fills this from the snapshot it already holds; unknown fields stay out of the payload. */
export function setErrorContext(next: Partial<ErrorContext>): void {
  errorContext.update((current) => ({ ...current, ...next }));
}

export function resetErrorContext(): void {
  errorContext.set({ ...EMPTY });
}

const PLATFORM_NAMES = { macos: 'macOS', windows: 'Windows', linux: 'Linux' } as const;

/** The app-wide lines for `Copy details`: version, platform, engine. */
export function errorContextLines(): string[] {
  const { version, engine } = get(errorContext);
  const lines: string[] = [];
  if (version) lines.push(`LocalSR ${version}`);
  if (typeof navigator !== 'undefined') {
    lines.push(`Platform: ${PLATFORM_NAMES[systemPlatform()]}`);
  }
  if (engine) lines.push(`Engine: ${engine}`);
  return lines;
}

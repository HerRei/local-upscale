import { get } from 'svelte/store';
import { beforeEach, describe, expect, it } from 'vitest';
import {
  errorContext,
  errorContextLines,
  resetErrorContext,
  setErrorContext,
} from './errorContext';

beforeEach(resetErrorContext);

describe('errorContext', () => {
  it('lists version, platform and engine lines once they are known', () => {
    setErrorContext({ version: '0.8.0-beta', engine: 'Apple GPU' });
    const lines = errorContextLines();
    expect(lines).toContain('LocalSR 0.8.0-beta');
    expect(lines.some((line) => /^Platform: (macOS|Windows|Linux)$/.test(line))).toBe(true);
    expect(lines).toContain('Engine: Apple GPU');
  });

  it('leaves out what is not known yet and merges updates', () => {
    expect(errorContextLines().some((line) => line.startsWith('LocalSR'))).toBe(false);
    expect(errorContextLines().some((line) => line.startsWith('Engine'))).toBe(false);
    setErrorContext({ version: '1' });
    setErrorContext({ engine: 'CPU' });
    expect(get(errorContext)).toMatchObject({ version: '1', engine: 'CPU' });
  });
});

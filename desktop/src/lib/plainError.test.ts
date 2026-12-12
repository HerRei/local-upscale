import { describe, expect, it } from 'vitest';
import { plainError } from './plainError';

const FALLBACK = 'LocalSR could not finish this.';

describe('plainError', () => {
  const table: Array<[string, unknown, string]> = [
    ['Error prefix', 'Error: Not enough free disk space', 'Not enough free disk space'],
    ['lowercase error prefix', 'error: disk full', 'disk full'],
    ['TypeError prefix', 'TypeError: x is undefined', 'x is undefined'],
    ['RuntimeError prefix', 'RuntimeError: CUDA out of memory', 'CUDA out of memory'],
    ['Uncaught prefix', 'Uncaught Error: boom', 'boom'],
    ['stacked prefixes', 'Error: network error: Error: refused', 'refused'],
    ['Error instance', new Error('Error: wrapped'), 'wrapped'],
    ['object with message', { message: 'OSError: no such file' }, 'no such file'],
    [
      'network failure',
      'network error: error sending request for url (https://x)',
      'Could not reach the download server. Check your internet connection and try again.',
    ],
    [
      'external ffmpeg encode',
      'Error: External FFmpeg failed during external_encode: [libx265 @ 0x55a] Cannot open encoder',
      'FFmpeg could not encode the video; try another codec or format.',
    ],
    [
      'raw ffmpeg stderr',
      '[avfilter @ 0x1234] Error initializing output stream\nConversion failed!',
      'Could not export the video with the chosen codec or format.',
    ],
    [
      'python traceback',
      'Traceback (most recent call last):\n  File "x.py", line 1\nValueError: bad input',
      'bad input',
    ],
    ['multi line', 'Error: first line\nsecond line', 'first line'],
    ['plain text stays', 'Out of GPU memory.', 'Out of GPU memory.'],
    ['word Error inside text stays', 'The Error: tab is open', 'The Error: tab is open'],
    ['empty string', '', FALLBACK],
    ['whitespace', '   ', FALLBACK],
    ['undefined', undefined, FALLBACK],
    ['prefix only', 'Error:', FALLBACK],
    ['object without message', {}, FALLBACK],
  ];
  it.each(table)('%s', (_name, raw, expected) => {
    expect(plainError(raw).message).toBe(expected);
  });

  it('never lets a code prefix through', () => {
    for (const [, raw] of table) {
      expect(plainError(raw).message).not.toMatch(/^(?:Uncaught\s+)?[\w.]*(?:Error|Exception):/i);
    }
  });

  it('keeps the raw text as the Copy details payload', () => {
    const raw = 'Error: External FFmpeg failed during external_encode: [libx265 @ 0x55a] boom';
    expect(plainError(raw).details).toBe(raw);
    expect(plainError(new Error('bad')).details).toContain('bad');
    expect(plainError('').details).toBe('');
  });

  it('takes a custom fallback', () => {
    expect(plainError('', 'The engine operation failed.').message).toBe(
      'The engine operation failed.',
    );
  });
});

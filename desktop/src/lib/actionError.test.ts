import { afterEach, describe, expect, it } from 'vitest';
import { buildErrorDetailsPayload, formatActionErrorLine, makeActionError } from './actionError';
import { resetErrorContext, setErrorContext } from './errorContext';

afterEach(() => {
  resetErrorContext();
});

describe('actionError', () => {
  it('strips code prefixes from raw errors while keeping raw details for Copy details', () => {
    const err = makeActionError('Could not add files', new Error('TypeError: unsupported file'));
    expect(err.title).toBe('Could not add files');
    expect(err.message).toBe('unsupported file');
    expect(err.message).not.toMatch(/Error:/i);
    expect(err.details).toBe('TypeError: unsupported file');
  });

  it('uses plain summary override while preserving raw technical details', () => {
    const err = makeActionError('Could not move to the Trash', 'Error: EACCES permission denied', {
      message: 'LocalSR could not move photo.png to the Trash.',
      context: 'File: /tmp/photo.png',
    });
    expect(err.message).toBe('LocalSR could not move photo.png to the Trash.');
    expect(err.details).toBe('Error: EACCES permission denied');
    expect(err.context).toBe('File: /tmp/photo.png');
  });

  it('falls back to UNKNOWN_FAILURE when raw error is empty', () => {
    const err = makeActionError('Could not save settings', '');
    expect(err.message).toBe('LocalSR could not finish this.');
    expect(err.details).toBe('');
  });

  it('formats single-line status text without duplicating a matching prefix', () => {
    expect(
      formatActionErrorLine({
        title: 'Could not start',
        message: 'No GPU available.',
      }),
    ).toBe('Could not start: No GPU available.');
    expect(
      formatActionErrorLine({
        title: 'Could not start',
        message: 'Could not start because the queue is paused.',
      }),
    ).toBe('Could not start because the queue is paused.');
  });

  it('builds a Copy details payload with app context, site context, and raw error', () => {
    setErrorContext({ version: '0.8.0', engine: 'MPS' });
    const payload = buildErrorDetailsPayload({
      details: 'Error: CUDA out of memory',
      context: 'Model: HAT-S\nFile type: photo',
    });
    expect(payload).toContain('LocalSR 0.8.0');
    expect(payload).toContain('Engine: MPS');
    expect(payload).toContain('Model: HAT-S');
    expect(payload).toContain('File type: photo');
    expect(payload).toContain('Error: CUDA out of memory');
  });

  it('returns an empty payload when there are neither raw details nor site context', () => {
    setErrorContext({ version: '0.8.0', engine: 'MPS' });
    expect(buildErrorDetailsPayload({ details: '', context: '' })).toBe('');
  });
});

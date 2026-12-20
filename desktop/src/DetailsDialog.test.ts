// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import DetailsDialog from './DetailsDialog.svelte';
import { resetLocaleForTests, setLocalePreference } from './lib/i18n';
import { resetErrorContext, setErrorContext } from './lib/errorContext';

const writeText = vi.fn<(_text: string) => Promise<void>>();

beforeEach(() => {
  writeText.mockReset().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText },
  });
  setErrorContext({ version: '0.8.0', engine: 'MPS' });
});

afterEach(() => {
  cleanup();
  resetErrorContext();
  resetLocaleForTests();
  vi.useRealTimers();
});

describe('DetailsDialog', () => {
  it('renders plain summary without raw Error: prefix, folded details, Copy details, and Close', () => {
    const onClose = vi.fn();
    render(DetailsDialog, {
      props: {
        title: 'Could not start',
        raw: 'Error: CUDA out of memory',
        context: 'Model: HAT-S\nFile type: photo',
        onClose,
      },
    });

    const dialog = screen.getByRole('dialog', { name: 'Could not start' });
    expect(dialog.querySelector('.modal-message')?.textContent).toBe('CUDA out of memory');
    expect(dialog.querySelector('.modal-message')?.textContent).not.toContain('Error:');

    // Not an OK-only modal: uses Close and quiet Copy details.
    expect(screen.queryByRole('button', { name: 'OK' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Close' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Copy details' })).toBeTruthy();

    // Raw payload lives only inside a folded <details> block.
    const details = dialog.querySelector('details.modal-raw-details') as HTMLDetailsElement;
    expect(details).toBeTruthy();
    expect(details.open).toBe(false);
    const pre = details.querySelector('pre')?.textContent ?? '';
    expect(pre).toContain('LocalSR 0.8.0');
    expect(pre).toContain('Engine: MPS');
    expect(pre).toContain('Model: HAT-S');
    expect(pre).toContain('File type: photo');
    expect(pre).toContain('Error: CUDA out of memory');
  });

  it('copies the full technical payload and shows Copied for 2 seconds', async () => {
    vi.useFakeTimers();
    render(DetailsDialog, {
      props: {
        title: 'Could not save settings',
        raw: 'I/O error: disk full',
        onClose: vi.fn(),
      },
    });

    const copyBtn = screen.getByRole('button', { name: 'Copy details' });
    await fireEvent.click(copyBtn);
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    expect(writeText.mock.calls[0][0]).toContain('LocalSR 0.8.0');
    expect(writeText.mock.calls[0][0]).toContain('I/O error: disk full');
    expect(copyBtn.textContent).toBe('Copied');

    vi.advanceTimersByTime(1999);
    await waitFor(() => expect(copyBtn.textContent).toBe('Copied'));

    vi.advanceTimersByTime(1);
    await waitFor(() => expect(copyBtn.textContent).toBe('Copy details'));
  });

  it('closes on Close button and Escape, and never closes on a scrim click', async () => {
    const onClose = vi.fn();
    render(DetailsDialog, {
      props: {
        title: 'Could not add files',
        raw: 'Permission denied',
        onClose,
      },
    });

    // Scrim click must not dismiss error/details dialogs (U27).
    const backdrop = document.querySelector('.modal-backdrop') as HTMLElement;
    await fireEvent.pointerDown(backdrop);
    await fireEvent.click(backdrop);
    expect(onClose).not.toHaveBeenCalled();

    // Escape closes.
    await fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);

    // Close button closes.
    await fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('omits Copy details and folded block when there is no technical payload', () => {
    render(DetailsDialog, {
      props: {
        title: 'Could not finish',
        message: 'LocalSR could not finish this.',
        raw: '',
        onClose: vi.fn(),
      },
    });
    expect(screen.queryByRole('button', { name: 'Copy details' })).toBeNull();
    expect(document.querySelector('details.modal-raw-details')).toBeNull();
  });
});

it('localizes a backend failure in German while copying the original diagnostic text', async () => {
  setLocalePreference('de');
  const raw = 'The model folder is unavailable.';
  render(DetailsDialog, { title: 'Download fehlgeschlagen', raw, onClose: vi.fn() });
  expect(screen.getByRole('dialog').querySelector('.modal-message')?.textContent).toBe(
    'Der Modellordner ist nicht verfügbar.',
  );
  expect(screen.getByRole('dialog').querySelector('pre')?.textContent).toContain(
    'Der Modellordner ist nicht verfügbar.',
  );
  await fireEvent.click(screen.getByRole('button', { name: 'Details kopieren' }));
  expect(writeText.mock.calls[0][0]).toContain(raw);
});

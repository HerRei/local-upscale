// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import EmptyState from './EmptyState.svelte';
import WhatsNewDialog from './WhatsNewDialog.svelte';
import { resetLocaleForTests, setLocalePreference } from './lib/i18n';
import { buildNativeStrings } from './lib/i18n/nativeStrings';

afterEach(() => {
  cleanup();
  resetLocaleForTests();
  vi.restoreAllMocks();
});

describe('EmptyState secondaryQuietAction', () => {
  it('renders both quiet actions inside a wrapping row and invokes both callbacks', async () => {
    const user = userEvent.setup();
    const onPrimaryQuiet = vi.fn();
    const onSecondaryQuiet = vi.fn();

    const { container } = render(EmptyState, {
      title: 'Drop photos or videos here',
      quietAction: { label: 'Start from a workflow…', onClick: onPrimaryQuiet },
      secondaryQuietAction: { label: "What's new in 0.8.0", onClick: onSecondaryQuiet },
    });

    const row = container.querySelector('.empty-state-quiet-actions');
    expect(row).toBeTruthy();
    expect(row?.querySelectorAll('button')).toHaveLength(2);

    await user.click(screen.getByRole('button', { name: 'Start from a workflow…' }));
    await user.click(screen.getByRole('button', { name: "What's new in 0.8.0" }));
    expect(onPrimaryQuiet).toHaveBeenCalledTimes(1);
    expect(onSecondaryQuiet).toHaveBeenCalledTimes(1);
  });

  it('preserves single-action markup when secondaryQuietAction is omitted', async () => {
    const user = userEvent.setup();
    const onQuiet = vi.fn();

    const { container } = render(EmptyState, {
      title: 'Empty',
      quietAction: { label: 'Only quiet action', onClick: onQuiet },
    });

    expect(container.querySelector('.empty-state-quiet-actions')).toBeNull();
    const button = screen.getByRole('button', { name: 'Only quiet action' });
    expect(button.parentElement?.classList.contains('empty-state')).toBe(true);
    await user.click(button);
    expect(onQuiet).toHaveBeenCalledTimes(1);
  });
});

describe('WhatsNewDialog', () => {
  it('has the accessible name, seven description pairs, and focuses Close initially', () => {
    const onClose = vi.fn();
    const { container } = render(WhatsNewDialog, {
      onOpenNotes: vi.fn(),
      onClose,
    });

    const dialog = screen.getByRole('dialog', { name: "What's new in 0.8.0" });
    expect(dialog.getAttribute('aria-describedby')).toBeNull();

    const terms = Array.from(container.querySelectorAll('.whats-new-row dt')).map((el) =>
      el.textContent?.trim(),
    );
    const definitions = Array.from(container.querySelectorAll('.whats-new-row dd')).map((el) =>
      el.textContent?.trim(),
    );
    expect(terms).toEqual([
      'Faster processing',
      'New models',
      'Preview',
      'Queue',
      'Video audio',
      'Benchmark v4',
      'Interface',
    ]);
    expect(definitions).toHaveLength(7);
    expect(definitions[1]).toContain('Settings › Labs');
    expect(definitions[1]).toContain('Expand');

    const closeBtn = screen.getByRole('button', { name: 'Close' });
    expect(document.activeElement).toBe(closeBtn);
  });

  it('switches the Models row copy when Labs is unavailable and adds largeText at 150%', () => {
    const { container } = render(WhatsNewDialog, {
      interfaceScale: 150,
      labsAvailable: false,
      onOpenNotes: vi.fn(),
      onClose: vi.fn(),
    });

    expect(container.querySelector('.whats-new-list')?.classList.contains('largeText')).toBe(true);
    const definitions = Array.from(container.querySelectorAll('.whats-new-row dd')).map((el) =>
      el.textContent?.trim(),
    );
    expect(definitions[1]).toBe(
      'Best, Stabilise, Text and Video are now standard features outside Labs.',
    );
    expect(definitions[1]).not.toContain('Settings › Labs');
  });

  it('supports forward and reverse Tab traversal including the optional Copy link', async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue(undefined);

    render(WhatsNewDialog, {
      onOpenNotes: vi.fn(async () => {
        throw {
          code: 'no_handler',
          path_or_url: 'https://localsr.com/release-notes/#release-v0.8.0-beta',
        };
      }),
      onClose: vi.fn(),
    });

    const closeBtn = screen.getByRole('button', { name: 'Close' });
    const body = screen.getByRole('region', { name: "What's new in 0.8.0" });
    const notesBtn = screen.getByRole('button', { name: 'Full release notes' });

    expect(document.activeElement).toBe(closeBtn);
    await user.tab();
    expect(document.activeElement).toBe(body);
    await user.tab();
    expect(document.activeElement).toBe(notesBtn);
    await user.tab();
    expect(document.activeElement).toBe(closeBtn);

    await user.tab({ shift: true });
    expect(document.activeElement).toBe(notesBtn);
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(body);
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(closeBtn);

    await user.click(notesBtn);
    const copyBtn = await screen.findByRole('button', { name: 'Copy link' });
    expect(screen.getByRole('status').textContent).toContain(
      'No web browser is set up on this system.',
    );

    closeBtn.focus();
    await user.tab();
    expect(document.activeElement).toBe(body);
    await user.tab();
    expect(document.activeElement).toBe(copyBtn);
    await user.tab();
    expect(document.activeElement).toBe(notesBtn);
    await user.tab();
    expect(document.activeElement).toBe(closeBtn);

    await user.click(copyBtn);
    expect(writeText).toHaveBeenCalledWith(
      'https://localsr.com/release-notes/#release-v0.8.0-beta',
    );
  });

  it('dismisses on Escape, Close, and genuine scrim click, but not on drag from dialog to scrim', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();

    const { container } = render(WhatsNewDialog, {
      onOpenNotes: vi.fn(),
      onClose,
    });

    const backdrop = container.querySelector('.modal-backdrop') as HTMLElement;
    const dialog = screen.getByRole('dialog');

    // Dragging from inside the dialog onto the scrim must not dismiss.
    fireEvent.pointerDown(dialog);
    fireEvent.click(backdrop);
    expect(onClose).toHaveBeenCalledTimes(0);

    // Genuine press and click on scrim dismisses.
    fireEvent.pointerDown(backdrop);
    fireEvent.click(backdrop);
    expect(onClose).toHaveBeenCalledTimes(1);

    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(2);

    await user.click(screen.getByRole('button', { name: 'Close' }));
    expect(onClose).toHaveBeenCalledTimes(3);
  });

  it('ignores repeated footer clicks while opening is in flight and leaves dialog open', async () => {
    const user = userEvent.setup();
    let resolveOpen!: () => void;
    const onOpenNotes = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolveOpen = resolve;
        }),
    );
    const onClose = vi.fn();

    render(WhatsNewDialog, { onOpenNotes, onClose });
    const notesBtn = screen.getByRole('button', { name: 'Full release notes' });

    await user.click(notesBtn);
    expect(notesBtn.getAttribute('aria-busy')).toBe('true');
    await user.click(notesBtn);
    expect(onOpenNotes).toHaveBeenCalledTimes(1);

    resolveOpen();
    await vi.waitFor(() => {
      expect(notesBtn.getAttribute('aria-busy')).toBe('false');
    });
    expect(onClose).not.toHaveBeenCalled();

    // After completion, another click can invoke again.
    await user.click(notesBtn);
    expect(onOpenNotes).toHaveBeenCalledTimes(2);
    resolveOpen();
  });

  it('renders localized German and Simplified Chinese copy', () => {
    setLocalePreference('de');
    const first = render(WhatsNewDialog, { onOpenNotes: vi.fn(), onClose: vi.fn() });
    expect(screen.getByRole('dialog', { name: 'Neu in 0.8.0' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Vollständige Versionshinweise' })).toBeTruthy();
    first.unmount();

    setLocalePreference('zh-CN');
    render(WhatsNewDialog, { onOpenNotes: vi.fn(), onClose: vi.fn() });
    expect(screen.getByRole('dialog', { name: '0.8.0 新功能' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '完整发行说明' })).toBeTruthy();

    expect(buildNativeStrings('en')['whatsNew.title']).toBe("What's new in 0.8.0");
    expect(buildNativeStrings('de')['whatsNew.title']).toBe('Neu in 0.8.0');
    expect(buildNativeStrings('zh-CN')['whatsNew.title']).toBe('0.8.0 新功能');
  });
});

// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import AboutDialog from './AboutDialog.svelte';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('AboutDialog', () => {
  it('shows the version, the licence line and the portable line', async () => {
    const opener = document.createElement('button');
    opener.textContent = 'Trigger';
    document.body.appendChild(opener);
    opener.focus();

    const onClose = vi.fn();
    const onOpenLicences = vi.fn(async () => undefined);
    const onOpenSource = vi.fn(async () => undefined);
    const user = userEvent.setup();

    const { unmount } = render(AboutDialog, {
      about: {
        version: '0.8.0-beta',
        licence_line:
          'LocalSR is free software under the GNU AGPL v3 with the additional terms in LICENSE-EXCEPTIONS, and comes with no warranty.',
        portable_line: 'Portable copy. Its data is in the folder LocalSR-Data beside the app.',
      },
      onClose,
      onOpenLicences,
      onOpenSource,
    });

    const dialog = screen.getByRole('dialog', { name: 'About LocalSR' });
    expect(dialog.textContent).toContain('LocalSR 0.8.0-beta');
    expect(dialog.textContent).toContain('Free, offline upscaling and restoring.');
    expect(dialog.textContent).toContain('GNU AGPL v3');
    expect(dialog.textContent).toContain('Portable copy. Its data is in the folder LocalSR-Data');

    const closeBtn = screen.getByRole('button', { name: 'Close' });
    expect(document.activeElement).toBe(closeBtn);

    await user.click(screen.getByRole('button', { name: 'Licences of models and libraries' }));
    expect(onOpenLicences).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Source code' }));
    expect(onOpenSource).toHaveBeenCalledTimes(1);

    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);

    unmount();
    expect(document.activeElement).toBe(opener);
    opener.remove();
  });

  it('shows Windows on ARM with the Labs pill on an ARM Labs build and offers Copy link when no browser is set up', async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue(undefined);

    render(AboutDialog, {
      about: {
        version: '0.8.0-beta',
        licence_line: 'Licensed under the GNU AGPL v3.',
      },
      build: { arch: 'arm64', labs: true, emulated: false },
      onClose: vi.fn(),
      onOpenLicences: vi.fn(async () => {
        throw {
          code: 'no_handler',
          path_or_url: 'https://github.com/HerRei/local-upscale/blob/main/THIRD_PARTY_NOTICES.md',
        };
      }),
      onOpenSource: vi.fn(async () => undefined),
    });

    expect(screen.getByText(/0\.8\.0-beta · Windows on ARM/)).toBeTruthy();
    const pill = screen.getByText('Labs');
    expect(pill.getAttribute('title')).toBe('A trial build. Tested on few devices so far.');

    await user.click(screen.getByRole('button', { name: 'Licences of models and libraries' }));
    const status = await screen.findByRole('status');
    expect(status.textContent).toContain('No web browser is set up on this system.');
    await user.click(screen.getByRole('button', { name: 'Copy link' }));
    expect(writeText).toHaveBeenCalledWith(
      'https://github.com/HerRei/local-upscale/blob/main/THIRD_PARTY_NOTICES.md',
    );
    expect(screen.getByRole('button', { name: 'Copied' })).toBeTruthy();
  });

  it('shows Intel Mac with the Labs pill and edition tooltip on the Intel Mac Labs build', () => {
    render(AboutDialog, {
      about: {
        version: '0.8.0-beta',
        licence_line: 'Licensed under the GNU AGPL v3.',
      },
      build: { arch: 'x64', labs: true, emulated: false, edition: 'macos-intel' },
      onClose: vi.fn(),
      onOpenLicences: vi.fn(async () => undefined),
      onOpenSource: vi.fn(async () => undefined),
    });

    expect(screen.getByText(/0\.8\.0-beta · Intel Mac/)).toBeTruthy();
    const pill = screen.getByText('Labs');
    expect(pill.getAttribute('title')).toBe(
      'A trial build. It gets fewer features and may get updates later than the main editions.',
    );
  });
});

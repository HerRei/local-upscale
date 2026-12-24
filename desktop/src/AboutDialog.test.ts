// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import AboutDialog from './AboutDialog.svelte';
import { resetLocaleForTests, setLocalePreference, translate } from './lib/i18n';

afterEach(() => {
  cleanup();
  resetLocaleForTests();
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

  it('shows the host`s standard licence and portable lines in the UI language (D2-11)', () => {
    setLocalePreference('de');
    render(AboutDialog, {
      about: {
        version: '0.8.0',
        licence_line: translate('about.defaultLicenceLine', undefined, 'en'),
        portable_line: translate('native.about.portableLine', undefined, 'en'),
      },
      onClose: vi.fn(),
      onOpenLicences: vi.fn(),
      onOpenSource: vi.fn(),
    });
    const dialog = screen.getByRole('dialog');
    expect(dialog.textContent).toContain(translate('about.defaultLicenceLine', undefined, 'de'));
    expect(dialog.textContent).toContain(translate('native.about.portableLine', undefined, 'de'));
    expect(dialog.textContent).not.toContain('This software uses libraries');
  });

  it('matches the host`s English lines, so they are recognised and translated', () => {
    const rust = (file: string) => readFileSync(join(process.cwd(), 'src-tauri/src', file), 'utf8');
    const licence = /ABOUT_LICENCE_LINE: &str =\s*"([\s\S]*?)";/.exec(rust('native_menu.rs'))![1];
    expect(licence.replace(/\\\n\s*/g, '')).toBe(
      translate('about.defaultLicenceLine', undefined, 'en'),
    );
    const folder = /DATA_FOLDER: &str = "([^"]+)"/.exec(rust('portable_copy.rs'))![1];
    const portable = /fn about_line\(\) -> String \{\s*format!\("([^"]+)"\)/.exec(
      rust('portable_copy.rs'),
    )![1];
    expect(portable.replace('{DATA_FOLDER}', folder)).toBe(
      translate('native.about.portableLine', undefined, 'en'),
    );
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

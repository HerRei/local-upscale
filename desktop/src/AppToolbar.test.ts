// @vitest-environment jsdom

import { cleanup, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import AppToolbar from './AppToolbar.svelte';
import { demoSnapshot } from './lib/demo';

afterEach(cleanup);

describe('AppToolbar', () => {
  it('renders the workspace tabs with media count and updates active state on click', async () => {
    const user = userEvent.setup();
    const snapshot = demoSnapshot();
    const openSettings = vi.fn();
    const { container } = render(AppToolbar, {
      props: {
        snapshot,
        page: 'preview',
        compactLayout: false,
        openSettings,
      },
    });

    const header = container.querySelector('header.toolbar');
    expect(header).not.toBeNull();
    expect(header?.hasAttribute('data-tauri-drag-region')).toBe(true);

    const mediaBtn = screen.getByRole('button', { name: /Media/ });
    const viewerBtn = screen.getByRole('button', { name: 'Viewer' });
    const enhanceBtn = screen.getByRole('button', { name: 'Enhance' });

    expect(mediaBtn.textContent).toBe(`Media ${snapshot.media.length}`);
    expect(viewerBtn.classList.contains('active')).toBe(true);
    expect(mediaBtn.classList.contains('active')).toBe(false);
    expect(screen.queryByRole('button', { name: 'Settings' })).toBeNull();

    await user.click(mediaBtn);
    expect(mediaBtn.classList.contains('active')).toBe(true);
    expect(viewerBtn.classList.contains('active')).toBe(false);

    await user.click(enhanceBtn);
    expect(enhanceBtn.classList.contains('active')).toBe(true);
    expect(mediaBtn.classList.contains('active')).toBe(false);
  });

  it('shows the Settings button only in compact layout and opens general settings', async () => {
    const user = userEvent.setup();
    const openSettings = vi.fn();
    render(AppToolbar, {
      props: {
        snapshot: demoSnapshot(),
        page: 'preview',
        compactLayout: true,
        openSettings,
      },
    });

    const settingsBtn = screen.getByRole('button', { name: 'Settings' });
    expect(settingsBtn.classList.contains('toolbar-settings-btn')).toBe(true);
    expect(settingsBtn.classList.contains('icon-button')).toBe(true);
    await user.click(settingsBtn);
    expect(openSettings).toHaveBeenCalledTimes(1);
    expect(openSettings).toHaveBeenCalledWith('general');
  });

  it('uses roving tabindex and Arrow/Home/End keys across workspace tabs', async () => {
    const user = userEvent.setup();
    render(AppToolbar, {
      props: {
        snapshot: demoSnapshot(),
        page: 'preview',
        compactLayout: true,
        openSettings: vi.fn(),
      },
    });

    const mediaBtn = screen.getByRole('button', { name: /Media/ });
    const viewerBtn = screen.getByRole('button', { name: 'Viewer' });
    const enhanceBtn = screen.getByRole('button', { name: 'Enhance' });

    expect(mediaBtn.tabIndex).toBe(-1);
    expect(viewerBtn.tabIndex).toBe(0);
    expect(enhanceBtn.tabIndex).toBe(-1);
    expect(viewerBtn.getAttribute('aria-current')).toBe('page');
    expect(mediaBtn.getAttribute('aria-current')).toBeNull();
    expect(enhanceBtn.getAttribute('aria-current')).toBeNull();

    viewerBtn.focus();
    await user.keyboard('{ArrowRight}');
    expect(document.activeElement).toBe(enhanceBtn);
    expect(enhanceBtn.tabIndex).toBe(0);
    expect(viewerBtn.tabIndex).toBe(-1);
    expect(enhanceBtn.getAttribute('aria-current')).toBe('page');

    await user.keyboard('{ArrowRight}');
    expect(document.activeElement).toBe(mediaBtn);
    expect(mediaBtn.tabIndex).toBe(0);
    expect(mediaBtn.getAttribute('aria-current')).toBe('page');

    await user.keyboard('{End}');
    expect(document.activeElement).toBe(enhanceBtn);
    expect(enhanceBtn.tabIndex).toBe(0);

    await user.keyboard('{Home}');
    expect(document.activeElement).toBe(mediaBtn);
    expect(mediaBtn.tabIndex).toBe(0);

    await user.keyboard('{ArrowLeft}');
    expect(document.activeElement).toBe(enhanceBtn);
    expect(enhanceBtn.tabIndex).toBe(0);
  });
});

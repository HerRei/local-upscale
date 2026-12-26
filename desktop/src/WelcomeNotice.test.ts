// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import WelcomeNotice from './WelcomeNotice.svelte';
import { emptyUpdateStatus, updateState } from './lib/updates';

const api = vi.hoisted(() => ({
  isTauri: vi.fn(() => true),
  openUserGuide: vi.fn(async () => {}),
}));
vi.mock('./lib/api', () => api);

const storage = new Map<string, string>();

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  storage.clear();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
  });
  updateState.set({ ...emptyUpdateStatus, configured: true });
});

it('welcomes a first launch, discloses the update count and opens the guide', async () => {
  const user = userEvent.setup();
  render(WelcomeNotice, { anonymousUpdateCount: true });

  expect(screen.getByRole('region', { name: 'Welcome to LocalSR' })).toBeTruthy();
  expect(screen.getByText(/sends an anonymous count/)).toBeTruthy();
  await user.click(screen.getByRole('button', { name: 'User guide' }));
  expect(api.openUserGuide).toHaveBeenCalledTimes(1);
});

it('keeps the welcome short: privacy and downloads, no tour of the window', () => {
  render(WelcomeNotice, { anonymousUpdateCount: true });
  expect(
    screen.getByText(
      'Photos and videos stay on this computer. Models download once, when a task first needs them.',
    ),
  ).toBeTruthy();
  expect(screen.queryByText(/Drop photos or videos in the middle/)).toBeNull();
});

it('says where the launch check and the count can be turned off without a button for it', () => {
  render(WelcomeNotice, { anonymousUpdateCount: true, checkAtLaunch: true });
  expect(
    screen.getByText(/You can turn either off in Settings → Privacy & updates\./),
  ).toBeTruthy();
  expect(screen.queryByText(/off in the .* menu/)).toBeNull();
  expect(screen.queryByRole('button', { name: /turn off/i })).toBeNull();
});

it('says the count is off when it is', () => {
  render(WelcomeNotice, { anonymousUpdateCount: false, checkAtLaunch: true });
  expect(
    screen.getByText(
      'At launch LocalSR checks for updates; the anonymous update-check count is off.',
    ),
  ).toBeTruthy();
});

it('says when LocalSR does not check at launch', () => {
  render(WelcomeNotice, { anonymousUpdateCount: true, checkAtLaunch: false });
  expect(screen.getByText(/does not check for updates at launch/)).toBeTruthy();
  expect(screen.queryByText(/sends an anonymous count/)).toBeNull();
});

it('stays closed after Got it', async () => {
  const user = userEvent.setup();
  render(WelcomeNotice, { anonymousUpdateCount: true });
  await user.click(screen.getByRole('button', { name: 'Got it' }));
  expect(screen.queryByRole('region', { name: 'Welcome to LocalSR' })).toBeNull();
  cleanup();

  render(WelcomeNotice, { anonymousUpdateCount: true });
  expect(screen.queryByRole('region', { name: 'Welcome to LocalSR' })).toBeNull();
});

it('does not mention the count where no update feed is configured', () => {
  updateState.set({ ...emptyUpdateStatus, configured: true, managed_by_store: true });
  render(WelcomeNotice, { anonymousUpdateCount: true });
  expect(screen.queryByText(/anonymous count/)).toBeNull();
});

it('no welcome while setup is pending or just finished', async () => {
  const view = render(WelcomeNotice, {
    anonymousUpdateCount: false,
    checkAtLaunch: true,
    setupPending: true,
  });
  expect(screen.queryByRole('region', { name: 'Welcome to LocalSR' })).toBeNull();

  await view.rerender({
    anonymousUpdateCount: false,
    checkAtLaunch: true,
    setupPending: false,
    setupFinishedInSession: true,
  });
  expect(screen.queryByRole('region', { name: 'Welcome to LocalSR' })).toBeNull();
  view.unmount();

  render(WelcomeNotice, {
    anonymousUpdateCount: false,
    checkAtLaunch: true,
    setupPending: false,
    setupFinishedInSession: true,
  });
  expect(screen.queryByRole('region', { name: 'Welcome to LocalSR' })).toBeNull();
});

it('persists welcome seen during first-run setup so launch #2 shows no duplicate welcome card (C3-05)', async () => {
  const view = render(WelcomeNotice, {
    anonymousUpdateCount: false,
    checkAtLaunch: true,
    setupPending: true,
  });
  expect(screen.queryByRole('region', { name: 'Welcome to LocalSR' })).toBeNull();

  await view.rerender({
    anonymousUpdateCount: false,
    checkAtLaunch: true,
    setupPending: false,
    setupFinishedInSession: true,
  });
  expect(screen.queryByRole('region', { name: 'Welcome to LocalSR' })).toBeNull();
  view.unmount();

  render(WelcomeNotice, {
    anonymousUpdateCount: false,
    checkAtLaunch: true,
    setupPending: false,
    setupFinishedInSession: false,
  });
  expect(screen.queryByRole('region', { name: 'Welcome to LocalSR' })).toBeNull();
});

// @vitest-environment jsdom

import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { expect, it, vi } from 'vitest';
import { translate } from './i18n';
import { sectionActionFor } from './statusBar';
import type { SectionPhase } from './videoSection';
import App from '../App.svelte';
import appSource from '../App.svelte?raw';
import * as api from './api';
import { demoSnapshot } from './demo';

it('keeps the preview-menu window listener in App and binds the status bar to it', () => {
  const windowListener = appSource.match(/<svelte:window\b[^>]*>/)?.[0];
  const statusBar = appSource.match(/<StatusBar\b[^>]*>/)?.[0];

  expect(windowListener).toContain('on:keydown={previewMenuKeyDown}');
  expect(windowListener).toContain('on:pointerdown={previewMenuPointerDown}');
  expect(statusBar).toBeDefined();
  expect(appSource.indexOf(windowListener!)).toBeLessThan(appSource.indexOf(statusBar!));
  expect(statusBar).toContain('view={statusBarView}');
  expect(statusBar).toContain('actions={statusBarActions}');
  expect(statusBar).toMatch(/bind:anchor=\{previewMenuAnchor\}/);
  expect(statusBar).toMatch(/bind:button=\{previewMenuBtn\}/);
  expect(statusBar).toMatch(/bind:previewMenuOpen\b/);
});

it('consumes Escape while the preview menu is open and returns focus to its button', async () => {
  const snapshot = structuredClone(demoSnapshot());
  snapshot.media = [
    {
      id: 'clip',
      path: '/input/clip.mp4',
      name: 'clip.mp4',
      kind: 'video',
      width: 640,
      height: 480,
      frame_count: 240,
      fps: 24,
      duration_seconds: 10,
      preview_data_url: 'data:image/png;base64,iVBORw0KGgo=',
      probe_status: 'ready',
      error: '',
      selected: true,
    },
  ];
  Object.assign(snapshot.settings, {
    task: 'video',
    quality: 'quick',
    deflicker: true,
    selected_model_id: 'span_photo_x4',
    output_scale: 2,
    check_updates_at_launch: false,
  });
  snapshot.runtime.worker = 'ready';
  snapshot.engine = {
    protocol_version: 1,
    minimum_protocol_version: 1,
    engine_id: 'localsr.test',
    engine_version: '0.0.11-alpha',
    features: ['image', 'video_frame', 'patch_preview'],
    model_formats: ['.safetensors'],
    video_engines: ['spandrel_image'],
  };
  vi.spyOn(api, 'bootstrap').mockResolvedValue(snapshot);

  render(App);
  const trigger = await screen.findByRole('button', { name: 'Preview', expanded: false });
  await fireEvent.click(trigger);
  const menu = screen.getByRole('menu', { name: 'Preview options' });
  const item = within(menu).getByRole('menuitem', { name: /Square on this frame/ });
  await fireEvent.pointerDown(item);
  expect(screen.getByRole('menu', { name: 'Preview options' })).toBe(menu);

  item.focus();
  const escape = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
  await fireEvent(item, escape);
  expect(escape.defaultPrevented).toBe(true);
  expect(screen.queryByRole('menu', { name: 'Preview options' })).toBeNull();
  expect(document.activeElement).toBe(trigger);
});

it.each<{ phase: SectionPhase; label: string; action: 'start' | 'stop' | 'close' | null }>([
  { phase: { kind: 'ready', seconds: 110 }, label: 'Preview · about 1:50', action: 'start' },
  { phase: { kind: 'ready', seconds: null }, label: 'Preview', action: 'start' },
  {
    phase: { kind: 'ready', seconds: 110, download: '1.3 GB' },
    label: 'Download 1.3 GB, then preview',
    action: 'start',
  },
  {
    phase: { kind: 'running', frame: 10, frames: 120, seconds: 10 },
    label: 'Stop',
    action: 'stop',
  },
  {
    phase: { kind: 'done', stale: true, seconds: 110 },
    label: 'Preview again · about 1:50',
    action: 'start',
  },
  {
    phase: { kind: 'done', stale: true, seconds: null },
    label: 'Preview again',
    action: 'start',
  },
  {
    phase: { kind: 'done', stale: false, seconds: 110 },
    label: 'Close preview',
    action: 'close',
  },
  { phase: { kind: 'failed', error: 'Out of memory' }, label: 'Try again', action: 'start' },
  { phase: { kind: 'empty', reason: 'Nothing to run' }, label: 'Preview', action: null },
])('offers $label for a section in phase $phase.kind', ({ phase, label, action }) => {
  expect(sectionActionFor(phase, translate)).toEqual({ label, action });
});

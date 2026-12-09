// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  previewOutputName: vi.fn(),
}));

vi.mock('./lib/api', () => api);

import NameField from './NameField.svelte';
import { demoSnapshot } from './lib/demo';
import type { UiSettings } from './lib/types';

function renderField(
  overrides: Partial<UiSettings> = {},
  options: { mediaId?: string | null; disabled?: boolean } = {},
) {
  const settings: UiSettings = { ...demoSnapshot().settings, ...overrides };
  const updateSettings = vi.fn();
  const result = render(NameField, {
    settings,
    updateSettings,
    mediaId: options.mediaId ?? 'photo-1',
    disabled: options.disabled ?? false,
  });
  return { ...result, updateSettings };
}

beforeEach(() => {
  api.previewOutputName.mockReset();
  api.previewOutputName.mockImplementation(async (pattern: string) => {
    if (!pattern) return { name: 'Cliffs_upscaled_4x.png' };
    if (pattern.includes('/')) throw new Error("A file name can't contain /");
    return {
      name: `${pattern
        .replace('{name}', 'Cliffs')
        .replace('{task}', 'upscaled')
        .replace('{scale}', '4x')
        .replace('{model}', 'localsr-quick-x4-v1')
        .replace('{date}', '2026-12-08')}.png`,
    };
  });
});

afterEach(() => {
  vi.useRealTimers();
  cleanup();
});

describe('NameField', () => {
  it('shows what previewOutputName returned when closed and displays Custom only with a pattern', async () => {
    renderField({ output_name_pattern: '' });
    await waitFor(() => {
      expect(
        screen.getByRole('button', { name: 'Name: Cliffs_upscaled_4x.png. Change' }),
      ).toBeTruthy();
    });
    expect(document.querySelector('.name-mode')).toBeNull();

    cleanup();
    renderField({ output_name_pattern: '{name}_{date}' });
    await waitFor(() => {
      expect(
        screen.getByRole('button', { name: 'Name: Cliffs_2026-12-08.png. Change' }),
      ).toBeTruthy();
    });
    expect(document.querySelector('.name-mode')?.textContent).toBe('Custom');
  });

  it('opens from Automatic with {name}_{task}_{scale} and saves nothing until the text changes', async () => {
    const { updateSettings } = renderField({ output_name_pattern: '' });
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Name: Cliffs_upscaled_4x\.png/ })).toBeTruthy();
    });

    await fireEvent.click(screen.getByRole('button', { name: /Name: Cliffs_upscaled_4x\.png/ }));
    const input = screen.getByLabelText('Name pattern') as HTMLInputElement;
    expect(input.value).toBe('{name}_{task}_{scale}');
    expect(document.activeElement).toBe(input);
    await waitFor(() => {
      expect(document.querySelector('.name-example > span')?.textContent).toBe(
        'Cliffs_upscaled_4x.png',
      );
    });
    expect(updateSettings).not.toHaveBeenCalled();

    await fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    expect(updateSettings).not.toHaveBeenCalled();
    expect(screen.queryByLabelText('Name pattern')).toBeNull();
  });

  it('saves only 300 ms after the last keystroke when accepted by the host', async () => {
    vi.useFakeTimers();
    const { updateSettings } = renderField({ output_name_pattern: '' });
    await tick();
    await Promise.resolve();

    await fireEvent.click(screen.getByRole('button', { name: /Name:/ }));
    const input = screen.getByLabelText('Name pattern') as HTMLInputElement;

    await fireEvent.input(input, { target: { value: '{name}_{date}' } });
    expect(updateSettings).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(299);
    expect(updateSettings).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(1);
    await Promise.resolve();
    await Promise.resolve();
    await tick();
    expect(updateSettings).toHaveBeenCalledTimes(1);
    expect(updateSettings).toHaveBeenCalledWith({ output_name_pattern: '{name}_{date}' });
    expect(document.querySelector('.name-example > span')?.textContent).toBe(
      'Cliffs_2026-12-08.png',
    );
  });

  it('shows the host reason, sets aria-invalid and saves nothing on refusal', async () => {
    vi.useFakeTimers();
    const { updateSettings } = renderField({ output_name_pattern: '{name}_{scale}' });
    await tick();
    await Promise.resolve();

    await fireEvent.click(screen.getByRole('button', { name: /Name:/ }));
    const input = screen.getByLabelText('Name pattern') as HTMLInputElement;

    await fireEvent.input(input, { target: { value: '{name}/bad' } });
    await vi.advanceTimersByTimeAsync(300);
    await Promise.resolve();

    expect(input.getAttribute('aria-invalid')).toBe('true');
    const example = document.querySelector('.name-example')!;
    expect(example.classList.contains('error')).toBe(true);
    const reason = example.querySelector('span')!;
    expect(reason.getAttribute('role')).toBe('alert');
    expect(reason.textContent).toBe("A file name can't contain /");
    expect(updateSettings).not.toHaveBeenCalled();
  });

  it('clears the pattern on Automatic and closes on Enter returning focus to the row', async () => {
    const { updateSettings } = renderField({ output_name_pattern: '{name}_{date}' });
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Name: Cliffs_2026-12-08\.png/ })).toBeTruthy();
    });

    await fireEvent.click(screen.getByRole('button', { name: /Name: Cliffs_2026-12-08\.png/ }));
    const input = screen.getByLabelText('Name pattern') as HTMLInputElement;

    await fireEvent.click(screen.getByRole('button', { name: 'Automatic' }));
    expect(input.value).toBe('');
    expect(updateSettings).toHaveBeenCalledWith({ output_name_pattern: '' });
    await waitFor(() => {
      expect(document.querySelector('.name-example > span')?.textContent).toBe(
        'Cliffs_upscaled_4x.png',
      );
    });

    await fireEvent.keyDown(input, { key: 'Enter' });
    await tick();
    expect(screen.queryByLabelText('Name pattern')).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: /Name:/ }));
  });
});

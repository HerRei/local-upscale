// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import StepArea from './StepArea.svelte';

afterEach(cleanup);

const props = (extra: Record<string, unknown> = {}) => ({
  painted: false,
  photoOpen: true,
  paint: vi.fn(),
  whole: vi.fn(),
  ...extra,
});

describe('StepArea', () => {
  it('reads Area, Whole photo and Paint… for a step without paint', async () => {
    const user = userEvent.setup();
    const start = props();
    render(StepArea, start);
    expect(screen.getByText('Area')).toBeTruthy();
    expect(screen.getByText('Whole photo', { selector: '.area-value' })).toBeTruthy();
    const paint = screen.getByRole('button', { name: 'Paint…' });
    expect(paint.getAttribute('title')).toBe('Paint where this step should work');
    await user.click(paint);
    expect(start.paint).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('button', { name: 'Change' })).toBeNull();
  });

  it('reads Painted with Change and Whole photo once there is an area', async () => {
    const user = userEvent.setup();
    const start = props({ painted: true });
    render(StepArea, start);
    expect(screen.getByText('Painted', { selector: '.area-value' })).toBeTruthy();
    const change = screen.getByRole('button', { name: 'Change' });
    expect(change.getAttribute('title')).toBe('Change the painted area');
    const whole = screen.getByRole('button', { name: 'Whole photo' });
    expect(whole.getAttribute('title')).toBe(
      'Remove the area: the step works on the whole photo again',
    );
    await user.click(change);
    expect(start.paint).toHaveBeenCalledTimes(1);
    await user.click(whole);
    expect(start.whole).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('button', { name: 'Paint…' })).toBeNull();
  });

  it('Paint… is disabled without an open photo, with its reason', () => {
    render(StepArea, props({ photoOpen: false }));
    const paint = screen.getByRole('button', { name: 'Paint…' }) as HTMLButtonElement;
    expect(paint.disabled).toBe(true);
    expect(paint.getAttribute('title')).toBe('Open a photo first.');
  });

  it("is closed, with the composer's title, on the photo a running job is processing", () => {
    render(StepArea, props({ paintClosed: true }));
    const paint = screen.getByRole('button', { name: 'Paint…' }) as HTMLButtonElement;
    expect(paint.disabled).toBe(true);
    expect(paint.title).toBe('This photo is being processed. Paint on it when it is done.');
  });
});

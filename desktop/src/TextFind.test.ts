// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import TextFind from './TextFind.svelte';

afterEach(cleanup);

describe('TextFind', () => {
  it('shows Finding text… while searching and the line count once found', () => {
    const view = render(TextFind, { status: 'searching' });
    expect(screen.getByRole('status').textContent).toContain('Finding text…');
    view.rerender({ status: 'found', count: 12 });
    expect(screen.getByRole('button', { name: /12 lines/ })).toBeTruthy();
    view.rerender({ status: 'found', count: 1 });
    expect(screen.getByRole('button', { name: /1 line/ })).toBeTruthy();
    view.rerender({ status: 'found', count: 0 });
    expect(screen.getByRole('button', { name: /No text found/ })).toBeTruthy();
  });

  it('a failure shows Could not find the text. with Try again and the message as title', async () => {
    const user = userEvent.setup();
    const retry = vi.fn();
    render(TextFind, {
      status: 'failed',
      message: 'The text detector could not be installed.',
      retry,
    });
    const status = screen.getByRole('status');
    expect(status.textContent).toContain('Could not find the text.');
    expect(status.getAttribute('title')).toBe('The text detector could not be installed.');
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(retry).toHaveBeenCalledTimes(1);
  });

  it('a host refusal shows the host sentence with role="status" and no link', () => {
    render(TextFind, {
      status: 'failed',
      message: 'Text can be searched when the queue is done.',
    });
    const status = screen.getByRole('status');
    expect(status.textContent).toBe('Text can be searched when the queue is done.');
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('opens the sensitivity stops and moves between them with arrow keys', async () => {
    const user = userEvent.setup();
    const setSensitivity = vi.fn();
    render(TextFind, { status: 'found', count: 4, sensitivity: 0.5, setSensitivity });
    await user.click(screen.getByRole('button', { name: /4 lines/ }));
    expect(screen.getByText('Find text')).toBeTruthy();
    const normal = screen.getByRole('radio', { name: 'Normal' });
    expect(normal.getAttribute('aria-checked')).toBe('true');
    normal.focus();
    await user.keyboard('{ArrowRight}');
    expect(setSensitivity).toHaveBeenLastCalledWith(0.75);
    await user.click(screen.getByRole('radio', { name: 'Careful' }));
    expect(setSensitivity).toHaveBeenLastCalledWith(0.25);
  });
});

// @vitest-environment jsdom
import { cleanup, render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import CreativityRow from './CreativityRow.svelte';

afterEach(cleanup);

function mount(props: Partial<Parameters<typeof render<typeof CreativityRow>>[1]> = {}) {
  const onChange = vi.fn();
  const onSee = vi.fn();
  render(CreativityRow, {
    props: {
      modelName: 'Kandinsky ImageSR 2.0 Q8',
      value: 4,
      facts: 'Labs · 4.4 GB download · needs 10 GB of GPU memory',
      onChange,
      onSee,
      radioGroupKeydown: vi.fn(),
      ...props,
    },
  });
  return { onChange, onSee, user: userEvent.setup() };
}

const trigger = () => screen.getByRole('button', { name: /^Creativity options, / });

describe('CreativityRow', () => {
  it('shows the word and the stop it is on, with the number in the title', () => {
    mount();
    expect(screen.getByText('Creativity')).toBeTruthy();
    expect(trigger().getAttribute('aria-label')).toBe('Creativity options, Balanced');
    expect(trigger().getAttribute('title')).toBe('Creativity 4 of 8');
    expect(trigger().getAttribute('aria-expanded')).toBe('false');
  });

  it('opens with the head, three stops with the right one checked, the facts and the note', async () => {
    const { user } = mount({ value: 0 });
    await user.click(trigger());
    const popover = screen.getByRole('group', { name: 'Creativity options' });
    expect(within(popover).getByText('Kandinsky ImageSR 2.0 Q8')).toBeTruthy();
    const stops = within(popover).getAllByRole('radio');
    expect(stops.map((stop) => [stop.textContent, stop.getAttribute('aria-checked')])).toEqual([
      ['Faithful', 'true'],
      ['Balanced', 'false'],
      ['Creative', 'false'],
    ]);
    expect(stops[2].getAttribute('title')).toBe('Adds the most detail of its own (8 of 8)');
    expect(popover.textContent).toContain('Labs · 4.4 GB download · needs 10 GB of GPU memory');
    const note = popover.textContent!.replace(/\s+/g, ' ');
    expect(note).toContain('redraws faces at every level, so they are not the real people');
    expect(note).toContain('Clear lettering stays exact');
    expect(within(popover).queryByRole('button', { name: 'See it on this photo' })).toBeNull();
  });

  it('writes a stop on a click and stays open', async () => {
    const { user, onChange } = mount();
    await user.click(trigger());
    await user.click(screen.getByRole('radio', { name: 'Creative' }));
    await user.click(screen.getByRole('radio', { name: 'Balanced' }));
    expect(onChange.mock.calls).toEqual([[8], [4]]);
    expect(screen.getByRole('group', { name: 'Creativity options' })).toBeTruthy();
  });

  it('offers the link when the patch is on offer and calls onSee', async () => {
    const { user, onSee } = mount({ canSee: true });
    await user.click(trigger());
    await user.click(screen.getByRole('button', { name: 'See it on this photo' }));
    expect(onSee).toHaveBeenCalledTimes(1);
  });

  it('keeps the value readable and does not open while disabled', async () => {
    const { user } = mount({ disabled: true });
    expect((trigger() as HTMLButtonElement).disabled).toBe(true);
    expect(trigger().textContent).toContain('Balanced');
    await user.click(trigger());
    expect(screen.queryByRole('group', { name: 'Creativity options' })).toBeNull();
  });

  it('writes a level between the stops as its number and says where it comes from', async () => {
    const { user } = mount({ value: 6 });
    expect(trigger().textContent).toContain('6');
    expect(trigger().getAttribute('aria-label')).toBe('Creativity options, 6');
    await user.click(trigger());
    const popover = screen.getByRole('group', { name: 'Creativity options' });
    expect(
      within(popover)
        .getAllByRole('radio')
        .map((stop) => stop.getAttribute('aria-checked')),
    ).toEqual(['false', 'false', 'false']);
    expect(popover.textContent).toContain('creativity 6 of 8, between the stops');
  });
});

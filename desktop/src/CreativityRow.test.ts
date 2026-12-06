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

const group = () => screen.getByRole('radiogroup', { name: 'Creativity' });

describe('CreativityRow', () => {
  it('renders inline segmented radio boxes with the active stop checked and number in titles', () => {
    mount({ value: 0 });
    expect(screen.getByText('Creativity')).toBeTruthy();
    const stops = within(group()).getAllByRole('radio');
    expect(stops.map((stop) => [stop.textContent, stop.getAttribute('aria-checked')])).toEqual([
      ['Faithful', 'true'],
      ['Balanced', 'false'],
      ['Creative', 'false'],
    ]);
    expect(stops[1].getAttribute('title')).toBe('The release default (4 of 8)');
    expect(stops[2].getAttribute('title')).toBe('Adds the most detail of its own (8 of 8)');
    expect(screen.queryByRole('button', { name: 'See it on this photo' })).toBeNull();
  });

  it('explains faces and lettering in the Creativity help tip', async () => {
    const { user } = mount();
    await user.click(screen.getByRole('button', { name: 'About Creativity' }));
    const tip = screen.getByRole('tooltip').textContent!.replace(/\s+/g, ' ');
    expect(tip).toContain('faces are redrawn at every level so they do not match the real people');
    expect(tip).toContain('Clear lettering stays exact');
  });

  it('writes a stop directly when a segmented box is clicked', async () => {
    const { user, onChange } = mount();
    await user.click(screen.getByRole('radio', { name: 'Creative' }));
    await user.click(screen.getByRole('radio', { name: 'Balanced' }));
    expect(onChange.mock.calls).toEqual([[8], [4]]);
  });

  it('offers See it on this photo when the patch is available and calls onSee', async () => {
    const { user, onSee } = mount({ canSee: true });
    await user.click(screen.getByRole('button', { name: 'See it on this photo' }));
    expect(onSee).toHaveBeenCalledTimes(1);
  });

  it('disables all three boxes while disabled', async () => {
    const { user, onChange } = mount({ disabled: true });
    const stops = within(group()).getAllByRole('radio') as HTMLButtonElement[];
    expect(stops.map((stop) => stop.disabled)).toEqual([true, true, true]);
    expect(stops[1].getAttribute('aria-checked')).toBe('true');
    await user.click(stops[2]);
    expect(onChange).not.toHaveBeenCalled();
  });

  it('notes when a recipe set a creativity level between the stops', () => {
    mount({ value: 6 });
    expect(
      within(group())
        .getAllByRole('radio')
        .map((stop) => stop.getAttribute('aria-checked')),
    ).toEqual(['false', 'false', 'false']);
    expect(document.body.textContent).toContain('creativity 6 of 8, between the stops');
  });
});

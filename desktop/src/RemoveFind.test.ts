// @vitest-environment jsdom
import { cleanup, render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import RemoveFind from './RemoveFind.svelte';
import type { StampRegion } from './lib/types';

afterEach(cleanup);

const STAMP: StampRegion = { kind: 'date', corners: [120, 920, 280, 920, 280, 960, 120, 960] };
const LINE_1: StampRegion = { kind: 'text', corners: [120, 140, 560, 140, 560, 185, 120, 185] };
const LINE_2: StampRegion = { kind: 'text', corners: [120, 200, 480, 200, 480, 240, 120, 240] };
const LINE_3: StampRegion = { kind: 'text', corners: [120, 260, 420, 260, 420, 300, 120, 300] };

function props(extra: Record<string, unknown> = {}) {
  return {
    status: 'idle' as const,
    regions: [] as StampRegion[],
    omitted: new Set<number>(),
    message: '',
    detectorMissing: false,
    find: vi.fn(),
    stop: vi.fn(),
    paintOver: vi.fn(),
    clearFound: vi.fn(),
    ...extra,
  };
}

const trigger = () => screen.getByRole('button', { name: /^(Find…|Looking…)/ });
async function open(user: ReturnType<typeof userEvent.setup>) {
  await user.click(trigger());
  return screen.getByRole('group', { name: 'Find on this photo' });
}

describe('RemoveFind', () => {
  it('Find asks for the ticked kinds and shows the counts', async () => {
    const user = userEvent.setup();
    const start = props();
    const view = render(RemoveFind, start);
    expect(trigger().textContent?.trim()).toBe('Find…');
    expect(trigger().getAttribute('title')).toBe('Find a date stamp or text to remove');

    const popover = await open(user);
    const dateBox = within(popover).getByRole('checkbox', {
      name: 'Date stamp',
    }) as HTMLInputElement;
    const textBox = within(popover).getByRole('checkbox', { name: 'Text' }) as HTMLInputElement;
    expect(dateBox.checked).toBe(true);
    expect(textBox.checked).toBe(false);

    // Tick Text as well and press Find: asks for both ticked kinds.
    await user.click(textBox);
    await user.click(within(popover).getByRole('button', { name: 'Find' }));
    expect(start.find).toHaveBeenLastCalledWith(['date', 'text']);

    // Counts show both kinds joined with a middle dot.
    await view.rerender(
      props({
        status: 'found',
        regions: [STAMP, LINE_1, LINE_2, LINE_3],
        open: true,
      }),
    );
    expect(within(popover).getByText('1 date stamp · 3 lines of text')).toBeTruthy();
    expect(within(popover).getByRole('button', { name: 'Paint over these' })).toBeTruthy();
    expect(within(popover).getByRole('button', { name: 'Clear found' })).toBeTruthy();

    // Nothing found after an empty answer.
    await view.rerender(props({ status: 'found', regions: [], open: true }));
    expect(within(popover).getByText('Nothing found')).toBeTruthy();
    expect(within(popover).queryByRole('button', { name: 'Paint over these' })).toBeNull();
  });

  it('Logos is a disabled stand-in', async () => {
    const user = userEvent.setup();
    render(RemoveFind, props());
    const popover = await open(user);
    const logos = within(popover).getByRole('checkbox', { name: /Logos/ }) as HTMLInputElement;
    expect(logos.disabled).toBe(true);
    expect(logos.checked).toBe(false);
    const row = logos.closest('label')!;
    expect(row.getAttribute('title')).toBe('Coming in an update.');
    const pill = row.querySelector('.pill.soon');
    expect(pill?.textContent?.trim()).toBe('Soon');
  });

  it('Paint over these turns each kept region into a stroke', async () => {
    const user = userEvent.setup();
    const paintOver = vi.fn();
    render(
      RemoveFind,
      props({
        status: 'found',
        regions: [STAMP, LINE_1, LINE_2],
        omitted: new Set([1]),
        paintOver,
      }),
    );
    const popover = await open(user);
    await user.click(within(popover).getByRole('button', { name: 'Paint over these' }));
    expect(paintOver).toHaveBeenCalledTimes(1);
    const strokes = paintOver.mock.calls[0][0];
    // Region 1 was left out, so only regions 0 (STAMP) and 2 (LINE_2) become strokes.
    expect(strokes).toHaveLength(2);
    expect(strokes[0].mode).toBe('paint');
    expect(strokes[1].mode).toBe('paint');
    // The second stroke belongs to LINE_2 (y around 200..240), not LINE_1 (y around 140..185).
    const ys = strokes[1].points.filter((_: number, index: number) => index % 2 === 1);
    expect(Math.min(...ys)).toBeGreaterThan(190);
    // The popover closes after painting over.
    expect(screen.queryByRole('group', { name: 'Find on this photo' })).toBeNull();
  });

  it('shows Download 4.7 MB and find when the detector is not installed, Looking… with Stop while busy, and refusal/failure states', async () => {
    const user = userEvent.setup();
    const start = props({ detectorMissing: true });
    const view = render(RemoveFind, start);
    const popover = await open(user);
    expect(within(popover).getByRole('button', { name: 'Download 4.7 MB and find' })).toBeTruthy();

    await view.rerender(props({ status: 'searching', stop: start.stop, open: true }));
    const busy = within(popover).getByRole('status');
    expect(busy.textContent).toContain('Looking…');
    await user.click(within(popover).getByRole('button', { name: 'Stop' }));
    expect(start.stop).toHaveBeenCalledTimes(1);

    // Queue refusal: host sentence directly in role="status".
    await view.rerender(
      props({
        status: 'failed',
        message: 'Date stamps and text can be searched when the queue is done.',
        open: true,
      }),
    );
    expect(within(popover).getByRole('status').textContent?.trim()).toBe(
      'Date stamps and text can be searched when the queue is done.',
    );

    // Other failure: plain sentence + Try again, host sentence as title.
    await view.rerender(
      props({
        status: 'failed',
        message: 'ONNX Runtime crashed.',
        find: start.find,
        open: true,
      }),
    );
    const status = within(popover).getByRole('status');
    expect(status.textContent).toContain('Could not search this photo.');
    expect(status.getAttribute('title')).toBe('ONNX Runtime crashed.');
    await user.click(within(status).getByRole('button', { name: 'Try again' }));
    expect(start.find).toHaveBeenCalledTimes(1);
  });
});

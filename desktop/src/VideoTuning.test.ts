// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import VideoTuning from './VideoTuning.svelte';

afterEach(cleanup);

function mount(
  props: {
    primaryParams?: Record<string, number | boolean>;
    disabled?: boolean;
  } = {},
) {
  const onChange = vi.fn();
  const onPreview = vi.fn();
  const result = render(VideoTuning, {
    props: {
      primaryParams: props.primaryParams,
      disabled: props.disabled ?? false,
      onChange,
      onPreview,
      radioGroupKeydown: vi.fn(),
    },
  });
  return { ...result, onChange, onPreview, user: userEvent.setup() };
}

describe('VideoTuning', () => {
  it('By hand shows four sliders and writes vsr_auto false', async () => {
    const { user, onChange, onPreview, rerender } = mount();
    const group = screen.getByRole('radiogroup', { name: 'Tuning' });
    const radios = within(group).getAllByRole('radio');
    expect(radios.map((r) => [r.textContent, r.getAttribute('aria-checked')])).toEqual([
      ['Automatic', 'true'],
      ['By hand', 'false'],
    ]);
    // Sliders hidden under Automatic.
    expect(screen.queryByRole('slider', { name: 'Compression' })).toBeNull();
    expect(screen.queryByRole('slider', { name: 'Detail' })).toBeNull();
    expect(screen.queryByRole('slider', { name: 'Sharpen' })).toBeNull();
    expect(screen.queryByRole('slider', { name: 'Noise' })).toBeNull();

    // Help tip explains Automatic and the four sliders.
    await user.click(screen.getByRole('button', { name: 'About Tuning' }));
    expect(screen.getByRole('tooltip').textContent?.replace(/\s+/g, ' ').trim()).toBe(
      'Automatic measures the clip and sets the four amounts scene by scene. By hand fixes them for the whole clip: Compression removes blocks, Detail brings back texture, Sharpen firms edges, Noise removes grain.',
    );

    // Clicking By hand writes vsr_auto: false.
    await user.click(radios[1]);
    expect(onChange).toHaveBeenLastCalledWith({ vsr_auto: false });

    // Re-render with vsr_auto: false -> four sliders appear with defaults 40, 50, 30, 20.
    await rerender({ primaryParams: { vsr_auto: false } });
    const compression = screen.getByRole('slider', { name: 'Compression' }) as HTMLInputElement;
    const detail = screen.getByRole('slider', { name: 'Detail' }) as HTMLInputElement;
    const sharpen = screen.getByRole('slider', { name: 'Sharpen' }) as HTMLInputElement;
    const noise = screen.getByRole('slider', { name: 'Noise' }) as HTMLInputElement;
    expect([compression.value, detail.value, sharpen.value, noise.value]).toEqual([
      '40',
      '50',
      '30',
      '20',
    ]);

    // Input previews without writing; change writes 0..1 and clears preview.
    onChange.mockClear();
    await fireEvent.input(compression, { target: { value: '65' } });
    expect(onChange).not.toHaveBeenCalled();
    expect(onPreview).toHaveBeenLastCalledWith(
      expect.objectContaining({ vsr_auto: false, vsr_compression: 0.65 }),
    );

    await fireEvent.change(compression, { target: { value: '65' } });
    expect(onChange).toHaveBeenLastCalledWith({ vsr_auto: false, vsr_compression: 0.65 });
    expect(onPreview).toHaveBeenLastCalledWith(null);
  });

  it('Automatic keeps the stored amounts', async () => {
    const stored = {
      vsr_auto: false,
      vsr_compression: 0.7,
      vsr_detail: 0.8,
      vsr_sharpen: 0.15,
      vsr_noise: 0.55,
    };
    const { user, onChange, rerender } = mount({ primaryParams: stored });
    const group = screen.getByRole('radiogroup', { name: 'Tuning' });
    await user.click(within(group).getByRole('radio', { name: 'Automatic' }));
    expect(onChange).toHaveBeenLastCalledWith({
      vsr_auto: true,
      vsr_compression: 0.7,
      vsr_detail: 0.8,
      vsr_sharpen: 0.15,
      vsr_noise: 0.55,
    });

    await rerender({ primaryParams: { ...stored, vsr_auto: true } });
    expect(screen.queryByRole('slider', { name: 'Compression' })).toBeNull();
  });
});

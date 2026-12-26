// @vitest-environment jsdom
import { cleanup, render } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ModelPicker from './ModelPicker.svelte';
import type { PickerOption } from './lib/modelPicker';

afterEach(cleanup);

const options: PickerOption[] = [
  {
    modelId: 'm1',
    name: 'LocalSR Photo S',
    role: 'Fast everyday photos',
    presets: ['quick'],
    notes: ['Installed'],
    chosen: true,
    disabled: false,
    disabledReason: '',
    own: false,
  },
  {
    modelId: 'm2',
    name: 'HAT-L',
    role: 'Highest detail',
    presets: ['best'],
    notes: ['160 MB download'],
    chosen: false,
    disabled: false,
    disabledReason: '',
    own: false,
  },
];

describe('ModelPicker (D-6)', () => {
  it('renders an SVG icon check mark instead of a raw check text glyph', () => {
    const { container } = render(ModelPicker, {
      options,
      menuName: 'Model for Noise',
      choose: vi.fn(),
    });
    const dot = container.querySelector('.picker-option.chosen .picker-dot') as HTMLElement;
    expect(dot).not.toBeNull();
    expect((dot.textContent ?? '').trim()).toBe('');
    expect(dot.querySelector('svg')).not.toBeNull();
  });
});

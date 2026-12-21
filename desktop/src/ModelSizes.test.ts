// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest';
import { cleanup, render, within } from '@testing-library/svelte';
import ModelSizes from './ModelSizes.svelte';
import { demoSnapshot } from './lib/demo';
import { familyOf, formatFactMemory, formatSizeNeed, type FamilyContext } from './lib/families';
import type { AppSnapshot } from './lib/types';

afterEach(cleanup);

function makeContext(onMac = false): FamilyContext {
  return {
    onMac,
    imageFit: () => 'runs',
    editFit: () => 'runs',
    reflectionFit: () => 'runs',
    reflections: [],
    videoUnavailable: {},
    photoUnavailable: {},
  };
}

function cloneSnapshot(): AppSnapshot {
  return structuredClone(demoSnapshot());
}

describe('ModelSizes catalog-derived hardware requirements', () => {
  it('renders Kandinsky Q8 plain-word blurb without repeating requirement numbers', () => {
    const snapshot = cloneSnapshot();
    const lines = familyOf('kandinsky_imagesr_2_q8', snapshot, makeContext(false));
    render(ModelSizes, {
      props: {
        lines,
        current: 'kandinsky_imagesr_2_q8',
        select: () => {},
      },
    });
    const list = document.body.querySelector('ul.size-boxes') as HTMLElement;
    const buttons = within(list).getAllByRole('button');
    const q8Btn = buttons[0];
    expect(q8Btn.querySelector('.size-box-blurb')?.textContent).toBe(
      'Smaller download with nearly identical photo detail.',
    );
    expect(q8Btn.querySelector('.size-need')?.textContent).toBe('graphics card 4 GB+ · Mac 16 GB+');
    expect(q8Btn.querySelector('.size-box-blurb')?.textContent).not.toMatch(/\d+\s*GB/i);
  });

  it('renders Kandinsky BF16 plain-word blurb and merges duplicate memory status onto the top right', () => {
    const snapshot = cloneSnapshot();
    const lines = familyOf('kandinsky_imagesr_2_bf16', snapshot, {
      ...makeContext(true),
      photoUnavailable: {
        kandinsky_imagesr_2_bf16: { tag: 'Needs 24 GB memory', reason: 'Needs 24 GB memory.' },
      },
    });
    render(ModelSizes, {
      props: {
        lines,
        current: 'kandinsky_imagesr_2_bf16',
        select: () => {},
      },
    });
    const list = document.body.querySelector('ul.size-boxes') as HTMLElement;
    const bf16Btn = within(list)
      .getAllByRole('button')
      .find((button) => button.getAttribute('aria-current') === 'true')!;
    expect(bf16Btn.querySelector('.size-need')?.textContent).toBe(
      'graphics card 16 GB+ · Mac 24 GB+',
    );
    expect(bf16Btn.querySelector('.size-box-blurb')?.textContent).toBe(
      'Original full precision for maximum fine detail.',
    );
    expect(bf16Btn.querySelector('.size-status')?.textContent?.trim()).toBe(
      'Not enough memory here',
    );
    expect(bf16Btn.querySelector('.size-download')).toBeNull();
    expect(bf16Btn.querySelector('.size-end')).toBeNull();
    expect(bf16Btn.textContent?.match(/24\s*GB/gi)).toHaveLength(1);
  });

  it('follows catalog changes dynamically in the requirement line while keeping blurbs plain', () => {
    const snapshot = cloneSnapshot();
    const q8 = snapshot.catalog.photo_models!.find(
      (model) => model.model_id === 'kandinsky_imagesr_2_q8',
    )!;
    const bf16 = snapshot.catalog.photo_models!.find(
      (model) => model.model_id === 'kandinsky_imagesr_2_bf16',
    )!;
    q8.min_vram_gb = 3;
    q8.min_unified_memory_gb = 12;
    bf16.min_vram_gb = 8;
    bf16.min_unified_memory_gb = 16;

    const q8Lines = familyOf('kandinsky_imagesr_2_q8', snapshot, makeContext(true));
    render(ModelSizes, {
      props: {
        lines: q8Lines,
        current: 'kandinsky_imagesr_2_q8',
        select: () => {},
      },
    });
    const q8Btn = within(document.body.querySelector('ul.size-boxes') as HTMLElement).getAllByRole(
      'button',
    )[0];
    expect(q8Btn.querySelector('.size-need')?.textContent).toBe('graphics card 3 GB+ · Mac 12 GB+');
    expect(q8Btn.querySelector('.size-box-blurb')?.textContent).toBe(
      'Smaller download with nearly identical photo detail.',
    );

    cleanup();
    const bf16Lines = familyOf('kandinsky_imagesr_2_bf16', snapshot, makeContext(false));
    render(ModelSizes, {
      props: {
        lines: bf16Lines,
        current: 'kandinsky_imagesr_2_bf16',
        select: () => {},
      },
    });
    const bf16Btn = within(document.body.querySelector('ul.size-boxes') as HTMLElement)
      .getAllByRole('button')
      .find((button) => button.getAttribute('aria-current') === 'true')!;
    expect(bf16Btn.querySelector('.size-need')?.textContent).toBe(
      'graphics card 8 GB+ · Mac 16 GB+',
    );
    expect(bf16Btn.querySelector('.size-box-blurb')?.textContent).toBe(
      'Original full precision for maximum fine detail.',
    );
  });

  it('handles a model without a GPU minimum (Mac only, and neither minimum)', () => {
    const snapshot = cloneSnapshot();
    const q8 = snapshot.catalog.photo_models!.find(
      (model) => model.model_id === 'kandinsky_imagesr_2_q8',
    )!;
    q8.min_vram_gb = 0;
    q8.min_unified_memory_gb = 16;

    const macOnlyLines = familyOf('kandinsky_imagesr_2_q8', snapshot, makeContext(false));
    render(ModelSizes, {
      props: {
        lines: macOnlyLines,
        current: 'kandinsky_imagesr_2_q8',
        select: () => {},
      },
    });
    const macOnlyBtn = within(
      document.body.querySelector('ul.size-boxes') as HTMLElement,
    ).getAllByRole('button')[0];
    expect(macOnlyBtn.querySelector('.size-need')?.textContent).toBe('Mac 16 GB+');
    expect(macOnlyBtn.querySelector('.size-box-blurb')?.textContent).toBe(
      'Smaller download with nearly identical photo detail.',
    );
    expect(macOnlyBtn.textContent).not.toContain('graphics card');

    cleanup();
    q8.min_vram_gb = 0;
    q8.min_unified_memory_gb = 0;
    const neitherLines = familyOf('kandinsky_imagesr_2_q8', snapshot, makeContext(false));
    render(ModelSizes, {
      props: {
        lines: neitherLines,
        current: 'kandinsky_imagesr_2_q8',
        select: () => {},
      },
    });
    const neitherBtn = within(
      document.body.querySelector('ul.size-boxes') as HTMLElement,
    ).getAllByRole('button')[0];
    expect(neitherBtn.querySelector('.size-need')).toBeNull();
    expect(neitherBtn.querySelector('.size-box-blurb')?.textContent).toBe(
      'Smaller download with nearly identical photo detail.',
    );
  });

  it('builds Q2 edit blurb and reflections GPU-only line from catalog numbers', () => {
    const snapshot = cloneSnapshot();
    const q2 = snapshot.edit.models.find((model) => model.model_id === 'qwen_edit_2511_q2_k')!;
    q2.min_vram_gb = 6;
    q2.min_unified_memory_gb = 12;

    const editLines = familyOf('qwen_edit_2511_q2_k', snapshot, makeContext(false));
    render(ModelSizes, {
      props: {
        lines: editLines,
        current: 'qwen_edit_2511_q2_k',
        select: () => {},
      },
    });
    const q2Btn = within(document.body)
      .getAllByRole('button')
      .find((button) => button.getAttribute('aria-current') === 'true')!;
    expect(q2Btn.querySelector('.size-need')?.textContent).toBe('graphics card 6 GB+ · Mac 12 GB+');
    expect(q2Btn.querySelector('.size-box-blurb')?.textContent).toBe(
      'Compact download; fine details are slightly softer.',
    );

    cleanup();
    const reflections = (snapshot.edit.step_models ?? []).filter(
      (model) => model.task === 'dereflect',
    );
    const reflLines = familyOf('windowseat_q4', snapshot, {
      ...makeContext(true),
      reflections,
    });
    render(ModelSizes, {
      props: {
        lines: reflLines,
        current: 'windowseat_q4',
        select: () => {},
      },
    });
    const q4Btn = within(document.body)
      .getAllByRole('button')
      .find((button) => button.getAttribute('aria-current') === 'true')!;
    expect(q4Btn.querySelector('.size-need')?.textContent).toBe('graphics card 16 GB+');
  });

  it('formats size needs and details memory facts for GPU+Mac, GPU-only, Mac-only, and neither', () => {
    expect(formatSizeNeed({ min_vram_gb: 4, min_unified_memory_gb: 16 })).toBe(
      'graphics card 4 GB+ · Mac 16 GB+',
    );
    expect(formatSizeNeed({ min_vram_gb: 16, min_unified_memory_gb: 24 })).toBe(
      'graphics card 16 GB+ · Mac 24 GB+',
    );
    expect(formatSizeNeed({ min_vram_gb: 0, min_unified_memory_gb: 16 })).toBe('Mac 16 GB+');
    expect(formatSizeNeed({ min_vram_gb: 16, min_unified_memory_gb: 0 })).toBe(
      'graphics card 16 GB+',
    );
    expect(formatSizeNeed({ min_vram_gb: 0, min_unified_memory_gb: 0 })).toBe('');

    expect(formatFactMemory({ min_vram_gb: 12, min_unified_memory_gb: 16 })).toBe(
      '12 GB+ GPU · 16 GB+ Mac',
    );
    expect(formatFactMemory({ min_vram_gb: 0, min_unified_memory_gb: 16 })).toBe('16 GB+ Mac');
    expect(formatFactMemory({ min_vram_gb: 8, min_unified_memory_gb: 0 })).toBe('8 GB+ GPU');
    expect(formatFactMemory({ min_vram_gb: 0, min_unified_memory_gb: 0 })).toBe('');
  });

  it('lists every size under Sizes of this model, with no More sizes toggle (GUI check 18 Dec, item 7b)', () => {
    const snapshot = cloneSnapshot();
    const lines = familyOf('kandinsky_imagesr_2_q8', snapshot, makeContext(false));
    render(ModelSizes, {
      props: {
        lines,
        current: 'kandinsky_imagesr_2_q8',
        recommendedId: 'kandinsky_imagesr_2_q8',
        select: () => {},
      } as Record<string, unknown> as never,
    });
    const list = within(document.body).getByRole('list', { name: 'Sizes of this model' });
    const boxes = within(list).getAllByRole('button');
    expect(lines.length).toBeGreaterThan(1);
    expect(boxes).toHaveLength(lines.length);
    expect(boxes.map((box) => box.querySelector('.size-variant')?.textContent)).toEqual(
      lines.map((line) => line.variant),
    );
    expect(list.textContent).toContain('Recommended for this computer');
    expect(within(document.body).queryByRole('button', { name: 'More sizes' })).toBeNull();
    expect(within(document.body).queryByRole('button', { name: 'Fewer sizes' })).toBeNull();
  });

  it('the ? next to Sizes of this model explains quantisation, for quantised families only', () => {
    const snapshot = cloneSnapshot();
    const lines = familyOf('kandinsky_imagesr_2_q8', snapshot, makeContext(false));
    render(ModelSizes, {
      props: { lines, current: 'kandinsky_imagesr_2_q8', select: () => {} },
    });
    expect(
      within(document.body).getByRole('button', { name: 'About Sizes of this model' }),
    ).toBeTruthy();
    expect(document.body.querySelector('.help-tip-text')?.textContent).toBe(
      'Quantisation stores the same model with less precision, so it is smaller. A smaller size downloads faster and needs less memory, but loses a little fine detail. Take the one marked Recommended; pick a larger one only if this computer has memory to spare.',
    );
    cleanup();
    render(ModelSizes, {
      props: {
        lines: lines.map((line) => ({ ...line, kind: 'image' as const })),
        current: 'kandinsky_imagesr_2_q8',
        select: () => {},
      },
    });
    expect(within(document.body).getByRole('list', { name: 'Sizes of this model' })).toBeTruthy();
    expect(
      within(document.body).queryByRole('button', { name: 'About Sizes of this model' }),
    ).toBeNull();
  });

  it('renders a localNote only on the active size card and includes it in the accessible name', () => {
    const snapshot = cloneSnapshot();
    const lines = familyOf('kandinsky_imagesr_2_q8', snapshot, makeContext(true)).map((line) =>
      line.model_id === 'kandinsky_imagesr_2_q8'
        ? {
            ...line,
            localNote:
              "On this Mac it runs as LocalSR's own 8-bit version, built on first use: about a third faster, less memory.",
          }
        : line,
    );
    render(ModelSizes, {
      props: { lines, current: 'kandinsky_imagesr_2_q8', select: () => {} },
    });
    const list = within(document.body).getByRole('list', { name: 'Sizes of this model' });
    const [q8Btn, bf16Btn] = within(list).getAllByRole('button');
    expect(q8Btn.querySelector('.size-box-local-note')?.textContent).toBe(
      "On this Mac it runs as LocalSR's own 8-bit version, built on first use: about a third faster, less memory.",
    );
    expect(q8Btn.getAttribute('aria-label')).toContain("LocalSR's own 8-bit version");
    expect(bf16Btn.querySelector('.size-box-local-note')).toBeNull();

    // Switching active selection to BF16 hides the inactive Q8 localNote.
    cleanup();
    render(ModelSizes, {
      props: { lines, current: 'kandinsky_imagesr_2_bf16', select: () => {} },
    });
    expect(document.body.querySelector('.size-box-local-note')).toBeNull();
  });
});

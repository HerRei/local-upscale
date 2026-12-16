// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import EditComposer from './EditComposer.svelte';
import type { EditModel, EditReference, MediaItem } from './lib/types';

afterEach(cleanup);

const photo: MediaItem = {
  id: 'm1',
  path: '/photos/Cliffs.jpg',
  name: 'Cliffs.jpg',
  kind: 'image',
  width: 1600,
  height: 1000,
  frame_count: 1,
  fps: 0,
  duration_seconds: 0,
  preview_data_url: 'data:image/png;base64,PHOTO',
  probe_status: 'ready',
  error: '',
  selected: true,
};

const qwenModel = {
  model_id: 'qwen_edit_2511_q2_k',
  name: 'Qwen Image Edit 2511 · Q2_K',
  family: 'qwen-image-edit-2511',
  quantization: 'Q2_K',
  max_references: 2,
} as EditModel;

const mageModel = {
  model_id: 'mage_flow_edit_turbo_q6_k',
  name: 'Mage-Flow-Edit-Turbo · Q6_K',
  family: 'mage-flow-edit-turbo',
  quantization: 'Q6_K',
  max_references: 0,
} as EditModel;

const customModel = {
  model_id: '__custom__',
  name: 'Your edit model',
  family: 'qwen-image-edit-2511',
  quantization: 'Custom',
} as EditModel;

const ref = (id: string, name: string, overrides: Partial<EditReference> = {}): EditReference => ({
  id,
  name,
  width: 1500,
  height: 1000,
  preview_data_url: `data:image/png;base64,${id}`,
  status: 'ready',
  error: '',
  ...overrides,
});

describe('EditComposer', () => {
  it('renders no foot when neither edit_mask nor edit_references is in features', () => {
    const { container } = render(EditComposer, { value: '', features: [] });
    expect(screen.getByLabelText('What to change')).toBeTruthy();
    expect(container.querySelector('.composer-foot')).toBeNull();
    expect(container.querySelector('.composer-shelf')).toBeNull();
  });

  it('shows each foot tool only when its feature is present', () => {
    const first = render(EditComposer, { value: '', features: ['edit_mask'], photo });
    expect(screen.getByRole('button', { name: 'Paint mask…' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Add reference image' })).toBeNull();
    first.unmount();

    render(EditComposer, {
      value: '',
      features: ['edit_references'],
      model: qwenModel,
      limit: 2,
      photo,
    });
    expect(screen.queryByRole('button', { name: 'Paint mask…' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Add reference image' })).toBeTruthy();
  });

  it('numbers the photo tile 1 and references from 2, and moves focus on remove', async () => {
    let refs = [ref('r1', 'Sky.jpg'), ref('r2', 'Jacket.jpg')];
    let rendered: ReturnType<typeof render>;
    const removeReferences = vi.fn(async (ids: string[]) => {
      refs = refs.filter((entry) => !ids.includes(entry.id));
      await rendered.rerender({
        value: '',
        features: ['edit_mask', 'edit_references'],
        model: qwenModel,
        limit: 2,
        photo,
        references: refs,
        removeReferences,
      });
    });
    rendered = render(EditComposer, {
      value: '',
      features: ['edit_mask', 'edit_references'],
      model: qwenModel,
      limit: 2,
      photo,
      references: refs,
      removeReferences,
    });

    const shelf = screen.getByRole('list', { name: 'Images for this edit' });
    const numbers = Array.from(shelf.querySelectorAll('.slot-number')).map((el) => el.textContent);
    expect(numbers).toEqual(['1', '2', '3']);
    expect(within(shelf).getByAltText('image 2, Sky.jpg')).toBeTruthy();
    expect(within(shelf).getByAltText('image 3, Jacket.jpg')).toBeTruthy();

    const removeButtons = within(shelf).getAllByRole('button', { name: /^Remove image / });
    removeButtons[0].focus();
    await fireEvent.click(removeButtons[0]);
    expect(removeReferences).toHaveBeenCalledWith(['r1']);

    const remainingRemove = await screen.findByRole('button', {
      name: 'Remove image 2, Jacket.jpg',
    });
    expect(document.activeElement).toBe(remainingRemove);

    // Removing the last reference via Backspace moves focus to the Reference button.
    await fireEvent.keyDown(remainingRemove, { key: 'Backspace' });
    expect(removeReferences).toHaveBeenCalledWith(['r2']);
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole('button', { name: 'Add reference image' }),
      ),
    );
  });

  it('disables Reference with the right tooltip at the limit, on no-ref models, and on custom models', () => {
    const atLimit = render(EditComposer, {
      value: '',
      features: ['edit_references'],
      model: qwenModel,
      limit: 2,
      references: [ref('r1', 'A.jpg'), ref('r2', 'B.jpg')],
      photo,
    });
    const fullBtn = screen.getByRole('button', {
      name: 'Add reference image',
    }) as HTMLButtonElement;
    expect(fullBtn.disabled).toBe(true);
    expect(fullBtn.title).toBe('Qwen Image Edit 2511 takes 2 references.');
    atLimit.unmount();

    const none = render(EditComposer, {
      value: '',
      features: ['edit_references'],
      model: mageModel,
      limit: 0,
      photo,
    });
    const noneBtn = screen.getByRole('button', {
      name: 'Add reference image',
    }) as HTMLButtonElement;
    expect(noneBtn.disabled).toBe(true);
    expect(noneBtn.title).toBe('Mage-Flow-Edit-Turbo takes no reference images.');
    none.unmount();

    render(EditComposer, {
      value: '',
      features: ['edit_references'],
      model: customModel,
      limit: 0,
      photo,
    });
    const customBtn = screen.getByRole('button', {
      name: 'Add reference image',
    }) as HTMLButtonElement;
    expect(customBtn.disabled).toBe(true);
    expect(customBtn.title).toBe('Your own model takes no reference images.');
  });

  it('marks extra tiles and offers the exact fix in the note', async () => {
    const removeReferences = vi.fn();
    const refs = [ref('r1', 'A.jpg'), ref('r2', 'B.jpg'), ref('r3', 'C.jpg')];
    const { container } = render(EditComposer, {
      value: '',
      features: ['edit_references'],
      model: qwenModel,
      limit: 2,
      references: refs,
      photo,
      removeReferences,
    });
    const tiles = container.querySelectorAll('.composer-shelf > .ref-tile');
    expect(tiles[3].classList.contains('over')).toBe(true);
    expect(tiles[2].classList.contains('over')).toBe(false);
    const note = screen.getByRole('status');
    expect(note.textContent).toContain('This model takes 2 references.');
    await fireEvent.click(within(note).getByRole('button', { name: 'Remove image 4' }));
    expect(removeReferences).toHaveBeenCalledWith(['r3']);
  });

  it('shows a warning sign and note for an unreadable tile', async () => {
    const removeReferences = vi.fn();
    const refs = [
      ref('r1', 'A.jpg'),
      ref('r2', 'Broken.jpg', { status: 'failed', error: 'File cannot be decoded.' }),
    ];
    const { container } = render(EditComposer, {
      value: '',
      features: ['edit_references'],
      model: qwenModel,
      limit: 2,
      references: refs,
      photo,
      removeReferences,
    });
    expect(container.querySelector('.ref-tile.failed')).not.toBeNull();
    const note = screen.getByRole('status');
    expect(note.textContent).toContain('Image 3 could not be read.');
    await fireEvent.click(within(note).getByRole('button', { name: 'Remove it' }));
    expect(removeReferences).toHaveBeenCalledWith(['r2']);
  });

  it('hides remove/clear/slot buttons and disables tools when locked, while keeping prompt editable', () => {
    const { container } = render(EditComposer, {
      value: 'Edit sky',
      features: ['edit_mask', 'edit_references'],
      model: qwenModel,
      limit: 2,
      references: [ref('r1', 'A.jpg')],
      photo,
      masked: true,
      locked: true,
    });
    expect((screen.getByLabelText('What to change') as HTMLTextAreaElement).disabled).toBe(false);
    expect(container.querySelector('.ref-remove')).toBeNull();
    expect(container.querySelector('.ref-slot')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Clear the mask' })).toBeNull();
    expect(
      (screen.getByRole('button', { name: 'Painted area' }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(
      (screen.getByRole('button', { name: 'Add reference image' }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it('shows Painted area, clear button, aria-pressed while painting, and calls showMask on hover', async () => {
    const paintMask = vi.fn();
    const clearMask = vi.fn();
    const showMask = vi.fn();
    const { rerender } = render(EditComposer, {
      value: '',
      features: ['edit_mask'],
      photo,
      masked: false,
      painting: true,
      paintMask,
      clearMask,
      showMask,
    });

    const paintBtn = screen.getByRole('button', { name: 'Paint mask…' });
    expect(paintBtn.getAttribute('aria-pressed')).toBe('true');

    await rerender({
      value: '',
      features: ['edit_mask'],
      photo,
      masked: true,
      painting: false,
      paintMask,
      clearMask,
      showMask,
    });
    const paintedBtn = screen.getByRole('button', { name: 'Painted area' });
    expect(paintedBtn.getAttribute('aria-pressed')).toBe('false');
    expect(paintedBtn.querySelector('.area-mark')).not.toBeNull();

    await fireEvent.pointerEnter(paintedBtn);
    expect(showMask).toHaveBeenLastCalledWith(true);
    await fireEvent.pointerLeave(paintedBtn);
    expect(showMask).toHaveBeenLastCalledWith(false);

    await fireEvent.click(screen.getByRole('button', { name: 'Clear the mask' }));
    expect(clearMask).toHaveBeenCalledTimes(1);
  });

  it('opens shelf with drop hint when files hover and shows stacked edge for several photos', () => {
    const { container, rerender } = render(EditComposer, {
      value: '',
      features: ['edit_references'],
      model: qwenModel,
      limit: 2,
      photo,
      several: true,
      dropCount: 1,
      dropping: true,
    });
    expect(container.querySelector('.composer.dropping')).not.toBeNull();
    expect(container.querySelector('.ref-tile.stack')?.getAttribute('title')).toBe(
      'image 1 · each selected photo in turn',
    );
    expect(container.querySelector('.shelf-hint')?.textContent?.trim()).toBe(
      'Drop to add as image 2',
    );

    void rerender({
      value: '',
      features: ['edit_references'],
      model: qwenModel,
      limit: 2,
      photo,
      dropCount: 2,
      dropping: false,
    });
    expect(container.querySelector('.composer.dropping')).toBeNull();
    expect(container.querySelector('.shelf-hint')?.textContent?.trim()).toBe(
      'Drop to add 2 references',
    );
  });

  it('with several photos the Painted area tool says how many are painted', async () => {
    const { rerender } = render(EditComposer, {
      value: '',
      features: ['edit_mask'],
      photo,
      several: true,
      masked: true,
      batchCount: 3,
      paintedCount: 1,
    });
    const paintedBtn = screen.getByRole('button', { name: 'Painted area' });
    expect(paintedBtn.getAttribute('title')).toBe(
      'Painted on 1 of 3 photos. Each of those changes only inside its paint; the others are edited whole.',
    );

    await rerender({
      value: '',
      features: ['edit_mask'],
      photo,
      several: true,
      masked: true,
      batchCount: 5,
      paintedCount: 2,
    });
    expect(screen.getByRole('button', { name: 'Painted area' }).getAttribute('title')).toBe(
      'Painted on 2 of 5 photos. Each of those changes only inside its paint; the others are edited whole.',
    );
  });
});

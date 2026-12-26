// @vitest-environment jsdom

import { render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import RecipesMenu from './RecipesMenu.svelte';
import { demoSnapshot } from './lib/demo';
import type { Recipe } from './lib/types';

function makeRecipe(id: string, name: string, overrides: Partial<Recipe> = {}): Recipe {
  return {
    id,
    name,
    task: 'upscale',
    model_id: 'localsr_quick_x4_v1',
    output_scale: 4,
    tile_size: 256,
    halo: 32,
    precision: 'fp16',
    safe_memory: false,
    ...overrides,
  };
}

describe('Recipes menu', () => {
  it('shows names with plan lines, no Delete buttons, and opens the library on Browse recipes…', async () => {
    const user = userEvent.setup();
    const { catalog } = demoSnapshot();
    const openRecipesLibrary = vi.fn();
    const onClose = vi.fn();
    const recipes = [
      makeRecipe('r1', 'Phone photos', {
        fixes: ['jpeg', 'noise'],
        stages: [
          { kind: 'deblock', model_id: 'fbcnn_color', fix: 'jpeg' },
          { kind: 'restore', model_id: 'denoise_realplksr_1x', fix: 'noise' },
          { kind: 'upscale', model_id: 'localsr_quick_x4_v1' },
        ],
      }),
      makeRecipe('r2', 'Clean noise', {
        task: 'denoise',
        output_scale: 1,
        model_id: 'denoise_realplksr_1x',
        fixes: ['noise'],
        stages: [{ kind: 'restore', model_id: 'denoise_realplksr_1x', fix: 'noise' }],
      }),
      makeRecipe('r3', 'Quick 2x', { output_scale: 2 }),
    ];

    render(RecipesMenu, {
      props: {
        recipes,
        catalog,
        pins: ['r1'],
        recent: [],
        activeRecipeIds: new Set(['r2']),
        selectedMediaKind: 'image',
        canSave: true,
        recipeName: '',
        recipeEditorOpen: false,
        openRecipeEditor: vi.fn(async () => {}),
        openRecipesLibrary,
        applyRecipe: vi.fn(),
        addRecipe: vi.fn(async () => {}),
        onClose,
      },
    });

    const first = screen.getByRole('button', { name: /^Phone photos/ });
    expect(first.textContent).toContain('JPEG → Noise → Upscale 4×');
    expect(first.querySelector('.recipe-pin svg')).not.toBeNull();
    expect(screen.getByRole('button', { name: /^Clean noise/ }).textContent).toContain('Noise');
    expect(screen.getByRole('button', { name: /^Quick 2x/ }).textContent).toContain('Upscale 2×');
    expect(screen.queryByRole('button', { name: /^Delete / })).toBeNull();

    await user.click(screen.getByRole('button', { name: 'Browse recipes…' }));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(openRecipesLibrary).toHaveBeenCalledTimes(1);
  });

  it('gives a cut Edit instruction in full as the tooltip of its row (C9)', () => {
    const { catalog } = demoSnapshot();
    const prompt =
      'Replace the grey sky with a warm sunset, keep the water and the boat exactly as they are';
    render(RecipesMenu, {
      props: {
        recipes: [makeRecipe('e1', 'Sunset', { task: 'edit', edit_prompt: prompt })],
        catalog,
        activeRecipeIds: new Set<string>(),
        selectedMediaKind: 'image',
        canSave: true,
        recipeName: '',
        recipeEditorOpen: false,
        openRecipeEditor: vi.fn(async () => {}),
        openRecipesLibrary: vi.fn(),
        applyRecipe: vi.fn(),
        addRecipe: vi.fn(async () => {}),
        onClose: vi.fn(),
      },
    });
    const row = screen.getByRole('button', { name: /^Sunset/ });
    expect(row.textContent).toContain('…');
    expect(row.getAttribute('title')).toBe(`Edit · ${prompt}`);
  });

  it('shows Update with the recipe name, and disables Save with the limit wording at 100', async () => {
    const user = userEvent.setup();
    const { catalog } = demoSnapshot();
    const updateRecipe = vi.fn(async () => {});
    const recipes = Array.from({ length: 100 }, (_, index) =>
      makeRecipe(`r${index}`, `R ${index}`),
    );
    render(RecipesMenu, {
      props: {
        recipes,
        catalog,
        activeRecipeIds: new Set<string>(),
        selectedMediaKind: 'image',
        canSave: true,
        recipeName: '',
        recipeEditorOpen: false,
        openRecipeEditor: vi.fn(async () => {}),
        openRecipesLibrary: vi.fn(),
        applyRecipe: vi.fn(),
        addRecipe: vi.fn(async () => {}),
        updatableRecipe: recipes[0],
        updateRecipe,
        onClose: vi.fn(),
      },
    });
    const save = screen.getByRole('button', {
      name: 'Save current as recipe…',
    }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    expect(save.title).toBe('100 recipes is the limit. Delete one in Browse recipes… first.');
    await user.click(screen.getByRole('button', { name: 'Update “R 0”' }));
    expect(updateRecipe).toHaveBeenCalledTimes(1);
  });

  it('disables Update with a media-type hint when the updatable recipe belongs to another media kind', async () => {
    const { catalog } = demoSnapshot();
    const photoRecipe = makeRecipe('r-photo', 'Phone photos', { task: 'upscale' });
    const videoRecipe = makeRecipe('r-video', 'VHS tape', { task: 'video' });

    const { rerender } = render(RecipesMenu, {
      props: {
        recipes: [photoRecipe, videoRecipe],
        catalog,
        activeRecipeIds: new Set<string>(),
        selectedMediaKind: 'video',
        canSave: true,
        recipeName: '',
        recipeEditorOpen: false,
        openRecipeEditor: vi.fn(async () => {}),
        openRecipesLibrary: vi.fn(),
        applyRecipe: vi.fn(),
        addRecipe: vi.fn(async () => {}),
        updatableRecipe: photoRecipe,
        updateRecipe: vi.fn(async () => {}),
        onClose: vi.fn(),
      },
    });
    const updatePhoto = screen.getByRole('button', {
      name: 'Update “Phone photos”',
    }) as HTMLButtonElement;
    expect(updatePhoto.disabled).toBe(true);
    expect(updatePhoto.title).toBe('Select a photo first.');

    await rerender({
      recipes: [photoRecipe, videoRecipe],
      catalog,
      activeRecipeIds: new Set<string>(),
      selectedMediaKind: 'image',
      canSave: true,
      recipeName: '',
      recipeEditorOpen: false,
      openRecipeEditor: vi.fn(async () => {}),
      openRecipesLibrary: vi.fn(),
      applyRecipe: vi.fn(),
      addRecipe: vi.fn(async () => {}),
      updatableRecipe: videoRecipe,
      updateRecipe: vi.fn(async () => {}),
      onClose: vi.fn(),
    });
    const updateVideo = screen.getByRole('button', {
      name: 'Update “VHS tape”',
    }) as HTMLButtonElement;
    expect(updateVideo.disabled).toBe(true);
    expect(updateVideo.title).toBe('Select a video first.');
  });

  it('a recipe cannot be saved without a name', async () => {
    const user = userEvent.setup();
    const { catalog } = demoSnapshot();
    const addRecipe = vi.fn(async () => {});
    render(RecipesMenu, {
      props: {
        recipes: [makeRecipe('r1', 'Phone photos')],
        catalog,
        activeRecipeIds: new Set<string>(),
        selectedMediaKind: 'image',
        canSave: true,
        recipeName: '',
        recipeEditorOpen: false,
        openRecipeEditor: vi.fn(async () => {}),
        openRecipesLibrary: vi.fn(),
        applyRecipe: vi.fn(),
        addRecipe,
        onClose: vi.fn(),
      },
    });

    await user.click(screen.getByRole('button', { name: 'Save current as recipe…' }));
    const input = screen.getByRole('textbox', { name: 'Recipe name' }) as HTMLInputElement;
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(input.value).toBe('My Recipe 2');
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe('My Recipe 2'.length);
    expect(save.disabled).toBe(false);

    await user.clear(input);
    expect(save.disabled).toBe(true);
    expect(save.title).toBe('Give the recipe a name.');

    await user.type(input, '   ');
    expect(save.disabled).toBe(true);
    expect(save.title).toBe('Give the recipe a name.');
    await user.keyboard('{Enter}');
    expect(addRecipe).not.toHaveBeenCalled();

    await user.clear(input);
    await user.type(input, 'Portrait');
    expect(save.disabled).toBe(false);
    expect(save.title).toBe('');
    await user.click(save);
    expect(addRecipe).toHaveBeenCalledTimes(1);
  });
});

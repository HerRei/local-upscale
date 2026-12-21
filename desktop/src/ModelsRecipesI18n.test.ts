// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import CustomEditModelModal from './CustomEditModelModal.svelte';
import ModelCredit from './ModelCredit.svelte';
import ModelExample from './ModelExample.svelte';
import ModelLibrary from './ModelLibrary.svelte';
import ModelPicker from './ModelPicker.svelte';
import ModelSizes from './ModelSizes.svelte';
import RecipesLibrary from './RecipesLibrary.svelte';
import RecipesMenu from './RecipesMenu.svelte';
import { demoSnapshot } from './lib/demo';
import { EXAMPLES, exampleCaption } from './lib/examples';
import { formatFactMemory, formatSizeNeed, quantBlurb, type SizeLine } from './lib/families';
import { resetLocaleForTests, setLocalePreference } from './lib/i18n';
import { legacyInfo, strictFaithfulInfo } from './lib/legacyModels';
import { pickerOptions } from './lib/modelPicker';
import { hardwareBundleEstimate, referenceFor, timeBasisText, timesHead } from './lib/modelTime';
import { keptTrialSettings, trialIncompatibility, trialTime } from './lib/modelTrials';
import {
  creativityLabel,
  photoModelNeeds,
  photoModelPlanNote,
  photoModelRequirement,
  photoModelUnavailable,
} from './lib/photoBundles';
import { duplicateName, nextRecipeName, recipeDetails, recipePlanLine } from './lib/recipeList';
import type { Recipe } from './lib/types';
import { videoModelSummary, videoModelUnavailable } from './lib/videoEngines';
import { WORKFLOWS } from './lib/workflows';

const PSEUDO_RE = /\[[^\]]+\]/;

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
    quality: 'quick',
    output_format: 'png',
    ...overrides,
  };
}

function makeModelLibraryProps(snapshot = demoSnapshot()) {
  const device = snapshot.capabilities.devices.find((d) => d.id === snapshot.settings.device_id);
  return {
    snapshot,
    settings: snapshot.settings,
    context: {
      task: 'upscale' as const,
      content: 'photo' as const,
      quality: 'quick' as const,
      slot: 'browse' as const,
    },
    device,
    close: vi.fn(),
    useForJob: vi.fn(),
    rememberFix: vi.fn(),
    forgetFix: vi.fn(),
    useEditModel: vi.fn(),
    pin: vi.fn(),
    download: vi.fn(async () => {}),
    importFile: vi.fn(async () => {}),
    remove: vi.fn(async () => {}),
    chooseCustom: vi.fn(async () => {}),
    openLicense: vi.fn(async () => {}),
    openSource: vi.fn(async () => {}),
  };
}

describe('Lane C i18n extraction (Model Library, Recipes, and helpers)', () => {
  beforeEach(() => {
    resetLocaleForTests();
    window.localStorage.setItem('localsr.i18n.pseudo', '1');
    setLocalePreference('pseudo');
  });

  afterEach(() => {
    cleanup();
    window.localStorage.removeItem('localsr.i18n.pseudo');
    resetLocaleForTests();
  });

  it('localizes Lane C lib helpers under pseudo-locale while preserving model names and units', () => {
    const snap = demoSnapshot();
    const quickModel = snap.catalog.models.find((m) => m.model_id === 'localsr_quick_x4_v1')!;

    expect(formatSizeNeed({ min_vram_gb: 8, min_unified_memory_gb: 16 })).toMatch(PSEUDO_RE);
    expect(formatFactMemory({ min_vram_gb: 8, min_unified_memory_gb: 16 })).toMatch(PSEUDO_RE);
    expect(
      quantBlurb({
        kind: 'edit',
        tag: 'Q4_K_M',
        variant: 'Balanced',
        min_vram_gb: 12,
        min_unified_memory_gb: 16,
      }),
    ).toMatch(PSEUDO_RE);

    expect(trialIncompatibility({ ...quickModel, installed: false }, snap.settings)).toMatch(
      PSEUDO_RE,
    );
    expect(trialTime([{ model_id: 'm1', model_label: 'HAT-S', seconds: 12 }])).toMatch(PSEUDO_RE);
    expect(keptTrialSettings({ ...snap.settings, fixes: ['noise'] })).toMatch(PSEUDO_RE);

    expect(creativityLabel(0)).toMatch(PSEUDO_RE);
    expect(
      photoModelPlanNote({ model_id: 'k', admitted: true, uses_host_ram: true } as never),
    ).toMatch(PSEUDO_RE);
    const photoBundle = snap.catalog.photo_models?.[0];
    if (photoBundle) {
      expect(photoModelNeeds(photoBundle, 'mps')).toMatch(PSEUDO_RE);
      expect(photoModelRequirement(photoBundle, 'mps')).toMatch(PSEUDO_RE);
      const unavail = photoModelUnavailable(photoBundle, null, snap.capabilities, 'mps');
      expect(unavail?.reason).toMatch(PSEUDO_RE);
      expect(unavail?.tag).toMatch(PSEUDO_RE);
      expect(unavail?.reason).toContain('Kandinsky ImageSR');
    }

    const videoModel = snap.catalog.video_models[0];
    if (videoModel) {
      const vUnavail = videoModelUnavailable(videoModel, null, snap.capabilities, 'cpu');
      expect(vUnavail?.reason).toMatch(PSEUDO_RE);
      expect(videoModelSummary(videoModel)).toMatch(PSEUDO_RE);
    }

    expect(nextRecipeName([])).toMatch(PSEUDO_RE);
    expect(duplicateName('Portraits', [])).toMatch(PSEUDO_RE);
    const rec = makeRecipe('r1', 'Portraits');
    expect(recipePlanLine(rec, snap.catalog)).toMatch(PSEUDO_RE);
    const details = recipeDetails(rec, snap, snap.settings);
    expect(details.quality).toMatch(PSEUDO_RE);
    expect(details.run).toMatch(PSEUDO_RE);

    expect(strictFaithfulInfo('hat_s_x4')?.summary).toMatch(PSEUDO_RE);
    expect(legacyInfo('span_photo_x4')?.reason).toMatch(PSEUDO_RE);

    expect(timesHead('photos', false)).toMatch(PSEUDO_RE);
    expect(referenceFor({ native_scale: 4 }).job).toMatch(PSEUDO_RE);
    expect(timeBasisText(undefined, 'Apple M1 Pro', '')).toMatch(PSEUDO_RE);
    expect(
      hardwareBundleEstimate('photo_bundle', 'kandinsky_imagesr_2_q8', 'mps', 'Apple M1 Pro')
        ?.basisText,
    ).toMatch(PSEUDO_RE);

    const ex = EXAMPLES[0];
    expect(exampleCaption({ example: ex, borrowed: false }, snap.catalog.models)).toMatch(
      PSEUDO_RE,
    );

    const picked = pickerOptions({
      models: [quickModel],
      quickId: quickModel.model_id,
      chosenId: quickModel.model_id,
      device: snap.capabilities.devices[0],
      scale: 4,
    });
    expect(picked[0].role).toMatch(PSEUDO_RE);
  });

  it('renders ModelCredit, ModelPicker, ModelSizes, and ModelExample in pseudo-locale', async () => {
    const snap = demoSnapshot();
    const model = snap.catalog.models.find((m) => m.model_id === 'realplksr_nomoswebphoto_x4')!;

    const credit = render(ModelCredit, {
      model: { ...model, installed: false },
      openLicense: vi.fn(async () => {}),
      openSource: vi.fn(async () => {}),
    });
    expect(credit.container.textContent).toMatch(PSEUDO_RE);
    expect(credit.container.textContent).toContain('CC BY 4.0');
    expect(credit.container.textContent).toContain('Philip Hofmann');
    expect(credit.container.textContent).not.toContain('used unchanged');
    credit.unmount();

    const picker = render(ModelPicker, {
      options: [
        {
          modelId: 'm1',
          name: 'LocalSR Photo S',
          role: '[Ëṽëŕÿðåÿ þĥöţöš]',
          presets: ['quick', 'best'],
          notes: [],
          chosen: true,
          disabled: false,
          disabledReason: '',
          own: false,
        },
      ],
      menuName: '[Ɱöðëĺ]',
      choose: vi.fn(),
    });
    expect(picker.container.querySelector('.picker-label')?.textContent).toMatch(PSEUDO_RE);
    expect(picker.container.textContent).not.toContain('>Quick<');
    picker.unmount();

    const lines: SizeLine[] = [
      {
        model_id: 's1',
        variant: '[Çöɱþåçţ]',
        tag: 'Q4_K_M',
        download: 4_000_000_000,
        installed: true,
        min_vram_gb: 8,
        min_unified_memory_gb: 16,
        need: '[ĝŕåþĥïçš çåŕð 8 GB+]',
        fit: 'runs',
        kind: 'edit',
      },
      {
        model_id: 's2',
        variant: '[Ƒüĺĺ ðëţåïĺ]',
        tag: 'Q8_0',
        download: 8_000_000_000,
        installed: false,
        min_vram_gb: 16,
        min_unified_memory_gb: 24,
        need: '[ĝŕåþĥïçš çåŕð 16 GB+]',
        fit: 'heavy',
        kind: 'edit',
      },
    ];
    const sizes = render(ModelSizes, {
      lines,
      current: 's1',
      recommendedId: 's1',
      select: vi.fn(),
    });
    expect(sizes.container.querySelector('#sizes-heading')?.textContent).toMatch(PSEUDO_RE);
    expect(sizes.container.textContent).not.toContain('Sizes of this model');
    expect(sizes.container.textContent).not.toContain('Recommended for this computer');
    expect(sizes.container.textContent).not.toContain('More sizes');
    sizes.unmount();

    const example = render(ModelExample, {
      example: EXAMPLES[0],
      caption: '[Ëẋåɱþĺë · 4×]',
      modelLabel: 'HAT-S ×4',
    });
    const aboutBtn = example.container.querySelector('.example-about') as HTMLButtonElement;
    expect(aboutBtn.textContent).toMatch(PSEUDO_RE);
    expect(aboutBtn.textContent).not.toBe('About this picture');
    await fireEvent.click(aboutBtn);
    expect(example.container.querySelector('.example-honest')?.textContent).toMatch(PSEUDO_RE);
    expect(example.container.textContent).not.toContain('Nothing was retouched');
    example.unmount();
  });

  it('renders CustomEditModelModal in pseudo-locale', () => {
    const snap = demoSnapshot();
    const { container } = render(CustomEditModelModal, {
      capabilities: snap.capabilities,
      device: snap.capabilities.devices[0],
      editRuntime: '',
      chooseRuntime: vi.fn(async () => {}),
      saved: vi.fn(async () => {}),
      close: vi.fn(),
    });
    expect(container.querySelector('#custom-edit-title')?.textContent).toMatch(PSEUDO_RE);
    expect(container.textContent).not.toContain('Use your own edit model');
    expect(container.textContent).not.toContain('No file chosen');
    expect(container.textContent).not.toContain('Check and save');
    expect(container.textContent).not.toContain('Select the sd-cli editing runtime');
  });

  it('renders RecipesLibrary and RecipesMenu in pseudo-locale and switches live', async () => {
    const snap = demoSnapshot();
    snap.recipes = [makeRecipe('r1', 'My Portraits')];

    const menu = render(RecipesMenu, {
      recipes: snap.recipes,
      catalog: snap.catalog,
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
    });
    expect(menu.container.querySelector('.recipes-browse')?.textContent).toMatch(PSEUDO_RE);
    expect(menu.container.querySelector('.recipes-save')?.textContent).toMatch(PSEUDO_RE);
    expect(menu.container.textContent).not.toContain('Browse recipes…');
    menu.unmount();

    const lib = render(RecipesLibrary, {
      snapshot: snap,
      settings: snap.settings,
      activeRecipeIds: new Set<string>(),
      selectedMediaKind: 'image',
      workflows: WORKFLOWS,
      initialGroup: 'recommended',
      close: vi.fn(),
      applyRecipe: vi.fn(),
      togglePinRecipe: vi.fn(),
      duplicateRecipe: vi.fn(async () => undefined),
      renameRecipe: vi.fn(async () => true),
      deleteRecipe: vi.fn(async () => true),
    });
    expect(lib.container.querySelector('#recipes-library-title')?.textContent).toMatch(PSEUDO_RE);
    expect(lib.container.textContent).not.toContain('Recommended workflow');
    expect(lib.container.textContent).not.toContain('Use workflow');
    expect(lib.container.textContent).not.toContain(
      'For drawings, anime frames, comics and flat artwork.',
    );

    setLocalePreference('en');
    await Promise.resolve();
    expect(screen.getByRole('heading', { name: 'Recipes' })).toBeTruthy();
    expect(lib.container.textContent).toContain('Recommended workflow');
    expect(lib.container.textContent).toContain(
      'For drawings, anime frames, comics and flat artwork.',
    );
    lib.unmount();
  });

  it('renders ModelLibrary in pseudo-locale, translates descriptions, keeps model names untranslated, and switches live', async () => {
    const snap = demoSnapshot();
    const { container } = render(ModelLibrary, { props: makeModelLibraryProps(snap) });

    expect(container.querySelector('#library-title')?.textContent).toMatch(PSEUDO_RE);
    expect(container.textContent).not.toContain('Model library');
    expect(container.textContent).not.toContain('Upscale photos');
    expect(container.textContent).not.toContain('SHA-256 checked before use');
    // Model proper name stays untranslated while its description is translated.
    expect(container.textContent).toContain('LocalSR Photo');
    const description = container.querySelector('.detail .model-description')?.textContent ?? '';
    expect(description).toMatch(PSEUDO_RE);

    setLocalePreference('en');
    await Promise.resolve();
    expect(container.querySelector('#library-title')?.textContent).toBe('Model library');
    expect(container.textContent).toContain('SHA-256 checked before use');
  });
});

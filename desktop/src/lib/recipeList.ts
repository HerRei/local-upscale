import { customModels, defaultCustomModelName } from './customModels';
import { available } from './comingSoon';
import { editFamilyLabel, editSpeedAddon, editStepsFor, editVariantName } from './editing';
import { outputSummary } from './enhancePanel';
import { fixStageKind, FIX_ROW_LABELS } from './fixStages';
import { formatNumber, translate, type Translator } from './i18n';
import { CREATIVITY_DEFAULT } from './photoBundles';
import {
  activeStepStages,
  displayName,
  fixesOf,
  pendingDownloads,
  resolvePlan,
  type PlanStage,
} from './plan';
import { planLine, slowMotionName } from './planLine';
import { targetLabel } from './targetSize';
import {
  editRecipeLine,
  isRestoreRecipe,
  recipeCreativity,
  recipeFixStages,
  recipeSettingsPatch,
  recipeStepStages,
} from './recipes';
import type { Workflow } from './workflows';
import type {
  AppSnapshot,
  EditModel,
  FixKind,
  FixStageSelection,
  MediaKind,
  Recipe,
  UiSettings,
} from './types';
import { videoModelShortName } from './videoEngines';

export const MAX_RECIPE_PINS = 20;
export const MAX_RECIPE_RECENT = 12;

const MAX_MENU_RECIPES = 6;
const MAX_RECIPE_NAME_LENGTH = 60;

/** What the menu and the search need of a workflow; `Workflow` (workflows.ts) satisfies it. */
export type WorkflowEntry = Pick<Workflow, 'id' | 'name' | 'media'> & {
  planLine?: string;
  modelIds?: string[];
};

export type MenuRow =
  | {
      kind: 'recipe';
      id: string;
      recipe: Recipe;
      pinned: boolean;
      disabled: boolean;
    }
  | {
      kind: 'workflow';
      id: string;
      workflow: WorkflowEntry;
      pinned: boolean;
      disabled: boolean;
    }
  | {
      kind: 'separator';
      id: string;
    };

export interface MenuRowsOptions {
  pins?: readonly string[];
  recent?: readonly string[];
  mediaKind?: MediaKind;
  workflows?: readonly WorkflowEntry[];
}

type CatalogSubset = Pick<AppSnapshot['catalog'], 'models'> &
  Partial<
    Pick<
      AppSnapshot['catalog'],
      'video_models' | 'interpolation_models' | 'audio_models' | 'photo_models'
    >
  >;

export function fitsMediaKind(isVideo: boolean, mediaKind?: MediaKind): boolean {
  if (!mediaKind || mediaKind === 'unknown') return true;
  return isVideo === (mediaKind === 'video');
}

function makePlanStage(
  kind: PlanStage['kind'],
  role: PlanStage['role'],
  label: string,
  fix?: Exclude<FixKind, 'faces'>,
): PlanStage {
  return {
    kind,
    role,
    label,
    installed: true,
    canDownload: false,
    needsFile: false,
    sizeBytes: 0,
    ...(fix ? { fix } : {}),
  };
}

/** Plan-line summary shown beneath a recipe name in the menu and library. */
export function recipePlanLine(
  recipe: Recipe,
  catalog: CatalogSubset,
  tr: Translator = translate,
  uncut = false,
): string {
  if (recipe.task === 'edit') return editRecipeLine(recipe, tr, uncut);
  const restoring = isRestoreRecipe(recipe, catalog);
  const isVideo = recipe.task === 'video';
  const temporalVideo =
    isVideo && Boolean(recipe.video_model_id) && recipe.video_model_id !== 'frame_by_frame';
  const fullCatalog: AppSnapshot['catalog'] = {
    schema_version: 2,
    catalog_revision: '',
    models: catalog.models,
    video_models: [],
    interpolation_models: [],
    audio_models: [],
    photo_models: catalog.photo_models ?? [],
  };

  const stages: PlanStage[] = [];
  let fixStages: FixStageSelection[] = [];
  const stepStages = recipeStepStages(recipe);
  const activeSteps = activeStepStages(
    { task: recipe.task, step_stages: stepStages },
    temporalVideo,
  );
  for (const { step, placement } of activeSteps) {
    if (placement === 'before_fixes') {
      stages.push(makePlanStage(step.id as PlanStage['kind'], 'step', step.label));
    }
  }
  if (!temporalVideo) {
    fixStages = recipeFixStages(recipe, fullCatalog);
    if (fixStages.length === 0 && !recipe.stages?.length && recipe.fixes?.length) {
      fixStages = recipe.fixes
        .filter((fix): fix is Exclude<FixKind, 'faces'> => fix !== 'faces')
        .map((fix) => ({ fix, model_id: '' }));
    }

    if (restoring && fixStages.length === 0) {
      if (recipe.model_id === '__custom__') {
        stages.push(makePlanStage('restore', 'primary', 'Fix'));
      } else if (!recipe.stages && recipe.model_id) {
        const model = available(catalog.models).find((entry) => entry.model_id === recipe.model_id);
        if (model && model.native_scale === 1) {
          const fix = fixesOf(model).find(
            (candidate): candidate is Exclude<FixKind, 'faces'> => candidate !== 'faces',
          );
          if (fix) {
            stages.push(
              makePlanStage(fixStageKind(model, fix), 'primary', FIX_ROW_LABELS[fix], fix),
            );
          } else {
            stages.push(makePlanStage('restore', 'primary', 'Fix'));
          }
        }
      }
    } else {
      for (const selection of fixStages) {
        const model = available(catalog.models).find(
          (entry) => entry.model_id === selection.model_id,
        );
        stages.push(
          makePlanStage(
            fixStageKind(model, selection.fix),
            'fix',
            FIX_ROW_LABELS[selection.fix],
            selection.fix,
          ),
        );
      }
    }
  }

  if (!restoring) {
    const kind = isVideo ? 'video' : 'upscale';
    const label =
      isVideo && recipe.video_target_resolution
        ? 'Upscale'
        : !isVideo && recipe.target_size
          ? targetLabel(recipe.target_size)
          : `Upscale ×${recipe.output_scale}`;
    const bundle = isVideo
      ? undefined
      : available(catalog.photo_models ?? []).find((entry) => entry.model_id === recipe.model_id);
    stages.push(
      bundle
        ? { ...makePlanStage(kind, 'primary', label), photoModel: bundle }
        : makePlanStage(kind, 'primary', label),
    );
  }
  for (const { step, placement } of activeSteps) {
    if (placement === 'after_primary') {
      stages.push(makePlanStage(step.id as PlanStage['kind'], 'step', step.label));
    }
  }

  const slow =
    isVideo &&
    !temporalVideo &&
    Boolean(recipe.video_slow_motion) &&
    (recipe.video_interpolation === 'x2' || recipe.video_interpolation === 'x4');
  if (isVideo) {
    if (!temporalVideo && recipe.deflicker) {
      stages.push(makePlanStage('deflicker', 'step', 'De-flicker'));
    }
    if (!temporalVideo && recipe.video_interpolation && recipe.video_interpolation !== 'off') {
      const interp = makePlanStage('interpolate', 'interpolate', 'Interpolate');
      if (recipe.video_interpolation_order === 'before_upscale') stages.unshift(interp);
      else stages.push(interp);
    }
    if (recipe.video_clean_audio && !slow) {
      stages.unshift(makePlanStage('audio_denoise', 'audio_denoise', 'Clean up audio'));
    }
  }

  const names = planLine(
    stages,
    {
      task: recipe.task,
      output_scale: recipe.output_scale,
      target_size: recipe.target_size,
      video_target_resolution: recipe.video_target_resolution,
      video_interpolation: recipe.video_interpolation || 'off',
      video_slow_motion: slow,
      fix_stages: fixStages,
      step_stages: stepStages,
      primary_params: { creativity: recipeCreativity(recipe) ?? CREATIVITY_DEFAULT },
    },
    isVideo ? { kind: 'video' } : { kind: 'image' },
    {},
    tr,
  );
  return names.length > 0 ? names.join(' → ') : tr('recipes.plan.sameSize');
}

/** Build the Recipes popover rows according to pins, recents, and media kind. */
export function menuRows(recipes: readonly Recipe[], options: MenuRowsOptions = {}): MenuRow[] {
  const { pins = [], recent = [], mediaKind, workflows = [] } = options;

  type Entry =
    | { kind: 'recipe'; id: string; recipe: Recipe; isVideo: boolean }
    | { kind: 'workflow'; id: string; workflow: WorkflowEntry; isVideo: boolean };

  const entries: Entry[] = recipes.map((recipe) => ({
    kind: 'recipe',
    id: recipe.id,
    recipe,
    isVideo: recipe.task === 'video',
  }));
  const seenEntryIds = new Set(entries.map((entry) => entry.id));
  const pinSetRaw = new Set(pins);

  for (const workflow of workflows) {
    if (pinSetRaw.has(workflow.id) && !seenEntryIds.has(workflow.id)) {
      seenEntryIds.add(workflow.id);
      entries.push({
        kind: 'workflow',
        id: workflow.id,
        workflow,
        isVideo: workflow.media === 'video',
      });
    }
  }

  if (entries.length === 0) {
    return workflows
      .filter((workflow) => fitsMediaKind(workflow.media === 'video', mediaKind))
      .map((workflow) => ({
        kind: 'workflow',
        id: workflow.id,
        workflow,
        pinned: false,
        disabled: false,
      }));
  }

  const byId = new Map(entries.map((entry) => [entry.id, entry]));
  const pinnedIds: string[] = [];
  const pinnedSet = new Set<string>();
  for (const id of pins) {
    if (!pinnedSet.has(id) && byId.has(id)) {
      pinnedSet.add(id);
      pinnedIds.push(id);
    }
  }

  const toRow = (entry: Entry, pinned: boolean): MenuRow =>
    entry.kind === 'recipe'
      ? {
          kind: 'recipe',
          id: entry.id,
          recipe: entry.recipe,
          pinned,
          disabled: !fitsMediaKind(entry.isVideo, mediaKind),
        }
      : {
          kind: 'workflow',
          id: entry.id,
          workflow: entry.workflow,
          pinned,
          disabled: !fitsMediaKind(entry.isVideo, mediaKind),
        };

  if (entries.length <= MAX_MENU_RECIPES) {
    const pinnedRows = pinnedIds.map((id) => toRow(byId.get(id)!, true));
    const restRows = entries
      .filter((entry) => !pinnedSet.has(entry.id))
      .map((entry) => toRow(entry, false));
    return [...pinnedRows, ...restRows];
  }

  const pinnedRows = pinnedIds.slice(0, MAX_MENU_RECIPES).map((id) => toRow(byId.get(id)!, true));
  const remaining = MAX_MENU_RECIPES - pinnedRows.length;
  const recentRows: MenuRow[] = [];
  const seenRecent = new Set<string>();

  for (const id of recent) {
    if (recentRows.length >= remaining) break;
    if (seenRecent.has(id) || pinnedSet.has(id)) continue;
    seenRecent.add(id);
    const entry = byId.get(id);
    if (!entry || !fitsMediaKind(entry.isVideo, mediaKind)) continue;
    recentRows.push(toRow(entry, false));
  }

  // Nothing pinned and nothing recent that fits: show the first fitting entries in saved order
  // instead of an empty menu.
  if (pinnedRows.length === 0 && recentRows.length === 0) {
    return entries
      .filter((entry) => fitsMediaKind(entry.isVideo, mediaKind))
      .slice(0, MAX_MENU_RECIPES)
      .map((entry) => toRow(entry, false));
  }

  if (pinnedRows.length > 0 && recentRows.length > 0) {
    return [...pinnedRows, { kind: 'separator', id: 'menu-separator' }, ...recentRows];
  }
  return [...pinnedRows, ...recentRows];
}

function catalogModelNames(catalog: CatalogSubset, modelIds: readonly string[]): string[] {
  const names: string[] = [];
  for (const id of modelIds) {
    if (!id || id === 'frame_by_frame' || id === '__custom__') continue;
    const image = available(catalog.models).find((entry) => entry.model_id === id);
    if (image) {
      names.push(displayName(image));
      continue;
    }
    const video = [
      ...available(catalog.video_models ?? []),
      ...available(catalog.photo_models ?? []),
    ].find((entry) => entry.model_id === id);
    if (video) {
      names.push(videoModelShortName(video));
      continue;
    }
    const extra = [
      ...available(catalog.interpolation_models ?? []),
      ...available(catalog.audio_models ?? []),
    ].find((entry) => entry.model_id === id);
    if (extra) names.push(extra.name.split(' — ')[0]);
  }
  return names;
}

function isRecipeItem(item: Recipe | WorkflowEntry): item is Recipe {
  return 'task' in item;
}

/** The edit model's name in the library: `Qwen Image Edit 2511 · Compact`. */
function editModelLabel(model: EditModel, tr: Translator = translate): string {
  return model.model_id === '__custom__'
    ? tr('modelLibrary.edit.yourOwnModel')
    : `${editFamilyLabel(model.family)} · ${editVariantName(model, tr)}`;
}

/**
 * Match recipes or workflows where every typed word appears in name, plan line, or models. An
 * Edit recipe matches its whole instruction and its model's names (`editModels`).
 */
export function searchRecipes<T extends Recipe | WorkflowEntry>(
  items: readonly T[],
  query: string,
  catalog: CatalogSubset,
  editModels: readonly EditModel[] = [],
  tr: Translator = translate,
): T[] {
  const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return [...items];

  return items.filter((item) => {
    let text: string;
    if (isRecipeItem(item) && item.task === 'edit') {
      const model = editModels.find((entry) => entry.model_id === item.edit_model_id);
      text = [
        item.name,
        item.edit_prompt ?? '',
        ...(model ? [model.name, editModelLabel(model, tr)] : []),
      ]
        .join(' ')
        .toLowerCase();
    } else if (isRecipeItem(item)) {
      const ids = new Set<string>();
      for (const stage of item.stages ?? []) {
        if (stage.model_id) ids.add(stage.model_id);
      }
      for (const stage of item.step_stages ?? []) {
        if (stage.model_id) ids.add(stage.model_id);
      }
      if (item.model_id) ids.add(item.model_id);
      if (item.video_model_id) ids.add(item.video_model_id);
      if (item.video_clean_audio && item.video_audio_model) ids.add(item.video_audio_model);
      text = [item.name, recipePlanLine(item, catalog, tr), ...catalogModelNames(catalog, [...ids])]
        .join(' ')
        .toLowerCase();
    } else {
      text = [item.name, item.planLine ?? '', ...catalogModelNames(catalog, item.modelIds ?? [])]
        .join(' ')
        .toLowerCase();
    }
    return words.every((word) => text.includes(word));
  });
}

/** Order entries with pins in pin order, then recent in use order, then by name. */
export function sortRecipes<T extends { id: string; name: string }>(
  items: readonly T[],
  pins: readonly string[] = [],
  recent: readonly string[] = [],
): T[] {
  const pinIndex = new Map<string, number>();
  pins.forEach((id, index) => {
    if (!pinIndex.has(id)) pinIndex.set(id, index);
  });
  const recentIndex = new Map<string, number>();
  recent.forEach((id, index) => {
    if (!recentIndex.has(id)) recentIndex.set(id, index);
  });

  return [...items].sort((left, right) => {
    const leftPin = pinIndex.get(left.id);
    const rightPin = pinIndex.get(right.id);
    if (leftPin !== undefined || rightPin !== undefined) {
      if (leftPin === undefined) return 1;
      if (rightPin === undefined) return -1;
      return leftPin - rightPin;
    }

    const leftRecent = recentIndex.get(left.id);
    const rightRecent = recentIndex.get(right.id);
    if (leftRecent !== undefined || rightRecent !== undefined) {
      if (leftRecent === undefined) return 1;
      if (rightRecent === undefined) return -1;
      return leftRecent - rightRecent;
    }

    return (
      left.name.localeCompare(right.name, undefined, { sensitivity: 'base' }) ||
      left.name.localeCompare(right.name) ||
      left.id.localeCompare(right.id)
    );
  });
}

/** Default name when opening the recipe save field: `My Recipe 1`, `My Recipe 2`, ... */
export function nextRecipeName(
  existing: readonly (string | { name: string })[],
  tr: Translator = translate,
): string {
  const used = new Set(
    existing.map((item) => (typeof item === 'string' ? item : item.name).trim().toLowerCase()),
  );
  let count = existing.length + 1;
  while (
    used.has(
      tr('recipes.defaultName', {
        count: formatNumber(count, { useGrouping: false }),
      }).toLowerCase(),
    )
  ) {
    count += 1;
  }
  return tr('recipes.defaultName', { count: formatNumber(count, { useGrouping: false }) });
}

/** Generate "<name> copy", "<name> copy 2", ... capped to the host's 60-character limit. */
export function duplicateName(
  name: string,
  existing: readonly (string | { name: string })[],
  tr: Translator = translate,
): string {
  const used = new Set(
    existing.map((item) => (typeof item === 'string' ? item : item.name).trim().toLowerCase()),
  );
  const trimmed = name.trim();
  const base =
    trimmed.replace(/ copy(?: \d+)?$/i, '').trim() || trimmed || tr('recipes.defaultBaseName');
  for (let count = 1; ; count += 1) {
    const template =
      count === 1
        ? tr('recipes.copyName', { name: '' })
        : tr('recipes.copyNameNumbered', {
            name: '',
            count: formatNumber(count, { useGrouping: false }),
          });
    const maxHead = Math.max(1, MAX_RECIPE_NAME_LENGTH - template.length);
    const head = base.slice(0, maxHead).trimEnd();
    const candidate =
      count === 1
        ? tr('recipes.copyName', { name: head })
        : tr('recipes.copyNameNumbered', {
            name: head,
            count: formatNumber(count, { useGrouping: false }),
          });
    if (!used.has(candidate.toLowerCase())) return candidate;
  }
}

/** Prepend an applied recipe or workflow id to the recent list, keeping at most 12 unique ids. */
export function recordUse(
  recent: readonly string[] | undefined,
  id: string,
  limit = MAX_RECIPE_RECENT,
): string[] {
  const unique = [...new Set(recent ?? [])];
  if (!id) return unique.slice(0, limit);
  return [id, ...unique.filter((entry) => entry !== id)].slice(0, limit);
}

/** Add or remove an id in pin order, keeping at most 20 unique pins. */
export function togglePin(
  pins: readonly string[] | undefined,
  id: string,
  limit = MAX_RECIPE_PINS,
): string[] {
  const unique = [...new Set(pins ?? [])];
  if (unique.includes(id)) return unique.filter((entry) => entry !== id);
  if (!id || unique.length >= limit) return unique.slice(0, limit);
  return [...unique, id];
}

export interface RecipeDetailStep {
  name: string;
  modelName: string;
  downloadBytes: number;
  needsFile: boolean;
}

export interface RecipeDetails {
  steps: RecipeDetailStep[];
  output: string;
  quality: string;
  run: string;
  downloadBytes: number;
}

function recipeStagesForDetail(
  recipe: Recipe,
  snapshot: AppSnapshot,
  settings: UiSettings,
): { previewSettings: UiSettings; stages: PlanStage[] } {
  const patch = recipeSettingsPatch(recipe, snapshot, settings);
  const previewSettings: UiSettings = { ...settings, ...patch };
  const restoring = isRestoreRecipe(recipe, snapshot.catalog);
  if (restoring && previewSettings.fix_stages.length === 0 && !recipe.stages?.length) {
    if (recipe.fixes?.length) {
      const fixes = recipe.fixes.filter((fix): fix is Exclude<FixKind, 'faces'> => fix !== 'faces');
      previewSettings.fix_stages = fixes.map((fix, index) => ({
        fix,
        model_id: index === fixes.length - 1 ? previewSettings.selected_model_id : '',
      }));
      previewSettings.fixes = fixes;
    } else if (
      previewSettings.selected_model_id &&
      previewSettings.selected_model_id !== '__custom__'
    ) {
      const model = available(snapshot.catalog.models).find(
        (entry) => entry.model_id === previewSettings.selected_model_id,
      );
      if (model && model.native_scale === 1) {
        const fix = fixesOf(model).find(
          (candidate): candidate is Exclude<FixKind, 'faces'> => candidate !== 'faces',
        );
        if (fix) {
          previewSettings.fix_stages = [{ fix, model_id: model.model_id }];
          previewSettings.fixes = [fix];
        }
      }
    }
  }
  const usingTemporalVideo =
    previewSettings.task === 'video' &&
    Boolean(previewSettings.selected_video_model_id) &&
    previewSettings.selected_video_model_id !== 'frame_by_frame';
  const selectedVideoModel = usingTemporalVideo
    ? available(snapshot.catalog.video_models).find(
        (entry) => entry.model_id === previewSettings.selected_video_model_id,
      )
    : undefined;
  const stages = resolvePlan(snapshot, previewSettings, {
    usingTemporalVideo,
    selectedVideoModel,
    stepModels: snapshot.edit?.step_models ?? [],
    features: snapshot.engine?.features ?? [],
    maskedSteps: (previewSettings.step_stages ?? []).map((stage) => stage.step),
  });
  return { previewSettings, stages };
}

function stageModelLabel(stage: PlanStage, previewSettings: UiSettings, tr: Translator): string {
  if (stage.model) return displayName(stage.model);
  if (stage.photoModel) return stage.photoModel.name;
  if (stage.editModel) return editModelLabel(stage.editModel, tr);
  if (stage.videoModel) return videoModelShortName(stage.videoModel);
  if (stage.interpolationModel) return stage.interpolationModel.name.split(' — ')[0];
  if (stage.audioModel) return stage.audioModel.name.split(' — ')[0];
  if (stage.custom !== undefined) {
    return stage.custom
      ? (customModels(previewSettings).find((model) => model.path === stage.custom)?.name ??
          defaultCustomModelName(stage.custom))
      : tr('modelLibrary.own.label');
  }
  if (stage.missing) return tr('recipes.step.noModelForFix');
  return '';
}

interface EditRecipeStep {
  model: EditModel | undefined;
  addon: EditModel | undefined;
  step: RecipeDetailStep;
}

/**
 * The one step of an Edit recipe: its bundle from `snapshot.edit` and, in Quick, the Lightning
 * add-on, with what is still to download.
 */
function editRecipeStep(
  recipe: Recipe,
  snapshot: AppSnapshot,
  tr: Translator = translate,
): EditRecipeStep {
  const custom = recipe.edit_model_id === '__custom__';
  const model = custom
    ? (snapshot.edit.custom_model ?? undefined)
    : available(snapshot.edit.models).find((entry) => entry.model_id === recipe.edit_model_id);
  const addon =
    recipe.edit_speed === 'lightning'
      ? editSpeedAddon(model, snapshot.edit.addons, snapshot.engine?.features ?? [])
      : undefined;
  const missing = (entry: EditModel | undefined): number =>
    entry && !entry.installed
      ? entry.total_size_bytes || entry.files.reduce((total, file) => total + file.size_bytes, 0)
      : 0;
  return {
    model,
    addon,
    step: {
      name: tr('statusBar.action.edit'),
      modelName: custom
        ? tr('modelLibrary.edit.yourOwnModel')
        : model
          ? editModelLabel(model, tr)
          : tr('recipes.step.noLongerListed'),
      downloadBytes: custom ? 0 : missing(model) + missing(addon),
      needsFile: custom && !model?.installed,
    },
  };
}

/** `512 px · Lightning · 4 steps · Seed 42`: the saved size, Lightning when active, the steps, the seed. */
function editRecipeRun(
  recipe: Recipe,
  model: EditModel | undefined,
  addon: EditModel | undefined,
  tr: Translator,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  const lightningOn = recipe.edit_speed === 'lightning' && Boolean(addon);
  const steps = model
    ? editStepsFor({ edit_steps: recipe.edit_steps ?? 0 }, model, recipe.edit_speed ?? null, addon)
    : recipe.edit_steps || 0;
  return [
    recipe.edit_max_dimension ? `${fmtInt(recipe.edit_max_dimension)} px` : '',
    lightningOn ? tr('modelLibrary.edit.lightning') : '',
    steps ? tr('modelExample.partnerSteps', { count: steps, formatted: fmtInt(steps) }) : '',
    recipe.edit_seed !== undefined
      ? tr('recipes.run.seed', { seed: fmtInt(recipe.edit_seed) })
      : '',
  ]
    .filter(Boolean)
    .join(' · ');
}

/** Total missing downloadable model bytes for a saved recipe. */
export function recipeMissingBytes(
  recipe: Recipe,
  snapshot: AppSnapshot,
  settings: UiSettings,
): number {
  if (recipe.task === 'edit') return editRecipeStep(recipe, snapshot).step.downloadBytes;
  const { stages } = recipeStagesForDetail(recipe, snapshot, settings);
  return pendingDownloads(stages).bytes;
}

/** Structured details shown in the Recipes library detail pane for a saved recipe. */
export function recipeDetails(
  recipe: Recipe,
  snapshot: AppSnapshot,
  settings: UiSettings,
  tr: Translator = translate,
): RecipeDetails {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  if (recipe.task === 'edit') {
    const { model, addon, step } = editRecipeStep(recipe, snapshot, tr);
    return {
      steps: [step],
      // An edit writes a PNG beside the others in Save to; a recipe does not choose it.
      output: '',
      quality: '',
      run: editRecipeRun(recipe, model, addon, tr),
      downloadBytes: step.downloadBytes,
    };
  }
  const { previewSettings, stages } = recipeStagesForDetail(recipe, snapshot, settings);
  const names = planLine(
    stages,
    previewSettings,
    recipe.task === 'video' ? { kind: 'video' } : { kind: 'image' },
    {},
    tr,
  );
  const steps: RecipeDetailStep[] = stages.map((stage, index) => ({
    name: names[index] ?? stage.label,
    modelName: stageModelLabel(stage, previewSettings, tr),
    downloadBytes: !stage.installed && stage.canDownload ? stage.sizeBytes : 0,
    needsFile: !stage.installed && stage.needsFile,
  }));
  const downloadBytes = pendingDownloads(stages).bytes;
  const output = outputSummary(previewSettings, {
    includeFolder: false,
    slowMotion:
      slowMotionName(previewSettings, tr) !== null &&
      stages.some((stage) => stage.kind === 'interpolate'),
    preservingHdr:
      previewSettings.task === 'video' && previewSettings.video_hdr_mode === 'preserve',
  });
  const quality =
    recipe.quality === 'quick'
      ? tr('benchmark.role.quick')
      : recipe.quality === 'best'
        ? tr('benchmark.role.best')
        : tr('recipes.quality.custom');
  const precision =
    recipe.precision === 'auto' ? tr('recipes.precision.auto') : recipe.precision.toUpperCase();
  const run = [
    tr('recipes.run.tile', { size: fmtInt(recipe.tile_size) }),
    tr('recipes.run.halo', { size: fmtInt(recipe.halo) }),
    precision,
    recipe.safe_memory ? tr('recipes.run.safeMemory') : '',
  ]
    .filter(Boolean)
    .join(' · ');
  return { steps, output, quality, run, downloadBytes };
}

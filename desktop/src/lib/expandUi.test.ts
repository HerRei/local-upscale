import { describe, expect, it } from 'vitest';
import type { PlanStage } from './plan';
import type { EditModel } from './types';
import {
  expandPhotoModelMissing,
  expandPreviewFlag,
  expandAddonOf,
  expandCannotLine,
  expandRunKey,
  expandSizeLine,
  plannedRoom,
  modelCanExpand,
  tryAnotherOffered,
  viewMargin,
  withExpandStage,
} from './expandUi';

const addon = {
  model_id: 'flux2_klein_4b_expand',
  kind: 'task_addon',
  task: 'expand',
  family: 'flux2-klein-4b',
  installed: false,
  total_size_bytes: 76_038_936,
  automated_download_allowed: true,
  default_steps: 4,
} as unknown as EditModel;
const lightning = {
  model_id: 'flux2_klein_4b_lightning',
  kind: 'speed_addon',
  speed: 'lightning',
  family: 'flux2-klein-4b',
} as unknown as EditModel;
const stage = (kind: PlanStage['kind']): PlanStage =>
  ({ kind, role: kind === 'edit' ? 'primary' : 'step', label: kind }) as PlanStage;

describe('the Expand add-on and the models that can use it', () => {
  it('finds the task add-on only while the engine lists edit_expand', () => {
    expect(expandAddonOf([lightning, addon], ['edit_expand'])?.model_id).toBe(addon.model_id);
    expect(expandAddonOf([lightning, addon], ['edit_lightning'])).toBeUndefined();
    expect(expandAddonOf([lightning], ['edit_expand'])).toBeUndefined();
  });
  it('lets only FLUX.2 klein 4B expand', () => {
    expect(modelCanExpand({ family: 'flux2-klein-4b' })).toBe(true);
    for (const family of ['qwen-image-edit-2511', 'flux-3-image-klein', 'mage-flow-edit-turbo'])
      expect(modelCanExpand({ family })).toBe(false);
    expect(modelCanExpand(undefined)).toBe(false);
  });
});

describe('the plan with an expansion', () => {
  it('replaces Quick by the Expand add-on stage, which carries its size', () => {
    const out = withExpandStage([stage('edit'), stage('edit_addon')], addon);
    expect(out.map((s) => s.kind)).toEqual(['edit', 'expand_addon']);
    expect(out[1].sizeBytes).toBe(76_038_936);
    expect(out[1].canDownload).toBe(true);
    expect(out[1].editModel).toBe(addon);
  });
  it('has no download once the add-on is installed', () => {
    const out = withExpandStage([stage('edit')], { ...addon, installed: true });
    expect(out[1].sizeBytes).toBe(0);
    expect(out[1].canDownload).toBe(false);
  });
  it('leaves the plan alone without an add-on or without an edit stage', () => {
    const plan = [stage('edit'), stage('edit_addon')];
    expect(withExpandStage(plan, undefined)).toBe(plan);
    const none = [stage('upscale')];
    expect(withExpandStage(none, addon)).toBe(none);
  });
});

describe('status-bar words', () => {
  it('gives the size line "4000 × 3000 → 5333 × 3000"', () => {
    expect(
      expandSizeLine({ width: 4000, height: 3000 }, { left: 667, top: 0, right: 666, bottom: 0 }),
    ).toEqual({ width: 4000, height: 3000, newWidth: 5333, newHeight: 3000 });
  });
  it('names the model that can expand when the chosen one cannot', () => {
    expect(expandCannotLine({ family: 'qwen-image-edit-2511' })).toBe(true);
    expect(expandCannotLine({ family: 'flux2-klein-4b' })).toBe(false);
    expect(expandCannotLine(undefined)).toBe(false);
  });
  it('offers Try another only while the last finished run equals the settings now', () => {
    const sides = { left: 100, top: 0, right: 100, bottom: 0 };
    const now = expandRunKey({ sides, prompt: 'more sky', modelId: 'm', seed: 7 });
    expect(tryAnotherOffered({ key: now, finished: true }, now)).toBe(true);
    expect(tryAnotherOffered({ key: now, finished: false }, now)).toBe(false);
    expect(tryAnotherOffered(undefined, now)).toBe(false);
    const changed = expandRunKey({
      sides: { ...sides, left: 101 },
      prompt: 'more sky',
      modelId: 'm',
      seed: 7,
    });
    expect(tryAnotherOffered({ key: now, finished: true }, changed)).toBe(false);
    const prompt = expandRunKey({ sides, prompt: 'water', modelId: 'm', seed: 7 });
    expect(tryAnotherOffered({ key: now, finished: true }, prompt)).toBe(false);
  });
  it('ignores the seed in the key, since Try another raises it', () => {
    const sides = { left: 1, top: 0, right: 0, bottom: 0 };
    expect(expandRunKey({ sides, prompt: '', modelId: 'm', seed: 1 })).toBe(
      expandRunKey({ sides, prompt: '', modelId: 'm', seed: 2 }),
    );
  });
});

describe('the view around the photo', () => {
  it('shows a quarter on each side, half once a side passes 20 %', () => {
    const photo = { width: 4000, height: 3000 };
    expect(viewMargin(photo, { left: 0, top: 0, right: 0, bottom: 0 })).toBe(0.25);
    expect(viewMargin(photo, { left: 800, top: 0, right: 0, bottom: 0 })).toBe(0.25);
    expect(viewMargin(photo, { left: 801, top: 0, right: 0, bottom: 0 })).toBe(0.5);
    expect(viewMargin(photo, { left: 0, top: 0, right: 0, bottom: 601 })).toBe(0.5);
  });
});

describe('the room the viewer keeps for a set expansion', () => {
  it('fits the whole new size: the larger of its two growths, and 1 without an expansion', () => {
    const photo = { width: 4000, height: 3000 };
    expect(plannedRoom(photo, { left: 0, top: 0, right: 0, bottom: 0 })).toBe(1);
    expect(plannedRoom(photo, { left: 400, top: 0, right: 400, bottom: 0 })).toBeCloseTo(1.2);
    expect(plannedRoom(photo, { left: 0, top: 600, right: 0, bottom: 600 })).toBeCloseTo(1.4);
  });
});

describe('round 3: is LocalSR Photo S there for the new area', () => {
  const photoS = (installed: boolean) => ({ model_id: 'localsr_quick_x4_v1', installed });
  it('is missing when the catalogue lists it but it is not installed', () => {
    expect(expandPhotoModelMissing([photoS(false)])).toBe(true);
    expect(expandPhotoModelMissing([photoS(true)])).toBe(false);
    expect(expandPhotoModelMissing([{ model_id: 'other', installed: true }, photoS(false)])).toBe(
      true,
    );
  });
  it('says nothing before the catalogue is known', () => {
    expect(expandPhotoModelMissing([])).toBe(false);
  });
});

describe('round 3: the memory check of an expand', () => {
  it('marks a candidate that will expand, so the host can count Photo S', () => {
    expect(expandPreviewFlag(true, { family: 'flux2-klein-4b' })).toEqual({ expand: true });
    expect(expandPreviewFlag(false, { family: 'flux2-klein-4b' })).toEqual({});
    expect(expandPreviewFlag(true, { family: 'qwen-image-edit-2511' })).toEqual({});
  });
});

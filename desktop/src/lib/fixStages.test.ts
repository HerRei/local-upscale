import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import type { FixKind } from './types';
import { applyWorkerEnvelope } from './workerEvents';
import { chooseFixModel, moveFixStage, rememberedFixModel, toggleFixStage } from './fixStages';
import { pendingDownloads, resolvePlan, withKeptBytes } from './plan';

describe('several fixes in one pass', () => {
  const blur = { fix: 'blur' as const, model_id: 'nafnet_gopro_deblur' };
  const jpeg = { fix: 'jpeg' as const, model_id: 'fbcnn_color' };
  const noise = { fix: 'noise' as const, model_id: 'scunet_color_real_psnr' };

  it('turns a fix on at its place in the order JPEG, noise, blur and off again', () => {
    expect(toggleFixStage([], 'noise').map((stage) => stage.fix)).toEqual(['noise']);
    expect(toggleFixStage([noise], 'blur').map((stage) => stage.fix)).toEqual(['noise', 'blur']);
    expect(toggleFixStage([noise, blur], 'jpeg').map((stage) => stage.fix)).toEqual([
      'jpeg',
      'noise',
      'blur',
    ]);
    // A new fix has no model yet; resolving the recipe gives it one.
    expect(toggleFixStage([blur], 'jpeg')[0]).toEqual({ fix: 'jpeg', model_id: '' });
    // An order the user changed stays; the new fix goes before the first that follows it.
    expect(toggleFixStage([blur, noise], 'jpeg').map((stage) => stage.fix)).toEqual([
      'jpeg',
      'blur',
      'noise',
    ]);
    expect(toggleFixStage([jpeg, noise, blur], 'noise')).toEqual([jpeg, blur]);
  });

  it('moves one fix earlier or later and leaves the ends alone', () => {
    expect(moveFixStage([blur, jpeg, noise], 'noise', -1)).toEqual([blur, noise, jpeg]);
    expect(moveFixStage([blur, jpeg, noise], 'blur', 1)).toEqual([jpeg, blur, noise]);
    const stages = [blur, noise];
    expect(moveFixStage(stages, 'blur', -1)).toBe(stages);
    expect(moveFixStage(stages, 'noise', 1)).toBe(stages);
    expect(moveFixStage(stages, 'jpeg', 1)).toBe(stages);
  });

  it('keeps every ordered fix row visible, deduplicates downloads, and identifies the Restore primary', () => {
    const snapshot = demoSnapshot();
    const settings = {
      ...snapshot.settings,
      task: 'upscale' as const,
      selected_model_id: 'span_photo_x4',
      fix_stages: [blur, { fix: 'jpeg' as const, model_id: 'missing' }, noise],
    };
    const options = { usingTemporalVideo: false };
    const plan = resolvePlan(snapshot, settings, options);
    expect(plan.map((stage) => [stage.role, stage.fix, stage.kind])).toEqual([
      ['fix', 'blur', 'restore'],
      ['fix', 'jpeg', 'deblock'],
      ['fix', 'noise', 'restore'],
      ['primary', undefined, 'upscale'],
    ]);
    // A fix without a model stays in the plan and blocks Start; it needs no file.
    expect(plan[1]).toMatchObject({
      label: 'Fix JPEG',
      missing: true,
      installed: false,
      canDownload: false,
      needsFile: false,
    });
    // A model that does not fix the problem it is listed for is no model for it.
    const misfit = resolvePlan(
      snapshot,
      { ...settings, fix_stages: [{ fix: 'blur' as const, model_id: 'fbcnn_color' }] },
      options,
    );
    expect(misfit[0]).toMatchObject({ fix: 'blur', missing: true });
    const downloads = pendingDownloads([...plan, plan[0]]);
    expect(downloads.stages.filter((stage) => stage.fix === 'blur')).toHaveLength(1);
    expect(downloads.bytes).toBe(plan[0].sizeBytes + plan[2].sizeBytes + plan[3].sizeBytes);
    // A part kept from an earlier try is not fetched again; more than the size counts as all.
    const blurId = plan[0].model!.model_id;
    const lastId = plan[3].model!.model_id;
    const resumed = pendingDownloads(plan, { [blurId]: 1000, [lastId]: plan[3].sizeBytes + 5 });
    expect(resumed.left[blurId]).toBe(plan[0].sizeBytes - 1000);
    expect(resumed.left[lastId]).toBe(0);
    expect(resumed.bytes).toBe(plan[0].sizeBytes - 1000 + plan[2].sizeBytes);
    expect(pendingDownloads(plan, { [blurId]: -50 }).bytes).toBe(downloads.bytes);
    const restore = resolvePlan(
      snapshot,
      { ...settings, task: 'denoise', selected_model_id: 'scunet_color_real_psnr' },
      options,
    );
    expect(restore.map((stage) => [stage.role, stage.fix, stage.label])).toEqual([
      ['fix', 'blur', 'Fix blur'],
      ['fix', 'jpeg', 'Fix JPEG'],
      ['primary', 'noise', 'Fix noise'],
    ]);

    const restoreColour = resolvePlan(
      snapshot,
      {
        ...settings,
        task: 'denoise',
        selected_model_id: 'ddcolor_modelscope',
        fix_stages: [{ fix: 'colour', model_id: 'ddcolor_modelscope' }],
      },
      options,
    );
    expect(restoreColour.map((stage) => [stage.role, stage.fix, stage.label])).toEqual([
      ['primary', 'colour', 'Colour'],
    ]);
  });

  it('counts a model used by two stages once', () => {
    const snapshot = demoSnapshot();
    const model = snapshot.catalog.models.find((entry) => entry.model_id === 'fbcnn_color')!;
    model.installed = false;
    const plan = resolvePlan(
      snapshot,
      {
        ...snapshot.settings,
        task: 'denoise',
        selected_model_id: 'fbcnn_color',
        fix_stages: [jpeg],
      },
      { usingTemporalVideo: false },
    );
    expect(pendingDownloads([...plan, ...plan]).bytes).toBe(model.size_bytes);
  });

  it('keeps the running stage in the title while tiles progress in a job of several stages', () => {
    const title = (index: number, count: number): string => {
      let snapshot = applyWorkerEnvelope(demoSnapshot(), {
        type: 'stage_started',
        data: {
          job_id: 'j',
          stage_index: index,
          stage_count: count,
          stage_kind: 'restore',
          model_id: 'noise',
        },
      });
      snapshot = applyWorkerEnvelope(snapshot, {
        type: 'progress',
        data: { job_id: 'j', percentage: 45, completed_tiles: 1, total_tiles: 4 },
      });
      return snapshot.runtime.status_title;
    };
    expect(title(2, 5)).toBe('Step 3 of 5 · Fix');
    // A one-stage job reads as before.
    expect(title(0, 1)).toBe('Enhancing');
  });

  it('adds colour as a fix stage for photos and video', () => {
    const snapshot = demoSnapshot();
    const withColour = toggleFixStage([], 'colour');
    expect(withColour).toEqual([{ fix: 'colour', model_id: '' }]);

    const photoPlan = resolvePlan(
      snapshot,
      {
        ...snapshot.settings,
        task: 'upscale',
        selected_model_id: 'span_photo_x4',
        fix_stages: [{ fix: 'colour', model_id: 'ddcolor_modelscope' }],
      },
      { usingTemporalVideo: false },
    );
    expect(photoPlan.map((stage) => [stage.role, stage.fix, stage.model?.model_id])).toEqual([
      ['fix', 'colour', 'ddcolor_modelscope'],
      ['primary', undefined, 'span_photo_x4'],
    ]);

    const videoPlan = resolvePlan(
      snapshot,
      {
        ...snapshot.settings,
        task: 'video',
        selected_model_id: 'span_photo_x4',
        fix_stages: [{ fix: 'colour', model_id: 'ddcolor_modelscope' }],
      },
      { usingTemporalVideo: false },
    );
    expect(videoPlan.map((stage) => stage.fix)).toEqual(['colour', undefined]);
  });
});

describe('bytes kept by an interrupted download', () => {
  it('are remembered per model and dropped when nothing is kept', () => {
    const kept = withKeptBytes({}, 'a', 1200);
    expect(kept).toEqual({ a: 1200 });
    expect(withKeptBytes(kept, 'b', '300')).toEqual({ a: 1200, b: 300 });
    // A completed download sends no bytes; a damaged part is deleted and reported as 0.
    expect(withKeptBytes(kept, 'a', undefined)).toEqual({});
    expect(withKeptBytes(kept, 'a', 0)).toEqual({});
    expect(withKeptBytes(kept, 'a', 'not a number')).toEqual({});
    expect(kept).toEqual({ a: 1200 });
  });

  it('skips coming-soon fix models in rememberedFixModel and chooseFixModel', () => {
    const snapshot = demoSnapshot();
    const standIn = snapshot.catalog.models.find((model) => model.availability === 'coming_soon')!;
    const soonBlur = {
      ...standIn,
      purposes: ['deblur'],
      fixes: ['blur'] as FixKind[],
      native_scale: 1,
    };
    const withSoon = {
      ...snapshot,
      catalog: { ...snapshot.catalog, models: [soonBlur, ...snapshot.catalog.models] },
    };

    expect(
      rememberedFixModel(withSoon, 'blur', 'best', { 'fix/blur/best': soonBlur.model_id }),
    ).toBeUndefined();

    const picked = chooseFixModel(withSoon, 'blur', 'best', { 'fix/blur/best': soonBlur.model_id });
    expect(picked?.model_id).not.toBe(soonBlur.model_id);
    expect(picked?.availability).not.toBe('coming_soon');
  });

  it('never picks an impossible Fix model or impossible pin on a 2 GB GPU', () => {
    const snapshot = demoSnapshot();
    const gpu = (gib: number) => ({
      id: 'cuda:0',
      type: 'cuda',
      name: `GPU ${gib} GB`,
      total_memory: gib * 1024 ** 3,
      free_memory: Math.round(Math.min(gib - 0.5, gib * 0.9) * 1024 ** 3),
      supports_fp16: true,
      is_integrated: false,
      recommended_tile_sizes: [256],
    });
    const gpu1 = gpu(1);
    const gpu2 = gpu(2);
    const gpu3 = gpu(3);
    const gpu16 = gpu(16);

    expect(chooseFixModel(snapshot, 'jpeg', 'quick', {}, gpu1)).toBeUndefined();
    expect(chooseFixModel(snapshot, 'jpeg', 'best', {}, gpu1)).toBeUndefined();
    // FBCNN Color has a measured 1500 MiB allowance, so Quick and Best fit at 2 GB.
    expect(chooseFixModel(snapshot, 'jpeg', 'quick', {}, gpu2)?.model_id).toBe('fbcnn_color');
    expect(chooseFixModel(snapshot, 'jpeg', 'best', {}, gpu2)?.model_id).toBe('fbcnn_color');
    // It also fits on a 3 GB GPU.
    expect(chooseFixModel(snapshot, 'jpeg', 'quick', {}, gpu3)?.model_id).toBe('fbcnn_color');
    expect(chooseFixModel(snapshot, 'jpeg', 'best', {}, gpu3)?.model_id).toBe('fbcnn_color');

    // An impossible noise pin (NAFNet SIDD 4000 MiB) is ignored on a 2 GB GPU for this job
    // while preserved in pins for the original 16 GB machine.
    const pins = { 'fix/noise/best': 'nafnet_sidd_width64' };
    expect(chooseFixModel(snapshot, 'noise', 'best', pins, gpu2)?.model_id).toBe(
      'scunet_color_real_psnr',
    );
    expect(pins['fix/noise/best']).toBe('nafnet_sidd_width64');
    expect(chooseFixModel(snapshot, 'noise', 'best', pins, gpu16)?.model_id).toBe(
      'nafnet_sidd_width64',
    );
  });
});

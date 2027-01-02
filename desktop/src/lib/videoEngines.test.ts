import { describe, expect, it } from 'vitest';
import rawCatalog from '../../src-tauri/resources/model-catalog.json';
import { available, comingSoon } from './comingSoon';
import type { Translator } from './i18n';
import type { CatalogManifest, CatalogVideoModel, DeviceInfo } from './types';
import {
  LIVE_ENGINE_KIND,
  LIVE_LABS_FEATURE,
  isLiveVideo,
  severalFramesTip,
  videoAvailability,
  videoEngineName,
  videoFamilySummary,
  videoModelShortName,
  videoModelSummary,
  videoModelTip,
  videoModelUnavailable,
  videoModelsForJob,
  videoUnavailableSummary,
} from './videoEngines';

const GIB = 1024 ** 3;
const flash = {
  model_id: 'flashvsr_v11',
  engine_kind: 'flashvsr',
  min_unified_memory_gb: 16,
  min_vram_gb: 12,
};
const seed = {
  model_id: 'seedvr2_3b',
  engine_kind: 'seedvr2',
  min_unified_memory_gb: 16,
  min_vram_gb: 16,
};
const seedFp8 = {
  model_id: 'seedvr2_3b_fp8',
  engine_kind: 'seedvr2',
  min_unified_memory_gb: 0,
  min_vram_gb: 12,
  unsupported_backends: ['mps'],
};
const seedQ4 = {
  model_id: 'seedvr2_3b_q4',
  engine_kind: 'seedvr2',
  min_unified_memory_gb: 16,
  min_vram_gb: 8,
};

function device(id: string, totalGb = 0): DeviceInfo {
  return {
    id,
    type: id.split(':')[0],
    name: id,
    total_memory: totalGb * GIB,
    free_memory: 0,
    supports_fp16: true,
    is_integrated: false,
    recommended_tile_sizes: [],
  };
}

// The Apple GPU reports PyTorch's recommended share (about two thirds), not the Mac's memory.
const mac = (gb: number) => ({
  devices: [device('mps', (gb * 2) / 3), device('cpu', gb)],
  system_ram_total: gb * GIB,
});
const pc = { devices: [device('cpu', 32), device('cuda:0', 24)], system_ram_total: 32 * GIB };
const macEngine = { video_engines: ['spandrel_image', 'seedvr2', 'flashvsr', 'kandinsky_vsr'] };
const seedOnly = { video_engines: ['spandrel_image', 'seedvr2'] };

describe('FlashVSR availability', () => {
  it('runs on the Apple GPU of a 16 GB Mac whose engine lists it', () => {
    expect(videoModelUnavailable(flash, macEngine, mac(16), 'mps')).toBeUndefined();
    expect(videoModelUnavailable(flash, macEngine, mac(64), 'mps')).toBeUndefined();
  });

  it('runs FlashVSR+ on CUDA but not on a Mac', () => {
    const plus = {
      ...flash,
      model_id: 'flashvsr_plus_turbo',
      min_unified_memory_gb: 0,
      unsupported_backends: ['mps'],
    };
    expect(videoModelUnavailable(plus, macEngine, pc, 'cuda:0')).toBeUndefined();
    // Turbo and Base are one-size families, so there is no other size to choose.
    const expected = {
      reason:
        'This model needs an NVIDIA or AMD graphics card. Choose another model or a frame-by-frame model.',
      tag: 'Not on Mac',
    };
    expect(videoModelUnavailable(plus, macEngine, mac(64), 'mps')).toEqual(expected);
    // Even without MLX installed on Mac, report "Not on Mac" rather than asking for MLX.
    expect(videoModelUnavailable(plus, seedOnly, mac(64), 'mps')).toEqual(expected);
  });

  it('does not run on the CPU or unsupported backends', () => {
    const wrongDevice = {
      reason:
        'FlashVSR cannot run on this device. Choose a frame-by-frame model or a compatible CUDA, ROCm or Metal device.',
      tag: 'Unavailable',
    };
    expect(videoModelUnavailable(flash, macEngine, mac(16), 'cpu')).toEqual(wrongDevice);
    expect(videoModelUnavailable(flash, macEngine, pc, 'cpu')).toEqual(wrongDevice);
    expect(videoModelUnavailable(flash, macEngine, pc, 'directml:0')).toEqual(wrongDevice);
    expect(videoModelUnavailable(flash, macEngine, pc, 'xpu:0')).toEqual(wrongDevice);
    expect(videoModelUnavailable(flash, macEngine, pc, 'openvino:GPU')).toEqual(wrongDevice);
  });

  it('runs on CUDA and ROCm GPUs with enough VRAM when the engine lists it', () => {
    expect(videoModelUnavailable(flash, macEngine, pc, 'cuda:0')).toBeUndefined();
    const pc12 = { devices: [device('cpu', 32), device('cuda:0', 12)], system_ram_total: 32 * GIB };
    expect(videoModelUnavailable(flash, macEngine, pc12, 'cuda:0')).toBeUndefined();
    // Driver reports slightly below 12 GiB (e.g. 11.8 GiB) still rounds to 12 GB.
    const pc11_8 = {
      devices: [device('cpu', 32), device('cuda:0', 11.8)],
      system_ram_total: 32 * GIB,
    };
    expect(videoModelUnavailable(flash, macEngine, pc11_8, 'cuda:0')).toBeUndefined();
  });

  it('does not run on a CUDA/ROCm GPU with less than min_vram_gb', () => {
    const pc8 = { devices: [device('cpu', 32), device('cuda:0', 8)], system_ram_total: 32 * GIB };
    expect(videoModelUnavailable(flash, macEngine, pc8, 'cuda:0')).toEqual({
      reason: 'FlashVSR needs 12 GB of GPU memory. This GPU has 8 GB.',
      tag: 'Needs 12 GB GPU',
    });
    // Unknown VRAM leaves the check to the engine.
    const pcUnknown = { devices: [device('cuda:0', 0)], system_ram_total: 32 * GIB };
    expect(videoModelUnavailable(flash, macEngine, pcUnknown, 'cuda:0')).toBeUndefined();
  });

  it('does not run on a Mac with 8 GB, whatever device is chosen', () => {
    const small = {
      reason: 'FlashVSR needs 16 GB of memory. This Mac has 8 GB.',
      tag: 'Needs 16 GB memory',
    };
    expect(videoModelUnavailable(flash, macEngine, mac(8), 'mps')).toEqual(small);
    expect(videoModelUnavailable(flash, macEngine, mac(8), 'cpu')).toEqual(small);
    // An engine that leaves FlashVSR out on a small Mac gets the same reason.
    expect(videoModelUnavailable(flash, seedOnly, mac(8), 'mps')).toEqual(small);
  });

  it('counts the memory the Mac has, not the smaller share its GPU reports', () => {
    // 16 GB installed, 10.7 GB reported for the Apple GPU: still enough.
    expect(mac(16).devices[0].total_memory).toBeLessThan(16 * GIB);
    expect(videoModelUnavailable(flash, macEngine, mac(16), 'mps')).toBeUndefined();
  });

  it('leaves an unknown memory size to the engine', () => {
    const unknown = { devices: [device('mps')], system_ram_total: 0 };
    expect(videoModelUnavailable(flash, macEngine, unknown, 'mps')).toBeUndefined();
  });

  it('is unavailable when the engine does not list it', () => {
    expect(videoModelUnavailable(flash, seedOnly, pc, 'cuda:0')).toEqual({
      reason:
        'This installation supports frame-by-frame models. FlashVSR requires a compatible CUDA, ROCm or Metal engine.',
      tag: 'Unavailable',
    });
    // On a Mac that should run it, a missing engine is unexpected and says so.
    expect(videoModelUnavailable(flash, seedOnly, mac(16), 'mps')).toEqual({
      reason: 'FlashVSR needs the MLX runtime, which this installation does not have.',
      tag: 'Unavailable',
    });
  });

  it('claims nothing about the computer before the engine has started', () => {
    for (const engine of [null, undefined])
      expect(videoModelUnavailable(flash, engine, mac(16), 'mps')).toEqual({
        reason: 'FlashVSR is unavailable until the engine has started.',
        tag: 'Unavailable',
      });
  });
});

describe('SeedVR2 availability', () => {
  const notListed =
    'This installation supports frame-by-frame models. SeedVR2 requires a compatible CUDA, ROCm or Metal engine.';
  const wrongDevice =
    'SeedVR2 cannot run on this device. Choose a frame-by-frame model or a compatible CUDA, ROCm or Metal device.';

  it.each(['mps', 'cuda', 'cuda:0', 'cuda:1'])('runs on %s when listed and memory fits', (id) => {
    const caps = id === 'mps' ? mac(16) : pc;
    expect(videoModelUnavailable(seed, seedOnly, caps, id)).toBeUndefined();
  });

  it.each(['cpu', 'directml:0', 'xpu:0', 'xpu', 'openvino:GPU'])('does not run on %s', (id) => {
    expect(videoModelUnavailable(seed, seedOnly, pc, id)).toEqual({
      reason: wrongDevice,
      tag: 'Unavailable',
    });
  });

  it('is unavailable when the engine does not list it, or has not started', () => {
    const others = { video_engines: ['spandrel_image', 'flashvsr'] };
    const state = { reason: notListed, tag: 'Unavailable' };
    expect(videoModelUnavailable(seed, others, pc, 'cuda:0')).toEqual(state);
    expect(videoModelUnavailable(seed, null, pc, 'cuda:0')).toEqual(state);
  });

  it('applies min_vram_gb on CUDA/ROCm: 4 GB GPU shows Needs 8 GB GPU for 3B Q4', () => {
    const pc4 = { devices: [device('cpu', 16), device('cuda:0', 4)], system_ram_total: 16 * GIB };
    expect(videoModelUnavailable(seedQ4, seedOnly, pc4, 'cuda:0')).toEqual({
      reason: 'SeedVR2 needs 8 GB of GPU memory. This GPU has 4 GB.',
      tag: 'Needs 8 GB GPU',
    });
    const pc8 = { devices: [device('cpu', 16), device('cuda:0', 8)], system_ram_total: 16 * GIB };
    expect(videoModelUnavailable(seedQ4, seedOnly, pc8, 'cuda:0')).toBeUndefined();
  });

  it('applies min_unified_memory_gb on Apple Silicon: 8 GB Mac is unavailable', () => {
    expect(videoModelUnavailable(seedQ4, macEngine, mac(8), 'mps')).toEqual({
      reason: 'SeedVR2 needs 16 GB of memory. This Mac has 8 GB.',
      tag: 'Needs 16 GB memory',
    });
    expect(videoModelUnavailable(seed, macEngine, mac(8), 'mps')).toEqual({
      reason: 'SeedVR2 needs 16 GB of memory. This Mac has 8 GB.',
      tag: 'Needs 16 GB memory',
    });
  });

  it('refuses seedvr2_3b_fp8 on Apple GPUs from the catalog data', () => {
    const catalogVideoModels = rawCatalog.video_models as unknown as CatalogVideoModel[];
    const catalogFp8 = catalogVideoModels.find((model) => model.model_id === 'seedvr2_3b_fp8')!;
    const onMac32 = videoModelUnavailable(catalogFp8, macEngine, mac(32), 'mps');
    expect(onMac32).toBeDefined();
    expect(onMac32?.reason).toMatch(/NVIDIA|AMD/i);
    expect(videoModelUnavailable(catalogFp8, macEngine, pc, 'cuda:0')).toBeUndefined();
  });
});

describe('per-model availability and library helpers', () => {
  const models = [seed, seedFp8, flash];
  const ids = (state: ReturnType<typeof videoAvailability>) =>
    Object.keys(state).filter((id) => state[id]);

  it('judges each model by its own engine', () => {
    const onMac = videoAvailability(models, macEngine, mac(16), 'mps');
    expect(ids(onMac)).toEqual(['seedvr2_3b_fp8']);
    expect(onMac.seedvr2_3b_fp8?.tag).toBe('Not on Mac');

    const onPc = videoAvailability(models, seedOnly, pc, 'cuda:0');
    expect(ids(onPc)).toEqual(['flashvsr_v11']);
    expect(onPc.flashvsr_v11?.tag).toBe('Unavailable');

    const onCuda = videoAvailability(models, macEngine, pc, 'cuda:0');
    expect(ids(onCuda)).toEqual([]);
  });

  it('covers every video model of the shipped catalog', () => {
    // A new engine kind in the catalog needs its own rule here before it ships.
    const allVideoModels = rawCatalog.video_models as unknown as CatalogVideoModel[];
    const shipped = available(allVideoModels);
    expect(new Set(shipped.map((model) => model.engine_kind))).toEqual(
      new Set(['seedvr2', 'flashvsr', 'kandinsky_vsr', 'live_ane']),
    );
    expect(comingSoon(allVideoModels)).toHaveLength(6);
    expect(new Set(comingSoon(allVideoModels).map((model) => model.model_id)).size).toBe(6);
    const state = videoAvailability(shipped, macEngine, mac(16), 'mps');
    expect(Object.keys(state)).toContain('flashvsr_v11');
    // macEngine has no live_ane: the engine of this Mac does not run Live ×2.
    expect(ids(state)).toEqual([
      'seedvr2_3b_fp8',
      'seedvr2_7b_q4',
      'seedvr2_7b_sharp_q4',
      'flashvsr_plus_turbo',
      'flashvsr_plus_base',
      'localsr_live_x2_v1',
    ]);
    expect(state.seedvr2_7b_q4?.tag).toBe('Needs 24 GB memory');

    const onMac32 = videoAvailability(shipped, macEngine, mac(32), 'mps');
    expect(ids(onMac32)).toEqual([
      'seedvr2_3b_fp8',
      'flashvsr_plus_turbo',
      'flashvsr_plus_base',
      'localsr_live_x2_v1',
    ]);

    const pc4 = { devices: [device('cpu', 16), device('cuda:0', 4)], system_ram_total: 16 * GIB };
    const onCuda4 = videoAvailability(shipped, macEngine, pc4, 'cuda:0');
    expect(ids(onCuda4)).toHaveLength(shipped.length);
    expect(videoUnavailableSummary(shipped, onCuda4, 'cuda:0')).toBe(
      'SeedVR2 needs 8 GB of GPU memory. This GPU has 4 GB.',
    );
    const onMac8 = videoAvailability(shipped, macEngine, mac(8), 'mps');
    expect(ids(onMac8)).toHaveLength(shipped.length - 1);
    expect(onMac8.flashvsr_v11).toBeUndefined();
    const onMac4 = videoAvailability(shipped, macEngine, mac(4), 'mps');
    expect(ids(onMac4)).toHaveLength(shipped.length);
    expect(videoUnavailableSummary(shipped, onMac4, 'mps')).toBe(
      'FlashVSR needs 8 GB of memory. This Mac has 4 GB.',
    );

    const byId = Object.fromEntries(shipped.map((model) => [model.model_id, model]));
    expect([byId.seedvr2_3b.quality_tier, byId.seedvr2_3b.speed_tier]).toEqual([4, 0]);
    expect([byId.seedvr2_3b_fp8.quality_tier, byId.seedvr2_3b_fp8.speed_tier]).toEqual([4, 0]);
    expect([byId.seedvr2_3b_q4.quality_tier, byId.seedvr2_3b_q4.speed_tier]).toEqual([4, 0]);
    expect([byId.seedvr2_3b_q4.min_unified_memory_gb, byId.seedvr2_3b_q4.min_vram_gb]).toEqual([
      16, 8,
    ]);
    for (const id of ['seedvr2_7b_q4', 'seedvr2_7b_sharp_q4']) {
      expect(byId[id].speed_tier).toBe(0);
      expect(byId[id].family).toBe('seedvr2_7b');
      expect(byId[id].files[0].size_bytes).toBe(4_758_306_592);
    }
    expect([byId.flashvsr_v11.quality_tier, byId.flashvsr_v11.speed_tier]).toEqual([3, 1]);
    expect(byId.kandinsky_vsr_2_q8.name).toBe('Kandinsky VSR 2.0 — Labs');
    expect(videoModelUnavailable(byId.kandinsky_vsr_2_q8, seedOnly, mac(16), 'mps')?.tag).toBe(
      'Unavailable',
    );
    expect(videoModelUnavailable(byId.kandinsky_vsr_2_q8, macEngine, pc, 'cpu')?.tag).toBe(
      'Unavailable',
    );
  });

  it('runs Live ×2 only where the engine lists it, on the Apple GPU device, and says why not', () => {
    const live = (rawCatalog.video_models as unknown as CatalogVideoModel[]).find(
      (model) => model.model_id === 'localsr_live_x2_v1',
    )!;
    expect(live.engine_kind).toBe(LIVE_ENGINE_KIND);
    const liveEngine = { video_engines: [...macEngine.video_engines, LIVE_ENGINE_KIND] };
    expect(videoModelUnavailable(live, liveEngine, mac(8), 'mps')).toBeUndefined();
    expect(videoModelUnavailable(live, liveEngine, mac(16), 'cpu')?.reason).toBe(
      'Live ×2 cannot run on this device. Choose a frame-by-frame model or a compatible CUDA, ROCm or Metal device.',
    );
    // Off in Settings › Labs: the host keeps the engine kind back but lists the switch's marker.
    const off = { video_engines: macEngine.video_engines, features: [LIVE_LABS_FEATURE] };
    expect(videoModelUnavailable(live, off, mac(16), 'mps')).toEqual({
      reason:
        'Live ×2 is a Labs experiment. Turn it on in Settings › Labs, or choose another model.',
      tag: 'Off in Labs',
    });
    // An engine that never runs it (not Apple silicon) says so.
    expect(
      videoModelUnavailable(live, { video_engines: ['spandrel_image'] }, pc, 'cuda:0')?.reason,
    ).toBe(
      'Live ×2 runs on the Neural Engine of Macs with Apple silicon only. Choose another video model.',
    );
    expect(videoModelUnavailable(live, null, mac(16), 'mps')?.tag).toBe('Unavailable');
    // Bug hunt V14: a video above 720p is refused at start, so the row says so before it.
    const forSource = (width: number, height: number) =>
      videoModelUnavailable(live, liveEngine, mac(16), 'mps', undefined, false, undefined, {
        width,
        height,
      });
    expect(forSource(1280, 720)).toBeUndefined();
    expect(forSource(720, 1280)).toBeUndefined();
    expect(forSource(640, 360)).toBeUndefined();
    expect(forSource(1920, 1080)).toEqual({
      reason:
        'Live ×2 works on videos up to 1280×720 (or 720×1280 upright); this one is 1920×1080. Choose another video model, or a smaller copy of the video.',
      tag: 'Over 720p',
    });
    expect(forSource(1080, 1920)?.tag).toBe('Over 720p');
    expect(forSource(1281, 600)?.tag).toBe('Over 720p');
    expect(videoEngineName(LIVE_ENGINE_KIND)).toBe('Live ×2');
    // It runs frame by frame: its help text is its own, not the several-frames one.
    expect(isLiveVideo(live)).toBe(true);
    expect(isLiveVideo(flash)).toBe(false);
    expect(videoModelTip(live)).toMatch(/^Live ×2: a small model doubles each frame/);
    expect(videoModelTip(flash)).toBe(severalFramesTip());
  });

  it('lets an engine this version does not know run when the worker lists it', () => {
    const next = {
      model_id: 'next',
      engine_kind: 'next_engine',
      min_unified_memory_gb: 0,
      min_vram_gb: 0,
    };
    expect(
      videoModelUnavailable(next, { video_engines: ['next_engine'] }, pc, 'cpu'),
    ).toBeUndefined();
    expect(videoModelUnavailable(next, seedOnly, pc, 'cpu')?.reason).toBe(
      'This installation cannot run next_engine.',
    );
    expect(videoEngineName('seedvr2')).toBe('SeedVR2');
    expect(videoEngineName('flashvsr')).toBe('FlashVSR');
  });

  it('lists video models only for video Upscale and skips coming-soon entries', () => {
    const catalog = rawCatalog as unknown as CatalogManifest;
    const listed = videoModelsForJob(catalog, 'video', 'upscale');
    expect(listed).toHaveLength(10);
    expect(listed.some((model) => model.model_id === 'kandinsky_vsr_2_q8')).toBe(true);
    expect(listed.every((model) => model.availability !== 'coming_soon')).toBe(true);
    expect(videoModelsForJob(catalog, 'video', 'denoise')).toEqual([]);
    expect(videoModelsForJob(catalog, 'upscale')).toEqual([]);
    expect(videoModelsForJob(catalog, 'denoise')).toEqual([]);
    expect(videoModelsForJob(catalog, 'edit')).toEqual([]);
    expect(videoModelsForJob(catalog, '')).toEqual([]);
  });

  it('the upscale list with stand-ins leaves out same-size stand-ins (GUI round 2, #6)', () => {
    const catalog = rawCatalog as unknown as CatalogManifest;
    const listed = videoModelsForJob(catalog, 'video', 'upscale', true);
    const ids = listed.map((model) => model.model_id);
    expect(listed).toHaveLength(12);
    for (const sameSize of [
      'localsr_video_denoise',
      'localsr_deint_clean',
      'localsr_analog_vhs_dvd',
      'localsr_video_flicker',
    ]) {
      expect(ids).not.toContain(sameSize);
    }
    expect(ids).toEqual(expect.arrayContaining(['localsr_vsr_x2', 'localsr_vsr_x4']));
    expect(comingSoon(listed).map((model) => model.model_id)).toEqual([
      'localsr_vsr_x2',
      'localsr_vsr_x4',
    ]);
    expect(available(listed)).toEqual(videoModelsForJob(catalog, 'video', 'upscale'));
  });

  it('derives short names and row summaries for catalog video models', () => {
    expect(videoModelShortName({ name: 'FlashVSR v1.1 — Labs' })).toBe('FlashVSR v1.1');
    expect(videoModelShortName({ name: 'SeedVR2-3B FP8 — Labs' })).toBe('SeedVR2-3B FP8');
    expect(videoModelSummary({ summary: 'Given summary', description: 'Ignored. More.' })).toBe(
      'Given summary',
    );
    expect(
      videoModelSummary({
        summary: '',
        description:
          'Experimental one-step diffusion video upscaling (Tiny pipeline). Runs on MLX.',
      }),
    ).toBe('Experimental one-step diffusion video upscaling (Tiny pipeline).');
  });

  it('a keeps_steps model leaves the clean-up sections shown', async () => {
    const mod = await import('./videoEngines');
    const vsr: Pick<CatalogVideoModel, 'keeps_steps' | 'parameters'> = {
      keeps_steps: true,
      parameters: ['vsr_tuning'],
    };
    const flashModel: Pick<CatalogVideoModel, 'keeps_steps' | 'parameters'> = {
      keeps_steps: undefined,
      parameters: undefined,
    };
    expect(mod.keepsSteps(vsr)).toBe(true);
    expect(mod.keepsSteps(flashModel)).toBe(false);
    expect(mod.keepsSteps(undefined)).toBe(false);
    expect(mod.takesTuning(vsr)).toBe(true);
    expect(mod.takesTuning(flashModel)).toBe(false);
    expect(mod.hidesVideoSteps(true, vsr)).toBe(false);
    expect(mod.hidesVideoSteps(true, flashModel)).toBe(true);
    expect(mod.hidesVideoSteps(false, flashModel)).toBe(false);
  });
});

it('keeps SeedVR2 out of presets when live GPU memory or host RAM cannot fit it', () => {
  const tight = {
    devices: [{ ...device('cuda:0', 8), free_memory: 2 * GIB }],
    system_ram_total: 16 * GIB,
    system_ram_available: 12 * GIB,
  };
  expect(videoModelUnavailable(seedQ4, seedOnly, tight, 'cuda:0')?.reason).toContain('Per frame');
  tight.devices[0].free_memory = 7 * GIB;
  tight.system_ram_available = 5 * GIB;
  expect(videoModelUnavailable(seedQ4, seedOnly, tight, 'cuda:0')?.reason).toContain('Per frame');
});

it('does not block SeedVR2 Q4 on a 24 GB Mac from startup raw reclaimable RAM (#356)', () => {
  const mac24Busy = {
    devices: [device('mps', 18)],
    system_ram_total: 24 * GIB,
    system_ram_available: 7.5 * GIB,
  };
  expect(videoModelUnavailable(seedQ4, seedOnly, mac24Busy, 'mps')).toBeUndefined();
  // Full FP16 3B still stays blocked on a 16 GB Mac whose working set cannot fit 13.1 GB.
  const seedFull = { ...seedQ4, model_id: 'seedvr2_3b', name: 'SeedVR2-3B — Labs' };
  const mac16 = {
    devices: [device('mps', 11.8)],
    system_ram_total: 16 * GIB,
    system_ram_available: 11.2 * GIB,
  };
  expect(videoModelUnavailable(seedFull, seedOnly, mac16, 'mps')?.reason).toContain('Per frame');
  // Installed-RAM floor still blocks an 8 GB Mac.
  const mac8 = {
    devices: [device('mps', 6)],
    system_ram_total: 8 * GIB,
    system_ram_available: 5 * GIB,
  };
  expect(videoModelUnavailable(seedQ4, seedOnly, mac8, 'mps')?.reason).toContain('16 GB');
});

it('scales the SeedVR2 CUDA floors with the job output size like the engine does', () => {
  // An 8 GB card with the desktop holding part of it: the 1080p floors (6.5 GiB free GPU,
  // 7.1 GiB free RAM for Q4) refuse it, the engine's share of them at 540p/720p does not
  // (video_memory._seedvr2_share_of_1080p).
  const desktopBusy = {
    devices: [{ ...device('cuda:0', 8), free_memory: 5 * GIB }],
    system_ram_total: 16 * GIB,
    system_ram_available: 5 * GIB,
  };
  const at = (width: number, height: number) =>
    videoModelUnavailable(seedQ4, seedOnly, desktopBusy, 'cuda:0', undefined, false, {
      width,
      height,
    });
  expect(at(1920, 1080)?.reason).toContain('Per frame');
  expect(at(960, 540)).toBeUndefined();
  expect(at(1280, 720)).toBeUndefined();
  expect(at(3840, 2160)?.reason).toContain('Per frame');
  // Without a known size the 1080p floors stay.
  expect(videoModelUnavailable(seedQ4, seedOnly, desktopBusy, 'cuda:0')?.reason).toContain(
    'Per frame',
  );
  const byId = videoAvailability([seedQ4], seedOnly, desktopBusy, 'cuda:0', undefined, false, {
    width: 960,
    height: 540,
  });
  expect(byId[seedQ4.model_id]).toBeUndefined();
});

it('uses "Not in the Intel Mac edition" when a recipe names a missing temporal video engine on Intel Mac', () => {
  const cpuOnly = {
    devices: [device('cpu', 16)],
    system_ram_total: 16 * GIB,
    system_ram_available: 12 * GIB,
  };
  expect(
    videoModelUnavailable(seedQ4, { video_engines: [] }, cpuOnly, 'cpu', undefined, true)?.reason,
  ).toBe('Not in the Intel Mac edition');
});

it('lowers Kandinsky VSR to 8 GB on CUDA while keeping unmeasured ROCm at 16 GB', () => {
  const kvsr = {
    model_id: 'kandinsky_vsr_2_q8',
    engine_kind: 'kandinsky_vsr',
    min_unified_memory_gb: 16,
    min_vram_gb: 8,
    min_rocm_vram_gb: 16,
  };
  const engines = { video_engines: ['spandrel_image', 'kandinsky_vsr'] };
  const cuda8 = {
    devices: [{ ...device('cuda:0', 8), type: 'cuda', free_memory: Math.floor(7.2 * GIB) }],
    system_ram_total: 16 * GIB,
    system_ram_available: Math.floor(11.2 * GIB),
  };
  expect(videoModelUnavailable(kvsr, engines, cuda8, 'cuda:0')).toBeUndefined();

  const rocm12 = {
    devices: [{ ...device('cuda:0', 12), type: 'rocm', free_memory: Math.floor(10.8 * GIB) }],
    system_ram_total: 16 * GIB,
    system_ram_available: Math.floor(11.2 * GIB),
  };
  const rocmIssue = videoModelUnavailable(kvsr, engines, rocm12, 'cuda:0');
  expect(rocmIssue?.tag).toBe('Needs 16 GB GPU');
  expect(rocmIssue?.reason).toContain('16 GB');

  const rocm16 = {
    devices: [{ ...device('cuda:0', 16), type: 'rocm', free_memory: Math.floor(14.4 * GIB) }],
    system_ram_total: 16 * GIB,
    system_ram_available: Math.floor(11.2 * GIB),
  };
  expect(videoModelUnavailable(kvsr, engines, rocm16, 'cuda:0')).toBeUndefined();
});

describe('video family row summaries', () => {
  const zh: Record<string, string> = {
    'modelCatalog.seedvr2_7b_q4.description':
      '面向高性能硬件的实验性 7B 视频修复模型。支持 NVIDIA CUDA、AMD ROCm 和 Apple Metal。',
    'modelCatalog.kandinsky_imagesr_2_q8.summary': '照片一步扩散重绘，Q8',
  };
  const zhTr = ((key: string) => zh[key] ?? key) as Translator;

  it('ends the first sentence at a Chinese full stop', () => {
    expect(
      videoModelSummary({ model_id: 'seedvr2_7b_q4', summary: '', description: 'x' }, zhTr),
    ).toBe('面向高性能硬件的实验性 7B 视频修复模型。');
  });

  it('drops the quantisation after a full-width comma from a family row', () => {
    const member = {
      model_id: 'kandinsky_imagesr_2_q8',
      summary: 'One-step diffusion for photos, Q8',
      description: '',
    };
    expect(videoFamilySummary([member], zhTr)).toBe('照片一步扩散重绘');
    expect(videoFamilySummary([member])).toBe('One-step diffusion for photos');
  });
});

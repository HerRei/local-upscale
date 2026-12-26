// The window's own memory gates, preset defaults and cold-start estimates, held against what
// the worker does when a job starts on the same 88 simulated machines
// (hardwareTiers.fixture.json, written by scripts/hardware_tiers.py from the real Python
// admission code) and against the measured runs in hardwareMeasurements.json.
import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { choosePhotoBundleForPreset, chooseVideoBundleForPreset } from './hardwarePreset';
import fixture from './hardwareTiers.fixture.json';
import measurements from './hardwareMeasurements.json';
import { hardwareBundleSeconds, type BundleKind } from './modelTime';
import { photoModelUnavailable } from './photoBundles';
import type { CapabilityInfo, DeviceInfo, EngineInfo } from './types';
import { videoModelUnavailable } from './videoEngines';

interface FixtureProfile {
  machine_id: string;
  backend: string;
  device_id: string;
  device_name: string;
  total_memory: number;
  free_memory: number;
  system_ram_total: number;
  system_ram_available: number;
  unified: boolean;
  is_integrated: boolean;
  neural_engine: boolean;
  features: string[];
  video_engines: string[];
}

interface FixtureCell {
  admitted: boolean;
  seconds?: number;
  cpuOnly?: boolean;
  speed?: 'full' | 'lightning';
}

const profiles = fixture.profiles as FixtureProfile[];
const rows = fixture.rows as Record<string, Record<string, FixtureCell>>;
const kinds = fixture.kinds as Record<string, BundleKind>;

function machine(profile: FixtureProfile): {
  device: DeviceInfo;
  capabilities: CapabilityInfo;
  engine: Pick<EngineInfo, 'features' | 'video_engines'>;
} {
  const cpu: DeviceInfo = {
    id: 'cpu',
    type: 'cpu',
    name: 'CPU',
    total_memory: profile.system_ram_total,
    free_memory: profile.system_ram_available,
    supports_fp16: false,
    is_integrated: false,
    recommended_tile_sizes: [128, 256],
  };
  const chip = profile.backend === 'mps' ? profile.device_name.replace(/ \(Metal\)$/, '') : '';
  const device: DeviceInfo =
    profile.device_id === 'cpu'
      ? cpu
      : {
          id: profile.device_id,
          type: profile.backend,
          name: profile.device_name,
          ...(chip ? { chip, neural_engine: profile.neural_engine } : {}),
          total_memory: profile.total_memory,
          free_memory: profile.free_memory,
          supports_fp16: true,
          is_integrated: profile.is_integrated,
          recommended_tile_sizes: [256, 512],
        };
  const capabilities: CapabilityInfo = {
    ...demoSnapshot().capabilities,
    system_ram_total: profile.system_ram_total,
    system_ram_available: profile.system_ram_available,
    devices: device.id === 'cpu' ? [cpu] : [device, cpu],
  };
  return {
    device,
    capabilities,
    engine: { features: profile.features, video_engines: profile.video_engines },
  };
}

const catalog = demoSnapshot().catalog;
const photoModels = (catalog.photo_models ?? []).filter(
  (model) => model.availability !== 'coming_soon',
);
const videoModels = catalog.video_models.filter((model) => model.availability !== 'coming_soon');

describe('hardware tiers: the window agrees with the worker on 88 machines', () => {
  it('has the fixture for every profile and every bundle model', () => {
    expect(profiles).toHaveLength(88);
    for (const model of [...photoModels, ...videoModels]) {
      expect(kinds[model.model_id], model.model_id).toBeDefined();
    }
  });

  it('never offers a video or photo model, or picks a default, that Start refuses', () => {
    const problems: string[] = [];
    for (const profile of profiles) {
      const { device, capabilities, engine } = machine(profile);
      const atStart = rows[profile.machine_id];
      const eligibleVideo = videoModels.filter(
        (model) => !videoModelUnavailable(model, engine, capabilities, device.id),
      );
      const eligiblePhoto = photoModels.filter(
        (model) =>
          !photoModelUnavailable(model, engine, capabilities, device.id, {
            liveAvailableRam: profile.system_ram_available,
          }),
      );
      for (const model of [...eligibleVideo, ...eligiblePhoto]) {
        if (!atStart[model.model_id]?.admitted)
          problems.push(`${profile.machine_id}: ${model.model_id} offered, refused at Start`);
      }
      for (const quality of ['quick', 'best'] as const) {
        const defaults = [
          chooseVideoBundleForPreset(eligibleVideo, quality, device, profile.system_ram_total),
          choosePhotoBundleForPreset(eligiblePhoto, quality, device, profile.system_ram_total),
        ];
        for (const model of defaults) {
          if (model && !atStart[model.model_id]?.admitted)
            problems.push(
              `${profile.machine_id}: ${quality} default ${model.model_id} refused at Start`,
            );
        }
      }
    }
    expect(problems).toEqual([]);
  });

  it('estimates what the audit mirrors (scripts/hardware_tiers.py estimate_bundle_time)', () => {
    const drift: string[] = [];
    for (const profile of profiles) {
      const { device, capabilities } = machine(profile);
      for (const [modelId, cell] of Object.entries(rows[profile.machine_id])) {
        if (cell.seconds === undefined) continue;
        const seconds = hardwareBundleSeconds(
          kinds[modelId],
          modelId,
          device.id,
          { device, systemRamBytes: capabilities.system_ram_total },
          { speed: cell.speed, cpuOnly: cell.cpuOnly },
        );
        // The audit rounds to 0.1 s.
        if (seconds === undefined || Math.abs(seconds - cell.seconds) > 0.051)
          drift.push(
            `${profile.machine_id}: ${modelId} window ${seconds} s, audit ${cell.seconds} s`,
          );
      }
    }
    expect(drift).toEqual([]);
  });

  it('keeps cold-start estimates within the stated factor of the measured runs', () => {
    const factor = measurements.tolerance.time_factor;
    const off: string[] = [];
    for (const entry of measurements.time) {
      const profile = profiles.find((candidate) => candidate.machine_id === entry.machine_id);
      expect(profile, entry.machine_id).toBeDefined();
      const { device, capabilities } = machine(profile!);
      const options = (entry as { options?: { speed?: 'full' | 'lightning'; cpuOnly?: boolean } })
        .options;
      const seconds = hardwareBundleSeconds(
        entry.kind as BundleKind,
        entry.model_id,
        device.id,
        { device, systemRamBytes: capabilities.system_ram_total },
        options,
      );
      const low = entry.seconds_min / factor;
      const high = entry.seconds_max * factor;
      if (seconds === undefined || seconds < low || seconds > high)
        off.push(
          `${entry.model_id} on ${entry.machine_id}: estimate ${seconds?.toFixed(1)} s, ` +
            `measured ${entry.seconds_min}-${entry.seconds_max} s (${entry.source})`,
        );
    }
    expect(off).toEqual([]);
  });

  it('does not apply the discrete-card Kandinsky discount to integrated ROCm APUs', () => {
    const rocmApu = profiles.find(
      (candidate) => candidate.backend === 'rocm' && candidate.is_integrated,
    );
    expect(rocmApu?.machine_id).toBe('rocm-igpu-ram64g');
    const { device, capabilities } = machine(rocmApu!);
    expect(
      hardwareBundleSeconds('photo_bundle', 'kandinsky_imagesr_2_q8', device.id, {
        device,
        systemRamBytes: capabilities.system_ram_total,
      }),
    ).toBeCloseTo(1430);
  });
});

// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/svelte';
import { afterEach, expect, it } from 'vitest';
import VideoMemory from './VideoMemory.svelte';
import { resetLocaleForTests, setLocalePreference } from './lib/i18n';
import type { VideoMemoryStatus } from './lib/types';
afterEach(() => {
  cleanup();
  resetLocaleForTests();
});

it('shows the failed stage and captured GPU evidence independently of changed settings', () => {
  const memory: VideoMemoryStatus = {
    job_id: 'failed-job',
    device: 'cuda:0',
    stage: 'decoding',
    low_memory: false,
    clip_frames: 9,
    vae_tile_size: 512,
    blocks_to_swap: 0,
    offload_tensors: false,
    output_width: 2160,
    output_height: 3840,
    gpu_sample_available: true,
    shared_memory: false,
    device_total_memory: 16 * 1024 ** 3,
    device_free_memory: 1024 ** 3,
    device_allocated_memory: 12 * 1024 ** 3,
    device_reserved_memory: 14 * 1024 ** 3,
    device_peak_memory: 13 * 1024 ** 3,
    system_ram_available: 10 * 1024 ** 3,
    process_ram: 6 * 1024 ** 3,
    elapsed_seconds: 30,
    oom: true,
  };
  render(VideoMemory, { memory, lowMemory: true, outputDimensions: '720 × 1280' });
  expect(screen.getByText('Out of memory')).toBeTruthy();
  expect(screen.getByText('VAE decoding')).toBeTruthy();
  expect(screen.getByText('12.00 GiB / 13.00 GiB')).toBeTruthy();
  expect(screen.getByText('1.00 GiB / 16.00 GiB')).toBeTruthy();
  expect(screen.getByText(/2160 × 3840 · up to 9 frames\/clip · standard/)).toBeTruthy();
  expect(screen.getByText(/Readings captured at failure/)).toBeTruthy();
});

it.each(['mps', 'cpu', 'xpu:0', 'directml:0'])(
  'does not offer ineffective GPU offload on %s',
  (id) => {
    render(VideoMemory, { device: { id } as never });
    expect(screen.queryByRole('checkbox', { name: 'Reduce GPU memory' })).toBeNull();
  },
);
it.each(['cuda:0', 'cuda:1'])('offers the real CPU offload control on CUDA/ROCm %s', (id) => {
  render(VideoMemory, { device: { id } as never });
  expect(screen.getByRole('checkbox', { name: 'Reduce GPU memory' })).toBeTruthy();
});

const flash = { engine_kind: 'flashvsr', temporal_window: 37, temporal_overlap: 8 };
const reading = (changes: Partial<VideoMemoryStatus>): VideoMemoryStatus => ({
  job_id: 'job',
  device: 'mps',
  stage: 'decoding',
  low_memory: true,
  clip_frames: 5,
  vae_tile_size: 128,
  blocks_to_swap: 0,
  offload_tensors: false,
  output_width: 1920,
  output_height: 1080,
  gpu_sample_available: true,
  shared_memory: true,
  device_total_memory: 0,
  device_free_memory: 0,
  device_allocated_memory: 9 * 1024 ** 3,
  device_reserved_memory: 0,
  device_peak_memory: 11 * 1024 ** 3,
  system_ram_available: 4 * 1024 ** 3,
  process_ram: 12 * 1024 ** 3,
  elapsed_seconds: 30,
  oom: false,
  ...changes,
});

it('explains FlashVSR by its tiles and windows, with no SeedVR2 numbers and nothing to set', () => {
  render(VideoMemory, {
    model: flash,
    device: { id: 'mps', total_memory: 10 * 1024 ** 3 } as never,
    outputDimensions: '3840 × 2160',
  });
  const text = screen.getByLabelText('FlashVSR memory').textContent ?? '';
  expect(text).toMatch(/Apple GPU · automatic memory management/);
  expect(text).toMatch(/tiles sized to this Mac's memory, so there is no memory setting/);
  expect(text).toMatch(/windows of up to 37 frames, each with up to 8\s+frames of run-up/);
  expect(text).toMatch(/with less free memory, the windows are shorter/);
  expect(text).toMatch(/Requested output: 3840 × 2160\. Jobs on large\s+frames can take hours\./);
  expect(text).not.toMatch(/SeedVR2|VAE|per clip|offload|GiB|Capacity/);
  expect(screen.queryByRole('checkbox')).toBeNull();
});

it('reads a FlashVSR job in windows, without VAE, clip or PyTorch wording', () => {
  render(VideoMemory, { model: flash, memory: reading({ clip_frames: 37 }), running: true });
  const text = screen.getByLabelText('FlashVSR memory').textContent ?? '';
  expect(screen.getByText('Decoding')).toBeTruthy();
  expect(text).toMatch(/1920 × 1080 · windows of 37 frames · automatic memory management/);
  expect(screen.getByText('9.00 GiB / 11.00 GiB')).toBeTruthy();
  expect(text).toMatch(/Measured every second\./);
  expect(text).not.toMatch(/VAE|frames\/clip|PyTorch/);
});

it('leaves the window count out when the engine does not report one', () => {
  render(VideoMemory, { model: flash, memory: reading({ clip_frames: 0, stage: 'enhancing' }) });
  expect(screen.getByText('Diffusion')).toBeTruthy();
  expect(screen.getByLabelText('FlashVSR memory').textContent).toMatch(
    /1920 × 1080 · automatic memory management/,
  );
});

it("keeps a SeedVR2 job's readings in SeedVR2 terms while FlashVSR is selected", () => {
  render(VideoMemory, { model: flash, memoryEngine: 'seedvr2', memory: reading({}) });
  expect(screen.getByText('VAE decoding')).toBeTruthy();
  expect(screen.getByText(/1920 × 1080 · up to 5 frames\/clip · automatic memory management/));
  expect(screen.getByText(/Reserved memory includes allocated tensors and PyTorch's cache/));
});

it('keeps the SeedVR2 panel as it was', () => {
  render(VideoMemory, {
    model: { engine_kind: 'seedvr2', temporal_window: 21, temporal_overlap: 0 },
    device: { id: 'mps', total_memory: 10 * 1024 ** 3 } as never,
    outputDimensions: '720 × 1280',
  });
  const text = screen.getByLabelText('SeedVR2 memory').textContent ?? '';
  expect(text).toMatch(/Up to 5 frames per clip · 128 px VAE tiles\./);
  expect(text).toMatch(/Requested output: 720 × 1280\. Memory saving keeps\s+this size\./);
  expect(text).toMatch(/10 GB shared memory\./);
});

it('gives the card as whole GB, like the rest of the window (GUI campaign B04)', () => {
  render(VideoMemory, {
    model: { engine_kind: 'seedvr2', temporal_window: 21, temporal_overlap: 0 },
    device: { id: 'cuda:0', total_memory: 16 * 1024 ** 3 } as never,
    outputDimensions: '7680 × 4320 · 4×',
  });
  const text = screen.getByLabelText('SeedVR2 memory').textContent ?? '';
  expect(text).toMatch(/16 GB device capacity\. Capacity is not a guarantee/);
  expect(text).not.toMatch(/GiB/);
});

it('zh-CN: the sentences join with 。 and no ASCII full stop or stray spaces (GUI campaign B11)', () => {
  setLocalePreference('zh-CN');
  render(VideoMemory, {
    model: { engine_kind: 'seedvr2', temporal_window: 21, temporal_overlap: 0 },
    device: { id: 'cuda:0', total_memory: 16 * 1024 ** 3 } as never,
    outputDimensions: '7680 × 4320 · 4×',
  });
  const panel = document.querySelector('.memory-panel') as HTMLElement;
  const paragraphs = [...panel.querySelectorAll('p')].map((p) => p.textContent ?? '');
  const requested = paragraphs.find((p) => p.includes('7680 × 4320')) ?? '';
  expect(requested).toMatch(/^目标输出：7680 × 4320 · 4×。\S/);
  for (const text of paragraphs) {
    expect(text).not.toMatch(/。 /);
    expect(text).not.toMatch(/×\. /);
  }
});

it('zh-CN automatic panel: no ASCII full stop after the size (GUI campaign B11)', () => {
  setLocalePreference('zh-CN');
  render(VideoMemory, {
    model: { engine_kind: 'flashvsr', temporal_window: 37, temporal_overlap: 8 },
    device: { id: 'cuda:0', total_memory: 16 * 1024 ** 3 } as never,
    outputDimensions: '7680 × 4320 · 4×',
  });
  const text = document.querySelector('.memory-panel')?.textContent ?? '';
  expect(text).toMatch(/目标输出：7680 × 4320 · 4×。处理/);
});

it('ja: omits ASCII space gap between concatenated sentences', () => {
  setLocalePreference('ja');
  render(VideoMemory, {
    model: { engine_kind: 'flashvsr', temporal_window: 37, temporal_overlap: 8 },
    device: { id: 'cuda:0', total_memory: 16 * 1024 ** 3 } as never,
    outputDimensions: '7680 × 4320 · 4×',
  });
  const text = document.querySelector('.memory-panel')?.textContent ?? '';
  expect(text).not.toMatch(/×\.\s+Large|×。\s+/);
});

it.each(['cpu', 'xpu:0', 'directml:0'])(
  'says SeedVR2 cannot run on %s instead of showing a plan',
  (id) => {
    render(VideoMemory, {
      model: { engine_kind: 'seedvr2', temporal_window: 21, temporal_overlap: 0 },
      device: { id, total_memory: 16 * 1024 ** 3 } as never,
      outputDimensions: '720 × 1280',
    });
    const text = screen.getByLabelText('SeedVR2 memory').textContent ?? '';
    expect(text).toMatch(
      /Redraw needs an NVIDIA graphics card with the CUDA engine, a supported AMD card with the ROCm engine, or an Apple silicon Mac\./,
    );
    expect(text).not.toMatch(/Up to 5 frames per clip/);
  },
);

it.each(['flashvsr', 'kandinsky_vsr', 'other_vsr'])(
  'never advises Reduce GPU memory on %s OOM where that setting is not shown',
  (engineKind) => {
    render(VideoMemory, {
      model: { engine_kind: engineKind, temporal_window: 37, temporal_overlap: 8 },
      device: { id: 'cuda:0', total_memory: 16 * 1024 ** 3 } as never,
      lowMemory: false,
      memory: reading({
        device: 'cuda:0',
        shared_memory: false,
        low_memory: false,
        blocks_to_swap: 0,
        offload_tensors: false,
        oom: true,
      }),
    });
    const recovery = document.querySelector('.recovery')?.textContent ?? '';
    expect(recovery).not.toMatch(/Reduce GPU memory|Memory saving/i);
    expect(recovery).toMatch(/Close other programs that use the GPU/i);
    expect(recovery).toMatch(/smaller Size or Target/i);
    expect(recovery).toMatch(/another video model|tiled HAT-S/i);
  },
);

it('never advises Reduce GPU memory for a FlashVSR OOM reading even when SeedVR2 is selected', () => {
  render(VideoMemory, {
    model: { engine_kind: 'seedvr2', temporal_window: 21, temporal_overlap: 0 },
    memoryEngine: 'flashvsr',
    device: { id: 'cuda:0', total_memory: 16 * 1024 ** 3 } as never,
    lowMemory: false,
    memory: reading({
      device: 'cuda:0',
      shared_memory: false,
      low_memory: false,
      blocks_to_swap: 0,
      offload_tensors: false,
      oom: true,
    }),
  });
  const recovery = document.querySelector('.recovery')?.textContent ?? '';
  expect(recovery).not.toMatch(/Reduce GPU memory|Memory saving/i);
  expect(recovery).toMatch(/Close other programs that use the GPU/i);
});

it.each([true, false])(
  'describes CUDA/ROCm SeedVR2 with 128 px VAE tiles and free-VRAM planning (lowMemory=%s)',
  (lowMemory) => {
    render(VideoMemory, {
      model: { engine_kind: 'seedvr2', temporal_window: 21, temporal_overlap: 0 },
      device: { id: 'cuda:0', total_memory: 24 * 1024 ** 3 } as never,
      lowMemory,
      outputDimensions: '1920 × 1080',
    });
    const text = screen.getByLabelText('SeedVR2 memory').textContent ?? '';
    expect(text).toMatch(/128 px VAE tiles/);
    expect(text).toMatch(/free GPU memory/i);
    expect(text).not.toMatch(/512 px|Up to 9 frames per clip|CPU block and tensor offload is off/);
  },
);

it('describes the actual SeedVR2 plan in readings and never advises Reduce GPU memory when already on or chosen from VRAM', () => {
  const residentOom = reading({
    device: 'cuda:0',
    shared_memory: false,
    low_memory: false,
    clip_frames: 21,
    vae_tile_size: 128,
    blocks_to_swap: 0,
    offload_tensors: false,
    gpu_sample_available: true,
    oom: true,
  });
  render(VideoMemory, {
    model: { engine_kind: 'seedvr2', temporal_window: 21, temporal_overlap: 0 },
    device: { id: 'cuda:0', total_memory: 24 * 1024 ** 3 } as never,
    lowMemory: true,
    memory: residentOom,
  });
  const text = screen.getByLabelText('SeedVR2 memory').textContent ?? '';
  expect(text).toMatch(
    /1920 × 1080 · up to 21 frames\/clip · standard · 128 px VAE tiles · CPU block swap and tensor offload off/,
  );
  const recovery = document.querySelector('.recovery')?.textContent ?? '';
  expect(recovery).not.toMatch(/Enable Reduce GPU memory/i);
  expect(recovery).toMatch(/free GPU memory/i);
  expect(recovery).toMatch(/Close other programs that use the GPU/i);
});

it('describes an offloaded CUDA SeedVR2 plan and marks offload as already active on OOM', () => {
  render(VideoMemory, {
    model: { engine_kind: 'seedvr2', temporal_window: 21, temporal_overlap: 0 },
    device: { id: 'cuda:0', total_memory: 8 * 1024 ** 3 } as never,
    lowMemory: false,
    memory: reading({
      device: 'cuda:0',
      shared_memory: false,
      low_memory: true,
      clip_frames: 5,
      vae_tile_size: 128,
      blocks_to_swap: 32,
      offload_tensors: true,
      gpu_sample_available: true,
      oom: true,
    }),
  });
  const text = screen.getByLabelText('SeedVR2 memory').textContent ?? '';
  expect(text).toMatch(
    /1920 × 1080 · up to 5 frames\/clip · memory saving · 128 px VAE tiles · CPU block swap \(32 blocks\) and tensor offload on/,
  );
  const recovery = document.querySelector('.recovery')?.textContent ?? '';
  expect(recovery).not.toMatch(/Enable Reduce GPU memory/i);
  expect(recovery).toMatch(/CPU block swap and tensor offload were already active/i);
});

it('only advises enabling Reduce GPU memory on CUDA when free VRAM was unavailable and the box is off', () => {
  const unsampled = reading({
    device: 'cuda:0',
    shared_memory: false,
    low_memory: false,
    clip_frames: 5,
    vae_tile_size: 128,
    blocks_to_swap: 0,
    offload_tensors: false,
    gpu_sample_available: false,
    oom: true,
  });
  render(VideoMemory, {
    model: { engine_kind: 'seedvr2', temporal_window: 21, temporal_overlap: 0 },
    device: { id: 'cuda:0', total_memory: 16 * 1024 ** 3 } as never,
    lowMemory: false,
    memory: unsampled,
  });
  expect(document.querySelector('.recovery')?.textContent ?? '').toMatch(
    /Enable Reduce GPU memory\./,
  );
  cleanup();

  render(VideoMemory, {
    model: { engine_kind: 'seedvr2', temporal_window: 21, temporal_overlap: 0 },
    device: { id: 'cuda:0', total_memory: 16 * 1024 ** 3 } as never,
    lowMemory: true,
    memory: unsampled,
  });
  expect(document.querySelector('.recovery')?.textContent ?? '').not.toMatch(
    /Enable Reduce GPU memory/i,
  );
});

it('renders accurate German SeedVR2 CUDA plan and OOM recovery text (ß, du)', () => {
  setLocalePreference('de');
  render(VideoMemory, {
    model: { engine_kind: 'seedvr2', temporal_window: 21, temporal_overlap: 0 },
    device: { id: 'cuda:0', total_memory: 24 * 1024 ** 3 } as never,
    lowMemory: true,
    memory: reading({
      device: 'cuda:0',
      shared_memory: false,
      low_memory: false,
      clip_frames: 21,
      vae_tile_size: 128,
      blocks_to_swap: 0,
      offload_tensors: false,
      gpu_sample_available: true,
      oom: true,
    }),
  });
  const text = screen.getByLabelText('SeedVR2-Speicher').textContent ?? '';
  expect(text).toMatch(/128\s*px/);
  expect(text).toMatch(/bis zu 21 Frames\/Clip/);
  expect(text).toMatch(/CPU-Block-Swap und Tensor-Offload aus/);
  expect(text).not.toMatch(/512\s*px|Bis zu 9 Frames pro Clip/);
  const recovery = document.querySelector('.recovery')?.textContent ?? '';
  expect(recovery).toMatch(/Schließe andere Programme/);
  expect(recovery).toMatch(/Wähle eine kleinere Größe oder ein kleineres Ziel/);
  expect(recovery).not.toMatch(/GPU-Speicher reduzieren.*aktivier/i);
});

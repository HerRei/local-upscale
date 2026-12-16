<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import type { CatalogVideoModel, DeviceInfo, VideoMemoryStatus } from './lib/types';
  import { videoEngineName } from './lib/videoEngines';

  export let lowMemory = true;
  export let device: DeviceInfo | undefined = undefined;
  export let memory: VideoMemoryStatus | undefined = undefined;
  export let running = false;
  export let outputDimensions = '';
  export let disabled = false;
  /** The selected video model; its engine decides what the panel explains. */
  export let model:
    Pick<CatalogVideoModel, 'engine_kind' | 'temporal_window' | 'temporal_overlap'> | undefined =
    undefined;
  /** The engine that produced `memory`, when that is known; otherwise the selected one. */
  export let memoryEngine = '';
  const dispatch = createEventDispatcher<{ change: boolean }>();
  const gib = (bytes: number) => `${(bytes / 1024 ** 3).toFixed(2)} GiB`;
  $: shared = device?.id.startsWith('mps');
  $: separateGpu = device?.id.startsWith('cuda');
  $: engine = model?.engine_kind ?? 'seedvr2';
  $: kandinsky = engine === 'kandinsky_vsr';
  $: automatic = engine === 'flashvsr' || kandinsky;
  $: readingEngine = memoryEngine || engine;
  $: automaticReadings = ['flashvsr', 'kandinsky_vsr'].includes(readingEngine);
  // FlashVSR has no VAE and no clips: it decodes with its own decoder, window by window.
  const flashLabels: Record<string, string> = {
    preparing_clip: 'Preparing window',
    encoding: 'Encoding',
    decoding: 'Decoding',
    finishing: 'Finishing window',
  };
  const labels: Record<string, string> = {
    loading_audio_denoise: 'Loading audio model',
    audio_denoise: 'Audio cleanup',
    loading_model: 'Loading model',
    reading_frames: 'Reading frames',
    preparing_clip: 'Preparing clip',
    encoding: 'VAE encoding',
    enhancing: 'Diffusion',
    decoding: 'VAE decoding',
    finishing: 'Finishing clip',
    saving: 'Saving video',
  };
</script>

<div
  class="memory-panel"
  class:failed={memory?.oom}
  aria-label={`${videoEngineName(engine)} memory`}
>
  {#if automatic}
    <strong>
      {shared ? 'Apple GPU · automatic memory management' : 'Automatic memory management'}
    </strong>
    <p>
      {#if kandinsky}
        Available memory determines the window length and how the model loads its weights. The
        windows overlap, and their shared frames are blended.
      {:else}
        Large frames are split into {shared
          ? "tiles sized to this Mac's memory, so there is no memory setting."
          : 'tiles sized to the GPU memory, so there is no memory setting.'}
        The video is processed in windows of {model?.temporal_window} frames; each starts with {model?.temporal_overlap}
        frames of run-up from the window before.
      {/if}
    </p>
    <p>
      Requested output: <strong>{outputDimensions || 'Choose a video'}</strong>. Jobs on large
      frames can take hours.
    </p>
  {:else}
    {#if separateGpu}<label class="memory-choice">
        <input
          type="checkbox"
          checked={lowMemory}
          {disabled}
          on:change={(event) => dispatch('change', event.currentTarget.checked)}
        /> Reduce GPU memory
      </label>
    {:else}<strong>
        {shared ? 'Apple GPU · automatic memory management' : 'SeedVR2 memory'}
      </strong>{/if}
    <p>
      {(lowMemory && separateGpu) || shared || device?.id === 'cpu'
        ? 'Up to 5 frames per clip · 128 px VAE tiles.'
        : 'Up to 9 frames per clip · 512 px VAE tiles.'}
      {#if lowMemory && separateGpu}
        32 diffusion blocks and intermediate tensors offload to CPU. Uses more system RAM and can be
        slower.{:else if separateGpu}
        CPU block and tensor offload is off. Larger tiles and clips use substantially more GPU
        memory.{:else if shared}
        Uses shared system memory with small tiles and short clips automatically. CPU block offload
        is not used. Safe memory mode belongs to frame-by-frame models.{:else if device?.id.startsWith('xpu') || device?.id.startsWith('directml')}
        SeedVR2 offload is not implemented for this backend. Use a supported CUDA/ROCm or Apple GPU
        backend.{/if}
      Smaller tiles and shorter clips can affect seams and temporal consistency.
    </p>
    <p>
      Requested output: <strong>{outputDimensions || 'Choose a video'}</strong>. Memory saving keeps
      this size.
    </p>
    <p>
      {#if device?.total_memory}{gib(device.total_memory)}
        {shared ? 'shared memory' : 'device capacity'}.{' '}{/if}Capacity is not a guarantee that a
      clip fits; output dimensions and clip length also matter.
    </p>
  {/if}
  {#if memory}
    <div class="reading-title">
      <strong>
        {memory.oom ? 'Out of memory' : running ? 'Live memory' : 'Last job memory'}
      </strong><span>
        {(readingEngine === 'flashvsr' ? flashLabels[memory.stage] : undefined) ??
          labels[memory.stage] ??
          memory.stage}
      </span>
    </div>
    <p>
      {#if automaticReadings}
        {memory.output_width} × {memory.output_height} · {memory.clip_frames
          ? `windows of ${memory.clip_frames} frames · `
          : ''}automatic memory management
      {:else}
        {memory.output_width} × {memory.output_height} · up to {memory.clip_frames} frames/clip · {memory.shared_memory
          ? 'automatic memory management'
          : memory.low_memory
            ? 'memory saving'
            : 'standard'}
      {/if}
    </p>
    <dl>
      {#if memory.gpu_sample_available}
        <div>
          <dt>GPU allocated / peak</dt>
          <dd>{gib(memory.device_allocated_memory)} / {gib(memory.device_peak_memory)}</dd>
        </div>
        {#if !memory.shared_memory}
          <div>
            <dt>GPU reserved</dt>
            <dd>{gib(memory.device_reserved_memory)}</dd>
          </div>
          <div>
            <dt>GPU free / total</dt>
            <dd>{gib(memory.device_free_memory)} / {gib(memory.device_total_memory)}</dd>
          </div>
        {/if}
      {:else}<div>
          <dt>GPU memory</dt>
          <dd>Measurement unavailable</dd>
        </div>{/if}
      <div>
        <dt>System RAM available</dt>
        <dd>{gib(memory.system_ram_available)}</dd>
      </div>
      <div>
        <dt>Worker RAM</dt>
        <dd>{gib(memory.process_ram)}</dd>
      </div>
    </dl>
    <p class="explanation">
      {automaticReadings
        ? ''
        : "Reserved memory includes allocated tensors and PyTorch's cache. "}{memory.oom
        ? 'Readings captured at failure.'
        : running
          ? 'Measured every second.'
          : 'Readings from the last job.'}
    </p>
    {#if memory.oom}<p class="recovery">
        {memory.device.startsWith('mps')
          ? 'Apple GPU memory management was already active. '
          : memory.device.startsWith('cuda')
            ? memory.low_memory
              ? 'Memory saving was already enabled. '
              : 'Enable Reduce GPU memory. '
            : ''}Choose a smaller Output resolution, or switch to tiled HAT-S for large video.
      </p>{/if}
  {/if}
</div>

<style>
  .memory-panel {
    margin: var(--space-6) 0;
    padding: 14px;
    background: var(--memory-fill);
    border: 1px solid var(--memory-border);
    border-radius: var(--radius);
    font-size: var(--text-md);
  }
  .memory-panel.failed {
    border-color: var(--memory-error-border);
  }
  .memory-choice {
    display: flex;
    align-items: center;
    gap: 9px;
    font-weight: 600;
    font-size: var(--text-lg);
  }
  input {
    accent-color: var(--memory-control);
  }
  p {
    color: var(--memory-secondary);
    line-height: 1.5;
    margin: 9px 0 0;
  }
  strong {
    color: var(--memory-text);
  }
  .reading-title {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-3) var(--space-5);
    justify-content: space-between;
    padding-top: 13px;
    margin-top: 13px;
    border-top: 1px solid var(--memory-divider);
  }
  .reading-title span {
    color: var(--memory-label);
  }
  dl {
    margin: var(--space-5) 0 0;
  }
  dl div {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: var(--space-2) 10px;
    margin-top: 7px;
  }
  dt {
    color: var(--memory-secondary);
  }
  dd {
    margin: 0;
    font-variant-numeric: tabular-nums;
  }
  .explanation {
    font-size: var(--text-sm);
  }
  .recovery {
    color: var(--memory-error-text);
  }
</style>

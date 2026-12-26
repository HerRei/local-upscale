<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { activeLocale, formatNumber, t } from './lib/i18n';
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
  /** A card's or a Mac's memory as the rest of the window gives it: whole GB. */
  const capacity = (bytes: number) =>
    `${formatNumber(Math.round(bytes / 1024 ** 3), { useGrouping: false })} GB`;
  // Chinese and Japanese run sentences together after 。; the other languages put a space between them.
  $: gap = $activeLocale === 'zh-CN' || $activeLocale === 'ja' ? '' : ' ';
  /** `Requested output: {{size}}.` around the size, which the panel sets in bold. */
  $: requested = $t('videoMemory.requestedOutput', { size: '\u0000' }).split('\u0000');
  $: shared = device?.id.startsWith('mps');
  $: separateGpu = device?.id.startsWith('cuda');
  $: engine = model?.engine_kind ?? 'seedvr2';
  $: kandinsky = engine === 'kandinsky_vsr';
  $: automatic = engine === 'flashvsr' || kandinsky;
  $: readingEngine = memoryEngine || engine;
  $: automaticReadings = readingEngine !== 'seedvr2';
  $: seedOffloadActive = Boolean(memory && (memory.blocks_to_swap > 0 || memory.offload_tensors));
  $: seedOffloadLabel = !memory
    ? ''
    : memory.blocks_to_swap > 0 && memory.offload_tensors
      ? $t('videoMemory.planOffloadBoth', { blocks: memory.blocks_to_swap })
      : memory.blocks_to_swap > 0
        ? $t('videoMemory.planOffloadBlocks', { blocks: memory.blocks_to_swap })
        : memory.offload_tensors
          ? $t('videoMemory.planOffloadTensors')
          : $t('videoMemory.planOffloadOff');
  // FlashVSR has no VAE and no clips: it decodes with its own decoder, window by window.
  $: flashLabels = {
    preparing_clip: $t('videoMemory.stage.preparingWindow'),
    encoding: $t('videoMemory.stage.encoding'),
    decoding: $t('videoMemory.stage.decoding'),
    finishing: $t('videoMemory.stage.finishingWindow'),
  } as Record<string, string>;
  $: labels = {
    loading_audio_denoise: $t('workerStage.loadingAudioDenoise'),
    audio_denoise: $t('workerStage.audioDenoise'),
    loading_model: $t('videoMemory.stage.loadingModel'),
    reading_frames: $t('videoMemory.stage.readingFrames'),
    preparing_clip: $t('workerStage.preparingClip'),
    encoding: $t('videoMemory.stage.vaeEncoding'),
    enhancing: $t('videoMemory.stage.diffusion'),
    decoding: $t('videoMemory.stage.vaeDecoding'),
    finishing: $t('workerStage.finishing'),
    saving: $t('workerStage.saving'),
  } as Record<string, string>;
</script>

<div
  class="memory-panel"
  class:failed={memory?.oom}
  aria-label={$t('videoMemory.panelAria', { engine: videoEngineName(engine) })}
>
  {#if automatic}
    <strong>
      {shared ? $t('videoMemory.appleAuto') : $t('videoMemory.auto')}
    </strong>
    <p>
      {#if kandinsky}
        {$t('videoMemory.kandinskyDesc')}
      {:else}
        {$t(shared ? 'videoMemory.flashMacDesc' : 'videoMemory.flashGpuDesc', {
          window: model?.temporal_window ?? '',
          overlap: model?.temporal_overlap ?? '',
        })}
      {/if}
    </p>
    <p>
      {requested[0]}<strong>
        {outputDimensions || $t('videoMemory.chooseVideo')}
      </strong>{`${requested[1] ?? ''}${gap}${$t('videoMemory.largeFramesHours')}`}
    </p>
  {:else}
    {#if separateGpu}<label class="memory-choice">
        <input
          type="checkbox"
          checked={lowMemory}
          {disabled}
          on:change={(event) => dispatch('change', event.currentTarget.checked)}
        />
        {$t('videoMemory.reduceGpuMemory')}
      </label>
    {:else}<strong>
        {shared ? $t('videoMemory.appleAuto') : $t('videoMemory.seedvr2Heading')}
      </strong>{/if}
    <p>
      <!-- Redraw runs only on CUDA/ROCm and Apple GPUs (core/video_memory.py). -->
      {[
        ...(separateGpu
          ? [
              $t('videoMemory.seedvr2CudaPlan'),
              lowMemory ? $t('videoMemory.seedvr2LowMem') : $t('videoMemory.seedvr2FullGpu'),
            ]
          : device && !shared
            ? [$t('videoMemory.seedvr2Unsupported')]
            : [
                $t('videoMemory.seedvr2SmallClips'),
                ...(shared ? [$t('videoMemory.seedvr2Apple')] : []),
              ]),
        $t('videoMemory.seedvr2SeamsNote'),
      ].join(gap)}
    </p>
    <p>
      {requested[0]}<strong>
        {outputDimensions || $t('videoMemory.chooseVideo')}
      </strong>{`${requested[1] ?? ''}${gap}${$t('videoMemory.memorySavingKeepsSize')}`}
    </p>
    <p>
      {[
        ...(device?.total_memory
          ? [
              $t(shared ? 'videoMemory.capacityShared' : 'videoMemory.capacityDevice', {
                size: capacity(device.total_memory),
              }),
            ]
          : []),
        $t('videoMemory.capacityCaveat'),
      ].join(gap)}
    </p>
  {/if}
  {#if memory}
    <div class="reading-title">
      <strong>
        {memory.oom
          ? $t('videoMemory.statusOom')
          : running
            ? $t('videoMemory.statusLive')
            : $t('videoMemory.statusLastJob')}
      </strong><span>
        {(readingEngine === 'flashvsr' ? flashLabels[memory.stage] : undefined) ??
          labels[memory.stage] ??
          memory.stage}
      </span>
    </div>
    <p>
      {#if automaticReadings}
        {memory.clip_frames
          ? $t('videoMemory.readingAutoWindows', {
              width: memory.output_width,
              height: memory.output_height,
              frames: memory.clip_frames,
            })
          : $t('videoMemory.readingAuto', {
              width: memory.output_width,
              height: memory.output_height,
            })}
      {:else}
        {$t('videoMemory.readingClips', {
          width: memory.output_width,
          height: memory.output_height,
          frames: memory.clip_frames,
          mode: memory.shared_memory
            ? $t('videoMemory.modeAuto')
            : seedOffloadActive || memory.low_memory
              ? $t('videoMemory.modeSaving')
              : $t('videoMemory.modeStandard'),
          tile: memory.vae_tile_size,
          offload: seedOffloadLabel,
        })}
      {/if}
    </p>
    <dl>
      {#if memory.gpu_sample_available}
        <div>
          <dt>{$t('videoMemory.metric.gpuAllocatedPeak')}</dt>
          <dd>{gib(memory.device_allocated_memory)} / {gib(memory.device_peak_memory)}</dd>
        </div>
        {#if !memory.shared_memory}
          <div>
            <dt>{$t('videoMemory.metric.gpuReserved')}</dt>
            <dd>{gib(memory.device_reserved_memory)}</dd>
          </div>
          <div>
            <dt>{$t('videoMemory.metric.gpuFreeTotal')}</dt>
            <dd>{gib(memory.device_free_memory)} / {gib(memory.device_total_memory)}</dd>
          </div>
        {/if}
      {:else}<div>
          <dt>{$t('enhance.fix.memoryKindGpu')}</dt>
          <dd>{$t('videoMemory.metric.unavailable')}</dd>
        </div>{/if}
      <div>
        <dt>{$t('videoMemory.metric.systemRamAvailable')}</dt>
        <dd>{gib(memory.system_ram_available)}</dd>
      </div>
      <div>
        <dt>{$t('videoMemory.metric.workerRam')}</dt>
        <dd>{gib(memory.process_ram)}</dd>
      </div>
    </dl>
    <p class="explanation">
      {automaticReadings ? '' : `${$t('videoMemory.explanationReserved')} `}{memory.oom
        ? $t('videoMemory.explanationOom')
        : running
          ? $t('videoMemory.explanationLive')
          : $t('videoMemory.explanationLast')}
    </p>
    {#if memory.oom}<p class="recovery">
        {#if automaticReadings}{memory.device.startsWith('mps')
            ? `${$t('videoMemory.recoveryApple')} `
            : ''}{$t('videoMemory.recoveryCloseGpu')}{' '}{$t(
            'videoMemory.recoverySuffix',
          )}{:else}{memory.device.startsWith('mps')
            ? `${$t('videoMemory.recoveryApple')} `
            : memory.device.startsWith('cuda')
              ? seedOffloadActive
                ? `${$t('videoMemory.recoveryCudaActive')} `
                : memory.gpu_sample_available
                  ? `${$t('videoMemory.recoveryCudaAutoPlan')} `
                  : !memory.low_memory && !lowMemory && separateGpu && !automatic
                    ? `${$t('videoMemory.recoveryCudaEnable')} `
                    : ''
              : ''}{$t('videoMemory.recoveryCloseGpu')}{' '}{$t('videoMemory.recoverySuffix')}{/if}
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

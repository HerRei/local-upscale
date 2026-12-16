<script lang="ts">
  import { onMount } from 'svelte';
  import MediaIllustration from './MediaIllustration.svelte';
  import type { MediaItem, SequenceProxyStatus } from './lib/types';

  export let media: MediaItem;
  /** A result still being prepared: the note sits over the picture instead of filling the stage. */
  export let loading = '';
  /** Sequence playback copy activity overlay shown over the first frame (W-20). */
  export let sequenceProxy: SequenceProxyStatus | null = null;
  export let onStop: (() => void) | undefined = undefined;
  export let onMake: (() => void) | undefined = undefined;
  const mountedAt = Date.now();
  let now = mountedAt;
  const labels: Record<string, string> = {
    opening: 'Opening file',
    decoding_video: 'Reading the first video frame',
    decoding_image: 'Reading image pixels',
    converting_hdr: 'Converting HDR to an SDR preview',
    preparing_preview: 'Creating preview',
  };
  $: elapsed = Math.max(0, Math.floor((now - (media.probe_started_at ?? mountedAt)) / 1000));
  $: stage = loading
    ? 'Creating preview'
    : (labels[media.probe_stage ?? ''] ?? 'Waiting for the preview engine');
  onMount(() => {
    if (sequenceProxy) return;
    const timer = setInterval(() => {
      now = Date.now();
    }, 1000);
    return () => clearInterval(timer);
  });
</script>

{#if sequenceProxy}
  <div
    class="viewer-banner sequence-proxy-activity"
    role="status"
    aria-busy={sequenceProxy.state === 'making' ? 'true' : undefined}
    on:pointerdown|stopPropagation
  >
    {#if sequenceProxy.state === 'making'}
      <span class="playback-spinner" aria-hidden="true"></span>
      <span>Making a playback copy… {Math.round(sequenceProxy.progress)} %</span>
      <button type="button" class="link-button" on:click={() => onStop?.()}>Stop</button>
    {:else}
      <span
        title={sequenceProxy.state === 'failed' ? sequenceProxy.message || undefined : undefined}
      >
        Shown by its first frame.
      </span>
      <button type="button" class="link-button" on:click={() => onMake?.()}>
        Make a playback copy
      </button>
    {/if}
  </div>
{:else}
  <div class="canvas-empty preview-activity" class:over-picture={loading} aria-busy="true">
    {#if !loading}<MediaIllustration active />{/if}
    <h2>{loading ? `Loading ${loading}…` : 'Preparing preview…'}</h2>
    {#if !loading}<p class="filename" title={media.name}>{media.name}</p>{/if}
    <div class="phase">
      <span class="activity-dot" aria-hidden="true"></span><span role="status">{stage}</span>
    </div>
    {#if !loading}<p class="elapsed" aria-hidden="true">{elapsed} s elapsed</p>{/if}
    {#if elapsed >= 15 && !loading}<p class="slow-file">
        Large files and files stored in iCloud can take longer to open.
      </p>{/if}
  </div>
{/if}

<style>
  .preview-activity {
    max-width: 420px;
    padding: var(--space-7);
  }
  .preview-activity.over-picture {
    padding: 14px 18px;
    border: 1px solid var(--border);
    border-radius: var(--radius-surface);
    background: var(--panel);
  }
  .over-picture h2 {
    margin: 0 0 var(--space-4);
  }
  .filename {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    max-width: 360px;
  }
  .phase {
    display: flex;
    justify-content: center;
    align-items: center;
    gap: var(--space-4);
    color: var(--secondary);
    font-size: var(--text-md);
  }
  .activity-dot {
    width: 6px;
    height: 6px;
    flex: 0 0 6px;
    border-radius: 50%;
    background: var(--activity-dot);
    animation: pulse 1.5s ease-in-out infinite;
  }
  p.elapsed {
    margin: 9px 0 0;
    font-variant-numeric: tabular-nums;
    font-size: var(--text-sm);
  }
  p.slow-file {
    margin: var(--space-6) 0 0;
    max-width: 320px;
  }
  .playback-spinner {
    width: 16px;
    height: 16px;
    flex-shrink: 0;
    border: 2px solid var(--spinner-track);
    border-top-color: var(--spinner-head);
    border-radius: 50%;
    animation: playback-spin 1s linear infinite;
  }
  .sequence-proxy-activity .link-button {
    flex: none;
  }
  @keyframes playback-spin {
    to {
      transform: rotate(360deg);
    }
  }
  @keyframes pulse {
    50% {
      opacity: 0.3;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .activity-dot,
    .playback-spinner {
      animation: none;
    }
  }
</style>

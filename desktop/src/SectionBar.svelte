<script lang="ts">
  /*
   * The bar of the section preview of a video, docked at the top of the viewer like the bar of the
   * preview on a photo. It holds no state of its own: the range, the state of the run and the view
   * come in as props, and every press goes out as a callback. The close control is at the right
   * end of the first row in every state.
   */
  import HelpTip from './HelpTip.svelte';
  import StepChips from './StepChips.svelte';
  import { formatEta } from './lib/eta-display';
  import type { StepChip } from './lib/jobSteps';
  import { sectionLabel, type SectionPhase, type SectionRange } from './lib/videoSection';

  export let range: SectionRange;
  export let phase: SectionPhase = { kind: 'ready', seconds: null };
  /** What the viewer shows once a clip is there. */
  export let view: 'original' | 'split' | 'enhanced' = 'split';
  export let onView: (view: 'original' | 'split' | 'enhanced') => void = () => {};
  export let onRun: () => void = () => {};
  export let onStop: () => void = () => {};
  export let onClose: () => void = () => {};

  const TIP =
    'Runs your current settings on a short video clip where you set the start and end with I and O or by dragging the timeline markers, so you can check the result first. Start runs the whole video. Press Esc to close.';

  const VIEWS = [
    { id: 'original', label: 'Original', title: 'The video, with the marked part' },
    { id: 'split', label: 'Split', title: 'Original left, result right · drag the divider' },
    { id: 'enhanced', label: 'Result', title: 'Show only the result · hold M for the original' },
  ] as const;

  $: chips = VIEWS.map((entry): StepChip => ({ ...entry, pressed: entry.id === view }));
  $: eta = phase.kind === 'ready' || phase.kind === 'done' ? formatEta(phase.seconds ?? 0) : null;
</script>

<div
  class="patch-bar section-bar"
  role="group"
  aria-label="Preview section"
  on:pointerdown|stopPropagation
  on:wheel|stopPropagation
>
  <div class="patch-bar-line">
    <span class="section-range">{sectionLabel(range)}</span>
    <span class="patch-bar-state" role="status">
      {#if phase.kind === 'empty'}
        {phase.reason}
      {:else if phase.kind === 'running'}
        <span class="patch-bar-running"
          ><span class="activity-dot" aria-hidden="true"></span>Frame {phase.frame} of {phase.frames}{phase.seconds
            ? ` · ${formatEta(phase.seconds)} left`
            : ''}</span
        >
        <button type="button" class="patch-action" on:click={onStop}>Stop</button>
      {:else if phase.kind === 'failed'}
        <span title={phase.error || undefined}>Preview failed.</span>
        {#if phase.error}<span class="section-failure">{phase.error}</span>{/if}
        <button type="button" class="patch-link" on:click={onRun}>Try again</button>
      {:else if phase.kind === 'done'}
        <StepChips
          {chips}
          label="Showing"
          ariaLabel="Showing"
          onSelect={(id) => onView(id as typeof view)}
        />
        {#if phase.stale}
          <span>Out of date</span>
          <button type="button" class="patch-action" on:click={onRun}
            >Preview again{eta ? ` · about ${eta}` : ''}</button
          >
        {/if}
      {:else}
        <button type="button" class="patch-action" on:click={onRun}
          >{phase.kind === 'ready' && phase.download
            ? `Download ${phase.download}, then preview`
            : `Preview${eta ? ` · about ${eta}` : ''}`}</button
        >
      {/if}
    </span>
    <span class="patch-bar-end">
      <HelpTip label="Preview section" text={TIP} />
      <button
        type="button"
        class="patch-bar-close"
        aria-label="Close preview"
        title="Close (Esc)"
        on:click={onClose}>✕</button
      >
    </span>
  </div>
</div>

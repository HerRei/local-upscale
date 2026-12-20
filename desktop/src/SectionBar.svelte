<script lang="ts">
  import { backendDetail } from './lib/backendText';
  /*
   * The bar of the section preview of a video, docked at the top of the viewer like the bar of the
   * preview on a photo. It holds no state of its own: the range, the state of the run and the view
   * come in as props, and every press goes out as a callback. The close control is at the right
   * end of the first row in every state.
   */
  import HelpTip from './HelpTip.svelte';
  import StepChips from './StepChips.svelte';
  import { formatEta } from './lib/eta-display';
  import { formatNumber, t } from './lib/i18n';
  import type { StepChip } from './lib/jobSteps';
  import {
    isCancelledSectionError,
    sectionLabel,
    type SectionPhase,
    type SectionRange,
  } from './lib/videoSection';

  export let range: SectionRange;
  export let phase: SectionPhase = { kind: 'ready', seconds: null };
  /** What the viewer shows once a clip is there. */
  export let view: 'original' | 'split' | 'enhanced' = 'split';
  export let onView: (view: 'original' | 'split' | 'enhanced') => void = () => {};
  export let onRun: () => void = () => {};
  export let onStop: () => void = () => {};
  export let onClose: () => void = () => {};

  $: views = [
    {
      id: 'original',
      label: $t('modelExample.original'),
      title: $t('viewer.section.viewOriginalTitle'),
    },
    { id: 'split', label: $t('viewer.view.split'), title: $t('viewer.view.splitTitle') },
    {
      id: 'enhanced',
      label: $t('modelExample.resultFallback'),
      title: $t('viewer.view.resultTitle'),
    },
  ] as const;

  $: effectivePhase = (
    phase.kind === 'failed' && isCancelledSectionError(phase.error)
      ? { kind: 'ready', seconds: null }
      : phase
  ) as SectionPhase;
  $: chips = views.map((entry): StepChip => ({ ...entry, pressed: entry.id === view }));
  $: eta =
    effectivePhase.kind === 'ready' || effectivePhase.kind === 'done'
      ? formatEta(effectivePhase.seconds ?? 0)
      : null;
  $: fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
</script>

<div
  class="patch-bar section-bar"
  role="group"
  aria-label={$t('statusBar.previewSection')}
  on:pointerdown|stopPropagation
  on:wheel|stopPropagation
>
  <div class="patch-bar-line">
    <span class="section-range">{sectionLabel(range, $t)}</span>
    <span class="patch-bar-state" role="status">
      {#if effectivePhase.kind === 'empty'}
        {backendDetail(effectivePhase.reason, $t)}
      {:else if effectivePhase.kind === 'running'}
        {@const runningEta = effectivePhase.seconds ? formatEta(effectivePhase.seconds) : null}
        <span class="patch-bar-running">
          <span class="activity-dot" aria-hidden="true"></span>{runningEta
            ? $t('viewer.section.frameProgressLeft', {
                frame: fmtInt(effectivePhase.frame),
                total: fmtInt(effectivePhase.frames),
                eta: runningEta,
              })
            : $t('viewer.video.frameOf', {
                frame: fmtInt(effectivePhase.frame),
                total: fmtInt(effectivePhase.frames),
              })}
        </span>
        <button type="button" class="patch-action" on:click={onStop}>{$t('common.stop')}</button>
      {:else if effectivePhase.kind === 'failed'}
        <span title={backendDetail(effectivePhase.error || '', $t) || undefined}>
          {$t('viewer.section.failed')}
        </span>
        {#if effectivePhase.error}<span class="section-failure">
            {backendDetail(effectivePhase.error, $t)}
          </span>{/if}
        <button type="button" class="patch-link" on:click={onRun}>{$t('common.tryAgain')}</button>
      {:else if effectivePhase.kind === 'done'}
        <StepChips
          {chips}
          label={$t('viewer.section.showing')}
          ariaLabel={$t('viewer.section.showing')}
          onSelect={(id) => onView(id as typeof view)}
        />
        {#if effectivePhase.stale}
          <span>{$t('viewer.section.outOfDate')}</span>
          <button type="button" class="patch-action" on:click={onRun}>
            {eta
              ? $t('viewer.section.previewAgainEta', { eta })
              : $t('viewer.section.previewAgain')}
          </button>
        {/if}
      {:else}
        <button type="button" class="patch-action" on:click={onRun}>
          {effectivePhase.kind === 'ready' && effectivePhase.download
            ? $t('viewer.section.downloadThenPreview', { size: effectivePhase.download })
            : eta
              ? $t('viewer.section.previewEta', { eta })
              : $t('statusBar.preview')}
        </button>
      {/if}
    </span>
    <span class="patch-bar-end">
      <HelpTip label={$t('statusBar.previewSection')} text={$t('viewer.section.tip')} />
      <button
        type="button"
        class="patch-bar-close"
        aria-label={$t('viewer.section.closeAria')}
        title={$t('viewer.section.closeTitle')}
        on:click={onClose}
      >
        ✕
      </button>
    </span>
  </div>
</div>

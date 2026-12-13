<script lang="ts">
  import { tick } from 'svelte';
  import { cancelImproveEstimate, improveEstimate } from './lib/api';
  import { measurement, measurementAnnouncement, measurementOutcome } from './lib/improveEstimate';
  import { timeText } from './lib/timeText';
  import type { Estimate, ImproveEstimateScope, SpeedProbeProgress } from './lib/types';

  export let estimate: Estimate | null | undefined;
  export let scope: ImproveEstimateScope | null;
  export let progress: SpeedProbeProgress | undefined;
  export let busy = false;
  export let modelName: (id: string) => string = (id) => id;
  let control: HTMLButtonElement;
  let container: HTMLSpanElement;
  let failure = '';
  let wasRunning = false;
  let awaitingFocus = false;
  let awaitingAnnouncement = false;
  let submittedEstimate: Estimate | null | undefined;
  let previousId = '';
  let stopRequested = false;
  $: key = scope ? JSON.stringify(scope) : '';
  $: own = Boolean($measurement && $measurement.scope === key);
  $: running = Boolean(progress?.state === 'running');
  $: ours = Boolean(
    own && ($measurement?.pending || (running && progress?.scope_key === $measurement?.id)),
  );
  $: other = Boolean((running || $measurement?.pending) && !ours);
  $: offer = estimate?.improve;
  function canMeasure(
    current: Estimate | null | undefined,
    currentScope: ImproveEstimateScope | null,
    outcome: { scope: string; progress: SpeedProbeProgress } | null,
    scopeKey: string,
  ): boolean {
    return Boolean(
      current?.improve ||
      (!current &&
        currentScope &&
        !(
          outcome?.scope === scopeKey &&
          outcome.progress.state === 'done' &&
          outcome.progress.items.every((item) => item.state === 'missing')
        )),
    );
  }
  $: block = offer?.blocked ?? (busy ? 'queue_busy' : undefined);
  function blockReason(code: unknown): string {
    return code === 'queue_busy'
      ? 'Available when the queue is done. Finished jobs also improve the estimate.'
      : code === 'engine_not_ready'
        ? 'Available when the engine has started.'
        : code === 'downloading'
          ? 'Available when the download is done.'
          : code === 'updating'
            ? 'Available after the update.'
            : code === 'benchmark_running'
              ? 'The benchmark is measuring this now.'
              : '';
  }
  $: reason = blockReason(block);
  $: title =
    failure ||
    (ours
      ? 'Keeps what is already measured.'
      : other
        ? 'A measurement is running.'
        : reason ||
          (scope?.kind === 'trials' && offer
            ? 'Times the available models on this computer. Nothing is downloaded.'
            : offer
              ? `${offer.models === 1 && offer.of === 1 ? 'Times this model' : offer.models < offer.of ? `Times ${offer.models} of ${offer.of} models` : `Times ${offer.models} models`} on this computer, ${timeText(offer.seconds, { form: 'line' }).text}. ${offer.models < offer.of ? 'The others are not downloaded.' : 'Nothing is downloaded.'}`
              : canMeasure(estimate, scope, $measurementOutcome, key)
                ? 'Times the available models on this computer. Nothing is downloaded.'
                : ''));
  $: if (ours && running && progress) {
    wasRunning = true;
    previousId = progress.scope_key;
  }
  $: if (
    progress &&
    progress.state !== 'running' &&
    ((wasRunning && progress.scope_key === previousId) ||
      (own && $measurement?.id && progress.scope_key === $measurement.id))
  ) {
    wasRunning = false;
    const failed =
      progress.state === 'failed' ||
      progress.items.some((item) => item.state === 'failed' || item.state === 'rejected');
    if (failed) {
      const failedItem = progress.items.find(
        (item) => item.state === 'failed' || item.state === 'rejected',
      );
      const code = failedItem?.code;
      failure =
        code === 'memory'
          ? 'There was not enough free memory.'
          : code === 'route'
            ? `${modelName(failedItem?.model_id ?? '')} could not run on ${estimate?.device_name || 'this device'}.`
            : 'The engine stopped. Try again.';
      measurementAnnouncement.set('Could not measure.');
    } else if (progress.state === 'done' || (progress.state === 'stopped' && stopRequested)) {
      measurementOutcome.set({ scope: $measurement?.scope ?? key, progress });
      if (progress.items.every((item) => item.state === 'missing')) {
        measurementAnnouncement.set(`0 of ${progress.items.length} measured. No time yet.`);
      } else if (progress.state === 'stopped' && progress.done === 0) {
        measurementAnnouncement.set(
          `0 of ${progress.items.length} measured. ${timeText(estimate, { form: 'line' }).spoken}.`,
        );
      } else {
        awaitingAnnouncement = true;
      }
    }
    stopRequested = false;
    awaitingFocus = document.activeElement === control;
    measurement.set(null);
  }
  $: if (awaitingFocus && !offer && !ours && !other && !failure) {
    awaitingFocus = false;
    void restoreFocus();
  }
  $: if (awaitingAnnouncement && estimate && estimate !== submittedEstimate && progress) {
    awaitingAnnouncement = false;
    const measured = progress.items.filter((item) => item.state === 'measured').length;
    const lead =
      measured < progress.items.length
        ? `${measured} of ${progress.items.length} measured.`
        : 'Measured.';
    measurementAnnouncement.set(`${lead} ${timeText(estimate, { form: 'line' }).spoken}.`);
  }
  async function restoreFocus(): Promise<void> {
    const parent = container?.parentElement;
    await tick();
    const target = parent?.classList.contains('library-improve')
      ? ((parent.querySelector('[aria-describedby]') as HTMLElement | null) ??
        (parent.previousElementSibling as HTMLElement | null))
      : parent;
    if (target && !control?.isConnected) {
      target.tabIndex = -1;
      target.focus();
    }
  }
  async function press(): Promise<void> {
    if (ours) {
      stopRequested = true;
      try {
        await cancelImproveEstimate();
      } catch {
        stopRequested = false;
        failure = 'The engine stopped. Try again.';
        measurementAnnouncement.set('Could not measure.');
      }
      return;
    }
    if (!scope || !canMeasure(estimate, scope, $measurementOutcome, key) || reason || other) return;
    failure = '';
    measurementOutcome.set(null);
    submittedEstimate = estimate;
    measurement.set({ scope: key, id: '', pending: true });
    measurementAnnouncement.set(
      !offer
        ? 'Measuring models.'
        : `Measuring ${scope.kind === 'trials' ? scope.model_ids.length : offer.models} ${(scope.kind === 'trials' ? scope.model_ids.length : offer.models) === 1 ? 'model' : 'models'}, ${timeText(offer.seconds, { form: 'line' }).spoken.replace(/, from your jobs$/, '')}.`,
    );
    try {
      const id = await improveEstimate(scope);
      measurement.set({ scope: key, id, pending: false });
    } catch (error) {
      measurement.set(null);
      const code =
        typeof error === 'object' && error !== null && 'code' in error ? error.code : undefined;
      failure = blockReason(code) || 'The engine stopped. Try again.';
      measurementAnnouncement.set('Could not measure.');
    }
  }
</script>

<span class="improve" bind:this={container} tabindex="-1">
  {#if ours && progress?.state === 'running'}
    <span class="progress-text"
      >{progress.total === 1
        ? `Measuring ${modelName(progress.current_model_id)}…`
        : `Measuring… ${Math.min(progress.done + 1, progress.total)} of ${progress.total} · ${modelName(progress.current_model_id)}`}</span
    >
  {/if}
  {#if canMeasure(estimate, scope, $measurementOutcome, key) || ours || failure}
    <button
      type="button"
      class="link-button"
      bind:this={control}
      aria-disabled={Boolean(!ours && (reason || other))}
      {title}
      on:click={() => void press()}
      >{ours
        ? 'Stop'
        : other
          ? 'Measuring…'
          : failure
            ? 'Try again'
            : estimate
              ? 'Improve estimate'
              : 'Measure it'}</button
    >
  {/if}
  {#if failure}<span class="failure" title={failure}>Could not measure.</span>{/if}
  {#if ours && running}<span class="bar" aria-hidden="true"
      ><span style={`width: ${Math.max(0, Math.min(100, (progress?.fraction ?? 0) * 100))}%`}
      ></span></span
    >{/if}
</span>

<style>
  .improve {
    display: contents;
  }
  button {
    margin-left: auto;
  }
  button[aria-disabled='true'] {
    opacity: var(--disabled-opacity);
  }
  :global(.foot-cost) .progress-text {
    flex: 1 1 0;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .bar {
    position: absolute;
    left: 0;
    bottom: 0;
    width: 100%;
    height: 3px;
    background: var(--recess);
  }
  .bar span {
    display: block;
    height: 100%;
    background: var(--accent);
  }
  .failure {
    flex-basis: 100%;
  }
</style>

<script lang="ts">
  import { tick } from 'svelte';
  import { cancelImproveEstimate, improveEstimate } from './lib/api';
  import { t, type Translator } from './lib/i18n';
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
  function blockReason(code: unknown, tr: Translator): string {
    return code === 'queue_busy'
      ? tr('estimate.improve.blockQueueBusy')
      : code === 'engine_not_ready'
        ? tr('estimate.improve.blockEngineNotReady')
        : code === 'downloading'
          ? tr('estimate.improve.blockDownloading')
          : code === 'updating'
            ? tr('estimate.improve.blockUpdating')
            : code === 'benchmark_running'
              ? tr('estimate.improve.blockBenchmark')
              : '';
  }
  $: reason = blockReason(block, $t);
  $: title =
    failure ||
    (ours
      ? $t('estimate.improve.titleKeepsMeasured')
      : other
        ? $t('estimate.improve.titleOtherRunning')
        : reason ||
          (scope?.kind === 'trials' && offer
            ? $t('estimate.improve.titleAvailable')
            : offer
              ? offer.models === 1 && offer.of === 1
                ? $t('estimate.improve.titleOneModel', {
                    time: timeText(offer.seconds, { form: 'line' }, $t).text,
                  })
                : offer.models < offer.of
                  ? $t('estimate.improve.titleSomeModels', {
                      models: offer.models,
                      total: offer.of,
                      time: timeText(offer.seconds, { form: 'line' }, $t).text,
                    })
                  : $t('estimate.improve.titleAllModels', {
                      models: offer.models,
                      time: timeText(offer.seconds, { form: 'line' }, $t).text,
                    })
              : canMeasure(estimate, scope, $measurementOutcome, key)
                ? $t('estimate.improve.titleAvailable')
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
          ? $t('estimate.improve.failMemory')
          : code === 'route'
            ? $t('estimate.improve.failRoute', {
                model: modelName(failedItem?.model_id ?? ''),
                device: estimate?.device_name || $t('estimate.time.thisDevice'),
              })
            : $t('estimate.improve.failEngineStopped');
      measurementAnnouncement.set($t('estimate.improve.couldNotMeasure'));
    } else if (progress.state === 'done' || (progress.state === 'stopped' && stopRequested)) {
      measurementOutcome.set({ scope: $measurement?.scope ?? key, progress });
      if (progress.items.every((item) => item.state === 'missing')) {
        measurementAnnouncement.set(
          $t('estimate.improve.announceNoneMissing', { total: progress.items.length }),
        );
      } else if (progress.state === 'stopped' && progress.done === 0) {
        measurementAnnouncement.set(
          $t('estimate.improve.announceNoneStopped', {
            total: progress.items.length,
            spoken: timeText(estimate, { form: 'line' }, $t).spoken,
          }),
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
    const spoken = timeText(estimate, { form: 'line' }, $t).spoken;
    measurementAnnouncement.set(
      measured < progress.items.length
        ? $t('estimate.improve.announcePartial', {
            measured,
            total: progress.items.length,
            spoken,
          })
        : $t('estimate.improve.announceMeasured', { spoken }),
    );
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
        failure = $t('estimate.improve.failEngineStopped');
        measurementAnnouncement.set($t('estimate.improve.couldNotMeasure'));
      }
      return;
    }
    if (!scope || !canMeasure(estimate, scope, $measurementOutcome, key) || reason || other) return;
    failure = '';
    measurementOutcome.set(null);
    submittedEstimate = estimate;
    measurement.set({ scope: key, id: '', pending: true });
    if (!offer) {
      measurementAnnouncement.set($t('estimate.improve.announceStartingGeneric'));
    } else {
      const count = scope.kind === 'trials' ? scope.model_ids.length : offer.models;
      const probeTime = timeText(offer.seconds, { form: 'line' }, $t);
      measurementAnnouncement.set(
        $t('estimate.improve.announceStarting', {
          count,
          time: probeTime.plainSpoken ?? probeTime.spoken,
        }),
      );
    }
    try {
      const id = await improveEstimate(scope);
      measurement.set({ scope: key, id, pending: false });
    } catch (error) {
      measurement.set(null);
      const code =
        typeof error === 'object' && error !== null && 'code' in error ? error.code : undefined;
      failure = blockReason(code, $t) || $t('estimate.improve.failEngineStopped');
      measurementAnnouncement.set($t('estimate.improve.couldNotMeasure'));
    }
  }
</script>

<span class="improve" bind:this={container} tabindex="-1">
  {#if ours && progress?.state === 'running'}
    <span class="progress-text">
      {progress.total === 1
        ? $t('estimate.improve.measuringOne', { model: modelName(progress.current_model_id) })
        : $t('estimate.improve.measuringOf', {
            current: Math.min(progress.done + 1, progress.total),
            total: progress.total,
            model: modelName(progress.current_model_id),
          })}
    </span>
  {/if}
  {#if canMeasure(estimate, scope, $measurementOutcome, key) || ours || failure}
    <button
      type="button"
      class="link-button"
      bind:this={control}
      aria-disabled={Boolean(!ours && (reason || other))}
      {title}
      on:click={() => void press()}
    >
      {ours
        ? $t('common.stop')
        : other
          ? $t('estimate.improve.measuringEllipsis')
          : failure
            ? $t('common.tryAgain')
            : estimate
              ? $t('estimate.improve.button')
              : $t('estimate.improve.measureIt')}
    </button>
  {/if}
  {#if failure}<span class="failure" title={failure}>
      {$t('estimate.improve.couldNotMeasure')}
    </span>{/if}
  {#if ours && running}<span class="bar" aria-hidden="true">
      <span style={`width: ${Math.max(0, Math.min(100, (progress?.fraction ?? 0) * 100))}%`}></span>
    </span>{/if}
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
    text-align: right;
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

<script lang="ts">
  /**
   * The two lines under Content in YOUR PHOTO (docs/design/autopilot.md, 4.1): `Found`, what the
   * check saw, and `Suggested`, the one change it would make, with `Use`. A finding or a suggestion
   * changes nothing by itself; only `Use` does.
   */
  import { tick } from 'svelte';
  import HelpTip from './HelpTip.svelte';
  import {
    CHANGED_SENTENCE,
    MODEL_MISSING_SENTENCE,
    runUse,
    suggestionView,
    type CheckDownload,
  } from './lib/autopilot';
  import { downloadFailureText, type DownloadFailure } from './lib/downloadProgress';
  import { formatBytes, formatRoughDuration } from './lib/format';
  import { modelTime, NO_SPEEDS, type ModelSpeedsAnswer, type SpeedEntry } from './lib/modelTime';
  import { displayName } from './lib/plan';
  import { strengthOf } from './lib/fixRows';
  import type {
    AppSnapshot,
    AutopilotPlan,
    MediaItem,
    ModelDownloadStatus,
    UiSettings,
  } from './lib/types';

  export let snapshot: AppSnapshot;
  export let settings: UiSettings;
  export let selectedMedia: MediaItem | undefined;
  export let qualityName: string;
  /** The queue is running: `Use` and `Undo` change settings, which are locked then. */
  export let locked = false;
  export let lockedTitle = '';
  export let check: (mediaId: string) => Promise<void>;
  /** Downloads the check's model; settles when the download has ended, however it ended. */
  export let download: (modelId: string) => Promise<void>;
  export let cancelDownload: (modelId: string) => Promise<void> = async () => {};
  /** The downloads running now, and what the failed ones said, by model id. */
  export let downloads: Map<string, ModelDownloadStatus> = new Map();
  export let downloadFailures: Record<string, DownloadFailure> = {};
  export let use: (planId: string) => Promise<void>;
  export let undo: () => Promise<void>;
  /** Whether Preview in the Suggested block is offered for the open photo. */
  export let previewOffered = false;
  /** Whether this suggestion's comparison is open in the preview. */
  export let previewing = false;
  export let preview: (plan: AutopilotPlan) => void = () => {};
  /** Incremented by the parent when `Use B` is refused with `CHANGED`. */
  export let useRefused = 0;
  /** This computer's measured speeds, for the time a change adds. */
  export let loadSpeeds: (device: string) => Promise<ModelSpeedsAnswer> = async () => NO_SPEEDS;

  /** What a refused or failed request said; `where` is the row it belongs under. */
  let problem: {
    where: 'check' | 'use' | 'undo';
    message: string;
    retry: () => Promise<void>;
  } | null = null;
  let speeds: ModelSpeedsAnswer = NO_SPEEDS;
  let speedKey = '';

  $: plan = snapshot.runtime.autopilot;
  $: models = snapshot.catalog.models;
  $: change = plan?.change;
  $: megapixels = selectedMedia ? (selectedMedia.width * selectedMedia.height) / 1_000_000 : 0;
  $: device = settings.device_id;
  $: void askSpeeds(`${device}|${plan?.state ?? ''}`);
  // A new plan (another state, photo or setting) clears what a refused request said.
  let seenPlan = '';
  $: if ((plan?.plan_id ?? '') !== seenPlan) {
    seenPlan = plan?.plan_id ?? '';
    problem = null;
  }
  let seenUseRefused = 0;
  $: if (useRefused !== seenUseRefused) {
    seenUseRefused = useRefused;
    if (useRefused > 0) {
      problem = {
        where: 'use',
        message: CHANGED_SENTENCE,
        retry: () => doUse(plan?.plan_id ?? ''),
      };
    }
  }

  // The first click on `Check this photo · … download` asks for the model and, once it has
  // arrived, for the check of that photo: the click already said so.
  let asked: { token: number; modelId: string; mediaId: string } | null = null;
  /** The download was seen running, and the check has been asked for. */
  let sawDownload = false;
  let checkAsked = false;
  let askToken = 0;
  $: checkModelId =
    plan?.check === 'model_missing'
      ? String(plan.reason.args.model_id ?? '')
      : (asked?.modelId ?? '');
  $: entry = downloads.get(checkModelId);
  $: failure = downloadFailures[checkModelId];
  $: if (asked && entry) sawDownload = true;
  // Another photo: the click no longer applies. Once the check is under way it has done its part.
  $: if (asked && plan && plan.media_id !== asked.mediaId) asked = null;
  $: if (asked && checkAsked && plan && plan.check !== 'not_checked') asked = null;
  $: checkDownload = ((): CheckDownload | undefined => {
    if (failure) return { phase: 'failed', message: downloadFailureText(failure, false).detail };
    if (entry) {
      if (entry.status === 'queued') return { phase: 'waiting' };
      if (entry.phase === 'verifying') return { phase: 'verifying' };
      return { phase: 'downloading', percent: Math.round(entry.progress) };
    }
    if (asked) return sawDownload || checkAsked ? { phase: 'done' } : { phase: 'waiting' };
    return undefined;
  })();

  async function startDownload(modelId: string): Promise<void> {
    const mediaId = plan?.media_id ?? '';
    askToken += 1;
    const mine = askToken;
    sawDownload = false;
    checkAsked = false;
    asked = { token: mine, modelId, mediaId };
    try {
      await download(modelId);
    } catch {
      /* the failure is shown by its own row */
    }
    await tick();
    if (!asked || asked.token !== mine) return;
    const ready =
      plan?.check === 'not_checked' &&
      plan.media_id === mediaId &&
      selectedMedia?.id === mediaId &&
      !locked;
    if (!ready) {
      asked = null;
      return;
    }
    checkAsked = true;
    await run('check', () => check(mediaId));
    if (problem && asked?.token === mine) asked = null;
  }

  async function stopDownload(modelId: string): Promise<void> {
    askToken += 1;
    asked = null;
    try {
      await cancelDownload(modelId);
    } catch {
      /* it was gone already */
    }
  }

  async function askSpeeds(key: string): Promise<void> {
    if (key === speedKey || plan?.state !== 'suggest') return;
    speedKey = key;
    try {
      const answer = await loadSpeeds(device);
      if (speedKey === key) speeds = answer;
    } catch {
      /* no time is shown */
    }
  }

  /** The time the change adds: the new model's time on this photo, less the row's model it replaces. */
  function addedSeconds(): number | undefined {
    if (!plan || !change || megapixels <= 0) return undefined;
    const timeOf = (modelId: string): number | undefined => {
      const model = models.find((entry) => entry.model_id === modelId);
      if (!model) return undefined;
      return modelTime({
        model,
        catalog: models,
        speeds: speeds.speeds as SpeedEntry[],
        benchmark: snapshot.latest_benchmark,
        deviceId: device,
        neuralEngine: false,
        reference: { megapixels, job: '', spoken: '' },
      })?.seconds;
    };
    const added = timeOf(change.model_id);
    if (added === undefined) return undefined;
    const replaced = settings.fix_stages.find((stage) => stage.fix === change.fix);
    const before = replaced?.model_id ? (timeOf(replaced.model_id) ?? 0) : 0;
    return Math.max(0, added - before);
  }

  $: ticked = new Map(
    settings.fix_stages.map((stage) => [
      stage.fix as string,
      { model_id: stage.model_id, strength: strengthOf(stage) },
    ]),
  );
  $: view = suggestionView(plan, {
    ticked,
    modelName: (id) => {
      const model = models.find((entry) => entry.model_id === id);
      return model ? displayName(model) : id;
    },
    photoName: (id) => snapshot.media.find((item) => item.id === id)?.name ?? 'another photo',
    addedSeconds: speeds && change ? addedSeconds() : undefined,
    qualityName,
    formatBytes,
    formatTime: formatRoughDuration,
    download: checkDownload,
    previewOffered,
  });

  $: suggested = view?.suggested;
  $: refused = problem?.where === 'use' && problem.message === CHANGED_SENTENCE;

  async function doUse(planId: string): Promise<void> {
    problem = null;
    const outcome = await runUse(use, planId);
    if (outcome.ok) return;
    problem = { where: 'use', message: outcome.message, retry: () => doUse(planId) };
  }

  async function run(where: 'check' | 'undo', task: () => Promise<void>): Promise<void> {
    problem = null;
    try {
      await task();
    } catch (failure) {
      const message = failure instanceof Error ? failure.message : String(failure);
      // The row already offers the download: the host's sentence would say it twice.
      if (where === 'check' && message === MODEL_MISSING_SENTENCE) return;
      problem = { where, message, retry: () => run(where, task) };
    }
  }

  function foundAction(kind: string): void {
    if (kind === 'download') void startDownload(checkModelId);
    else if (kind === 'retry_download') void startDownload(checkModelId);
    else if (kind === 'cancel') void stopDownload(checkModelId);
    else void run('check', () => check(plan?.media_id ?? ''));
  }
</script>

{#if view}<div class="suggestion-rows" role="group" aria-label="Suggestions">
    {#if view.other}
      <div class="panel-row suggestion-other">
        <div class="panel-key"></div>
        <div class="suggestion-line">
          <span class="suggestion-text">{view.other.text}</span>
          <button
            type="button"
            class="link-button"
            disabled={locked}
            title={locked ? lockedTitle : undefined}
            on:click={() => void run('undo', undo)}>Undo</button
          >
        </div>
      </div>
    {/if}
    <div class="panel-row suggestion-found">
      <div class="panel-key">
        <span class="panel-label">Found</span>{#if view.found.tip}<HelpTip
            label="Found"
            text={view.found.tip}
          />{/if}
      </div>
      <div class="suggestion-line" role={view.found.title ? 'status' : undefined}>
        {#if view.found.text}<span class="suggestion-text" title={view.found.title}
            >{view.found.text}</span
          >{/if}
        {#if view.found.action}
          <button
            type="button"
            class="link-button suggestion-action"
            on:click={() => foundAction(view?.found.action?.kind ?? 'check')}
            >{view.found.action.label}</button
          >
        {/if}
      </div>
    </div>
    {#if problem?.where === 'check'}
      <div class="panel-row suggestion-error" role="status">
        <div class="panel-key"></div>
        <div class="suggestion-line"><span class="suggestion-text">{problem.message}</span></div>
      </div>
    {/if}
    {#if suggested}
      <div class="panel-row suggestion-suggested">
        <div class="panel-key"><span class="panel-label">Suggested</span></div>
        <div class="suggestion-body">
          {#if 'change' in suggested}
            <span class="suggestion-text">{suggested.change}</span>
            {#if suggested.cost}<span class="suggestion-cost">{suggested.cost}</span>{/if}
            <div class="suggestion-buttons">
              {#if previewOffered}<button
                  type="button"
                  class="button compact"
                  disabled={locked}
                  aria-pressed={previewing}
                  title={locked
                    ? 'Available when the job finishes.'
                    : 'Shows the photo with and without the suggested fix, side by side in the preview'}
                  on:click={() => plan && preview(plan)}>Preview</button
                >{/if}
              <button
                type="button"
                class="button compact primary"
                disabled={locked}
                title={locked ? lockedTitle : undefined}
                on:click={() => void doUse(plan?.plan_id ?? '')}>Use</button
              >
            </div>
          {:else}
            <div class="suggestion-line">
              <span class="suggestion-text">{suggested.text}</span>
              {#if suggested.undo}<button
                  type="button"
                  class="link-button"
                  disabled={locked}
                  title={locked ? lockedTitle : undefined}
                  on:click={() => void run('undo', undo)}>Undo</button
                >{/if}
            </div>
          {/if}
        </div>
      </div>
    {/if}
    {#if problem && problem.where !== 'check'}
      <div class="panel-row suggestion-error" role="status">
        <div class="panel-key"></div>
        <div class="suggestion-line">
          {#if refused}
            <span class="suggestion-text suggestion-refused"
              >Not used: the photo or the settings changed.</span
            >
          {:else}
            <span class="suggestion-text" title={problem.message}
              >{problem.where === 'use' ? 'Could not use the suggestion.' : 'Could not undo.'}</span
            >
            <button type="button" class="link-button" on:click={() => void problem?.retry()}
              >Try again</button
            >
          {/if}
        </div>
      </div>
    {/if}
  </div>{/if}

<style>
  .suggestion-rows {
    display: grid;
    gap: 6px;
  }
  .suggestion-line {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 4px 10px;
    min-width: 0;
  }
  .suggestion-body {
    display: grid;
    gap: 2px;
    min-width: 0;
  }
  .suggestion-text {
    min-width: 0;
    overflow-wrap: anywhere;
    font-size: calc(12px * var(--ui-scale));
  }
  .suggestion-cost {
    color: var(--secondary);
    font-size: calc(12px * var(--ui-scale));
  }
  .suggestion-buttons {
    display: flex;
    justify-content: flex-end;
    gap: 6px;
    margin-top: 4px;
  }
  .suggestion-action {
    color: var(--accent-text, var(--text));
  }
  .suggestion-found,
  .suggestion-suggested {
    align-items: start;
  }
  .suggestion-other .suggestion-text,
  .suggestion-refused {
    color: var(--secondary);
  }
</style>

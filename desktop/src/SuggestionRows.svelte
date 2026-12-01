<script lang="ts">
  /**
   * The two lines under Content in YOUR PHOTO (docs/design/autopilot.md, 4.1): `Found`, what the
   * check saw, and `Suggested`, the one change it would make, with `Use`. A finding or a suggestion
   * changes nothing by itself; only `Use` does.
   */
  import HelpTip from './HelpTip.svelte';
  import { suggestionView } from './lib/autopilot';
  import { formatBytes, formatRoughDuration } from './lib/format';
  import { modelTime, NO_SPEEDS, type ModelSpeedsAnswer, type SpeedEntry } from './lib/modelTime';
  import { displayName } from './lib/plan';
  import { strengthOf } from './lib/fixRows';
  import type { AppSnapshot, MediaItem, UiSettings } from './lib/types';

  export let snapshot: AppSnapshot;
  export let settings: UiSettings;
  export let selectedMedia: MediaItem | undefined;
  export let qualityName: string;
  /** The queue is running: `Use` and `Undo` change settings, which are locked then. */
  export let locked = false;
  export let lockedTitle = '';
  export let check: (mediaId: string) => Promise<void>;
  export let download: (modelId: string) => void;
  export let use: (planId: string) => Promise<void>;
  export let undo: () => Promise<void>;
  /** This computer's measured speeds, for the time a change adds. */
  export let loadSpeeds: (device: string) => Promise<ModelSpeedsAnswer> = async () => NO_SPEEDS;

  let error = '';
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
    error = '';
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
  });

  $: suggested = view?.suggested;

  async function run(task: () => Promise<void>): Promise<void> {
    error = '';
    try {
      await task();
    } catch (failure) {
      error = failure instanceof Error ? failure.message : String(failure);
    }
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
            on:click={() => void run(undo)}>Undo</button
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
      <div class="suggestion-line">
        {#if view.found.text}<span class="suggestion-text">{view.found.text}</span>{/if}
        {#if view.found.action}
          <button
            type="button"
            class="link-button suggestion-action"
            on:click={() =>
              view?.found.action?.kind === 'download'
                ? download(String(plan?.reason.args.model_id ?? ''))
                : void run(() => check(plan?.media_id ?? ''))}>{view.found.action.label}</button
          >
        {/if}
      </div>
    </div>
    {#if error}
      <div class="panel-row suggestion-error" role="alert">
        <div class="panel-key"></div>
        <div class="suggestion-line"><span class="suggestion-text">{error}</span></div>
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
              <button
                type="button"
                class="button compact primary"
                disabled={locked}
                title={locked ? lockedTitle : undefined}
                on:click={() => void run(() => use(plan?.plan_id ?? ''))}>Use</button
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
                  on:click={() => void run(undo)}>Undo</button
                >{/if}
            </div>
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
  .suggestion-other .suggestion-text {
    color: var(--secondary);
  }
</style>

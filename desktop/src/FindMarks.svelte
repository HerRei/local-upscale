<script lang="ts">
  /*
   * Find marks: the engine looks for dust and scratches by itself. The popover sits in the paint
   * bar of Dust & scratches; what it finds is drawn in its own colour over the photo and is
   * filled only when the job starts.
   */
  import HelpTip from './HelpTip.svelte';
  import InlineMessage from './InlineMessage.svelte';
  import Popover from './Popover.svelte';
  import StepModelSelect from './StepModelSelect.svelte';
  import { countText, SENSITIVITY_STOPS, triggerText } from './lib/foundMarks';
  import { STEP_MODEL_TIPS } from './lib/stepRows';
  import type { CatalogModel, DeviceInfo, UiSettings } from './lib/types';

  /** Marks the search found on the open photo (`repair_found`). */
  export let found = 0;
  /** Paint strokes the person made on it. */
  export let painted = 0;
  /** Unified total (found + painted) when supplied by the parent via `marksCount(media)`. */
  export let total: number | undefined = undefined;
  export let status: 'idle' | 'searching' | 'failed' = 'idle';
  /** So many marks for the photo's size that they should be looked at first. */
  export let many = false;
  /** A search has answered for this photo this session: a count of none is then worth saying. */
  export let searched = false;
  /** The host's text of a failed search. */
  export let message = '';
  export let sensitivity: number;
  export let setSensitivity: (value: number) => void;
  export let find: () => void;
  export let stop: () => void;
  export let clearFound: () => void;
  /** The view can step through the found marks with N. */
  export let steppable = false;
  export let open = false;
  export let models: readonly CatalogModel[] = [];
  export let settings: Pick<UiSettings, 'step_stages'> | undefined = undefined;
  export let updateSettings: ((patch: Partial<UiSettings>) => void) | undefined = undefined;
  export let disabled = false;
  export let activeDevice: DeviceInfo | undefined = undefined;

  $: searching = status === 'searching';
  $: warn = many && !searching && found > 0;
  $: marks = total ?? found + painted;

  function stopKey(event: KeyboardEvent): void {
    const step =
      event.key === 'ArrowRight' || event.key === 'ArrowDown'
        ? 1
        : event.key === 'ArrowLeft' || event.key === 'ArrowUp'
          ? -1
          : 0;
    if (!step) return;
    event.preventDefault();
    const at = SENSITIVITY_STOPS.findIndex((stop) => stop.value === sensitivity);
    const next =
      SENSITIVITY_STOPS[(at + step + SENSITIVITY_STOPS.length) % SENSITIVITY_STOPS.length];
    const group = (event.currentTarget as HTMLElement).closest('[role="radiogroup"]');
    setSensitivity(next.value);
    queueMicrotask(() => group?.querySelector<HTMLElement>('[aria-checked="true"]')?.focus());
  }
</script>

<Popover
  label="Find marks"
  width={300}
  triggerClass="paint-action find-trigger"
  triggerTitle={`Looks for dust and scratches by itself${steppable ? ' · N shows the next one' : ''}`}
  bind:open
>
  <svelte:fragment slot="trigger">
    <span class="find-trigger-text" class:warn>{triggerText(marks, searching)}</span>{#if warn}<span
        class="visually-hidden"
      >
        , many
      </span>{/if}<svg
      class="pop-chevron"
      aria-hidden="true"
      xmlns="http://www.w3.org/2000/svg"
      width="12"
      height="12"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      stroke-width="2.25"
      stroke-linecap="round"
      stroke-linejoin="round"
    >
      <path d="m6 9 6 6 6-6" />
    </svg>
  </svelte:fragment>
  <div class="fix-pop-head find-head">
    <span>Find marks</span><HelpTip
      label="Find marks"
      text="Nothing is filled until you start. Careful marks clear dust specks and short hairs in their own colour, and Thorough catches fainter marks where foliage, stars, eyelashes, or small glints can get flagged too. Long scratches and large stains are not found: paint over them."
    />
  </div>
  {#if searching}
    <div class="find-busy" role="status">
      <span class="find-spinner" aria-hidden="true"></span>
      <span>Looking for marks…</span>
      <button type="button" class="link-button" on:click={stop}>Stop</button>
    </div>
  {:else}
    <div class="seg-inline strength-switch find-stops" role="radiogroup" aria-label="Sensitivity">
      {#each SENSITIVITY_STOPS as stop (stop.value)}
        <button
          type="button"
          role="radio"
          aria-checked={stop.value === sensitivity}
          class:active={stop.value === sensitivity}
          data-autofocus={stop.value === sensitivity ? '' : undefined}
          tabindex={stop.value === sensitivity ? 0 : -1}
          title={stop.title}
          on:keydown={stopKey}
          on:click={() => setSensitivity(stop.value)}
        >
          {stop.label}
        </button>
      {/each}
    </div>
    {#if settings && updateSettings}
      <StepModelSelect
        step="repair"
        {models}
        {settings}
        {updateSettings}
        label="Finder"
        tip={STEP_MODEL_TIPS.repair}
        {disabled}
        device={activeDevice}
      />
    {/if}
    <button type="button" class="button find-go" on:click={find}>
      {searched || found > 0 ? 'Find again' : 'Find marks'}
    </button>
  {/if}
  {#if found > 0 || painted > 0 || searched}
    <p class="fix-pop-note find-count">{countText(found, painted)}</p>
  {/if}
  {#if warn}<InlineMessage
      tone="warning"
      class="inline-warning"
      message="Many marks. Check them first."
    />{/if}
  {#if status === 'failed' && message}<InlineMessage class="inline-warning" raw={message} />{/if}
  {#if found > 0 && !searching}
    <div class="fix-pop-change find-clear">
      <button
        type="button"
        class="link-button"
        title="Takes the found marks off this photo. Nothing in the photo changes."
        on:click={clearFound}
      >
        Clear found marks
      </button>
    </div>
  {/if}
</Popover>

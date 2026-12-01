<script lang="ts">
  /*
   * Find marks: the engine looks for dust and scratches by itself. The popover sits in the paint
   * bar of Dust & scratches; what it finds is drawn in its own colour over the photo and is
   * filled only when the job starts.
   */
  import HelpTip from './HelpTip.svelte';
  import Popover from './Popover.svelte';
  import { countText, SENSITIVITY_STOPS, triggerText } from './lib/foundMarks';

  /** Marks the search found on the open photo (`repair_found`). */
  export let found = 0;
  /** Paint strokes the person made on it. */
  export let painted = 0;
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

  $: searching = status === 'searching';
  $: warn = many && !searching && found > 0;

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
    <span class="find-trigger-text" class:warn>{triggerText(found, searching)}</span>{#if warn}<span
        class="visually-hidden">, many</span
      >{/if}<svg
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
      stroke-linejoin="round"><path d="m6 9 6 6 6-6" /></svg
    >
  </svelte:fragment>
  <div class="fix-pop-head find-head">
    <span>Find marks</span><HelpTip
      label="Find marks"
      text="LocalSR looks for specks, hairs and scratches and marks them in their own colour. Nothing is filled until you start: paint adds marks, Erase takes marks off, also found ones. Careful finds only clear marks. Thorough finds fainter ones too and can mark fine detail such as eyelashes, eye highlights, thin branches or stars. On fine texture such as foliage, fabric or rough water it finds few, and marks wider than about 20 px are left to your brush. Searching again replaces what was found and keeps your paint. Many marks for the size of the photo usually means that stars, sand, glints or small text were taken for dust: look at them before you start."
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
          on:click={() => setSensitivity(stop.value)}>{stop.label}</button
        >
      {/each}
    </div>
    <button type="button" class="button find-go" on:click={find}
      >{searched || found > 0 ? 'Find again' : 'Find marks'}</button
    >
  {/if}
  {#if found > 0 || painted > 0 || searched}
    <p class="fix-pop-note find-count">{countText(found, painted)}</p>
  {/if}
  {#if warn}<p class="inline-warning">Many marks. Check them first.</p>{/if}
  {#if status === 'failed' && message}<p class="inline-warning" role="alert">{message}</p>{/if}
  {#if found > 0 && !searching}
    <div class="fix-pop-change find-clear">
      <button type="button" class="link-button" on:click={clearFound}>Remove found marks</button>
    </div>
  {/if}
</Popover>

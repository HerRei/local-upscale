<script lang="ts">
  import { backendDetail } from './lib/backendText';
  /*
   * Text detection status and sensitivity stops in the paint bar of Text.
   */
  import Popover from './Popover.svelte';
  import StepModelSelect from './StepModelSelect.svelte';
  import { t } from './lib/i18n';
  import { STEP_MODEL_TIPS } from './lib/stepRows';
  import { linesText, textSensitivityStops } from './lib/textLines';
  import type { CatalogModel, DeviceInfo, UiSettings } from './lib/types';

  export let status: 'idle' | 'searching' | 'found' | 'failed' = 'idle';
  export let count = 0;
  export let message = '';
  export let sensitivity = 0.5;
  export let setSensitivity: (value: number) => void = () => {};
  export let retry: () => void = () => {};
  export let open = false;
  export let models: readonly CatalogModel[] = [];
  export let settings: Pick<UiSettings, 'step_stages'> | undefined = undefined;
  export let updateSettings: ((patch: Partial<UiSettings>) => void) | undefined = undefined;
  export let disabled = false;
  export let activeDevice: DeviceInfo | undefined = undefined;

  $: refused = /when the queue is done/i.test(message);
  $: stops = textSensitivityStops($t);

  function stopKey(event: KeyboardEvent): void {
    const step =
      event.key === 'ArrowRight' || event.key === 'ArrowDown'
        ? 1
        : event.key === 'ArrowLeft' || event.key === 'ArrowUp'
          ? -1
          : 0;
    if (!step) return;
    event.preventDefault();
    const at = Math.max(
      0,
      stops.findIndex((stop) => Math.abs(stop.value - sensitivity) <= 0.005),
    );
    const next = stops[(at + step + stops.length) % stops.length];
    const group = (event.currentTarget as HTMLElement).closest('[role="radiogroup"]');
    setSensitivity(next.value);
    queueMicrotask(() => group?.querySelector<HTMLElement>('[aria-checked="true"]')?.focus());
  }
</script>

{#if status === 'searching'}
  <span class="text-find-status" role="status">
    <span class="find-spinner" aria-hidden="true"></span>
    <span>{$t('paint.textFind.finding')}</span>
  </span>
{:else if status === 'found'}
  <Popover
    label={$t('paint.textFind.label')}
    width={260}
    triggerClass="paint-action find-trigger text-find-status"
    triggerTitle={$t('paint.textFind.triggerTitle')}
    bind:open
  >
    <svelte:fragment slot="trigger">
      <span class="find-trigger-text">{linesText(count, $t)}</span><svg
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
    <div class="fix-pop-head">{$t('paint.textFind.label')}</div>
    <div
      class="seg-inline strength-switch find-stops"
      role="radiogroup"
      aria-label={$t('paint.find.sensitivityAria')}
    >
      {#each stops as stop (stop.value)}
        {@const active = Math.abs(stop.value - sensitivity) <= 0.005}
        <button
          type="button"
          role="radio"
          aria-checked={active}
          class:active
          data-autofocus={active ? '' : undefined}
          tabindex={active ? 0 : -1}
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
        step="text"
        {models}
        {settings}
        {updateSettings}
        label={$t('paint.textFind.redrawLabel')}
        tip={STEP_MODEL_TIPS.text}
        {disabled}
        device={activeDevice}
      />
    {/if}
  </Popover>
{:else if status === 'failed'}
  {#if refused}
    <span class="text-find-status" role="status">{backendDetail(message, $t)}</span>
  {:else}
    <span class="text-find-status" role="status" title={backendDetail(message, $t)}>
      {$t('paint.textFind.failed')}
      <button type="button" class="link-button" on:click={retry}>{$t('common.tryAgain')}</button>
    </span>
  {/if}
{/if}

<script lang="ts">
  /*
   * Find on this photo: finds camera date stamps and text lines in the paint bar of Remove
   * objects. Regions appear as clickable outlines on the photo and become paint strokes only on
   * Paint over these.
   */
  import HelpTip from './HelpTip.svelte';
  import InlineMessage from './InlineMessage.svelte';
  import Popover from './Popover.svelte';
  import { formatBytes } from './lib/format';
  import { t } from './lib/i18n';
  import type { RepairStroke } from './lib/maskPaint';
  import { regionStroke, stampCountsText } from './lib/textLines';
  import type { StampKind, StampRegion } from './lib/types';
  import type { Size } from './lib/viewport';

  export let status: 'idle' | 'searching' | 'found' | 'failed' = 'idle';
  export let regions: readonly StampRegion[] = [];
  export let omitted: ReadonlySet<number> = new Set();
  export let message = '';
  export let detectorMissing = false;
  export let detectorSizeBytes = 0;
  export let image: Size | undefined = undefined;
  export let find: (kinds: StampKind[]) => void;
  export let stop: () => void;
  export let paintOver: (strokes: RepairStroke[]) => void;
  export let clearFound: () => void;
  export let open = false;

  const uid = Math.random().toString(36).slice(2, 8);
  const dateId = `remove-find-date-${uid}`;
  const textId = `remove-find-text-${uid}`;
  const logosId = `remove-find-logos-${uid}`;

  let findDate = true;
  let findText = false;

  $: searching = status === 'searching';
  $: refused = /when the queue is done/i.test(message);
  $: selectedKinds = [
    ...(findDate ? (['date'] as const) : []),
    ...(findText ? (['text'] as const) : []),
  ] as StampKind[];
  $: detectorSizeLabel =
    detectorSizeBytes > 0 ? formatBytes(detectorSizeBytes, 1) : formatBytes(4_700_000, 1);
  $: findLabel = detectorMissing
    ? $t('paint.removeFind.downloadAndFind', { size: detectorSizeLabel })
    : $t('paint.removeFind.find');
  $: keptRegions = regions.filter((_, index) => !omitted.has(index));

  function runFind(): void {
    if (selectedKinds.length === 0) return;
    find(selectedKinds);
  }

  function handlePaintOver(): void {
    const strokes: RepairStroke[] = [];
    for (const region of keptRegions) {
      const stroke = regionStroke(region, image);
      if (stroke) strokes.push(stroke);
    }
    if (strokes.length === 0) return;
    paintOver(strokes);
    open = false;
  }
</script>

<Popover
  label={$t('paint.removeFind.label')}
  width={260}
  triggerClass="paint-action find-trigger"
  triggerTitle={$t('paint.removeFind.triggerTitle')}
  bind:open
>
  <svelte:fragment slot="trigger">
    <span class="find-trigger-text">
      {searching ? $t('paint.find.lookingEllipsis') : $t('paint.find.findEllipsis')}
    </span><svg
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
    <span>{$t('paint.removeFind.label')}</span><HelpTip
      label={$t('paint.removeFind.label')}
      text={$t('paint.removeFind.tip')}
    />
  </div>
  <div class="remove-find-kinds">
    <label class="remove-find-kind" for={dateId}>
      <input id={dateId} type="checkbox" bind:checked={findDate} data-autofocus="" />
      <span>{$t('paint.mask.dateStamp')}</span>
    </label>
    <label class="remove-find-kind" for={textId}>
      <input id={textId} type="checkbox" bind:checked={findText} />
      <span>{$t('modelCatalog.step.text')}</span>
    </label>
    <label class="remove-find-kind disabled" for={logosId} title={$t('modelPicker.comingInUpdate')}>
      <input id={logosId} type="checkbox" disabled title={$t('modelPicker.comingInUpdate')} />
      <span>{$t('paint.removeFind.logos')}</span>
      <span class="pill soon">{$t('modelLibrary.pill.soon')}</span>
    </label>
  </div>
  {#if searching}
    <div class="find-busy" role="status">
      <span class="find-spinner" aria-hidden="true"></span>
      <span>{$t('paint.find.lookingEllipsis')}</span>
      <button type="button" class="link-button" on:click={stop}>{$t('common.stop')}</button>
    </div>
  {:else}
    <button
      type="button"
      class="button find-go"
      disabled={selectedKinds.length === 0}
      title={selectedKinds.length === 0 ? $t('paint.removeFind.chooseKindTitle') : undefined}
      on:click={runFind}
    >
      {findLabel}
    </button>
    {#if status === 'found'}
      <p class="fix-pop-note find-count" role="status">{stampCountsText(regions, $t)}</p>
      {#if regions.length > 0}
        <button
          type="button"
          class="button primary find-go"
          disabled={keptRegions.length === 0}
          title={keptRegions.length === 0 ? $t('paint.removeFind.includeOutlineTitle') : undefined}
          on:click={handlePaintOver}
        >
          {$t('paint.removeFind.paintOverThese')}
        </button>
        <div class="fix-pop-change find-clear">
          <button type="button" class="link-button" on:click={clearFound}>
            {$t('paint.removeFind.clearFound')}
          </button>
        </div>
      {/if}
    {:else if status === 'failed' && message}
      {#if refused}
        <InlineMessage tone="warning" class="inline-warning" {message} />
      {:else}
        <InlineMessage
          tone="warning"
          class="inline-warning"
          title={message}
          message={$t('paint.removeFind.failed')}
          onTryAgain={runFind}
        />
      {/if}
    {/if}
  {/if}
</Popover>

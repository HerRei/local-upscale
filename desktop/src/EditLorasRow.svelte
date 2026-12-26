<script lang="ts">
  import { tick } from 'svelte';
  import FileName from './FileName.svelte';
  import HelpTip from './HelpTip.svelte';
  import { EDIT_USER_LORAS_FEATURE, MAX_USER_LORAS, editUserLoraBytes } from './lib/editing';
  import {
    USER_LORA_MAX_WEIGHT,
    USER_LORA_MIN_WEIGHT,
    USER_LORA_STEP,
    formatLoraWeight,
    parseLoraWeight,
  } from './lib/editLoras';
  import { formatBytes } from './lib/format';
  import { activeLocale, formatNumber, t } from './lib/i18n';
  import type { EditModel, EditUserLora } from './lib/types';

  export let model: EditModel | undefined = undefined;
  export let features: readonly string[] = [];
  export let loras: readonly EditUserLora[] = [];
  export let note = '';
  export let picking = false;
  export let locked = false;
  export let lockReason = '';
  export let onAdd: () => Promise<void> = async () => {};
  export let onRemove: (id: string) => Promise<void> = async () => {};
  export let onWeight: (id: string, weight: number) => Promise<void> = async () => {};

  let listEl: HTMLUListElement | undefined;
  let addButton: HTMLButtonElement | undefined;
  let drafts: Record<string, string> = {};
  let lastWeights: Record<string, number> = {};
  let announced = '';

  $: hasFeature = features.includes(EDIT_USER_LORAS_FEATURE);
  $: isKandinsky = model?.runtime === 'kandinsky5_i2i';
  $: visible = hasFeature && Boolean(model) && (!isKandinsky || loras.length > 0);
  $: atLimit = loras.length >= MAX_USER_LORAS;
  $: totalBytes = editUserLoraBytes(loras);
  $: metaText =
    loras.length > 0
      ? atLimit
        ? $t('edit.loras.metaMax', {
            count: formatNumber(loras.length, { useGrouping: false }, $activeLocale),
            max: formatNumber(MAX_USER_LORAS, { useGrouping: false }, $activeLocale),
            size: formatBytes(totalBytes, undefined, $activeLocale),
          })
        : $t('edit.loras.metaCount', {
            count: formatNumber(loras.length, { useGrouping: false }, $activeLocale),
            size: formatBytes(totalBytes, undefined, $activeLocale),
          })
      : '';
  $: missingLora = loras.find((lora) => lora.missing);
  $: displayNote =
    note || (missingLora ? $t('edit.loras.errorMissing', { name: missingLora.name }) : '');
  $: addTitle = locked
    ? lockReason || undefined
    : atLimit
      ? $t('edit.loras.atLimitTip')
      : undefined;

  // Keep draft strings synchronized when committed weights change from the host.
  $: {
    const nextDrafts: Record<string, string> = {};
    const nextWeights: Record<string, number> = {};
    for (const lora of loras) {
      const hostChanged = lastWeights[lora.id] !== lora.weight;
      nextDrafts[lora.id] =
        hostChanged || drafts[lora.id] === undefined
          ? formatLoraWeight(lora.weight)
          : drafts[lora.id];
      nextWeights[lora.id] = lora.weight;
    }
    drafts = nextDrafts;
    lastWeights = nextWeights;
  }

  async function handleAdd(): Promise<void> {
    if (locked || picking || atLimit) return;
    const beforeIds = new Set(loras.map((lora) => lora.id));
    await onAdd();
    await tick();
    const firstNewIndex = loras.findIndex((lora) => !beforeIds.has(lora.id));
    if (firstNewIndex >= 0) {
      const inputs = listEl?.querySelectorAll<HTMLInputElement>('.edit-lora-strength');
      inputs?.[firstNewIndex]?.focus();
      const addedCount = loras.filter((lora) => !beforeIds.has(lora.id)).length;
      announced = $t('edit.loras.announcedAdded', { count: addedCount });
    } else {
      addButton?.focus();
    }
  }

  async function commitDraft(lora: EditUserLora, raw: string): Promise<void> {
    const next = parseLoraWeight(raw, lora.weight);
    drafts = { ...drafts, [lora.id]: formatLoraWeight(next) };
    if (Math.abs(next - lora.weight) >= 1e-6) {
      await onWeight(lora.id, next);
    }
  }

  function onStrengthInput(lora: EditUserLora, event: Event): void {
    const input = event.currentTarget as HTMLInputElement;
    drafts = { ...drafts, [lora.id]: input.value };
  }

  function onStrengthKeydown(lora: EditUserLora, event: KeyboardEvent): void {
    const input = event.currentTarget as HTMLInputElement;
    if (event.key === 'Enter') {
      event.preventDefault();
      void commitDraft(lora, input.value);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      drafts = { ...drafts, [lora.id]: formatLoraWeight(lora.weight) };
      input.value = formatLoraWeight(lora.weight);
    }
  }

  async function removeOne(index: number, lora: EditUserLora): Promise<void> {
    if (locked) return;
    const remaining = loras.length - 1;
    await onRemove(lora.id);
    announced = $t('edit.loras.announcedRemoved', { name: lora.name });
    await tick();
    if (remaining <= 0) {
      addButton?.focus();
      return;
    }
    const buttons = listEl?.querySelectorAll<HTMLButtonElement>('.edit-lora-remove');
    const targetIndex = index < remaining ? index : remaining - 1;
    buttons?.[targetIndex]?.focus();
  }

  function onRemoveKey(event: KeyboardEvent, index: number, lora: EditUserLora): void {
    if (event.key !== 'Delete' && event.key !== 'Backspace') return;
    event.preventDefault();
    void removeOne(index, lora);
  }
</script>

{#if visible}
  {#if isKandinsky}
    <p class="edit-lora-unavailable">{$t('edit.loras.unavailable')}</p>
  {:else}
    <div class="edit-loras" role="group" aria-labelledby="edit-loras-label">
      <div class="edit-loras-head">
        <div class="edit-loras-key">
          <span id="edit-loras-label" class="panel-label">{$t('edit.loras.label')}</span><HelpTip
            label={$t('edit.loras.label')}
            text={$t('edit.loras.helpTip', {
              max: formatNumber(MAX_USER_LORAS, { useGrouping: false }, $activeLocale),
            })}
          />
          {#if metaText}
            <span class="edit-loras-meta">{metaText}</span>
          {/if}
        </div>
        <button
          bind:this={addButton}
          type="button"
          class="button compact"
          aria-label={$t('edit.loras.addAria')}
          aria-describedby={displayNote ? 'edit-loras-note' : undefined}
          disabled={locked || picking || atLimit}
          title={addTitle}
          on:click={() => void handleAdd()}
        >
          {$t('edit.loras.add')}
        </button>
      </div>
      {#if loras.length > 0}
        <ul bind:this={listEl} class="edit-loras-list" role="list">
          {#each loras as lora, index (lora.id)}
            <li class="edit-lora-row" class:missing={Boolean(lora.missing)}>
              <span class="edit-lora-name">
                <FileName name={lora.name} />
              </span>
              <span class="edit-lora-size">
                {formatBytes(lora.size_bytes, undefined, $activeLocale)}
              </span>
              <input
                type="number"
                class="edit-lora-strength"
                min={USER_LORA_MIN_WEIGHT}
                max={USER_LORA_MAX_WEIGHT}
                step={USER_LORA_STEP}
                value={drafts[lora.id] ?? formatLoraWeight(lora.weight)}
                aria-label={$t('edit.loras.strengthAria', { name: lora.name })}
                aria-invalid={lora.missing ? 'true' : undefined}
                aria-describedby={displayNote ? 'edit-loras-note' : undefined}
                disabled={locked}
                title={locked ? lockReason || undefined : undefined}
                on:input={(event) => onStrengthInput(lora, event)}
                on:change={(event) => void commitDraft(lora, event.currentTarget.value)}
                on:blur={(event) => void commitDraft(lora, event.currentTarget.value)}
                on:keydown={(event) => onStrengthKeydown(lora, event)}
              />
              <button
                type="button"
                class="composer-tool icon edit-lora-remove"
                aria-label={$t('edit.loras.removeAria', { name: lora.name })}
                title={locked ? lockReason || undefined : $t('settings.general.linuxMenu.remove')}
                disabled={locked}
                on:click={() => void removeOne(index, lora)}
                on:keydown={(event) => onRemoveKey(event, index, lora)}
              >
                <svg
                  width="12"
                  height="12"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2.2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  aria-hidden="true"
                >
                  <path d="M18 6 6 18M6 6l12 12" />
                </svg>
              </button>
            </li>
          {/each}
        </ul>
      {/if}
      {#if displayNote}
        <p id="edit-loras-note" class="edit-lora-note" role="status" aria-live="polite">
          {displayNote}
        </p>
      {/if}
      <span class="visually-hidden" role="status" aria-live="polite">{announced}</span>
    </div>
  {/if}
{/if}

<style>
  .edit-loras {
    container-type: inline-size;
    margin-top: var(--space-1);
  }
  .edit-loras-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-4);
    min-height: calc(24px * var(--ui-scale));
  }
  .edit-loras-key {
    display: inline-flex;
    align-items: center;
    gap: var(--space-3);
    min-width: 0;
  }
  .edit-loras-list {
    display: grid;
    gap: var(--space-1);
    margin: var(--space-2) 0 0;
    padding: 0;
    list-style: none;
  }
  .edit-lora-row {
    display: grid;
    grid-template-columns:
      minmax(0, 1fr)
      max-content
      calc(58px * var(--ui-scale))
      calc(24px * var(--ui-scale));
    align-items: center;
    gap: var(--space-3);
    min-height: calc(28px * var(--ui-scale));
  }
  .edit-lora-row.missing .edit-lora-name {
    color: var(--warning-text-muted);
  }
  .edit-lora-name {
    min-width: 0;
    overflow: hidden;
    color: var(--text);
    font-size: var(--text-md);
  }
  .edit-lora-size,
  .edit-loras-meta {
    color: var(--tertiary);
    font-size: var(--text-sm);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .edit-lora-strength {
    width: 100%;
    min-width: 0;
    min-height: calc(24px * var(--ui-scale));
    padding: 0 var(--space-2);
    text-align: right;
    font-variant-numeric: tabular-nums;
  }
  .edit-lora-remove {
    min-width: calc(24px * var(--ui-scale));
    min-height: calc(24px * var(--ui-scale));
  }
  .edit-lora-note {
    margin: var(--space-2) 0 0;
    color: var(--warning-text-muted);
    font-size: var(--text-sm);
    line-height: 1.4;
  }
  .edit-lora-unavailable {
    margin: var(--space-2) 0 0;
    color: var(--tertiary);
    font-size: var(--text-sm);
    line-height: 1.4;
  }
  @container (max-width: 260px) {
    .edit-lora-row {
      grid-template-columns:
        minmax(0, 1fr)
        calc(58px * var(--ui-scale))
        calc(24px * var(--ui-scale));
    }
    .edit-lora-size {
      grid-column: 1 / 2;
      grid-row: 2;
      margin-top: calc(-1 * var(--space-1));
    }
    .edit-lora-strength {
      grid-column: 2;
      grid-row: 1 / 3;
    }
    .edit-lora-remove {
      grid-column: 3;
      grid-row: 1 / 3;
    }
  }
</style>

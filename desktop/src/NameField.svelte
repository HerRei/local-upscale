<script context="module" lang="ts">
  let nextExampleId = 0;
</script>

<script lang="ts">
  import { onDestroy, tick } from 'svelte';
  import FileName from './FileName.svelte';
  import HelpTip from './HelpTip.svelte';
  import * as api from './lib/api';
  import { t } from './lib/i18n';
  import {
    DEFAULT_NAME_PATTERN,
    insertPart,
    nameParts,
    removePart,
    usedParts,
    type NamePartKey,
  } from './lib/namePattern';
  import type { UiSettings } from './lib/types';

  export let settings: UiSettings;
  export let updateSettings: (patch: Partial<UiSettings>) => void;
  export let mediaId: string | null = null;
  export let disabled = false;

  $: parts = nameParts($t);

  const exampleId = `name-example-${++nextExampleId}`;

  let editing = false;
  let draft = '';
  let closedExample = '';
  let editorExample = '';
  let errorMessage = '';
  let hitButton: HTMLButtonElement | undefined;
  let patternInput: HTMLInputElement | undefined;
  let debounceTimer: ReturnType<typeof setTimeout> | undefined;
  let closedSeq = 0;
  let editorSeq = 0;

  $: savedPattern = settings.output_name_pattern ?? '';
  $: used = usedParts(draft);
  $: if (disabled && editing) {
    clearDebounce();
    editing = false;
  }

  $: previewKey = JSON.stringify([
    savedPattern,
    mediaId,
    settings.task,
    settings.video_task ?? 'upscale',
    settings.output_scale,
    settings.target_size ?? null,
    settings.selected_model_id,
    settings.selected_video_model_id,
    settings.edit_model_id,
    settings.output_format,
    settings.video_container,
    settings.video_target_resolution ?? 0,
    settings.video_slow_motion ?? false,
    settings.video_interpolation ?? 'off',
    settings.edit_seed,
    settings.fix_stages,
    settings.step_stages ?? [],
    settings.output_directory,
  ]);

  let lastPreviewKey = '';
  $: if (previewKey !== lastPreviewKey) {
    lastPreviewKey = previewKey;
    void refreshClosedPreview(savedPattern, mediaId);
    if (editing && debounceTimer === undefined) {
      void refreshEditorPreview(draft, false);
    }
  }

  onDestroy(() => {
    clearDebounce();
    closedSeq += 1;
    editorSeq += 1;
  });

  function clearDebounce(): void {
    if (debounceTimer !== undefined) {
      clearTimeout(debounceTimer);
      debounceTimer = undefined;
    }
  }

  function getPreviewFn(): typeof api.previewOutputName | undefined {
    try {
      return typeof api.previewOutputName === 'function' ? api.previewOutputName : undefined;
    } catch {
      return undefined;
    }
  }

  async function refreshClosedPreview(
    pattern: string,
    currentMediaId: string | null,
  ): Promise<void> {
    const preview = getPreviewFn();
    if (!preview) return;
    const seq = ++closedSeq;
    try {
      const result = await preview(pattern, currentMediaId);
      if (seq === closedSeq && result?.name !== undefined) {
        closedExample = result.name;
      }
    } catch {
      // Keep the last valid closed example if the host preview is unavailable.
    }
  }

  async function refreshEditorPreview(pattern: string, saveIfAccepted: boolean): Promise<void> {
    const preview = getPreviewFn();
    if (!preview) return;
    const seq = ++editorSeq;
    try {
      const result = await preview(pattern, mediaId);
      if (seq !== editorSeq) return;
      errorMessage = '';
      editorExample = result?.name ?? '';
      if (saveIfAccepted) {
        if (pattern === '') {
          closedExample = editorExample;
        }
        updateSettings({ output_name_pattern: pattern });
      }
    } catch (error) {
      if (seq !== editorSeq) return;
      errorMessage = error instanceof Error ? error.message : String(error);
    }
  }

  async function openEditor(): Promise<void> {
    if (disabled) return;
    clearDebounce();
    draft = savedPattern || DEFAULT_NAME_PATTERN;
    errorMessage = '';
    editorExample = savedPattern ? closedExample : '';
    editing = true;
    void refreshEditorPreview(draft, false);
    await tick();
    patternInput?.focus();
    patternInput?.setSelectionRange(draft.length, draft.length);
  }

  async function closeEditor(): Promise<void> {
    clearDebounce();
    editing = false;
    await tick();
    hitButton?.focus();
  }

  function onPatternInput(event: Event & { currentTarget: HTMLInputElement }): void {
    clearDebounce();
    const nextDraft = event.currentTarget.value;
    draft = nextDraft;
    debounceTimer = setTimeout(() => {
      debounceTimer = undefined;
      void refreshEditorPreview(nextDraft, true);
    }, 300);
  }

  async function togglePart(partKey: NamePartKey): Promise<void> {
    clearDebounce();
    if (used.has(partKey)) {
      draft = removePart(draft, partKey);
      await tick();
      patternInput?.focus();
      patternInput?.setSelectionRange(draft.length, draft.length);
    } else {
      const caret = patternInput?.selectionStart ?? draft.length;
      const next = insertPart(draft, partKey, caret);
      draft = next.value;
      await tick();
      patternInput?.focus();
      patternInput?.setSelectionRange(next.caret, next.caret);
    }
    void refreshEditorPreview(draft, true);
  }

  function resetToAutomatic(): void {
    clearDebounce();
    draft = '';
    errorMessage = '';
    updateSettings({ output_name_pattern: '' });
    void refreshEditorPreview('', false);
  }
</script>

{#if !editing}
  <div class="directory-field">
    <button
      bind:this={hitButton}
      type="button"
      class="directory-hit"
      {disabled}
      aria-label={$t('output.name.changeAria', {
        example: closedExample || $t('settings.general.previewPatch.auto'),
      })}
      on:click={openEditor}
    ></button>
    <div class="directory-text">
      <span class="label-with-tip">
        <small>{$t('output.name.label')}</small><HelpTip
          label={$t('output.name.label')}
          text={$t('output.name.tip')}
        />{#if savedPattern}<span class="name-mode">
            {$t('modelLibrary.context.custom')}
          </span>{/if}
      </span><span class="directory-path name"><FileName name={closedExample} /></span>
    </div>
    <b>{$t('settings.performance.engine.change')}</b>
  </div>
{:else}
  <div class="name-editor">
    <div class="name-editor-head">
      <span class="label-with-tip">
        <small>{$t('output.name.label')}</small><HelpTip
          label={$t('output.name.label')}
          text={$t('output.name.tip')}
        />
      </span>
      <button type="button" class="link-button" on:click={closeEditor}>
        {$t('settings.footer.done')}
      </button>
    </div>
    <input
      bind:this={patternInput}
      type="text"
      class="name-pattern"
      aria-label={$t('output.name.patternAria')}
      aria-invalid={errorMessage ? 'true' : undefined}
      aria-describedby={exampleId}
      placeholder={DEFAULT_NAME_PATTERN}
      bind:value={draft}
      on:input={onPatternInput}
      on:keydown={(event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
          void closeEditor();
        }
      }}
    />
    <div class="name-parts" role="group" aria-label={$t('output.name.partsAria')}>
      {#each parts as part (part.key)}
        {@const pressed = used.has(part.key)}
        <button
          type="button"
          class="name-part"
          aria-pressed={pressed}
          title={pressed ? $t('output.name.removePartTitle', { part: part.label }) : part.tip}
          on:click={() => void togglePart(part.key)}
        >
          {part.label}
        </button>
      {/each}
    </div>
    <p class="name-example" class:error={Boolean(errorMessage)}>
      <span id={exampleId} aria-live="polite" role={errorMessage ? 'alert' : undefined}>
        {errorMessage || editorExample}
      </span>
      <button
        type="button"
        class="link-button"
        title={$t('output.name.resetTitle')}
        on:click={resetToAutomatic}
      >
        {$t('settings.general.previewPatch.auto')}
      </button>
    </p>
  </div>
{/if}

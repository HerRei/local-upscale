<script lang="ts">
  import { tick } from 'svelte';
  import ModelExample from './ModelExample.svelte';
  import { EXAMPLES, exampleCaption } from './lib/examples';
  import { formatBytes } from './lib/format';
  import { activeLocale, formatNumber, t } from './lib/i18n';
  import { tabFromKey } from './lib/keyboard';
  import Dialog from './Dialog.svelte';
  import InlineMessage from './InlineMessage.svelte';
  import { formatActionErrorLine, type ActionError } from './lib/actionError';
  import {
    MAX_RECIPE_PINS,
    recipeDetails,
    recipeMissingBytes,
    recipePlanLine,
    searchRecipes,
    sortRecipes,
  } from './lib/recipeList';
  import type { AppSnapshot, MediaItem, Recipe, UiSettings } from './lib/types';
  import {
    workflowDetailExtra,
    workflowDownload,
    workflowFor,
    workflowMatches,
    workflowName,
    workflowNote,
    workflowPlan,
    type Workflow,
  } from './lib/workflows';

  export let snapshot: AppSnapshot;
  export let settings: UiSettings;
  export let activeRecipeIds: Set<string>;
  export let selectedMediaKind: MediaItem['kind'] | undefined = undefined;
  export let workflows: readonly Workflow[] = [];
  export let initialGroup: 'my' | 'recommended' | 'photo' | 'video' | undefined = undefined;
  export let busy = false;
  export let close: () => void;
  /** Opens the page of an example picture's source. */
  export let openExampleSource: (sourceId: string) => Promise<void> = async () => undefined;
  export let applyRecipe: (recipe: Recipe) => boolean | void;
  export let applyWorkflow: (workflow: Workflow) => boolean | void = () => {};
  export let togglePinRecipe: (id: string) => void;
  export let duplicateRecipe: (recipe: Recipe) => Promise<string | undefined>;
  export let duplicateWorkflow: (workflow: Workflow) => Promise<string | undefined> = async () =>
    undefined;
  export let renameRecipe: (recipe: Recipe, name: string) => Promise<boolean>;
  export let deleteRecipe: (id: string) => Promise<boolean>;
  export let actionError: ActionError | null = null;
  export let onShowErrorDetails: ((error: ActionError) => void) | undefined = undefined;

  type GroupId = 'my' | 'recommended' | 'photo' | 'video';
  type Item =
    | { kind: 'recipe'; id: string; name: string; recipe: Recipe }
    | { kind: 'workflow'; id: string; name: string; workflow: Workflow };

  let group: GroupId =
    initialGroup ?? (workflows.length > 0 && snapshot.recipes.length === 0 ? 'recommended' : 'my');
  let searchQuery = '';
  let selectedId = '';
  let editContextId = '';
  let renaming = false;
  let renameValue = '';
  let confirmingDelete = false;
  let mutating = false;

  let rowsEl: HTMLElement | undefined;
  let renameInput: HTMLInputElement | undefined;
  let renameBtn: HTMLButtonElement | undefined;
  let deleteBtn: HTMLButtonElement | undefined;
  let cancelDeleteBtn: HTMLButtonElement | undefined;

  $: fmtInt = (n: number) => formatNumber(n, { useGrouping: false }, $activeLocale);
  $: fmtBytes = (bytes: number) => formatBytes(bytes, undefined, $activeLocale);
  $: recipes = snapshot.recipes;
  $: pins = settings.recipe_pins ?? [];
  $: recent = settings.recipe_recent ?? [];
  $: pinSet = new Set(pins);
  $: photoRecipes = recipes.filter((recipe) => recipe.task !== 'video');
  $: videoRecipes = recipes.filter((recipe) => recipe.task === 'video');
  $: photoWorkflows = workflows.filter((workflow) => workflow.media === 'image');
  $: videoWorkflows = workflows.filter((workflow) => workflow.media === 'video');
  $: groups = [
    { id: 'my' as GroupId, label: $t('recipes.group.my'), count: recipes.length },
    {
      id: 'recommended' as GroupId,
      label: $t('engine.badge.recommended'),
      count: workflows.length,
    },
    {
      id: 'photo' as GroupId,
      label: $t('recipes.media.photo'),
      count: photoRecipes.length + photoWorkflows.length,
    },
    {
      id: 'video' as GroupId,
      label: $t('recipes.media.video'),
      count: videoRecipes.length + videoWorkflows.length,
    },
  ];

  const recipeItem = (recipe: Recipe): Item => ({
    kind: 'recipe',
    id: recipe.id,
    name: recipe.name,
    recipe,
  });
  $: workflowItem = (workflow: Workflow): Item => ({
    kind: 'workflow',
    id: workflow.id,
    name: workflowName(workflow, $t),
    workflow,
  });

  $: groupItems =
    group === 'my'
      ? recipes.map(recipeItem)
      : group === 'recommended'
        ? workflows.map(workflowItem)
        : group === 'photo'
          ? [...photoRecipes.map(recipeItem), ...photoWorkflows.map(workflowItem)]
          : [...videoRecipes.map(recipeItem), ...videoWorkflows.map(workflowItem)];
  $: orderedItems = sortRecipes(groupItems, pins, recent);

  $: itemMatches = (item: Item, query: string): boolean => {
    if (item.kind === 'recipe') {
      return (
        searchRecipes([item.recipe], query, snapshot.catalog, snapshot.edit.models, $t).length > 0
      );
    }
    const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const plan = workflowPlan(item.workflow, snapshot, settings, $t);
    const text = [
      item.name,
      item.workflow.name,
      plan.map((entry) => entry.step).join(' → '),
      ...plan.map((entry) => entry.model),
    ]
      .join(' ')
      .toLowerCase();
    return words.every((word) => text.includes(word));
  };

  $: visibleItems = orderedItems.filter((item) => itemMatches(item, searchQuery));
  $: selectedItem = visibleItems.find((item) => item.id === selectedId) ?? visibleItems[0];
  $: selectedRecipe = selectedItem?.kind === 'recipe' ? selectedItem.recipe : undefined;
  $: selectedWorkflow = selectedItem?.kind === 'workflow' ? selectedItem.workflow : undefined;
  $: if ((selectedItem?.id ?? '') !== editContextId) {
    editContextId = selectedItem?.id ?? '';
    renaming = false;
    confirmingDelete = false;
  }
  $: selectedDetails = selectedRecipe
    ? recipeDetails(selectedRecipe, snapshot, settings, $t)
    : undefined;
  $: workflowCard = selectedWorkflow
    ? {
        plan: workflowPlan(selectedWorkflow, snapshot, settings, $t),
        download: workflowDownload(selectedWorkflow, snapshot, settings),
        example: EXAMPLES.find((example) => example.id === selectedWorkflow.example),
      }
    : undefined;
  $: selectedFits = selectedItem ? fitsMedia(selectedItem) : false;
  $: selectedPinned = selectedItem ? pinSet.has(selectedItem.id) : false;
  $: atRecipeLimit = recipes.length >= 100;

  function isVideoItem(item: Item): boolean {
    return item.kind === 'recipe' ? item.recipe.task === 'video' : item.workflow.media === 'video';
  }

  function fitsMedia(item: Item): boolean {
    if (!selectedMediaKind) return true;
    return isVideoItem(item) === (selectedMediaKind === 'video');
  }

  $: rowStatus = (item: Item): string => {
    if (!fitsMedia(item)) {
      return isVideoItem(item) ? $t('recipes.media.video') : $t('recipes.media.photo');
    }
    if (item.kind === 'recipe') {
      if (activeRecipeIds.has(item.id)) return $t('engine.badge.active');
      const missing = recipeMissingBytes(item.recipe, snapshot, settings);
      return missing > 0 ? fmtBytes(missing) : '';
    }
    if (workflowMatches(item.workflow, snapshot, settings)) return $t('engine.badge.active');
    const dl = workflowDownload(item.workflow, snapshot, settings);
    return dl.bytes > 0 ? fmtBytes(dl.bytes) : '';
  };

  $: planLineOf = (item: Item): string => {
    return item.kind === 'recipe'
      ? recipePlanLine(item.recipe, snapshot.catalog, $t)
      : workflowPlan(item.workflow, snapshot, settings, $t)
          .map((entry) => entry.step)
          .join(' → ');
  };

  $: emptyText = (() => {
    const trimmed = searchQuery.trim();
    if (trimmed) return $t('recipes.empty.noMatch', { query: trimmed });
    if (group === 'recommended') return $t('recipes.empty.recommended');
    if (group === 'photo') return $t('recipes.empty.photo');
    if (group === 'video') return $t('recipes.empty.video');
    return $t('recipes.empty.my');
  })();

  function pickGroup(next: GroupId): void {
    group = next;
    selectedId = '';
    renaming = false;
    confirmingDelete = false;
  }

  function selectItem(id: string): void {
    selectedId = id;
  }

  function applyAndClose(item: Item): void {
    if (busy || !fitsMedia(item)) return;
    const applied =
      item.kind === 'recipe' ? applyRecipe(item.recipe) : applyWorkflow(item.workflow);
    if (applied !== false) close();
  }

  function focusRow(index: number): void {
    const target = rowsEl?.querySelectorAll<HTMLButtonElement>('button.row')[index];
    if (!target) return;
    target.focus();
    target.scrollIntoView?.({ block: 'nearest' });
  }

  function onSearchKeydown(event: KeyboardEvent): void {
    if (event.key === 'ArrowDown' && visibleItems.length > 0) {
      event.preventDefault();
      selectedId = visibleItems[0].id;
      focusRow(0);
      return;
    }
    if (event.key === 'Enter' && selectedItem && fitsMedia(selectedItem)) {
      event.preventDefault();
      applyAndClose(selectedItem);
    }
  }

  function onRowKeydown(event: KeyboardEvent, index: number, item: Item): void {
    if (event.key === 'Enter') {
      event.preventDefault();
      if (fitsMedia(item)) applyAndClose(item);
      return;
    }
    const next = tabFromKey(event.key, index, visibleItems.length, 'vertical');
    if (next !== null) {
      event.preventDefault();
      selectedId = visibleItems[next].id;
      focusRow(next);
    }
  }

  async function startRename(): Promise<void> {
    if (!selectedRecipe || busy || mutating) return;
    renaming = true;
    confirmingDelete = false;
    renameValue = selectedRecipe.name;
    await tick();
    renameInput?.focus();
    renameInput?.select();
  }

  function cancelRename(): void {
    renaming = false;
    void tick().then(() => renameBtn?.focus());
  }

  async function commitRename(): Promise<void> {
    if (!selectedRecipe || !renaming || mutating) return;
    const trimmed = renameValue.trim().slice(0, 60);
    if (!trimmed) return;
    if (trimmed === selectedRecipe.name) {
      cancelRename();
      return;
    }
    mutating = true;
    try {
      const ok = await renameRecipe(selectedRecipe, trimmed);
      if (ok) {
        renaming = false;
        await tick();
        renameBtn?.focus();
      }
    } finally {
      mutating = false;
    }
  }

  async function handleDuplicate(recipe: Recipe): Promise<void> {
    if (busy || mutating || atRecipeLimit) return;
    mutating = true;
    try {
      const createdId = await duplicateRecipe(recipe);
      if (createdId) selectedId = createdId;
    } finally {
      mutating = false;
    }
  }

  async function handleDuplicateWorkflow(workflow: Workflow): Promise<void> {
    if (busy || mutating || atRecipeLimit) return;
    mutating = true;
    try {
      const createdId = await duplicateWorkflow(workflow);
      if (createdId) {
        group = 'my';
        searchQuery = '';
        selectedId = createdId;
      }
    } finally {
      mutating = false;
    }
  }

  async function askDelete(): Promise<void> {
    if (!selectedRecipe || busy || mutating) return;
    confirmingDelete = true;
    renaming = false;
    await tick();
    cancelDeleteBtn?.focus();
  }

  function cancelDelete(): void {
    confirmingDelete = false;
    void tick().then(() => deleteBtn?.focus());
  }

  async function confirmDelete(): Promise<void> {
    if (!selectedRecipe || mutating) return;
    const targetId = selectedRecipe.id;
    const currentIndex = visibleItems.findIndex((item) => item.id === targetId);
    const fallbackId =
      visibleItems[currentIndex + 1]?.id ?? visibleItems[currentIndex - 1]?.id ?? '';
    mutating = true;
    try {
      const ok = await deleteRecipe(targetId);
      confirmingDelete = false;
      if (ok && selectedId === targetId) selectedId = fallbackId;
    } finally {
      mutating = false;
    }
  }

  function handleEscape(): void {
    if (renaming) {
      cancelRename();
      return;
    }
    if (confirmingDelete) {
      cancelDelete();
      return;
    }
    close();
  }
</script>

<Dialog
  variant="sheet"
  backdropClass="library-backdrop"
  titleId="recipes-library-title"
  onClose={handleEscape}
>
  <div class="sheet-head">
    <h2 id="recipes-library-title">{$t('recipes.title')}</h2>
    <div class="sheet-right">
      <button class="close" type="button" aria-label={$t('recipes.closeAria')} on:click={close}>
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M18 6 6 18M6 6l12 12" />
        </svg>
      </button>
    </div>
  </div>

  {#if actionError}
    {@const activeError = actionError}
    <div class="sheet-action-error">
      <InlineMessage
        raw={activeError.details || activeError.message}
        message={formatActionErrorLine(activeError)}
        context={activeError.context ?? ''}
        onDetails={onShowErrorDetails && (activeError.details || activeError.context)
          ? () => onShowErrorDetails?.(activeError)
          : undefined}
      />
    </div>
  {/if}

  <div class="sheet-body">
    <nav class="rail" aria-label={$t('recipes.groupsAria')}>
      {#each groups as item (item.id)}
        {#if item.id === 'photo'}
          <hr class="rail-sep" />
        {/if}
        <button
          class="rail-item"
          class:active={group === item.id}
          type="button"
          aria-pressed={group === item.id}
          on:click={() => pickGroup(item.id)}
        >
          <span>{item.label}</span><small>{fmtInt(item.count)}</small>
        </button>
      {/each}
    </nav>

    <section class="list recipes-list" aria-label={$t('recipes.title')}>
      <div class="recipes-search">
        <input
          type="search"
          aria-label={$t('recipes.searchPlaceholder')}
          placeholder={$t('recipes.searchPlaceholder')}
          data-autofocus
          bind:value={searchQuery}
          on:keydown={onSearchKeydown}
        />
      </div>
      <div class="recipes-rows" bind:this={rowsEl}>
        {#if visibleItems.length === 0}
          <p class="library-empty">{emptyText}</p>
        {:else}
          {#each visibleItems as item, index (item.id)}
            {@const fits = fitsMedia(item)}
            {@const pinned = pinSet.has(item.id)}
            {@const status = rowStatus(item)}
            <button
              class="row"
              type="button"
              class:selected={selectedItem?.id === item.id}
              class:dimmed={!fits}
              aria-pressed={selectedItem?.id === item.id}
              on:click={() => selectItem(item.id)}
              on:dblclick={() => {
                if (fits) applyAndClose(item);
              }}
              on:keydown={(event) => onRowKeydown(event, index, item)}
            >
              <div>
                <div class="name">
                  <span title={item.name}>{item.name}</span>{#if pinned}<span
                      class="recipe-pin"
                      aria-hidden="true"
                    >
                      <svg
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
                        <path
                          d="M12 17v5M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"
                        />
                      </svg>
                    </span>{/if}
                </div>
                <div
                  class="role"
                  class:recipe-line-cut={item.kind === 'recipe' && item.recipe.task === 'edit'}
                >
                  {planLineOf(item)}
                </div>
              </div>
              <div class="right">{status}</div>
            </button>
          {/each}
        {/if}
      </div>
    </section>

    <aside class="detail recipes-detail" aria-label={$t('recipes.detailsAria')}>
      {#if selectedRecipe && selectedDetails && selectedItem}
        <div class="detail-scroll">
          <div>
            {#if renaming}
              <input
                bind:this={renameInput}
                class="recipe-rename-input"
                type="text"
                aria-label={$t('recipes.nameAria')}
                maxlength={60}
                bind:value={renameValue}
                on:keydown={(event) => {
                  if (event.key === 'Enter') {
                    event.preventDefault();
                    void commitRename();
                  } else if (event.key === 'Escape') {
                    event.preventDefault();
                    event.stopPropagation();
                    cancelRename();
                  }
                }}
              />
            {:else}
              <h3 class="recipe-detail-title">
                <span title={selectedRecipe.name}>
                  {selectedRecipe.name}
                </span>{#if selectedPinned}<span class="recipe-pin" aria-hidden="true">
                    <svg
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
                      <path
                        d="M12 17v5M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"
                      />
                    </svg>
                  </span>{/if}
              </h3>
            {/if}
            <div class="role">
              {selectedRecipe.task === 'video'
                ? $t('recipes.kind.video')
                : selectedRecipe.task === 'edit'
                  ? $t('recipes.kind.edit')
                  : $t('recipes.kind.photo')}
            </div>
          </div>

          {#if selectedRecipe.task === 'edit'}
            <div>
              <div class="role">{$t('recipes.editPromptHeading')}</div>
              <p class="recipe-prompt">{selectedRecipe.edit_prompt ?? ''}</p>
            </div>
          {/if}

          {#if selectedDetails.steps.length > 0}
            <div class="recipe-steps" role="list" aria-label={$t('recipes.stepsAria')}>
              {#each selectedDetails.steps as step, index}
                <div class="recipe-step" role="listitem">
                  <span class="recipe-step-head">
                    <span class="recipe-step-num">{fmtInt(index + 1)}</span>
                    <span class="recipe-step-name">{step.name}</span>
                  </span>
                  <span class="recipe-step-model">
                    {step.modelName}
                    {#if step.needsFile}
                      <span class="recipe-step-note warn">{$t('recipes.step.needsFile')}</span>
                    {:else if step.downloadBytes > 0}
                      <span class="recipe-step-note">{fmtBytes(step.downloadBytes)}</span>
                    {/if}
                  </span>
                </div>
              {/each}
            </div>
          {/if}

          <dl class="kv recipe-kv">
            <!-- An edit writes a new PNG in Save to; its recipe has no output to show. -->
            {#if selectedRecipe.task !== 'edit'}
              <div>
                <dt>{$t('recipes.field.output')}</dt>
                <dd>{selectedDetails.output}</dd>
              </div>
            {/if}
            {#if selectedDetails.quality}
              <div>
                <dt>{$t('recipes.field.quality')}</dt>
                <dd>{selectedDetails.quality}</dd>
              </div>
            {/if}
            <div>
              <dt>{$t('recipes.field.thisRun')}</dt>
              <dd>{selectedDetails.run}</dd>
            </div>
          </dl>

          <div class="recipe-download">
            {selectedDetails.downloadBytes > 0
              ? $t('recipes.downloadSize', { size: fmtBytes(selectedDetails.downloadBytes) })
              : $t('recipes.nothingToDownload')}
          </div>
        </div>

        <div class="actions">
          {#if confirmingDelete}
            <p class="recipe-question">
              <b>{$t('recipes.delete.confirmTitle', { name: selectedRecipe.name })}</b>
              <span>{$t('recipes.delete.cannotUndo')}</span>
            </p>
            <div class="pair">
              <button
                class="button danger"
                type="button"
                disabled={busy || mutating}
                on:click={() => void confirmDelete()}
              >
                {$t('recipes.action.delete')}
              </button>
              <button
                bind:this={cancelDeleteBtn}
                class="button"
                type="button"
                disabled={busy || mutating}
                on:click={cancelDelete}
              >
                {$t('statusBar.action.cancel')}
              </button>
            </div>
          {:else}
            <div class="pair">
              <button
                class="button primary"
                type="button"
                disabled={busy || !selectedFits}
                title={!selectedFits
                  ? selectedRecipe.task === 'video'
                    ? $t('recipes.hint.selectVideoFirst')
                    : $t('recipes.hint.selectPhotoFirst')
                  : undefined}
                on:click={() => applyAndClose(selectedItem)}
              >
                {$t('engine.action.use')}
              </button>
              <button
                class="button"
                type="button"
                disabled={busy || (!selectedPinned && pins.length >= MAX_RECIPE_PINS)}
                title={!selectedPinned && pins.length >= MAX_RECIPE_PINS
                  ? $t('recipes.hint.pinLimit', { limit: fmtInt(MAX_RECIPE_PINS) })
                  : undefined}
                on:click={() => togglePinRecipe(selectedRecipe.id)}
              >
                {selectedPinned ? $t('recipes.action.unpin') : $t('recipes.action.pin')}
              </button>
            </div>
            <div class="recipe-secondary-actions">
              <button
                class="link-button"
                type="button"
                disabled={busy || mutating || atRecipeLimit}
                title={atRecipeLimit ? $t('recipes.hint.recipeLimit') : undefined}
                on:click={() => void handleDuplicate(selectedRecipe)}
              >
                {$t('recipes.action.duplicate')}
              </button>
              <span aria-hidden="true">·</span>
              <button
                bind:this={renameBtn}
                class="link-button"
                type="button"
                disabled={busy || mutating}
                on:click={() => void startRename()}
              >
                {$t('recipes.action.rename')}
              </button>
              <span aria-hidden="true">·</span>
              <button
                bind:this={deleteBtn}
                class="link-button danger"
                type="button"
                disabled={busy || mutating}
                on:click={() => void askDelete()}
              >
                {$t('recipes.action.delete')}
              </button>
            </div>
          {/if}
        </div>
      {:else if selectedWorkflow && workflowCard}
        {@const selectedWorkflowTitle = workflowName(selectedWorkflow, $t)}
        {@const selectedWorkflowExtra = workflowDetailExtra(selectedWorkflow, $t)}
        <div class="detail-scroll">
          <div>
            <h3 class="recipe-detail-title">
              <span title={selectedWorkflowTitle}>
                {selectedWorkflowTitle}
              </span>{#if selectedPinned}<span class="recipe-pin" aria-hidden="true">
                  <svg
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
                    <path
                      d="M12 17v5M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"
                    />
                  </svg>
                </span>{/if}
            </h3>
            <div class="role">{$t('recipes.workflow.subtitle')}</div>
          </div>
          {#if workflowCard.example}
            {#key workflowCard.example.id}
              <ModelExample
                example={workflowCard.example}
                caption={exampleCaption(
                  { example: workflowCard.example, borrowed: false },
                  snapshot.catalog.models,
                  { scale: selectedWorkflow.output_scale },
                  $t,
                )}
                modelLabel={selectedWorkflowTitle}
                openSource={openExampleSource}
              />
            {/key}
          {/if}
          <div class="detail-copy">
            <p class="model-description">{workflowFor(selectedWorkflow, $t)}</p>
            <p class="model-description">{workflowNote(selectedWorkflow, $t)}</p>
            {#if selectedWorkflowExtra}
              <p class="model-description">{selectedWorkflowExtra}</p>
            {/if}
          </div>

          {#if workflowCard.plan.length > 0}
            <div class="recipe-steps" role="list" aria-label={$t('recipes.stepsAria')}>
              {#each workflowCard.plan as step, index}
                <div class="recipe-step" role="listitem">
                  <span class="recipe-step-head">
                    <span class="recipe-step-num">{fmtInt(index + 1)}</span>
                    <span class="recipe-step-name">{step.step}</span>
                  </span>
                  <span class="recipe-step-model">{step.model}</span>
                </div>
              {/each}
            </div>
          {/if}

          <dl class="kv recipe-kv">
            <div>
              <dt>{$t('recipes.field.quality')}</dt>
              <dd>
                {selectedWorkflow.quality === 'best'
                  ? $t('benchmark.role.best')
                  : $t('benchmark.role.quick')}
              </dd>
            </div>
          </dl>

          <div class="recipe-download">
            {workflowCard.download.bytes > 0
              ? $t('recipes.downloadSize', { size: fmtBytes(workflowCard.download.bytes) })
              : $t('recipes.nothingToDownload')}
          </div>
        </div>

        <div class="actions">
          <div class="pair">
            <button
              class="button primary"
              type="button"
              disabled={busy || !selectedFits}
              title={!selectedFits ? $t('recipes.hint.selectPhotoFirst') : undefined}
              on:click={() => applyAndClose(selectedItem)}
            >
              {$t('recipes.workflow.use')}
            </button>
            <button
              class="button"
              type="button"
              disabled={busy || (!selectedPinned && pins.length >= MAX_RECIPE_PINS)}
              title={!selectedPinned && pins.length >= MAX_RECIPE_PINS
                ? $t('recipes.hint.pinLimit', { limit: fmtInt(MAX_RECIPE_PINS) })
                : undefined}
              on:click={() => togglePinRecipe(selectedWorkflow.id)}
            >
              {selectedPinned ? $t('recipes.action.unpin') : $t('recipes.action.pin')}
            </button>
          </div>
          <div class="recipe-secondary-actions">
            <button
              class="link-button"
              type="button"
              disabled={busy || mutating || atRecipeLimit}
              title={atRecipeLimit ? $t('recipes.hint.recipeLimit') : undefined}
              on:click={() => void handleDuplicateWorkflow(selectedWorkflow)}
            >
              {$t('recipes.workflow.duplicateToMine')}
            </button>
          </div>
        </div>
      {:else if recipes.length > 0 || workflows.length > 0}
        <div class="detail-scroll">
          <p class="model-description">{$t('recipes.selectPrompt')}</p>
        </div>
      {/if}
    </aside>
  </div>
</Dialog>

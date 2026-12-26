<script module lang="ts">
  export interface EmptyStateAction {
    label: string;
    disabled?: boolean;
    title?: string;
    onClick: () => void;
  }
</script>

<script lang="ts">
  import type { Snippet } from 'svelte';

  interface Props {
    title: string;
    line?: string;
    actions?: readonly EmptyStateAction[];
    quietAction?: { label: string; onClick: (event?: MouseEvent) => void };
    secondaryQuietAction?: { label: string; onClick: (event?: MouseEvent) => void };
    size?: 'default' | 'dropzone';
    tone?: 'default' | 'error';
    status?: boolean;
    picture?: Snippet;
    class?: string;
  }

  let {
    title,
    line = '',
    actions = [],
    quietAction,
    secondaryQuietAction,
    size = 'default',
    tone = 'default',
    status = false,
    picture,
    class: extra = '',
  }: Props = $props();
</script>

<div
  class={[
    'empty-state',
    size === 'dropzone' && 'is-dropzone',
    tone === 'error' && 'is-error',
    extra,
  ]}
>
  {#if picture}
    <div class="empty-state-picture" aria-hidden="true">
      {@render picture()}
    </div>
  {/if}
  <h2 class="empty-state-title">{title}</h2>
  {#if line}
    <p class="empty-state-line" role={tone === 'error' ? 'alert' : status ? 'status' : undefined}>
      {line}
    </p>
  {/if}
  {#if actions.length}
    <div class="empty-state-actions">
      {#each actions.slice(0, 2) as action (action.label)}
        <button
          type="button"
          class="button"
          disabled={action.disabled}
          title={action.title || undefined}
          onclick={action.onClick}
        >
          {action.label}
        </button>
      {/each}
    </div>
  {/if}
  {#if quietAction && secondaryQuietAction}
    <div class="empty-state-quiet-actions">
      <button
        type="button"
        class="link-button empty-state-quiet"
        onclick={(event) => quietAction.onClick(event)}
      >
        {quietAction.label}
      </button>
      <button
        type="button"
        class="link-button empty-state-quiet"
        onclick={(event) => secondaryQuietAction.onClick(event)}
      >
        {secondaryQuietAction.label}
      </button>
    </div>
  {:else if quietAction}
    <button
      type="button"
      class="link-button empty-state-quiet"
      onclick={(event) => quietAction.onClick(event)}
    >
      {quietAction.label}
    </button>
  {:else if secondaryQuietAction}
    <button
      type="button"
      class="link-button empty-state-quiet"
      onclick={(event) => secondaryQuietAction.onClick(event)}
    >
      {secondaryQuietAction.label}
    </button>
  {/if}
</div>

<style>
  .empty-state {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: var(--space-4);
    max-width: 360px;
    margin: 0 auto;
    padding: var(--space-6);
    text-align: center;
  }
  .empty-state-picture {
    display: flex;
    align-items: center;
    justify-content: center;
    max-height: 96px;
    margin-bottom: var(--space-2);
  }
  .empty-state-picture :global(.media-illustration) {
    width: 149px;
    margin: 0;
  }
  .empty-state-title {
    margin: 0;
    color: var(--text);
    font-size: var(--text-xl);
    font-weight: var(--weight-semibold, 600);
    line-height: var(--leading-ui, 1.3);
    overflow-wrap: anywhere;
  }
  .empty-state.is-dropzone .empty-state-title {
    font-size: var(--text-2xl);
  }
  .empty-state-line {
    margin: 0;
    color: var(--secondary);
    font-size: var(--text-md);
    line-height: var(--leading-text, 1.45);
    overflow-wrap: anywhere;
  }
  .empty-state-actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: center;
    gap: var(--space-4);
    margin-top: var(--space-2);
  }
  .empty-state-quiet {
    color: var(--secondary);
    font-size: var(--text-md);
    white-space: nowrap;
  }
  .empty-state-quiet-actions {
    display: flex;
    flex-wrap: wrap;
    justify-content: center;
    align-items: center;
    gap: var(--space-3) var(--space-6);
    max-width: 100%;
  }
  .empty-state-quiet-actions .empty-state-quiet {
    min-width: 0;
    white-space: normal;
    overflow-wrap: anywhere;
    line-height: var(--leading-ui);
  }
  @media (forced-colors: active) {
    .empty-state-quiet-actions {
      forced-color-adjust: auto;
    }
    .empty-state-quiet-actions .link-button {
      color: LinkText;
      text-decoration: underline;
    }
  }
</style>

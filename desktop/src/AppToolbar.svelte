<script lang="ts">
  import { t } from './lib/i18n';
  import { tabFromKey } from './lib/keyboard';
  import { detectPlatform } from './lib/platform';
  import type { AppSnapshot, SettingsSection } from './lib/types';

  export let snapshot: AppSnapshot;
  export let page: 'media' | 'preview' | 'enhance';
  export let compactLayout: boolean;
  export let openSettings: (
    section?: SettingsSection,
    focusTarget?: 'hardware' | 'ffmpeg' | null,
  ) => void;

  const pages = ['media', 'preview', 'enhance'] as const;

  function compactNavKey(event: KeyboardEvent): void {
    const next = tabFromKey(event.key, pages.indexOf(page), pages.length);
    if (next === null) return;
    event.preventDefault();
    page = pages[next];
    (event.currentTarget as HTMLElement)
      .closest('nav')
      ?.querySelectorAll<HTMLButtonElement>('button')
      [next]?.focus();
  }
</script>

<!-- Only narrow windows need a bar: it switches between the panes that no longer fit side by side. -->
<header class="toolbar" data-tauri-drag-region>
  <nav class="compact-nav view-switch pane-tabs" aria-label={$t('shell.toolbar.workspaceAria')}>
    <button
      type="button"
      class:active={page === 'media'}
      aria-current={page === 'media' ? 'page' : undefined}
      tabindex={page === 'media' ? 0 : -1}
      on:keydown={compactNavKey}
      on:click={() => (page = 'media')}
    >
      {$t('shell.toolbar.media')} <span>{snapshot.media.length}</span>
    </button>
    <button
      type="button"
      class:active={page === 'preview'}
      aria-current={page === 'preview' ? 'page' : undefined}
      tabindex={page === 'preview' ? 0 : -1}
      on:keydown={compactNavKey}
      on:click={() => (page = 'preview')}
    >
      {$t('shell.toolbar.viewer')}
    </button>
    <button
      type="button"
      class:active={page === 'enhance'}
      aria-current={page === 'enhance' ? 'page' : undefined}
      tabindex={page === 'enhance' ? 0 : -1}
      on:keydown={compactNavKey}
      on:click={() => (page = 'enhance')}
    >
      {$t('shell.toolbar.enhance')}
    </button>
  </nav>
  {#if compactLayout}
    <button
      type="button"
      class="icon-button top-settings-btn toolbar-settings-btn"
      aria-label={$t('shell.settingsButtonAria')}
      aria-keyshortcuts={detectPlatform() === 'macos' ? 'Meta+,' : 'Control+,'}
      title={detectPlatform() === 'macos'
        ? $t('shell.settingsButtonTitleMac')
        : $t('shell.settingsButtonTitleOther')}
      on:click={() => openSettings('general')}
    >
      <svg
        aria-hidden="true"
        xmlns="http://www.w3.org/2000/svg"
        width="15"
        height="15"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="1.8"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <circle cx="12" cy="12" r="3" /><path
          d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.08a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.08a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z"
        />
      </svg>
    </button>
  {/if}
</header>

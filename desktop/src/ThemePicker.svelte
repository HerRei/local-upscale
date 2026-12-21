<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { t, type MessageKey } from './lib/i18n';
  import type { UiSettings } from './lib/types';

  type Appearance = UiSettings['appearance'];

  export let appearance: Appearance = 'dark';
  export let colourBlind = false;
  export let labelledBy = '';

  const dispatch = createEventDispatcher<{ choose: Appearance }>();

  const APPEARANCES: { id: Appearance; key: MessageKey }[] = [
    { id: 'dark', key: 'settings.appearance.theme.dark' },
    { id: 'black', key: 'settings.appearance.theme.black' },
    { id: 'light', key: 'settings.appearance.theme.light' },
    { id: 'system', key: 'settings.appearance.theme.system' },
    { id: 'christmas', key: 'settings.appearance.theme.christmas' },
  ];

  let tileButtons: HTMLButtonElement[] = [];

  function choose(next: Appearance): void {
    appearance = next;
    dispatch('choose', next);
  }

  function onThemeKeydown(event: KeyboardEvent): void {
    const step =
      event.key === 'ArrowRight' || event.key === 'ArrowDown'
        ? 1
        : event.key === 'ArrowLeft' || event.key === 'ArrowUp'
          ? -1
          : 0;
    if (!step) return;
    event.preventDefault();
    const current = APPEARANCES.findIndex((item) => item.id === appearance);
    const nextIndex =
      ((current < 0 ? 0 : current) + step + APPEARANCES.length) % APPEARANCES.length;
    choose(APPEARANCES[nextIndex].id);
    tileButtons[nextIndex]?.focus({ focusVisible: true } as FocusOptions);
  }
</script>

<div class="setup-theme-grid" role="radiogroup" aria-labelledby={labelledBy || undefined}>
  {#each APPEARANCES as option, index}
    <button
      type="button"
      class="setup-theme-tile"
      class:active={appearance === option.id}
      role="radio"
      aria-checked={appearance === option.id}
      tabindex={appearance === option.id ? 0 : -1}
      bind:this={tileButtons[index]}
      on:click={() => choose(option.id)}
      on:keydown={onThemeKeydown}
    >
      {#if option.id === 'system'}
        <div class="setup-mock setup-mock-system" aria-hidden="true">
          <div
            class="setup-mock-half left"
            data-theme="dark"
            data-polarity="dark"
            data-palette={colourBlind ? 'colour-blind' : 'default'}
          >
            <div class="setup-mock-bar"><span></span><span></span><span></span></div>
            <div class="setup-mock-body">
              <div class="setup-mock-sidebar"><i></i><i class="dim"></i></div>
              <div class="setup-mock-stage"><div class="setup-mock-frame"></div></div>
            </div>
          </div>
          <div
            class="setup-mock-half right"
            data-theme="light"
            data-polarity="light"
            data-palette={colourBlind ? 'colour-blind' : 'default'}
          >
            <div class="setup-mock-bar"></div>
            <div class="setup-mock-body">
              <div class="setup-mock-stage"><div class="setup-mock-frame"></div></div>
              <div class="setup-mock-inspector">
                <i></i><i class="short"></i><span class="setup-mock-cta"></span>
              </div>
            </div>
          </div>
        </div>
      {:else}
        <div
          class="setup-mock"
          class:setup-mock-christmas={option.id === 'christmas'}
          aria-hidden="true"
          data-theme={option.id}
          data-polarity={option.id === 'light' ? 'light' : 'dark'}
          data-palette={colourBlind ? 'colour-blind' : 'default'}
        >
          <div class="setup-mock-bar"><span></span><span></span><span></span></div>
          <div class="setup-mock-body">
            <div class="setup-mock-sidebar"><i></i><i class="dim"></i></div>
            <div class="setup-mock-stage">
              <div class="setup-mock-frame"><span class="setup-mock-split"></span></div>
            </div>
            <div class="setup-mock-inspector">
              <i></i><i class="short"></i><span class="setup-mock-cta"></span>
            </div>
          </div>
        </div>
      {/if}
      <span class="setup-theme-label">
        <span class="setup-theme-dot" aria-hidden="true"></span>
        <span>{$t(option.key)}</span>
      </span>
    </button>
  {/each}
</div>

<script lang="ts">
  import { createEventDispatcher, tick } from 'svelte';
  import * as api from './lib/api';
  import InlineMessage from './InlineMessage.svelte';
  import OpenerFeedback from './OpenerFeedback.svelte';
  import { modal } from './lib/modal';
  import { privacyCopy } from './lib/privacyCopy';
  import type { UiSettings } from './lib/types';
  import ThemePicker from './ThemePicker.svelte';
  import HelpTip from './HelpTip.svelte';

  type Appearance = UiSettings['appearance'];
  type Contrast = NonNullable<UiSettings['contrast']>;
  export let appearance: Appearance = 'dark';
  export let colourBlind = false;
  export let contrast: Contrast = 'system';
  export let checkAtLaunch = true;
  export let anonymousCount = true;
  export let crashReports = true;
  export let menuBar = true;
  export let sound = false;
  export let storeBuild = false;
  export let updatesConfigured = true;
  export let saving = false;
  export let error = '';
  let step: 1 | 2 = 1;
  let heading: HTMLHeadingElement;
  let privacyLinkError: unknown = null;
  const os = /Mac/.test(navigator.platform)
    ? 'macos'
    : /Win/.test(navigator.platform)
      ? 'windows'
      : 'linux';
  const trayName: 'menu bar' | 'system tray' | null = os === 'macos' ? 'menu bar' : 'system tray';
  const menu: 'LocalSR' | 'Help' = os === 'macos' ? 'LocalSR' : 'Help';
  const privacy = privacyCopy(menu);
  $: showUpdateOptions = !storeBuild && updatesConfigured;

  async function openPrivacyLink(): Promise<void> {
    privacyLinkError = null;
    try {
      await api.openPrivacyPage();
    } catch (caught) {
      privacyLinkError = caught;
    }
  }
  const trayTip =
    os === 'macos'
      ? 'An icon in the menu bar shows what is running and how many files wait, with Pause and Resume.'
      : os === 'windows'
        ? 'An icon in the system tray shows what is running and how many files wait, with Pause and Resume. Windows may keep it behind the ^ arrow next to the clock.'
        : 'An icon in the system tray shows what is running and how many files wait, with Pause and Resume. Some desktops, such as GNOME without an extension, do not show tray icons.';
  const dispatch = createEventDispatcher<{
    preview: { appearance: Appearance; colourBlind: boolean; contrast: Contrast };
    finish: {
      appearance: Appearance;
      colourBlind: boolean;
      contrast: Contrast;
      checkAtLaunch: boolean;
      anonymousCount: boolean;
      crashReports: boolean;
      menuBar: boolean | null;
      sound: boolean;
    };
  }>();
  function preview(): void {
    dispatch('preview', { appearance, colourBlind, contrast });
  }
  async function go(next: 1 | 2): Promise<void> {
    step = next;
    await tick();
    heading.focus();
  }
  function finish(): void {
    dispatch('finish', {
      appearance,
      colourBlind,
      contrast,
      checkAtLaunch,
      anonymousCount,
      crashReports,
      menuBar: trayName === null ? null : menuBar,
      sound,
    });
  }
</script>

<div class="modal-backdrop" role="presentation">
  <div
    class="modal setup-modal"
    role="dialog"
    aria-modal="true"
    aria-labelledby="setup-title"
    tabindex="-1"
    use:modal
  >
    <div class="setup-head">
      <h2 id="setup-title">Welcome to LocalSR</h2>
      <span class="setup-step" aria-label="Step {step} of 2">{step} of 2</span>
    </div>
    {#if step === 1}
      <h3 bind:this={heading} tabindex="-1">Privacy</h3>
      <p class="setup-intro">
        Your photos and videos stay on this computer. Nothing is sent until you finish setup.
      </p>
      <section class="setup-section">
        {#if showUpdateOptions}
          <div class="setting-row">
            <div class="setting-copy">
              <span class="label-with-tip"
                ><label class="setting-label" for="setup-check-updates"
                  >Check for updates when LocalSR starts</label
                ><HelpTip
                  label="Check for updates when LocalSR starts"
                  text={privacy.updateCheck.full}
                /></span
              >
            </div>
            <input
              id="setup-check-updates"
              class="switch"
              type="checkbox"
              role="switch"
              bind:checked={checkAtLaunch}
            />
          </div>
          <div class="setting-row">
            <div class="setting-copy">
              <span class="label-with-tip"
                ><label class="setting-label" for="setup-anonymous-count"
                  >Send an anonymous count with each update check</label
                ><HelpTip
                  label="Send an anonymous count with each update check"
                  text={privacy.anonymousCount.full}
                /></span
              >
            </div>
            <input
              id="setup-anonymous-count"
              class="switch"
              type="checkbox"
              role="switch"
              bind:checked={anonymousCount}
            />
          </div>
        {/if}
        <div class="setting-row">
          <div class="setting-copy">
            <span class="label-with-tip"
              ><label class="setting-label" for="setup-crash-reports">Offer to report crashes</label
              ><HelpTip label="Offer to report crashes" text={privacy.crashReports.full} /></span
            >
          </div>
          <input
            id="setup-crash-reports"
            class="switch"
            type="checkbox"
            role="switch"
            bind:checked={crashReports}
          />
        </div>
      </section>
      <div class="setup-footer">
        <div class="setup-note-stack">
          <p class="setup-note">
            You can change all of this later in Settings → {storeBuild
              ? 'Privacy'
              : 'Privacy & updates'}.
            <button type="button" class="link-button" on:click={() => void openPrivacyLink()}
              >What LocalSR sends, and why</button
            >
          </p>
          {#if privacyLinkError}
            <OpenerFeedback error={privacyLinkError} kind="link" />
          {/if}
        </div>
        <div class="setup-buttons">
          <button type="button" class="button primary" on:click={() => go(2)}>Continue</button>
        </div>
      </div>
    {:else}
      <h3 bind:this={heading} tabindex="-1">Look and feel</h3>
      <span id="setup-theme-label" class="visually-hidden">Theme</span>
      <ThemePicker
        {appearance}
        {colourBlind}
        labelledBy="setup-theme-label"
        on:choose={(event) => {
          appearance = event.detail;
          preview();
        }}
      />
      <div class="setting-row setup-appearance-toggle">
        <label class="setting-label" for="setup-colour-blind">Colour-blind friendly colours</label
        ><input
          id="setup-colour-blind"
          class="switch"
          type="checkbox"
          role="switch"
          bind:checked={colourBlind}
          on:change={preview}
        />
      </div>
      <div class="setting-row">
        <div class="setting-copy">
          <span class="label-with-tip"
            ><label class="setting-label" for="setup-contrast">High contrast</label><HelpTip
              label="High contrast"
              text="Stronger text, borders, and focus outlines. Turns on automatically when your computer asks for more contrast."
            /></span
          >
        </div>
        <input
          id="setup-contrast"
          class="switch"
          type="checkbox"
          role="switch"
          checked={contrast === 'high'}
          on:change={(event) => {
            contrast = event.currentTarget.checked ? 'high' : 'system';
            preview();
          }}
        />
      </div>
      <section class="setup-section">
        {#if trayName !== null}<div class="setting-row">
            <div class="setting-copy">
              <span class="label-with-tip"
                ><label class="setting-label" for="setup-menu-bar"
                  >Show LocalSR in the {trayName}</label
                ><HelpTip label={`Show LocalSR in the ${trayName}`} text={trayTip} /></span
              >
            </div>
            <input
              id="setup-menu-bar"
              class="switch"
              type="checkbox"
              role="switch"
              bind:checked={menuBar}
            />
          </div>{/if}
        <div class="setting-row">
          <div class="setting-copy">
            <span class="label-with-tip"
              ><label class="setting-label" for="setup-sound"
                >Play a sound when a file finishes</label
              ><HelpTip
                label="Play a sound when a file finishes"
                text="Plays your system notification sound when a file finishes or fails. Muted system notifications silence it too."
              /></span
            >
          </div>
          <input
            id="setup-sound"
            class="switch"
            type="checkbox"
            role="switch"
            bind:checked={sound}
          />
        </div>
      </section>
      {#if error}<div class="setup-error"><InlineMessage raw={error} /></div>{/if}
      <div class="setup-footer">
        <p class="setup-note">You can change all of this later in Settings.</p>
        <div class="setup-buttons">
          <button type="button" class="button" disabled={saving} on:click={() => go(1)}>Back</button
          ><button type="button" class="button primary" disabled={saving} on:click={finish}
            >{saving ? 'Saving…' : 'Done'}</button
          >
        </div>
      </div>
    {/if}
  </div>
</div>

<style>
  .setup-modal {
    width: min(600px, calc(100vw - 40px));
    padding: 20px 22px;
  }
  .setup-head {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
  }
  .setup-step,
  .setup-note {
    color: var(--secondary);
    font-size: calc(11.5px * var(--ui-scale));
  }
  h3 {
    margin: 0 0 10px;
    font-size: var(--text-md);
    font-weight: 600;
    color: var(--text);
    outline: none;
  }
  .setup-intro {
    margin: 0 0 14px;
  }
  .setup-section {
    padding-top: var(--space-5);
    border-top: 1px solid var(--border);
  }
  .setup-appearance-toggle {
    align-items: center;
    margin-top: 10px;
  }
  .setup-footer {
    display: flex;
    align-items: center;
    gap: var(--space-5);
    margin-top: var(--space-6);
    border-top: 1px solid var(--border);
    padding-top: var(--space-5);
  }
  .setup-note-stack {
    display: grid;
    gap: var(--space-2);
    min-width: 0;
  }
  .setup-note {
    margin: 0;
  }
  .setup-buttons {
    display: flex;
    margin-left: auto;
    gap: var(--space-4);
  }
  .setup-error {
    margin: 10px 0 0;
  }
</style>

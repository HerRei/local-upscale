<script lang="ts">
  import BrandMark from './BrandMark.svelte';
  import OpenerFeedback from './OpenerFeedback.svelte';
  import { isIntelMacEdition, isWindowsArmLabsEdition } from './lib/buildEdition';
  import { cleanDeviceName } from './lib/hardwareRoutes';
  import { t } from './lib/i18n';
  import type { AppSnapshot, CapabilityInfo } from './lib/types';

  const ARM_LABS_SEEN_KEY = 'localsr.arm-labs-notice.seen';
  const ARM_EMULATED_DISMISSED_KEY = 'localsr.arm-emulated-dismissed-version';
  const INTEL_MAC_LABS_SEEN_KEY = 'localsr.intel-mac-labs-notice.seen';
  const ROSETTA_SEEN_KEY = 'localsr.rosetta-notice.seen';
  // Flip to true once windows-arm64-qnn leaves withheld_targets in ci/tauri-targets.json.
  const ARM_BUILD_PUBLISHED: boolean = false;

  export let build: AppSnapshot['build'] = undefined;
  export let capabilities: CapabilityInfo;
  export let appVersion = '';
  export let onOpenHardware: () => void;
  export let onOpenDownloadPage: () => Promise<void> | void;
  export let onOpenIntelMacHelp: () => Promise<void> | void = () => undefined;

  function readStorage(key: string): string | null {
    try {
      return window.localStorage.getItem(key);
    } catch {
      return null;
    }
  }

  function writeStorage(key: string, value: string): void {
    try {
      window.localStorage.setItem(key, value);
    } catch {
      // Restricted storage: the notice returns next launch.
    }
  }

  let labsDismissed = readStorage(ARM_LABS_SEEN_KEY) === '1';
  let emulatedDismissedVersion = readStorage(ARM_EMULATED_DISMISSED_KEY) ?? '';
  let intelMacLabsDismissed = readStorage(INTEL_MAC_LABS_SEEN_KEY) === '1';
  let rosettaDismissed = readStorage(ROSETTA_SEEN_KEY) === '1';
  let linkError: unknown = null;

  $: isIntelMac = isIntelMacEdition(build);
  $: isRosetta = Boolean(isIntelMac && build?.emulated);
  $: isIntelMacLabs = Boolean(isIntelMac && build?.labs && !build?.emulated);
  $: isArmLabs = isWindowsArmLabsEdition(build);
  $: isEmulated = Boolean(ARM_BUILD_PUBLISHED && build?.emulated && !isArmLabs && !isIntelMac);
  $: showRosetta = isRosetta && !rosettaDismissed;
  $: showIntelMacLabs = isIntelMacLabs && !intelMacLabsDismissed;
  $: showLabs = isArmLabs && !labsDismissed;
  $: showEmulated = isEmulated && !(appVersion && emulatedDismissedVersion === appVersion);

  $: chosenDevice = (() => {
    const chosenId = capabilities.device_choice?.device_id;
    const matched = chosenId
      ? capabilities.devices.find((device) => device.id === chosenId)
      : undefined;
    if (matched) return cleanDeviceName(matched.name) || 'CPU';
    return 'CPU';
  })();

  function dismissLabs(): void {
    labsDismissed = true;
    writeStorage(ARM_LABS_SEEN_KEY, '1');
  }

  function dismissEmulated(): void {
    emulatedDismissedVersion = appVersion || 'dismissed';
    writeStorage(ARM_EMULATED_DISMISSED_KEY, emulatedDismissedVersion);
  }

  function dismissIntelMacLabs(): void {
    intelMacLabsDismissed = true;
    writeStorage(INTEL_MAC_LABS_SEEN_KEY, '1');
  }

  function dismissRosetta(): void {
    rosettaDismissed = true;
    writeStorage(ROSETTA_SEEN_KEY, '1');
  }

  async function openDownload(): Promise<void> {
    linkError = null;
    try {
      await onOpenDownloadPage();
    } catch (caught) {
      linkError = caught;
    }
  }

  async function openIntelHelp(): Promise<void> {
    linkError = null;
    try {
      await onOpenIntelMacHelp();
    } catch (caught) {
      linkError = caught;
    }
  }
</script>

{#if showRosetta}
  <div class="arm-notice" role="status" aria-live="polite" data-tauri-drag-region>
    <div class="glyph" aria-hidden="true">
      <svg viewBox="0 0 24 24">
        <path d="M12 4v11m-4.5-4.5L12 15l4.5-4.5" />
        <path d="M5 19h14" />
      </svg>
    </div>
    <div class="text">
      <span>{$t('intelMacNotice.rosettaMessage')}</span>
      {#if linkError}
        <OpenerFeedback error={linkError} kind="link" />
      {/if}
    </div>
    <div class="buttons">
      <button class="button primary compact" type="button" on:click={() => void openDownload()}>
        {$t('common.openDownloadPage')}
      </button>
      <button class="button compact" type="button" on:click={dismissRosetta}>
        {$t('common.notNow')}
      </button>
    </div>
  </div>
{:else if showIntelMacLabs}
  <div class="arm-notice" role="status" aria-live="polite" data-tauri-drag-region>
    <div class="glyph" aria-hidden="true">
      <BrandMark size={18} />
    </div>
    <div class="text">
      <span>{$t('intelMacNotice.labsMessage')}</span>
      {#if linkError}
        <OpenerFeedback error={linkError} kind="link" />
      {/if}
    </div>
    <div class="buttons">
      <button class="button compact" type="button" on:click={() => void openIntelHelp()}>
        {$t('intelMacNotice.whatsMissingButton')}
      </button>
      <button class="button primary compact" type="button" on:click={dismissIntelMacLabs}>
        {$t('common.ok')}
      </button>
    </div>
  </div>
{:else if showLabs}
  <div class="arm-notice" role="status" aria-live="polite" data-tauri-drag-region>
    <div class="glyph" aria-hidden="true">
      <BrandMark size={18} />
    </div>
    <div class="text">
      <span>{$t('armNotice.labsMessage', { device: chosenDevice })}</span>
    </div>
    <div class="buttons">
      <button class="button compact" type="button" on:click={onOpenHardware}>
        {$t('armNotice.hardwareButton')}
      </button>
      <button class="button primary compact" type="button" on:click={dismissLabs}>
        {$t('common.ok')}
      </button>
    </div>
  </div>
{:else if showEmulated}
  <div class="arm-notice" role="status" aria-live="polite" data-tauri-drag-region>
    <div class="glyph" aria-hidden="true">
      <svg viewBox="0 0 24 24">
        <path d="M12 4v11m-4.5-4.5L12 15l4.5-4.5" />
        <path d="M5 19h14" />
      </svg>
    </div>
    <div class="text">
      <span>{$t('armNotice.emulatedMessage')}</span>
      {#if linkError}
        <OpenerFeedback error={linkError} kind="link" />
      {/if}
    </div>
    <div class="buttons">
      <button class="button primary compact" type="button" on:click={() => void openDownload()}>
        {$t('common.openDownloadPage')}
      </button>
      <button class="button compact" type="button" on:click={dismissEmulated}>
        {$t('common.notNow')}
      </button>
    </div>
  </div>
{/if}

<style>
  .arm-notice {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--space-5);
    padding: var(--space-5) var(--space-6);
    border-bottom: 1px solid var(--border);
    background: var(--panel);
  }
  :global([data-layout='wide'] .app-shell.mac) .arm-notice {
    padding-left: calc(var(--space-7) + var(--space-7) + var(--space-7) + var(--space-5));
  }
  .glyph {
    display: grid;
    place-items: center;
    width: 34px;
    height: 34px;
    border-radius: var(--radius);
    background: var(--accent);
    color: var(--on-accent);
  }
  .glyph svg {
    width: 18px;
    height: 18px;
    fill: none;
    stroke: var(--on-accent);
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .text {
    display: grid;
    gap: var(--space-2);
    min-width: 0;
  }
  .text > span {
    color: var(--text);
    font-size: var(--text-md);
  }
  .buttons {
    display: flex;
    gap: var(--space-3);
    flex-wrap: wrap;
  }
  .buttons :global(.button) {
    min-height: 0;
    padding: var(--space-3) var(--space-5);
    font-weight: var(--weight-regular);
  }
  .buttons :global(.button.primary) {
    border-color: var(--accent);
    box-shadow: none;
    font-weight: var(--weight-semibold);
  }
  .buttons :global(.button.primary:disabled) {
    background: var(--accent);
    color: var(--on-accent);
  }
  @media (max-width: 899px) {
    .arm-notice {
      grid-template-columns: auto minmax(0, 1fr);
    }
    .buttons {
      grid-column: 1 / -1;
      justify-content: flex-end;
    }
  }
</style>

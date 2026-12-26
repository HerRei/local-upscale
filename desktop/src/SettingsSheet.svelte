<script lang="ts">
  import Progress from './Progress.svelte';
  import { onDestroy, onMount, tick } from 'svelte';
  import BenchmarkPanel from './BenchmarkPanel.svelte';
  import type { BenchmarkDownloadView } from './lib/benchmarkDownload';
  import FileName from './FileName.svelte';
  import HelpTip from './HelpTip.svelte';
  import ThemePicker from './ThemePicker.svelte';
  import {
    activeLocale,
    formatNumber,
    isMachineTranslatedLocale,
    isPseudoLocaleEnabled,
    localeOptionLabel,
    selectableLocales,
    setLocalePreference,
    t,
    type LocalePreference,
  } from './lib/i18n';
  import {
    VIEWER_BACKGROUNDS,
    backgroundLabel,
    type ViewerBackground,
  } from './lib/viewerBackground';
  import { ACCENT_SWATCHES, DEFAULT_ACCENT_HEX, normalizeAccentHex, onAccent } from './lib/accent';
  import * as api from './lib/api';
  import { isIntelMacEdition, isWindowsArmLabsEdition } from './lib/buildEdition';
  import { engineDisplayName } from './lib/engines';
  import { detectedFfmpeg, systemCodecs } from './lib/ffmpeg';
  import { formatBytes } from './lib/format';
  import {
    automaticHardwareDevice,
    autoSkippedCrashedNote,
    cpuFasterNote,
    gpuFallbackNote,
    groupedHardware,
    hardwareHelpText,
    npuNote,
    optionLabel,
    skippedCrashedDevice,
  } from './lib/hardwareRoutes';
  import { tabFromKey } from './lib/keyboard';
  import Dialog from './Dialog.svelte';
  import InlineMessage from './InlineMessage.svelte';
  import { formatActionErrorLine, type ActionError } from './lib/actionError';
  import { plainError } from './lib/plainError';
  import { hardwareChoices, hardwarePreferencePatch, selectedHardware } from './lib/neuralEngine';
  import { detectPlatform, fileManagerName, systemPlatform } from './lib/platform';
  import { editGpuDevice } from './lib/editing';
  import { trashName } from './lib/outputFormats';
  import { privacyCopy } from './lib/privacyCopy';
  import type {
    AppSnapshot,
    CapabilityInfo,
    EngineManagerSnapshot,
    ModelMoveProgress,
    PortableInfo,
    SettingsSection,
    UiSettings,
    WorkerEnvelope,
    BenchmarkRender,
  } from './lib/types';
  import { refreshUpdateStatus, updateState } from './lib/updates';

  export let settings: UiSettings;
  export let capabilities: CapabilityInfo;
  export let snapshot: AppSnapshot | undefined = undefined;
  export let benchmarkRunning = false;
  export let benchmarkTile: WorkerEnvelope | undefined = undefined;
  export let benchmarkRenders: BenchmarkRender[] = [];
  export let benchmarkBusy = false;
  export let benchmarkBlockReason = '';
  export let benchmarkError = '';
  export let benchmarkDownloadView: BenchmarkDownloadView | undefined = undefined;
  export let onRunBenchmark: () => Promise<void> | void = () => undefined;
  export let onCancelBenchmark: () => Promise<void> | void = () => undefined;
  export let onExportBenchmark: () => Promise<void> | void = () => undefined;
  export let onFetchBenchmarkLeaderboard: () => Promise<api.LeaderboardFetchResponse> = () =>
    api.fetchBenchmarkLeaderboard();
  export let onSubmitBenchmarkLeaderboard: (
    body: string,
  ) => Promise<api.LeaderboardSubmitResponse> = (body) => api.submitBenchmarkLeaderboard(body);
  export let engines: EngineManagerSnapshot | undefined = undefined;
  export let updateStatus: api.UpdateStatus | undefined = undefined;
  export let section: SettingsSection = 'general';
  export let focusTarget: 'hardware' | 'ffmpeg' | null = null;
  export let settingsLocked = false;
  /** The engine lists the photo check (feature `diagnosis`): Labs offers Suggestions. */
  export let suggestionsAvailable = false;
  export let defaultModelDirectory = '';
  export let modelDirectoryMissing = false;
  export let movingModels = false;
  export let modelMoveProgress: ModelMoveProgress | null = null;
  export let cacheSize: number | null = null;
  export let cacheBusy = false;
  export let linuxMenuAvailable = false;
  export let linuxMenuOffer = false;
  export let linuxMenuInstalled = false;
  export let linuxMenuBusy = false;
  export let actionError: ActionError | null = null;
  export let onShowErrorDetails: ((error: ActionError) => void) | undefined = undefined;
  /** A portable copy's data folder (the snapshot's `portable`); null for an installed copy. */
  export let portable: PortableInfo | null = null;
  export let setPreference: (
    name: api.PreferenceName,
    value:
      | boolean
      | UiSettings['appearance']
      | UiSettings['interface_scale']
      | NonNullable<UiSettings['contrast']>
      | NonNullable<UiSettings['viewer_background']>
      | NonNullable<UiSettings['preview_patch']>
      | NonNullable<UiSettings['preview_patch_size']>
      | NonNullable<UiSettings['accent']>
      | NonNullable<UiSettings['accent_custom']>
      | NonNullable<UiSettings['interface_font']>
      | NonNullable<UiSettings['stopped_job_result']>
      | NonNullable<UiSettings['folder_frames']>
      | NonNullable<UiSettings['language']>,
  ) => void | Promise<boolean>;
  export let updateSettings: (patch: Partial<UiSettings>) => void;

  // A switch the user just flipped. When its setting is not saved, it goes back, so it never
  // shows a value the settings file does not hold (GUI campaign D-06).
  let lastSwitch: HTMLInputElement | null = null;
  function noteSwitch(event: Event): void {
    const target = event.target;
    lastSwitch = target instanceof HTMLInputElement && target.type === 'checkbox' ? target : null;
  }
  async function savePreference(...args: Parameters<typeof setPreference>): Promise<void> {
    const flipped = lastSwitch;
    lastSwitch = null;
    const saved = await setPreference(...args);
    if (saved === false && flipped && flipped.checked === args[1])
      flipped.checked = !flipped.checked;
  }
  export let chooseModelFolder: () => Promise<void> = async () => undefined;
  export let resetModelFolder: () => Promise<void> = async () => undefined;
  export let clearCache: () => Promise<void> = async () => undefined;
  export let loadCacheSize: () => void = () => undefined;
  /** Reads the data folder's free space again; called when Storage opens, as the cache size. */
  export let loadDataFolder: () => void = () => undefined;
  export let revealDataFolder: () => Promise<void> = async () => undefined;
  export let refreshCapabilities: () => Promise<boolean> = async () => true;
  export let onRetrySkippedDevice: (
    deviceId: string,
    family?: string,
  ) => Promise<void> | void = () => undefined;
  export let onOpenEngineManager: () => void = () => undefined;
  export let onOpenIntegrations: () => void = () => undefined;
  export let onOpenUpdates: () => void = () => undefined;
  export let onInstallLinuxMenu: () => Promise<void> = async () => undefined;
  export let onUninstallLinuxMenu: () => Promise<void> = async () => undefined;
  export let onClose: () => void;

  const isMac = typeof navigator !== 'undefined' && /Mac/.test(navigator.platform);
  const platform = detectPlatform();
  $: fileManager = fileManagerName(systemPlatform(), $t);
  $: trashWord = trashName(systemPlatform(), $t);
  $: revealLabel = $t('settings.storage.dataFolder.revealAria', { fileManager });
  $: privacy = privacyCopy(isMac ? 'LocalSR' : 'Help', $t);
  $: labsBuildTitle = $t('common.labsBuildTitle');
  const pseudoAvailable = isPseudoLocaleEnabled();
  const languageOptions = selectableLocales({ includeIncomplete: pseudoAvailable });
  $: activeLanguageMachineTranslated = isMachineTranslatedLocale($activeLocale);
  $: languageValue =
    $activeLocale === 'pseudo' && pseudoAvailable
      ? 'pseudo'
      : settings.language &&
          (settings.language === 'system' ||
            languageOptions.some((option) => option.id === settings.language))
        ? settings.language
        : 'system';

  function onLanguageChange(event: Event): void {
    const value = (event.currentTarget as HTMLSelectElement).value as LocalePreference;
    if (value === 'pseudo') {
      setLocalePreference('pseudo');
      return;
    }
    setLocalePreference(value);
    savePreference('language', value);
  }

  $: armLabsBuild = isWindowsArmLabsEdition(snapshot?.build);
  $: intelMacBuild = isIntelMacEdition(snapshot?.build);
  $: versionEditionSuffix = intelMacBuild
    ? $t('settings.privacy.version.intelMac')
    : armLabsBuild
      ? $t('settings.privacy.version.windowsArm')
      : '';
  $: versionLabsPill = Boolean(snapshot?.build?.labs && (intelMacBuild || armLabsBuild));
  $: versionLabsTitle = intelMacBuild ? $t('common.intelMacLabsTitle') : labsBuildTitle;
  $: appVersion = snapshot?.about?.version || snapshot?.app_version || '';
  $: accentMode = (
    settings.accent === 'localsr' || settings.accent === 'custom' ? settings.accent : 'system'
  ) as NonNullable<UiSettings['accent']>;
  $: accentCustomHex = normalizeAccentHex(settings.accent_custom) ?? DEFAULT_ACCENT_HEX;
  let lastCustomAccentSent: string | null = null;
  $: {
    const currentCustom = normalizeAccentHex(settings.accent_custom);
    if (currentCustom && currentCustom !== lastCustomAccentSent) {
      lastCustomAccentSent = currentCustom;
    }
  }

  function pickCustomAccent(raw: string): void {
    const hex = normalizeAccentHex(raw);
    if (!hex) return;
    if (settings.accent !== 'custom') {
      savePreference('accent', 'custom');
    }
    if (hex !== lastCustomAccentSent) {
      lastCustomAccentSent = hex;
      savePreference('accent_custom', hex);
    }
  }

  let panelEl: HTMLElement | undefined;
  let tabButtons: HTMLButtonElement[] = [];
  let refreshing = false;
  let refreshed = false;
  let refreshedTimer: ReturnType<typeof setTimeout> | undefined;
  let ffmpegNote = '';
  let wasCacheBusy = false;
  let cacheLoadedForVisit = false;
  let devicePickedManually = false;

  $: activeUpdateStatus = updateStatus ?? $updateState;
  $: storeBuild = Boolean(activeUpdateStatus.managed_by_store);
  // A switch left on by another engine stays reachable, so it can be turned off. Once the page is
  // open the section stays, also after the switch went off.
  let labsKept = false;
  let suggestionsKept = false;
  $: if (section === 'labs' && (suggestionsAvailable || settings.suggestions))
    suggestionsKept = true;
  $: hardwareEncodeShown = Boolean(
    snapshot?.engine?.features.includes('hardware_video_encode_labs') ||
    settings.hardware_video_encode,
  );
  $: hardwareDecodeShown = Boolean(
    snapshot?.engine?.features.includes('hardware_video_decode_labs') ||
    settings.hardware_video_decode,
  );
  $: hardwareVideoShown = hardwareEncodeShown || hardwareDecodeShown;
  // The host lists the marker wherever the engine runs Recover (SeedVR2-3B Q4 on photos).
  $: photoRecoverShown = Boolean(
    snapshot?.engine?.features.includes('image_seedvr2_recover_labs') || settings.photo_recover,
  );
  // The host lists the marker wherever the engine runs Kandinsky ImageSR 2.0 Flash.
  $: photoFlashShown = Boolean(
    snapshot?.engine?.features.includes('image_kandinsky_sr_flash_labs') || settings.photo_flash,
  );
  // The host lists the marker wherever the engine runs Live ×2 (Apple silicon with Core ML).
  $: liveVideoShown = Boolean(
    snapshot?.engine?.features.includes('video_live_ane_labs') || settings.live_video,
  );
  $: expandShown = Boolean(snapshot?.engine?.features.includes('edit_expand') || settings.expand);
  // Recover and Expand run on an Apple, NVIDIA or AMD GPU only: without one their switch says
  // so (GUI R2 C2-12). The hardware sentence names what this platform has.
  $: labsGpuHere = (capabilities?.devices ?? []).some(editGpuDevice);
  $: photoRecoverNeeds = isMac
    ? $t('settings.labs.photoRecover.needsMac')
    : $t('settings.labs.photoRecover.needsGpu');
  $: if (
    section === 'labs' &&
    (suggestionsAvailable ||
      settings.suggestions ||
      hardwareVideoShown ||
      photoRecoverShown ||
      photoFlashShown ||
      liveVideoShown ||
      expandShown)
  )
    labsKept = true;
  $: labsShown =
    suggestionsAvailable ||
    Boolean(settings.suggestions) ||
    hardwareVideoShown ||
    photoRecoverShown ||
    photoFlashShown ||
    liveVideoShown ||
    expandShown ||
    labsKept;
  $: sections = [
    { id: 'general' as const, label: $t('settings.section.general') },
    { id: 'appearance' as const, label: $t('settings.section.appearance') },
    { id: 'accessibility' as const, label: $t('settings.section.accessibility') },
    { id: 'performance' as const, label: $t('settings.section.performance') },
    { id: 'benchmark' as const, label: $t('settings.section.benchmark') },
    { id: 'storage' as const, label: $t('settings.section.storage') },
    {
      id: 'privacy' as const,
      label: storeBuild ? $t('settings.section.privacy') : $t('settings.section.privacyAndUpdates'),
    },
    ...(labsShown ? [{ id: 'labs' as const, label: $t('settings.section.labs') }] : []),
  ];

  $: automaticDevice = automaticHardwareDevice(capabilities);
  $: hardwareGroups = groupedHardware(
    hardwareChoices(capabilities),
    automaticDevice ? $t('settings.performance.hardware.automatic') : undefined,
  );
  $: hardwareValue =
    automaticDevice && settings.automatic_device
      ? 'auto'
      : selectedHardware(settings, capabilities);
  $: onnxGpu =
    settings.device_id.startsWith('directml:') || settings.device_id.startsWith('openvino:');
  $: npuSelected = capabilities.devices.some(
    (device) => device.id === settings.device_id && device.type === 'npu',
  );
  $: hardwareHelpTip = hardwareHelpText(capabilities, platform, snapshot?.build, $t);
  $: npuNoteText = npuNote(capabilities, $t);
  $: gpuFallbackText = gpuFallbackNote(capabilities, $t);
  $: cpuFaster = devicePickedManually
    ? ''
    : cpuFasterNote(
        capabilities,
        hardwareValue === 'auto' ? settings.device_id : hardwareValue,
        $t,
      );
  $: skippedCrashed = devicePickedManually
    ? null
    : skippedCrashedDevice(capabilities, Boolean(settings.automatic_device));
  $: skippedCrashedText = skippedCrashed
    ? autoSkippedCrashedNote(capabilities, Boolean(settings.automatic_device), $t)
    : '';
  let retryingSkipped = false;
  async function retrySkippedDevice(): Promise<void> {
    if (!skippedCrashed || retryingSkipped) return;
    retryingSkipped = true;
    try {
      await onRetrySkippedDevice(skippedCrashed.deviceId, skippedCrashed.family);
    } finally {
      retryingSkipped = false;
    }
  }
  $: system = systemCodecs(capabilities);
  $: foundFfmpeg = detectedFfmpeg(capabilities);
  $: notifyOn = settings.notify_on_finish ?? true;
  $: menuBarOn = settings.show_in_menu_bar ?? true;
  $: showLinuxMenuRow = linuxMenuAvailable || linuxMenuOffer || linuxMenuInstalled;

  $: if (section === 'storage' && !cacheLoadedForVisit) {
    cacheLoadedForVisit = true;
    loadCacheSize();
    if (portable) loadDataFolder();
  } else if (section !== 'storage') {
    cacheLoadedForVisit = false;
  }

  $: if (cacheBusy) {
    wasCacheBusy = true;
  } else if (wasCacheBusy && section === 'storage') {
    wasCacheBusy = false;
    loadCacheSize();
  }

  let nvidiaStatus: api.NvidiaPackStatus | null = null;
  let nvidiaStatusRequested = false;
  let nvidiaPrevious = false;
  let nvidiaConsent = false;
  let nvidiaBusy = false;
  let nvidiaError = false;
  // The download runs with the engine still working; only the final swap stops it.
  let nvidiaProgress: api.NvidiaPackProgress | null = null;
  let nvidiaCancelling = false;
  $: nvidiaAvailable = capabilities.devices.some(
    (device) => device.type === 'cuda' && device.supports_fp16,
  );
  $: if (
    section === 'performance' &&
    !nvidiaBusy &&
    (!nvidiaStatusRequested || nvidiaPrevious !== nvidiaAvailable)
  ) {
    nvidiaPrevious = nvidiaAvailable;
    nvidiaStatusRequested = true;
    void loadNvidiaStatus();
  } else if (section !== 'performance') {
    nvidiaStatusRequested = false;
    nvidiaConsent = false;
  }

  async function loadNvidiaStatus(): Promise<void> {
    try {
      nvidiaStatus = await api.nvidiaPackStatus();
    } catch {
      nvidiaStatus = null;
    }
  }

  async function changeNvidiaPack(action: 'install' | 'remove'): Promise<void> {
    if (nvidiaBusy || settingsLocked || !nvidiaStatus || (action === 'install' && !nvidiaConsent))
      return;
    nvidiaBusy = true;
    nvidiaError = false;
    nvidiaProgress = null;
    nvidiaCancelling = false;
    let unlisten: (() => void) | null = null;
    try {
      if (action === 'install') {
        unlisten = await api
          .listenForNvidiaPackProgress((progress) => {
            nvidiaProgress = progress;
          })
          .catch(() => null);
      }
      await api.changeNvidiaPack(action, action === 'install' ? nvidiaStatus.consent : undefined);
    } catch {
      nvidiaError = !nvidiaCancelling;
    } finally {
      unlisten?.();
      nvidiaConsent = false;
      await loadNvidiaStatus();
      nvidiaBusy = false;
      nvidiaProgress = null;
      nvidiaCancelling = false;
    }
  }

  async function cancelNvidiaInstall(): Promise<void> {
    if (!nvidiaBusy || nvidiaCancelling) return;
    nvidiaCancelling = true;
    try {
      await api.cancelNvidiaPackInstall();
    } catch {
      nvidiaCancelling = false;
    }
  }

  onMount(() => {
    if (!updateStatus) {
      void refreshUpdateStatus().catch(() => undefined);
    }
  });

  onDestroy(() => clearTimeout(refreshedTimer));

  function lockDescribed(descId: string): string {
    return settingsLocked ? `${descId} settings-lock-note` : descId;
  }

  function requestClose(): void {
    if (!movingModels) onClose();
  }

  async function selectSection(next: SettingsSection): Promise<void> {
    if (section === next) return;
    section = next;
    await tick();
    if (panelEl) panelEl.scrollTop = 0;
  }

  async function onTabKeydown(event: KeyboardEvent, index: number): Promise<void> {
    const nextIndex = tabFromKey(event.key, index, sections.length, 'vertical');
    if (nextIndex === null) return;
    event.preventDefault();
    tabButtons[nextIndex]?.focus({ focusVisible: true } as FocusOptions);
    await selectSection(sections[nextIndex].id);
  }

  async function refresh(): Promise<void> {
    if (refreshing) return;
    refreshing = true;
    try {
      if (!(await refreshCapabilities())) return;
      refreshed = true;
      clearTimeout(refreshedTimer);
      refreshedTimer = setTimeout(() => (refreshed = false), 1500);
    } finally {
      refreshing = false;
    }
  }

  async function findFFmpeg(): Promise<void> {
    try {
      const found = await api.detectExternalFFmpeg();
      if (found.length) {
        updateSettings({ external_ffmpeg_path: found[0] });
        ffmpegNote =
          found.length > 1
            ? $t('settings.storage.ffmpeg.alsoFound', { paths: found.slice(1).join(', ') })
            : '';
      } else {
        ffmpegNote = $t('settings.storage.ffmpeg.noneFound');
      }
    } catch (error) {
      ffmpegNote = plainError(error).message;
    }
  }

  async function pickFFmpeg(): Promise<void> {
    try {
      const path = await api.chooseExternalFFmpeg(settings.external_ffmpeg_path ?? '');
      if (path) {
        updateSettings({ external_ffmpeg_path: path });
        ffmpegNote = '';
      }
    } catch (error) {
      ffmpegNote = plainError(error).message;
    }
  }
</script>

<Dialog
  variant="sheet"
  backdropClass="settings-backdrop"
  dialogClass="settings-sheet"
  title={$t('settings.title')}
  titleId="settings-title"
  showCloseButton
  closeLabel={$t('settings.close')}
  closeOnScrim
  canClose={!movingModels}
  onClose={requestClose}
>
  <div class="settings-body" on:change|capture={noteSwitch}>
    <div
      class="rail settings-rail"
      role="tablist"
      aria-orientation="vertical"
      aria-label={$t('settings.sectionsAria')}
    >
      {#each sections as item, index}
        <button
          type="button"
          class="rail-item"
          class:active={section === item.id}
          id={`settings-tab-${item.id}`}
          role="tab"
          aria-selected={section === item.id}
          aria-controls={`settings-panel-${item.id}`}
          tabindex={section === item.id ? 0 : -1}
          data-autofocus={section === item.id && !focusTarget ? '' : undefined}
          bind:this={tabButtons[index]}
          on:click={() => void selectSection(item.id)}
          on:keydown={(event) => void onTabKeydown(event, index)}
        >
          {item.label}
        </button>
      {/each}
    </div>

    <div
      class="settings-panel"
      bind:this={panelEl}
      id={`settings-panel-${section}`}
      role="tabpanel"
      aria-labelledby={`settings-tab-${section}`}
    >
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
      {#if settingsLocked}
        <p class="settings-lock-note" id="settings-lock-note" role="status">
          {$t('settings.lockNote')}
        </p>
      {/if}

      {#if section === 'general'}
        <h3 class="settings-section-heading">{$t('settings.section.general')}</h3>
        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-language">
              {$t('settings.general.language.label')}
            </label>
            <p class="setting-desc" id="settings-language-desc">
              {$t('settings.general.language.desc')}
            </p>
            {#if activeLanguageMachineTranslated}
              <p class="setting-desc" id="settings-language-machine-note">
                {$t('settings.general.language.machineNote')}
              </p>
            {/if}
          </div>
          <div class="setting-control">
            <select
              id="settings-language"
              aria-describedby={activeLanguageMachineTranslated
                ? 'settings-language-desc settings-language-machine-note'
                : 'settings-language-desc'}
              value={languageValue}
              on:change={onLanguageChange}
            >
              <option value="system">{$t('settings.general.language.system')}</option>
              {#each languageOptions as option (option.id)}
                <option value={option.id}>{localeOptionLabel(option)}</option>
              {/each}
              {#if pseudoAvailable}
                <option value="pseudo">Pseudo [Þšëüðö]</option>
              {/if}
            </select>
          </div>
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-menu-bar">
              {isMac
                ? $t('settings.general.menuBar.labelMac')
                : $t('settings.general.menuBar.labelTray')}
            </label>
            <p class="setting-desc" id="settings-menu-bar-desc">
              {$t('settings.general.menuBar.desc')}
            </p>
          </div>
          <input
            id="settings-menu-bar"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-menu-bar-desc"
            checked={menuBarOn}
            on:change={(event) => savePreference('show_in_menu_bar', event.currentTarget.checked)}
          />
        </div>

        {#if isMac}
          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-menu-bar-mono">
                {$t('settings.general.menuBarMono.label')}
              </label>
              <p class="setting-desc" id="settings-menu-bar-mono-desc">
                {$t('settings.general.menuBarMono.desc')}
              </p>
            </div>
            <input
              id="settings-menu-bar-mono"
              class="switch"
              type="checkbox"
              role="switch"
              aria-describedby="settings-menu-bar-mono-desc"
              disabled={!menuBarOn}
              checked={settings.menu_bar_icon_monochrome ?? true}
              on:change={(event) =>
                savePreference('menu_bar_icon_monochrome', event.currentTarget.checked)}
            />
          </div>
        {/if}

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-notify-finish">
              {$t('settings.general.notifyFinish.label')}
            </label>
            <p class="setting-desc" id="settings-notify-finish-desc">
              {$t('settings.general.notifyFinish.desc')}
            </p>
          </div>
          <input
            id="settings-notify-finish"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-notify-finish-desc"
            checked={notifyOn}
            on:change={(event) => savePreference('notify_on_finish', event.currentTarget.checked)}
          />
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-completion-sound">
              {$t('settings.general.completionSound.label')}
            </label>
            <p class="setting-desc" id="settings-completion-sound-desc">
              {notifyOn
                ? $t('settings.general.completionSound.descOn')
                : $t('settings.general.completionSound.descOff')}
            </p>
          </div>
          <input
            id="settings-completion-sound"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-completion-sound-desc"
            disabled={!notifyOn}
            checked={settings.completion_sound ?? false}
            on:change={(event) => savePreference('completion_sound', event.currentTarget.checked)}
          />
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-auto-content">
              {$t('settings.general.autoDetectContent.label')}
            </label>
            <p class="setting-desc" id="settings-auto-content-desc">
              {$t('settings.general.autoDetectContent.desc')}
            </p>
          </div>
          <input
            id="settings-auto-content"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-auto-content-desc"
            checked={settings.auto_detect_content ?? true}
            on:change={(event) =>
              savePreference('auto_detect_content', event.currentTarget.checked)}
          />
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-preserve-metadata">
              {$t('settings.general.preserveMetadata.label')}
            </label>
            <p class="setting-desc" id="settings-preserve-metadata-desc">
              {$t('settings.general.preserveMetadata.desc')}
            </p>
          </div>
          <input
            id="settings-preserve-metadata"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby={lockDescribed('settings-preserve-metadata-desc')}
            disabled={settingsLocked}
            checked={settings.preserve_metadata}
            on:change={(event) =>
              updateSettings({ preserve_metadata: event.currentTarget.checked })}
          />
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-open-output-finish">
              {$t('settings.general.openOutputOnFinish.label', { fileManager })}
            </label>
            <p class="setting-desc" id="settings-open-output-finish-desc">
              {$t('settings.general.openOutputOnFinish.desc')}
            </p>
          </div>
          <input
            id="settings-open-output-finish"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-open-output-finish-desc"
            checked={settings.open_output_on_finish ?? false}
            on:change={(event) =>
              savePreference('open_output_on_finish', event.currentTarget.checked)}
          />
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-live-preview">
              {$t('settings.general.livePreview.label')}
            </label>
            <p class="setting-desc" id="settings-live-preview-desc">
              {$t('settings.general.livePreview.desc')}
            </p>
          </div>
          <input
            id="settings-live-preview"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby={lockDescribed('settings-live-preview-desc')}
            disabled={settingsLocked}
            checked={settings.enable_live_preview}
            on:change={(event) =>
              updateSettings({ enable_live_preview: event.currentTarget.checked })}
          />
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-preview-patch">
              {$t('settings.general.previewPatch.label')}
            </label>
            <p class="setting-desc" id="settings-preview-patch-desc">
              {$t('settings.general.previewPatch.desc')}
            </p>
          </div>
          <div class="setting-control">
            <!-- A stored `off` reads as When I click and `live` as Automatic: the window
                 writes them once at start, and until then it shows what they now mean. -->
            <select
              id="settings-preview-patch"
              aria-describedby="settings-preview-patch-desc"
              value={settings.preview_patch === 'manual' || settings.preview_patch === 'off'
                ? 'manual'
                : 'auto'}
              on:change={(event) =>
                savePreference(
                  'preview_patch',
                  event.currentTarget.value as NonNullable<UiSettings['preview_patch']>,
                )}
            >
              <option value="auto">{$t('settings.general.previewPatch.auto')}</option>
              <option value="manual">{$t('settings.general.previewPatch.manual')}</option>
            </select>
          </div>
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-preview-patch-size">
              {$t('settings.general.previewPatchSize.label')}
            </label>
            <p class="setting-desc" id="settings-preview-patch-size-desc">
              {$t('settings.general.previewPatchSize.desc')}
            </p>
          </div>
          <div class="setting-control">
            <select
              id="settings-preview-patch-size"
              aria-describedby="settings-preview-patch-size-desc"
              value={settings.preview_patch_size === 192 ||
              settings.preview_patch_size === 256 ||
              settings.preview_patch_size === 512 ||
              settings.preview_patch_size === 768
                ? settings.preview_patch_size
                : 384}
              on:change={(event) =>
                savePreference(
                  'preview_patch_size',
                  Number(event.currentTarget.value) as NonNullable<
                    UiSettings['preview_patch_size']
                  >,
                )}
            >
              {#each [192, 256, 384, 512, 768] as sizeOpt (sizeOpt)}
                <option value={sizeOpt}>
                  {$t('settings.general.previewPatchSize.px', {
                    size: formatNumber(sizeOpt, { useGrouping: false }),
                  })}
                </option>
              {/each}
            </select>
          </div>
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-stopped-job-result">
              {$t('settings.general.stoppedJob.label')}
            </label>
            <p class="setting-desc" id="settings-stopped-job-result-desc">
              {$t('settings.general.stoppedJob.desc')}
            </p>
          </div>
          <div class="setting-control">
            <select
              id="settings-stopped-job-result"
              aria-describedby="settings-stopped-job-result-desc"
              value={settings.stopped_job_result ?? 'ask'}
              on:change={(event) =>
                savePreference(
                  'stopped_job_result',
                  event.currentTarget.value as NonNullable<UiSettings['stopped_job_result']>,
                )}
            >
              <option value="ask">{$t('settings.general.stoppedJob.ask')}</option>
              <option value="keep">{$t('settings.general.stoppedJob.keep')}</option>
              <option value="discard">{$t('settings.general.stoppedJob.discard')}</option>
            </select>
          </div>
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-confirm-trash-output">
              {$t('settings.general.confirmTrashOutput.label', { trash: trashWord })}
            </label>
            <p class="setting-desc" id="settings-confirm-trash-output-desc">
              {$t('settings.general.confirmTrashOutput.desc')}
            </p>
          </div>
          <input
            id="settings-confirm-trash-output"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-confirm-trash-output-desc"
            checked={settings.confirm_trash_output ?? true}
            on:change={(event) =>
              savePreference('confirm_trash_output', event.currentTarget.checked)}
          />
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-folder-frames">
              {$t('settings.general.folderFrames.label')}
            </label>
            <p class="setting-desc" id="settings-folder-frames-desc">
              {$t('settings.general.folderFrames.desc')}
            </p>
          </div>
          <div class="setting-control">
            <select
              id="settings-folder-frames"
              aria-describedby="settings-folder-frames-desc"
              value={settings.folder_frames ?? 'ask'}
              on:change={(event) =>
                savePreference(
                  'folder_frames',
                  event.currentTarget.value as NonNullable<UiSettings['folder_frames']>,
                )}
            >
              <option value="ask">{$t('settings.general.folderFrames.ask')}</option>
              <option value="sequence">{$t('settings.general.folderFrames.sequence')}</option>
              <option value="photos">{$t('settings.general.folderFrames.photos')}</option>
            </select>
          </div>
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <span class="setting-label" id="settings-integrations-label">
              {$t('settings.general.integrations.label')}
            </span>
            <p class="setting-desc" id="settings-integrations-desc">
              {$t(
                portable
                  ? 'settings.general.integrations.descPortable'
                  : 'settings.general.integrations.desc',
              )}
            </p>
          </div>
          <button
            type="button"
            class="button"
            aria-describedby="settings-integrations-desc"
            on:click={onOpenIntegrations}
          >
            {$t('settings.general.integrations.manage')}
          </button>
        </div>

        {#if showLinuxMenuRow}
          <div class="setting-row">
            <div class="setting-copy">
              <span class="setting-label" id="settings-linux-menu-label">
                {$t('settings.general.linuxMenu.label')}
              </span>
              <p class="setting-desc" id="settings-linux-menu-desc">
                {$t('settings.general.linuxMenu.desc')}
              </p>
            </div>
            <button
              type="button"
              class="button"
              aria-describedby="settings-linux-menu-desc"
              disabled={linuxMenuBusy}
              on:click={() =>
                void (linuxMenuInstalled ? onUninstallLinuxMenu() : onInstallLinuxMenu())}
            >
              {linuxMenuInstalled
                ? $t('settings.general.linuxMenu.remove')
                : $t('settings.general.linuxMenu.add')}
            </button>
          </div>
        {/if}
      {:else if section === 'appearance'}
        <h3 class="settings-section-heading">{$t('settings.section.appearance')}</h3>
        <div class="setting-block settings-block">
          <span class="setting-label" id="settings-theme-heading">
            {$t('settings.appearance.theme.label')}
          </span>
          <p class="setting-desc" id="settings-theme-desc">
            {$t('settings.appearance.theme.desc')}
          </p>
          <ThemePicker
            appearance={settings.appearance}
            colourBlind={settings.colour_blind_palette}
            labelledBy="settings-theme-heading"
            on:choose={(event) => savePreference('appearance', event.detail)}
          />
        </div>

        {#if settings.appearance === 'christmas'}
          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-festive-snow">
                {$t('settings.appearance.festiveSnow.label')}
              </label>
              <p class="setting-desc" id="settings-festive-snow-desc">
                {$t('settings.appearance.festiveSnow.desc')}
              </p>
            </div>
            <input
              id="settings-festive-snow"
              class="switch"
              type="checkbox"
              role="switch"
              aria-describedby="settings-festive-snow-desc"
              checked={settings.festive_snow ?? true}
              on:change={(event) => savePreference('festive_snow', event.currentTarget.checked)}
            />
          </div>
        {/if}

        <div class="setting-block settings-block">
          <div class="setting-row">
            <div class="setting-copy">
              <span class="label-with-tip">
                <label class="setting-label" for="settings-accent">
                  {$t('settings.appearance.accent.label')}
                </label>
                <HelpTip
                  label={$t('settings.appearance.accent.label')}
                  text={$t('settings.appearance.accent.tip')}
                />
              </span>
              <p class="setting-desc" id="settings-accent-desc">
                {$t('settings.appearance.accent.desc')}
              </p>
            </div>
            <div class="setting-control">
              <select
                id="settings-accent"
                aria-describedby="settings-accent-desc"
                value={accentMode}
                on:change={(event) =>
                  savePreference(
                    'accent',
                    event.currentTarget.value as NonNullable<UiSettings['accent']>,
                  )}
              >
                <option value="system">{$t('settings.appearance.accent.system')}</option>
                <option value="localsr">{$t('settings.appearance.accent.localsr')}</option>
                <option value="custom">{$t('settings.appearance.accent.custom')}</option>
              </select>
            </div>
          </div>

          {#if accentMode === 'custom'}
            <div
              class="accent-custom-row"
              role="group"
              aria-label={$t('settings.appearance.accent.swatchesLabel')}
            >
              {#each ACCENT_SWATCHES as swatch}
                <button
                  type="button"
                  class="accent-swatch"
                  class:active={accentCustomHex === swatch.hex}
                  aria-label={$t(swatch.labelKey)}
                  aria-pressed={accentCustomHex === swatch.hex}
                  title={$t(swatch.labelKey)}
                  style={`--swatch-color: ${swatch.hex}; --swatch-check: ${onAccent(swatch.hex)}`}
                  on:click={() => pickCustomAccent(swatch.hex)}
                >
                  {#if accentCustomHex === swatch.hex}
                    <span class="accent-swatch-check" aria-hidden="true"></span>
                  {/if}
                </button>
              {/each}
              <label class="accent-picker-wrap">
                <input
                  id="settings-accent-custom"
                  class="accent-color-input"
                  type="color"
                  aria-label={$t('settings.appearance.accent.pick')}
                  value={accentCustomHex}
                  on:input={(event) => pickCustomAccent(event.currentTarget.value)}
                  on:change={(event) => pickCustomAccent(event.currentTarget.value)}
                />
                <span class="accent-hex">{accentCustomHex}</span>
              </label>
            </div>
          {/if}
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <span class="label-with-tip">
              <label class="setting-label" for="settings-viewer-background">
                {$t('settings.appearance.viewerBackground.label')}
              </label>
              <HelpTip
                label={$t('settings.appearance.viewerBackground.label')}
                text={$t('settings.appearance.viewerBackground.tip')}
              />
            </span>
          </div>
          <div class="setting-control">
            <select
              id="settings-viewer-background"
              value={settings.viewer_background ?? 'checker'}
              on:change={(event) =>
                savePreference('viewer_background', event.currentTarget.value as ViewerBackground)}
            >
              {#each VIEWER_BACKGROUNDS as option}
                <option value={option.id}>{backgroundLabel(option.id, $t)}</option>
              {/each}
            </select>
          </div>
        </div>
      {:else if section === 'accessibility'}
        <h3 class="settings-section-heading">{$t('settings.section.accessibility')}</h3>
        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-colour-blind">
              {$t('settings.appearance.colourBlind.label')}
            </label>
            <p class="setting-desc" id="settings-colour-blind-desc">
              {$t('settings.appearance.colourBlind.desc')}
            </p>
          </div>
          <input
            id="settings-colour-blind"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-colour-blind-desc"
            checked={settings.colour_blind_palette}
            on:change={(event) =>
              savePreference('colour_blind_palette', event.currentTarget.checked)}
          />
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-contrast">
              {$t('settings.appearance.contrast.label')}
            </label>
            <p class="setting-desc" id="settings-contrast-desc">
              {$t('settings.appearance.contrast.desc')}
            </p>
          </div>
          <input
            id="settings-contrast"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-contrast-desc"
            checked={settings.contrast === 'high'}
            on:change={(event) =>
              savePreference('contrast', event.currentTarget.checked ? 'high' : 'system')}
          />
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-interface-scale">
              {$t('settings.appearance.scale.label')}
            </label>
            <p class="setting-desc" id="settings-interface-scale-desc">
              {$t('settings.appearance.scale.desc')}
            </p>
          </div>
          <div class="setting-control">
            <select
              id="settings-interface-scale"
              aria-describedby="settings-interface-scale-desc"
              value={String(settings.interface_scale)}
              on:change={(event) =>
                savePreference(
                  'interface_scale',
                  Number(event.currentTarget.value) as UiSettings['interface_scale'],
                )}
            >
              <option value="100">100%</option>
              <option value="110">110%</option>
              <option value="125">125%</option>
              <option value="150">150%</option>
            </select>
          </div>
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <span class="label-with-tip">
              <label class="setting-label" for="settings-interface-font">
                {$t('settings.appearance.font.label')}
              </label>
              <HelpTip
                label={$t('settings.appearance.font.label')}
                text={$t('settings.appearance.font.tip')}
              />
            </span>
            <p class="setting-desc" id="settings-interface-font-desc">
              {$t('settings.appearance.font.desc')}
            </p>
            {#if settings.interface_font === 'lexend'}
              <p class="setting-desc" id="settings-interface-font-labs-desc">
                {$t('settings.appearance.font.lexendNote')}
              </p>
            {/if}
          </div>
          <div class="setting-control">
            <select
              id="settings-interface-font"
              aria-describedby={settings.interface_font === 'lexend'
                ? 'settings-interface-font-desc settings-interface-font-labs-desc'
                : 'settings-interface-font-desc'}
              value={settings.interface_font ?? 'plex'}
              on:change={(event) =>
                savePreference(
                  'interface_font',
                  event.currentTarget.value as NonNullable<UiSettings['interface_font']>,
                )}
            >
              <option value="plex">{$t('settings.appearance.font.plex')}</option>
              <option value="legible">{$t('settings.appearance.font.legible')}</option>
              <option value="lexend">{$t('settings.appearance.font.lexend')}</option>
            </select>
          </div>
        </div>
      {:else if section === 'performance'}
        <h3 class="settings-section-heading">{$t('settings.section.performance')}</h3>
        <div class="setting-block settings-block">
          <div class="setting-row">
            <div class="setting-copy">
              <span class="label-with-tip">
                <label class="setting-label" for="settings-device">
                  {$t('settings.performance.hardware.label')}
                </label>
                <HelpTip label={$t('settings.performance.hardware.label')} text={hardwareHelpTip} />
              </span>
              <p class="setting-desc" id="settings-hardware-desc">
                {$t('settings.performance.hardware.desc')}
              </p>
            </div>
            <div class="setting-control">
              <select
                id="settings-device"
                title={optionLabel(hardwareGroups, hardwareValue) || undefined}
                aria-describedby={lockDescribed('settings-hardware-desc')}
                disabled={settingsLocked}
                data-autofocus={focusTarget === 'hardware' ? '' : undefined}
                value={hardwareValue}
                on:change={(event) => {
                  devicePickedManually = event.currentTarget.value !== 'auto';
                  updateSettings({
                    ...hardwarePreferencePatch(event.currentTarget.value, automaticDevice),
                    ...(settings.automatic_device && event.currentTarget.value !== 'auto'
                      ? { automatic_device: false }
                      : {}),
                  });
                }}
              >
                {#each hardwareGroups as group}
                  {#if group.options.length > 1}
                    <optgroup label={group.name}>
                      {#each group.options as option}
                        <option value={option.id}>{option.label}</option>
                      {/each}
                    </optgroup>
                  {:else}
                    <option value={group.options[0].id}>{group.name}</option>
                  {/if}
                {/each}
              </select>
              <button
                type="button"
                class="button"
                disabled={refreshing}
                on:click={() => void refresh()}
              >
                {refreshing
                  ? $t('settings.performance.hardware.refreshing')
                  : refreshed
                    ? $t('settings.performance.hardware.refreshed')
                    : $t('settings.performance.hardware.refresh')}
              </button>
            </div>
          </div>
          {#if skippedCrashedText}
            <p class="settings-note settings-note-action" role="status">
              <span>{skippedCrashedText}</span>
              <button
                type="button"
                class="button compact"
                disabled={settingsLocked || retryingSkipped}
                on:click={() => void retrySkippedDevice()}
              >
                {$t('common.tryAgain')}
              </button>
            </p>
          {/if}
          {#if gpuFallbackText}
            <p class="settings-note" role="status" data-testid="hardware-gpu-fallback">
              {gpuFallbackText}
            </p>
          {/if}
          {#if settings.device_pick_lost}
            <p class="settings-note" role="status" data-testid="hardware-pick-lost">
              {$t('settings.performance.hardware.pickLostNote', {
                device: settings.device_pick_lost,
              })}
            </p>
          {/if}
          {#if onnxGpu && !npuSelected}
            <p class="settings-note">
              {settings.device_id.startsWith('directml:')
                ? $t('settings.performance.hardware.directmlNote')
                : $t('settings.performance.hardware.openvinoNote')}
            </p>
          {:else if npuSelected}
            <p class="settings-note">{npuNoteText}</p>
          {:else if cpuFaster}
            <p class="settings-note">{cpuFaster}</p>
          {/if}
        </div>

        {#if nvidiaStatus && ((nvidiaStatus.supported && nvidiaAvailable) || nvidiaStatus.present || nvidiaBusy)}
          <div class="setting-block settings-block">
            <div class="setting-row">
              <div class="setting-copy">
                <span class="setting-label">{$t('settings.performance.nvidia.label')}</span>
                <p class="setting-desc">
                  {$t('settings.performance.nvidia.desc', { size: formatBytes(nvidiaStatus.size) })}
                </p>
                <button
                  type="button"
                  class="link-button"
                  on:click={() => void api.openNvidiaLicence(false)}
                >
                  {$t('settings.performance.nvidia.licence')}
                </button>
                <button
                  type="button"
                  class="link-button"
                  on:click={() => void api.openNvidiaLicence(true)}
                >
                  {$t('settings.performance.nvidia.wheelLicence')}
                </button>
              </div>
              <div class="setting-control">
                {#if nvidiaStatus.present || nvidiaStatus.installed}
                  <button
                    type="button"
                    class="button"
                    disabled={settingsLocked || nvidiaBusy}
                    on:click={() => void changeNvidiaPack('remove')}
                  >
                    {$t('settings.performance.nvidia.remove')}
                  </button>
                {/if}
                {#if !nvidiaStatus.installed && nvidiaStatus.supported && nvidiaAvailable}
                  <button
                    type="button"
                    class="button"
                    disabled={settingsLocked || nvidiaBusy || !nvidiaConsent}
                    on:click={() => void changeNvidiaPack('install')}
                  >
                    {$t('settings.performance.nvidia.install')}
                  </button>
                {/if}
              </div>
            </div>
            {#if !nvidiaStatus.installed && nvidiaStatus.supported && nvidiaAvailable}
              <label class="setting-desc">
                <input
                  type="checkbox"
                  bind:checked={nvidiaConsent}
                  disabled={settingsLocked || nvidiaBusy}
                />
                {$t('settings.performance.nvidia.consent')}
              </label>
            {/if}
            {#if nvidiaBusy && nvidiaProgress && nvidiaProgress.downloaded < nvidiaProgress.total}
              <div class="setting-row">
                <p class="settings-note" role="status">
                  {$t('settings.performance.nvidia.progress', {
                    done: formatBytes(nvidiaProgress.downloaded),
                    total: formatBytes(nvidiaProgress.total),
                  })}
                </p>
                <button
                  type="button"
                  class="button"
                  disabled={nvidiaCancelling}
                  on:click={() => void cancelNvidiaInstall()}
                >
                  {$t('settings.performance.nvidia.cancel')}
                </button>
              </div>
            {:else if nvidiaBusy}
              <p class="settings-note" role="status">{$t('settings.performance.nvidia.busy')}</p>
            {:else if nvidiaError}
              <p class="settings-note" role="alert">{$t('settings.performance.nvidia.error')}</p>
            {/if}
          </div>
        {/if}

        {#if engines?.supported && !engines.managed_by_store}
          <div class="setting-row">
            <div class="setting-copy">
              <span class="setting-label">{$t('settings.performance.engine.label')}</span>
              <p class="setting-desc" id="settings-engine-desc">
                {$t('settings.performance.engine.desc')}
              </p>
            </div>
            <div class="engine-value">
              <span class="engine-active-label">{engineDisplayName(engines.active_backend)}</span>
              {#if armLabsBuild}
                <span class="pill labs" title={labsBuildTitle}>{$t('common.labs')}</span>
              {/if}
              <button type="button" class="link-button" on:click={onOpenEngineManager}>
                {$t('settings.performance.engine.change')}
              </button>
            </div>
          </div>
        {/if}

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-hardware-presets">
              {$t('settings.performance.hardwarePresets.label')}
            </label>
            <p class="setting-desc" id="settings-hardware-presets-desc">
              {$t('settings.performance.hardwarePresets.desc')}
            </p>
          </div>
          <input
            id="settings-hardware-presets"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-hardware-presets-desc"
            checked={settings.hardware_aware_presets ?? true}
            on:change={(event) =>
              savePreference('hardware_aware_presets', event.currentTarget.checked)}
          />
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-video-webgl">
              {$t('settings.performance.videoWebgl.label')}
            </label>
            <p class="setting-desc" id="settings-video-webgl-desc">
              {$t('settings.performance.videoWebgl.desc')}
            </p>
          </div>
          <input
            id="settings-video-webgl"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-video-webgl-desc"
            checked={settings.video_compare_webgl ?? true}
            on:change={(event) =>
              savePreference('video_compare_webgl', event.currentTarget.checked)}
          />
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-safe-memory">
              {$t('settings.performance.safeMemory.label')}
            </label>
            <p class="setting-desc" id="settings-safe-memory-desc">
              {$t('settings.performance.safeMemory.desc')}
            </p>
          </div>
          <input
            id="settings-safe-memory"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby={lockDescribed('settings-safe-memory-desc')}
            disabled={settingsLocked}
            checked={settings.safe_memory}
            on:change={(event) => updateSettings({ safe_memory: event.currentTarget.checked })}
          />
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-low-priority">
              {$t('settings.performance.lowPriority.label')}
            </label>
            <p class="setting-desc" id="settings-low-priority-desc">
              {#if isMac}
                {$t('settings.performance.lowPriority.descMac')}
              {:else if platform === 'linux'}
                {$t('settings.performance.lowPriority.descLinux')}
              {:else}
                {$t('settings.performance.lowPriority.descOther')}
              {/if}
            </p>
          </div>
          <input
            id="settings-low-priority"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-low-priority-desc"
            checked={Boolean(settings.low_priority)}
            on:change={(event) => savePreference('low_priority', event.currentTarget.checked)}
          />
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-keep-awake">
              {$t('settings.performance.keepAwake.label')}
            </label>
            <p class="setting-desc" id="settings-keep-awake-desc">
              {$t('settings.performance.keepAwake.descLine1')}
              <br />{$t('settings.performance.keepAwake.descLine2')}
            </p>
          </div>
          <input
            id="settings-keep-awake"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-keep-awake-desc"
            checked={settings.keep_awake ?? true}
            on:change={(event) => savePreference('keep_awake', event.currentTarget.checked)}
          />
        </div>
      {:else if section === 'benchmark'}
        <h3 class="settings-section-heading">{$t('settings.section.benchmark')}</h3>
        {#if snapshot}
          <BenchmarkPanel
            {snapshot}
            tileMessage={benchmarkTile}
            renders={benchmarkRenders}
            running={benchmarkRunning}
            busy={benchmarkBusy}
            blockReason={benchmarkBlockReason}
            error={benchmarkError}
            downloadView={benchmarkDownloadView}
            onRun={onRunBenchmark}
            onCancel={onCancelBenchmark}
            onExport={onExportBenchmark}
            onFetchLeaderboard={onFetchBenchmarkLeaderboard}
            onSubmitLeaderboard={onSubmitBenchmarkLeaderboard}
          />
        {:else}
          <div class="setting-block">
            <div class="setting-label">{$t('settings.benchmark.fallbackLabel')}</div>
            <p class="setting-desc">
              {$t('settings.benchmark.fallbackDesc')}
            </p>
          </div>
        {/if}
      {:else if section === 'storage'}
        <h3 class="settings-section-heading">{$t('settings.section.storage')}</h3>
        {#if portable}
          <!-- Showing the folder changes nothing, so it is not locked while a job runs. -->
          <div class="setting-block settings-block">
            <span class="setting-label">{$t('settings.storage.dataFolder.label')}</span>
            <p class="setting-desc" id="settings-data-folder-desc">
              {$t('settings.storage.dataFolder.desc')}
            </p>
            <div class="directory-field">
              <button
                type="button"
                class="directory-hit"
                title={revealLabel}
                aria-label={revealLabel}
                aria-describedby="settings-data-folder-desc"
                on:click={() => void revealDataFolder()}
              ></button>
              <div class="directory-text">
                <span class="directory-path"><FileName name={portable.data_directory} /></span>
              </div>
              <b>{$t('settings.storage.dataFolder.reveal')}</b>
            </div>
            {#if portable.free_bytes !== null}
              <p class="settings-note">
                {$t('settings.storage.dataFolder.freeSpace', {
                  size: formatBytes(portable.free_bytes),
                })}
              </p>
            {/if}
          </div>
        {/if}
        <div class="setting-block settings-block">
          <span class="setting-label">{$t('settings.storage.modelFolder.label')}</span>
          <p class="setting-desc" id="settings-model-folder-desc">
            {portable
              ? $t('settings.storage.modelFolder.descPortable')
              : $t('settings.storage.modelFolder.desc')}
          </p>
          <div class="directory-field">
            <button
              type="button"
              class="directory-hit"
              disabled={settingsLocked || movingModels}
              aria-label={$t('settings.storage.modelFolder.aria', {
                path:
                  settings.model_directory ||
                  defaultModelDirectory ||
                  $t('settings.storage.modelFolder.defaultFolder'),
              })}
              aria-describedby={lockDescribed('settings-model-folder-desc')}
              on:click={() => void chooseModelFolder()}
            ></button>
            <div class="directory-text">
              <span
                class="directory-path"
                title={movingModels
                  ? modelMoveProgress
                    ? $t('settings.storage.modelFolder.movingFiles', {
                        moved: modelMoveProgress.moved_files,
                        count: modelMoveProgress.total_files,
                      })
                    : $t('settings.storage.modelFolder.movingGeneric')
                  : settings.model_directory ||
                    defaultModelDirectory ||
                    $t('settings.storage.modelFolder.defaultFolder')}
              >
                {movingModels
                  ? modelMoveProgress
                    ? $t('settings.storage.modelFolder.movingFiles', {
                        moved: modelMoveProgress.moved_files,
                        count: modelMoveProgress.total_files,
                      })
                    : $t('settings.storage.modelFolder.movingGeneric')
                  : settings.model_directory ||
                    defaultModelDirectory ||
                    $t('settings.storage.modelFolder.defaultFolder')}
              </span>
            </div>
            <b>
              {movingModels
                ? modelMoveProgress
                  ? `${Math.round(modelMoveProgress.progress)}%`
                  : '0%'
                : $t('common.chooseEllipsis')}
            </b>
          </div>
          {#if movingModels}
            <Progress
              class="download-progress"
              gap="var(--space-3)"
              value={(modelMoveProgress?.progress ?? 0) / 100}
              label={$t('settings.storage.modelFolder.movingProgressAria')}
            />
          {:else if !modelDirectoryMissing && settings.model_directory}
            <div class="eyebrow-actions">
              <button
                type="button"
                class="link-button"
                disabled={settingsLocked}
                on:click={() => void resetModelFolder()}
              >
                {$t('settings.storage.modelFolder.reset')}
              </button>
            </div>
          {/if}
        </div>

        <div class="setting-block settings-block">
          <span class="setting-label">{$t('settings.storage.ffmpeg.label')}</span>
          <p class="setting-desc" id="settings-ffmpeg-desc">
            {system
              ? $t('settings.storage.ffmpeg.descSystem', { system: system.label })
              : $t('settings.storage.ffmpeg.descOther')}
          </p>
          <div class="directory-field">
            <button
              id="settings-ffmpeg"
              type="button"
              class="directory-hit"
              disabled={settingsLocked}
              data-autofocus={focusTarget === 'ffmpeg' ? '' : undefined}
              aria-label={$t('settings.storage.ffmpeg.chooseAria')}
              aria-describedby={lockDescribed('settings-ffmpeg-desc')}
              on:click={() => void pickFFmpeg()}
            ></button>
            <div class="directory-text">
              <span class="directory-path">
                <FileName
                  name={settings.external_ffmpeg_path ||
                    (foundFfmpeg.length
                      ? $t('settings.storage.ffmpeg.foundAuto', { path: foundFfmpeg[0] })
                      : $t('settings.storage.ffmpeg.notUsed'))}
                />
              </span>
            </div>
            <b>{$t('common.chooseEllipsis')}</b>
          </div>
          <div class="eyebrow-actions">
            <button
              type="button"
              class="button"
              disabled={settingsLocked}
              on:click={() => void findFFmpeg()}
            >
              {$t('settings.storage.ffmpeg.findInstalled')}
            </button>
            {#if settings.external_ffmpeg_path}
              <button
                type="button"
                class="link-button"
                disabled={settingsLocked}
                on:click={() => updateSettings({ external_ffmpeg_path: '' })}
              >
                {$t('settings.storage.ffmpeg.dontUse')}
              </button>
            {/if}
          </div>
          {#if ffmpegNote}
            <p class="settings-note" role="status">{ffmpegNote}</p>
          {/if}
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <span class="setting-label">
              {$t('settings.storage.cache.label', {
                size:
                  cacheSize === null
                    ? $t('settings.storage.cache.unavailable')
                    : cacheSize === 0
                      ? '0 B'
                      : formatBytes(cacheSize),
              })}
            </span>
            <p class="setting-desc" id="settings-cache-desc">
              {$t('settings.storage.cache.desc')}
            </p>
          </div>
          <button
            type="button"
            class="button"
            aria-describedby={lockDescribed('settings-cache-desc')}
            disabled={cacheBusy || cacheSize === null || settingsLocked}
            on:click={() => void clearCache()}
          >
            {$t('settings.storage.cache.clear')}
          </button>
        </div>

        <div class="setting-row">
          <div class="setting-copy">
            <label class="setting-label" for="settings-auto-cache">
              {$t('settings.storage.autoCache.label')}
            </label>
            <p class="setting-desc" id="settings-auto-cache-desc">
              {$t('settings.storage.autoCache.desc')}
            </p>
          </div>
          <input
            id="settings-auto-cache"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-auto-cache-desc"
            checked={settings.auto_cache_cleanup ?? true}
            on:change={(event) => savePreference('auto_cache_cleanup', event.currentTarget.checked)}
          />
        </div>
      {:else if section === 'privacy'}
        <h3 class="settings-section-heading">
          {storeBuild ? $t('settings.section.privacy') : $t('settings.section.privacyAndUpdates')}
        </h3>
        {#if !storeBuild}
          <div class="setting-row">
            <div class="setting-copy">
              <span class="label-with-tip">
                <label class="setting-label" for="settings-check-updates">
                  {$t('settings.privacy.checkUpdates.label')}
                </label>
                <HelpTip
                  label={$t('settings.privacy.checkUpdates.label')}
                  text={privacy.updateCheck.full}
                />
              </span>
              <p class="setting-desc" id="settings-check-updates-desc">
                {privacy.updateCheck.summary}
              </p>
            </div>
            <input
              id="settings-check-updates"
              class="switch"
              type="checkbox"
              role="switch"
              aria-describedby={activeUpdateStatus.configured
                ? 'settings-check-updates-desc'
                : 'settings-check-updates-desc settings-no-feed'}
              disabled={!activeUpdateStatus.configured}
              checked={activeUpdateStatus.configured && (settings.check_updates_at_launch ?? true)}
              on:change={(event) =>
                savePreference('check_updates_at_launch', event.currentTarget.checked)}
            />
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <span class="label-with-tip">
                <label class="setting-label" for="settings-anonymous-count">
                  {$t('settings.privacy.anonymousCount.label')}
                </label>
                <HelpTip
                  label={$t('settings.privacy.anonymousCount.label')}
                  text={privacy.anonymousCount.full}
                />
              </span>
              <p class="setting-desc" id="settings-anonymous-count-desc">
                {privacy.anonymousCount.summary}
              </p>
            </div>
            <input
              id="settings-anonymous-count"
              class="switch"
              type="checkbox"
              role="switch"
              aria-describedby={activeUpdateStatus.configured
                ? 'settings-anonymous-count-desc'
                : 'settings-anonymous-count-desc settings-no-feed'}
              disabled={!activeUpdateStatus.configured}
              checked={activeUpdateStatus.configured && (settings.anonymous_update_count ?? false)}
              on:change={(event) =>
                savePreference('anonymous_update_count', event.currentTarget.checked)}
            />
          </div>
          {#if !activeUpdateStatus.configured}
            <p class="settings-note" id="settings-no-feed">
              {$t('settings.privacy.noFeedNote')}
            </p>
          {/if}
        {/if}

        {#if !storeBuild}
          <div class="setting-row">
            <div class="setting-copy">
              <span class="setting-label" id="settings-software-update-label">
                {$t('settings.privacy.softwareUpdate.label')}
              </span>
              <p class="setting-desc" id="settings-software-update-desc">
                {portable
                  ? $t('settings.privacy.softwareUpdate.descPortable')
                  : $t('settings.privacy.softwareUpdate.descInstalled')}
              </p>
            </div>
            <button
              type="button"
              class="button"
              aria-describedby="settings-software-update-desc"
              on:click={onOpenUpdates}
            >
              {$t('settings.privacy.softwareUpdate.checkButton')}
            </button>
          </div>
        {/if}

        <div class="setting-row">
          <div class="setting-copy">
            <span class="label-with-tip">
              <label class="setting-label" for="settings-crash-reports">
                {$t('settings.privacy.crashReports.label')}
              </label>
              <HelpTip
                label={$t('settings.privacy.crashReports.label')}
                text={privacy.crashReports.full}
              />
            </span>
            <p class="setting-desc" id="settings-crash-reports-desc">
              {privacy.crashReports.summary}
            </p>
          </div>
          <input
            id="settings-crash-reports"
            class="switch"
            type="checkbox"
            role="switch"
            aria-describedby="settings-crash-reports-desc"
            checked={settings.crash_reports ?? false}
            on:change={(event) => savePreference('crash_reports', event.currentTarget.checked)}
          />
        </div>

        {#if appVersion}
          <div class="setting-row">
            <div class="setting-copy">
              <span class="setting-label">{$t('settings.privacy.version.label')}</span>
            </div>
            <div class="engine-value">
              <span class="engine-active-label">
                {appVersion}{#if versionEditionSuffix}{' '}· {versionEditionSuffix}{/if}
              </span>
              {#if versionLabsPill}
                <span class="pill labs" title={versionLabsTitle}>{$t('common.labs')}</span>
              {/if}
            </div>
          </div>
        {/if}
      {:else if section === 'labs' && labsShown}
        <h3 class="settings-section-heading">{$t('settings.section.labs')}</h3>
        {#if photoRecoverShown}
          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-photo-recover">
                {$t('settings.labs.photoRecover.label')}
              </label>
              <p class="setting-desc" id="settings-photo-recover-desc">
                {$t('settings.labs.photoRecover.desc')}
                {photoRecoverNeeds}{#if !labsGpuHere}{' '}{$t('settings.labs.noGpuHere')}{/if}
              </p>
            </div>
            <input
              id="settings-photo-recover"
              class="switch"
              type="checkbox"
              role="switch"
              aria-label={$t('settings.labs.photoRecover.label')}
              aria-describedby="settings-photo-recover-desc"
              checked={settings.photo_recover ?? false}
              on:change={(event) => savePreference('photo_recover', event.currentTarget.checked)}
            />
          </div>
        {/if}
        {#if photoFlashShown}
          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-photo-flash">
                {$t('settings.labs.photoFlash.label')}
              </label>
              <p class="setting-desc" id="settings-photo-flash-desc">
                {$t('settings.labs.photoFlash.desc')}
              </p>
            </div>
            <input
              id="settings-photo-flash"
              class="switch"
              type="checkbox"
              role="switch"
              aria-label={$t('settings.labs.photoFlash.label')}
              aria-describedby="settings-photo-flash-desc"
              checked={settings.photo_flash ?? false}
              on:change={(event) => savePreference('photo_flash', event.currentTarget.checked)}
            />
          </div>
        {/if}
        {#if liveVideoShown}
          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-live-video">
                {$t('settings.labs.liveVideo.label')}
              </label>
              <p class="setting-desc" id="settings-live-video-desc">
                {$t('settings.labs.liveVideo.desc')}
              </p>
            </div>
            <input
              id="settings-live-video"
              class="switch"
              type="checkbox"
              role="switch"
              aria-label={$t('settings.labs.liveVideo.label')}
              aria-describedby="settings-live-video-desc"
              checked={settings.live_video ?? false}
              on:change={(event) => savePreference('live_video', event.currentTarget.checked)}
            />
          </div>
        {/if}
        {#if hardwareEncodeShown}
          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-hardware-video-encode">
                {$t('settings.labs.hardwareVideoEncode.label')}
              </label>
              <p class="setting-desc" id="settings-hardware-video-encode-desc">
                {$t('settings.labs.hardwareVideoEncode.desc')}
              </p>
            </div>
            <input
              id="settings-hardware-video-encode"
              class="switch"
              type="checkbox"
              role="switch"
              aria-label={$t('settings.labs.hardwareVideoEncode.label')}
              aria-describedby="settings-hardware-video-encode-desc"
              checked={settings.hardware_video_encode ?? false}
              on:change={(event) =>
                savePreference('hardware_video_encode', event.currentTarget.checked)}
            />
          </div>
        {/if}
        {#if hardwareDecodeShown}
          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-hardware-video-decode">
                {$t('settings.labs.hardwareVideoDecode.label')}
              </label>
              <p class="setting-desc" id="settings-hardware-video-decode-desc">
                {$t('settings.labs.hardwareVideoDecode.desc')}
              </p>
            </div>
            <input
              id="settings-hardware-video-decode"
              class="switch"
              type="checkbox"
              role="switch"
              aria-label={$t('settings.labs.hardwareVideoDecode.label')}
              aria-describedby="settings-hardware-video-decode-desc"
              checked={settings.hardware_video_decode ?? false}
              on:change={(event) =>
                savePreference('hardware_video_decode', event.currentTarget.checked)}
            />
          </div>
        {/if}
        {#if expandShown}
          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-expand">
                {$t('settings.labs.expand.label')}
              </label>
              <p class="setting-desc" id="settings-expand-desc">
                {$t('settings.labs.expand.desc')}{#if !labsGpuHere}{' '}{$t('settings.labs.noGpuHere')}{/if}
              </p>
            </div>
            <input
              id="settings-expand"
              class="switch"
              type="checkbox"
              role="switch"
              aria-label={$t('settings.labs.expand.label')}
              aria-describedby="settings-expand-desc"
              checked={settings.expand ?? false}
              on:change={(event) => savePreference('expand', event.currentTarget.checked)}
            />
          </div>
        {/if}
        {#if suggestionsAvailable || settings.suggestions || suggestionsKept}
          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-suggestions">
                {$t('settings.labs.suggestions.label')}
              </label>
              <p class="setting-desc" id="settings-suggestions-desc">
                {$t('settings.labs.suggestions.desc')}
              </p>
            </div>
            <input
              id="settings-suggestions"
              class="switch"
              type="checkbox"
              role="switch"
              aria-label={$t('settings.labs.suggestions.label')}
              aria-describedby="settings-suggestions-desc"
              checked={settings.suggestions ?? false}
              on:change={(event) => savePreference('suggestions', event.currentTarget.checked)}
            />
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-auto-recipe-open">
                {$t('settings.labs.autoRecipe.label')}
              </label>
              <p class="setting-desc" id="settings-auto-recipe-open-desc">
                {settings.suggestions
                  ? $t('settings.labs.autoRecipe.descOn')
                  : $t('settings.labs.autoRecipe.descOff')}
              </p>
            </div>
            <input
              id="settings-auto-recipe-open"
              class="switch"
              type="checkbox"
              role="switch"
              aria-label={$t('settings.labs.autoRecipe.label')}
              aria-describedby="settings-auto-recipe-open-desc"
              disabled={!settings.suggestions}
              checked={Boolean(settings.suggestions && settings.auto_recipe_on_open)}
              on:change={(event) =>
                savePreference('auto_recipe_on_open', event.currentTarget.checked)}
            />
          </div>
        {/if}
      {/if}
    </div>
  </div>

  {#if movingModels}
    <div class="settings-footer">
      <span class="settings-footer-note" role="status">{$t('settings.footer.movingWait')}</span>
    </div>
  {/if}
</Dialog>

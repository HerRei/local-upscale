<script lang="ts">
  import Progress from './Progress.svelte';
  import { onDestroy, onMount, tick } from 'svelte';
  import BenchmarkPanel from './BenchmarkPanel.svelte';
  import type { BenchmarkDownloadView } from './lib/benchmarkDownload';
  import FileName from './FileName.svelte';
  import HelpTip from './HelpTip.svelte';
  import ThemePicker from './ThemePicker.svelte';
  import { VIEWER_BACKGROUNDS, type ViewerBackground } from './lib/viewerBackground';
  import * as api from './lib/api';
  import { engineDisplayName } from './lib/engines';
  import { detectedFfmpeg, systemCodecs } from './lib/ffmpeg';
  import { formatBytes } from './lib/format';
  import {
    cpuFasterNote,
    groupedHardware,
    hardwareHelpText,
    npuNote,
    optionLabel,
  } from './lib/hardwareRoutes';
  import { tabFromKey } from './lib/keyboard';
  import { modal } from './lib/modal';
  import { hardwareChoices, hardwarePatch, selectedHardware } from './lib/neuralEngine';
  import { detectPlatform, fileManagerName, systemPlatform } from './lib/platform';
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
      | NonNullable<UiSettings['accent']>
      | NonNullable<UiSettings['stopped_job_result']>
      | NonNullable<UiSettings['folder_frames']>,
  ) => void;
  export let updateSettings: (patch: Partial<UiSettings>) => void;
  export let chooseModelFolder: () => Promise<void> = async () => undefined;
  export let resetModelFolder: () => Promise<void> = async () => undefined;
  export let clearCache: () => Promise<void> = async () => undefined;
  export let loadCacheSize: () => void = () => undefined;
  /** Reads the data folder's free space again; called when Storage opens, as the cache size. */
  export let loadDataFolder: () => void = () => undefined;
  export let revealDataFolder: () => Promise<void> = async () => undefined;
  export let refreshCapabilities: () => Promise<boolean> = async () => true;
  export let onOpenEngineManager: () => void = () => undefined;
  export let onOpenIntegrations: () => void = () => undefined;
  export let onOpenUpdates: () => void = () => undefined;
  export let onInstallLinuxMenu: () => Promise<void> = async () => undefined;
  export let onUninstallLinuxMenu: () => Promise<void> = async () => undefined;
  export let onClose: () => void;

  const isMac = typeof navigator !== 'undefined' && /Mac/.test(navigator.platform);
  const platform = detectPlatform();
  const revealLabel = `Show the data folder in ${fileManagerName(systemPlatform())}`;
  const privacy = privacyCopy(isMac ? 'LocalSR' : 'Help');
  const LABS_BUILD_TITLE = 'A trial build. Tested on few devices so far.';

  $: armLabsBuild = Boolean(snapshot?.build?.labs && snapshot?.build?.arch === 'arm64');
  $: appVersion = snapshot?.about?.version || snapshot?.app_version || '';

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
  $: if (section === 'labs' && (suggestionsAvailable || settings.suggestions)) labsKept = true;
  $: labsShown = suggestionsAvailable || Boolean(settings.suggestions) || labsKept;
  $: sections = [
    { id: 'general' as const, label: 'General' },
    { id: 'appearance' as const, label: 'Appearance' },
    { id: 'performance' as const, label: 'Performance' },
    { id: 'benchmark' as const, label: 'Benchmark' },
    { id: 'storage' as const, label: 'Storage' },
    { id: 'privacy' as const, label: storeBuild ? 'Privacy' : 'Privacy & updates' },
    ...(labsShown ? [{ id: 'labs' as const, label: 'Labs' }] : []),
  ];

  $: hardwareGroups = groupedHardware(hardwareChoices(capabilities));
  $: hardwareValue = selectedHardware(settings, capabilities);
  $: onnxGpu =
    settings.device_id.startsWith('directml:') || settings.device_id.startsWith('openvino:');
  $: npuSelected = capabilities.devices.some(
    (device) => device.id === settings.device_id && device.type === 'npu',
  );
  $: hardwareHelpTip = hardwareHelpText(capabilities, platform, snapshot?.build);
  $: npuNoteText = npuNote(capabilities);
  $: cpuFaster = devicePickedManually ? '' : cpuFasterNote(capabilities, hardwareValue);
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

  function closeFromBackdrop(event: MouseEvent): void {
    if (!movingModels && event.target === event.currentTarget) onClose();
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
        ffmpegNote = found.length > 1 ? `Also found: ${found.slice(1).join(', ')}` : '';
      } else {
        ffmpegNote =
          'No FFmpeg was found. Install it (for example with Homebrew, winget or your package manager), then choose it here.';
      }
    } catch (error) {
      ffmpegNote = String(error);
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
      ffmpegNote = String(error);
    }
  }
</script>

<!-- svelte-ignore a11y_no_static_element_interactions a11y_click_events_have_key_events -->
<div class="modal-backdrop settings-backdrop" role="presentation" on:click={closeFromBackdrop}>
  <div
    class="sheet settings-sheet"
    role="dialog"
    aria-modal="true"
    aria-labelledby="settings-title"
    tabindex="-1"
    use:modal={requestClose}
  >
    <header class="sheet-head">
      <h2 id="settings-title">Settings</h2>
    </header>

    <div class="settings-body">
      <div
        class="rail settings-rail"
        role="tablist"
        aria-orientation="vertical"
        aria-label="Settings sections"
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
            on:keydown={(event) => void onTabKeydown(event, index)}>{item.label}</button
          >
        {/each}
      </div>

      <div
        class="settings-panel"
        bind:this={panelEl}
        id={`settings-panel-${section}`}
        role="tabpanel"
        aria-labelledby={`settings-tab-${section}`}
      >
        {#if settingsLocked}
          <p class="settings-lock-note" id="settings-lock-note" role="status">
            Some settings are locked while the queue runs.
          </p>
        {/if}

        {#if section === 'general'}
          <h3 class="settings-section-heading">General</h3>
          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-menu-bar"
                >Show LocalSR in the {isMac ? 'menu bar' : 'system tray'}</label
              >
              <p class="setting-desc" id="settings-menu-bar-desc">
                Shows queue progress and pause or resume controls.
              </p>
            </div>
            <input
              id="settings-menu-bar"
              class="switch"
              type="checkbox"
              role="switch"
              aria-describedby="settings-menu-bar-desc"
              checked={menuBarOn}
              on:change={(event) => setPreference('show_in_menu_bar', event.currentTarget.checked)}
            />
          </div>

          {#if isMac}
            <div class="setting-row">
              <div class="setting-copy">
                <label class="setting-label" for="settings-menu-bar-mono"
                  >Monochrome menu bar icon</label
                >
                <p class="setting-desc" id="settings-menu-bar-mono-desc">
                  Black or white like the system's own icons. Off shows the coloured app icon.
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
                  setPreference('menu_bar_icon_monochrome', event.currentTarget.checked)}
              />
            </div>
          {/if}

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-notify-finish"
                >Notify when a file finishes</label
              >
              <p class="setting-desc" id="settings-notify-finish-desc">
                Shows a desktop notification with the file name.
              </p>
            </div>
            <input
              id="settings-notify-finish"
              class="switch"
              type="checkbox"
              role="switch"
              aria-describedby="settings-notify-finish-desc"
              checked={notifyOn}
              on:change={(event) => setPreference('notify_on_finish', event.currentTarget.checked)}
            />
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-completion-sound"
                >Play a sound with the notification</label
              >
              <p class="setting-desc" id="settings-completion-sound-desc">
                {notifyOn
                  ? 'Adds the system notification sound to finish and failure notices.'
                  : 'Turn on "Notify when a file finishes" to play a sound with finish notifications.'}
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
              on:change={(event) => setPreference('completion_sound', event.currentTarget.checked)}
            />
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-auto-content"
                >Auto-detect content type</label
              >
              <p class="setting-desc" id="settings-auto-content-desc">
                Automatically guesses Photo, Illustration, Film, or Old video from metadata,
                filename, and a quick thumbnail scan when you open a file. Manual choices always
                win.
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
                setPreference('auto_detect_content', event.currentTarget.checked)}
            />
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-preserve-metadata"
                >Preserve photo metadata by default</label
              >
              <p class="setting-desc" id="settings-preserve-metadata-desc">
                Keeps date, artist and copyright tags plus the colour profile when saving enhanced
                photos. GPS coordinates and camera serial numbers are never copied.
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
              <label class="setting-label" for="settings-open-output-finish"
                >Reveal finished files in {fileManagerName(systemPlatform())}</label
              >
              <p class="setting-desc" id="settings-open-output-finish-desc">
                Opens the output folder automatically when a file finishes processing.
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
                setPreference('open_output_on_finish', event.currentTarget.checked)}
            />
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-live-preview"
                >Show previews while a job runs</label
              >
              <p class="setting-desc" id="settings-live-preview-desc">
                Shows reduced pictures of the result, at most two a second. The job does not wait
                for them.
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
              <label class="setting-label" for="settings-preview-patch">Preview on photo</label>
              <p class="setting-desc" id="settings-preview-patch-desc">
                Shows what the ticked fixes and the size do on a part of the open photo before you
                start. Automatic updates the square by itself when that takes about 5 seconds or
                less on this computer. It waits for a click when it takes longer, and for
                Reflections and Kandinsky ImageSR until they have been timed here.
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
                  setPreference(
                    'preview_patch',
                    event.currentTarget.value as NonNullable<UiSettings['preview_patch']>,
                  )}
              >
                <option value="auto">Automatic</option>
                <option value="manual">When I click</option>
              </select>
            </div>
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-stopped-job-result"
                >When you stop a job</label
              >
              <p class="setting-desc" id="settings-stopped-job-result-desc">
                A video keeps its finished frames as a playable video; a photo keeps its finished
                tiles, with the rest left as in the original. Both are marked Unfinished. A stopped
                edit is always discarded; finished files in a queue always stay.
              </p>
            </div>
            <div class="setting-control">
              <select
                id="settings-stopped-job-result"
                aria-describedby="settings-stopped-job-result-desc"
                value={settings.stopped_job_result ?? 'ask'}
                on:change={(event) =>
                  setPreference(
                    'stopped_job_result',
                    event.currentTarget.value as NonNullable<UiSettings['stopped_job_result']>,
                  )}
              >
                <option value="ask">Ask</option>
                <option value="keep">Keep the finished part</option>
                <option value="discard">Discard</option>
              </select>
            </div>
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-folder-frames"
                >Folders of numbered pictures</label
              >
              <p class="setting-desc" id="settings-folder-frames-desc">
                Choose whether a folder of numbered frames is added as one image sequence or as
                individual photos.
              </p>
            </div>
            <div class="setting-control">
              <select
                id="settings-folder-frames"
                aria-describedby="settings-folder-frames-desc"
                value={settings.folder_frames ?? 'ask'}
                on:change={(event) =>
                  setPreference(
                    'folder_frames',
                    event.currentTarget.value as NonNullable<UiSettings['folder_frames']>,
                  )}
              >
                <option value="ask">Ask</option>
                <option value="sequence">Add as one sequence</option>
                <option value="photos">Add as photos</option>
              </select>
            </div>
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <span class="setting-label" id="settings-integrations-label"
                >File manager actions</span
              >
              <p class="setting-desc" id="settings-integrations-desc">
                Optional right-click actions for your file manager.
              </p>
            </div>
            <button
              type="button"
              class="button"
              aria-describedby="settings-integrations-desc"
              on:click={onOpenIntegrations}>Manage…</button
            >
          </div>

          {#if showLinuxMenuRow}
            <div class="setting-row">
              <div class="setting-copy">
                <span class="setting-label" id="settings-linux-menu-label">Applications menu</span>
                <p class="setting-desc" id="settings-linux-menu-desc">
                  Lists LocalSR in your desktop's applications menu.
                </p>
              </div>
              <button
                type="button"
                class="button"
                aria-describedby="settings-linux-menu-desc"
                disabled={linuxMenuBusy}
                on:click={() =>
                  void (linuxMenuInstalled ? onUninstallLinuxMenu() : onInstallLinuxMenu())}
                >{linuxMenuInstalled ? 'Remove' : 'Add'}</button
              >
            </div>
          {/if}
        {:else if section === 'appearance'}
          <h3 class="settings-section-heading">Appearance</h3>
          <div class="setting-block settings-block">
            <span class="setting-label" id="settings-theme-heading">Theme</span>
            <p class="setting-desc" id="settings-theme-desc">
              Match system follows your computer's light or dark mode.
            </p>
            <ThemePicker
              appearance={settings.appearance}
              colourBlind={settings.colour_blind_palette}
              labelledBy="settings-theme-heading"
              on:choose={(event) => setPreference('appearance', event.detail)}
            />
          </div>

          {#if settings.appearance === 'christmas'}
            <div class="setting-row">
              <div class="setting-copy">
                <label class="setting-label" for="settings-festive-snow">Gentle snowfall</label>
                <p class="setting-desc" id="settings-festive-snow-desc">
                  Soft drifting snow over the window while the Christmas theme is active. Pauses
                  automatically when Reduce Motion is enabled.
                </p>
              </div>
              <input
                id="settings-festive-snow"
                class="switch"
                type="checkbox"
                role="switch"
                aria-describedby="settings-festive-snow-desc"
                checked={settings.festive_snow ?? true}
                on:change={(event) => setPreference('festive_snow', event.currentTarget.checked)}
              />
            </div>
          {/if}

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-colour-blind"
                >Colour-blind friendly colours</label
              >
              <p class="setting-desc" id="settings-colour-blind-desc">
                Uses colours that stay distinct with colour vision deficiencies.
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
                setPreference('colour_blind_palette', event.currentTarget.checked)}
            />
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-contrast">High contrast</label>
              <p class="setting-desc" id="settings-contrast-desc">
                Stronger text, borders and focus outlines. Also turns on when your computer asks for
                more contrast.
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
                setPreference('contrast', event.currentTarget.checked ? 'high' : 'system')}
            />
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-accent">Use the system accent colour</label
              >
              <p class="setting-desc" id="settings-accent-desc">
                Buttons and ticks follow your operating system's accent colour when available. Off
                uses blue.
              </p>
            </div>
            <input
              id="settings-accent"
              class="switch"
              type="checkbox"
              role="switch"
              aria-describedby="settings-accent-desc"
              checked={(settings.accent ?? 'system') === 'system'}
              on:change={(event) =>
                setPreference('accent', event.currentTarget.checked ? 'system' : 'localsr')}
            />
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-interface-scale">Interface text</label>
              <p class="setting-desc" id="settings-interface-scale-desc">
                Enlarges the app's text and controls. Your pictures are not affected.
              </p>
            </div>
            <div class="setting-control">
              <select
                id="settings-interface-scale"
                aria-describedby="settings-interface-scale-desc"
                value={String(settings.interface_scale)}
                on:change={(event) =>
                  setPreference(
                    'interface_scale',
                    Number(event.currentTarget.value) as UiSettings['interface_scale'],
                  )}
              >
                <option value="100">100%</option>
                <option value="110">110%</option>
                <option value="125">125%</option>
              </select>
            </div>
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <span class="label-with-tip">
                <label class="setting-label" for="settings-viewer-background"
                  >Viewer background</label
                >
                <HelpTip
                  label="Viewer background"
                  text="Background behind pictures in the viewer and Compare. Grey is 18% neutral grey for judging brightness and colour, Black and White check edges, and Checkerboard shows transparency. Saved files are unchanged."
                />
              </span>
            </div>
            <div class="setting-control">
              <select
                id="settings-viewer-background"
                value={settings.viewer_background ?? 'checker'}
                on:change={(event) =>
                  setPreference('viewer_background', event.currentTarget.value as ViewerBackground)}
              >
                {#each VIEWER_BACKGROUNDS as option}
                  <option value={option.id}>{option.label}</option>
                {/each}
              </select>
            </div>
          </div>
        {:else if section === 'performance'}
          <h3 class="settings-section-heading">Performance</h3>
          <div class="setting-block settings-block">
            <div class="setting-row">
              <div class="setting-copy">
                <span class="label-with-tip">
                  <label class="setting-label" for="settings-device">Hardware</label>
                  <HelpTip label="Hardware" text={hardwareHelpTip} />
                </span>
                <p class="setting-desc" id="settings-hardware-desc">
                  Which processor runs the models. A model that cannot use your choice runs on the
                  next best one.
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
                    devicePickedManually = true;
                    updateSettings(hardwarePatch(event.currentTarget.value));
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
                  >{refreshing ? 'Refreshing…' : refreshed ? 'Refreshed' : 'Refresh'}</button
                >
              </div>
            </div>
            {#if onnxGpu && !npuSelected}
              <p class="settings-note">
                {#if settings.device_id.startsWith('directml:')}DirectML has not been tested on real
                  hardware yet.{/if}
                The first time a model runs on this GPU, LocalSR checks once that it gives the same result
                as the CPU.
                {#if settings.device_id.startsWith('directml:')}Choose a smaller tile if shared
                  memory is tight.{/if}
              </p>
            {:else if npuSelected}
              <p class="settings-note">{npuNoteText}</p>
            {:else if cpuFaster}
              <p class="settings-note">{cpuFaster}</p>
            {/if}
          </div>

          {#if engines?.supported && !engines.managed_by_store}
            <div class="setting-row">
              <div class="setting-copy">
                <span class="setting-label">Engine</span>
                <p class="setting-desc" id="settings-engine-desc">
                  The inference runtime LocalSR uses on this computer.
                </p>
              </div>
              <div class="engine-value">
                <span class="engine-active-label">{engineDisplayName(engines.active_backend)}</span>
                {#if armLabsBuild}
                  <span class="pill labs" title={LABS_BUILD_TITLE}>Labs</span>
                {/if}
                <button type="button" class="link-button" on:click={onOpenEngineManager}
                  >Change…</button
                >
              </div>
            </div>
          {/if}

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-hardware-presets"
                >Tune Quick &amp; Best presets for your hardware</label
              >
              <p class="setting-desc" id="settings-hardware-presets-desc">
                Scales Quick and Best model picks for CPU, NPU, integrated GPU, or discrete GPU so
                presets stay responsive. Turn off to always pick the catalog's default models.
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
                setPreference('hardware_aware_presets', event.currentTarget.checked)}
            />
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-video-webgl"
                >GPU-accelerated video split comparison</label
              >
              <p class="setting-desc" id="settings-video-webgl-desc">
                Uses WebGL shaders for smooth Before/After video playback. Turn off to force 2D
                canvas rendering if a GPU driver flickers.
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
                setPreference('video_compare_webgl', event.currentTarget.checked)}
            />
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-safe-memory"
                >Safe-memory tiling by default</label
              >
              <p class="setting-desc" id="settings-safe-memory-desc">
                Uses smaller tiles to keep peak GPU and RAM usage low on large photos and videos.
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
              <label class="setting-label" for="settings-low-priority">Run at low priority</label>
              <p class="setting-desc" id="settings-low-priority-desc">
                {#if isMac}
                  Keeps other apps responsive. Jobs take about twice as long.
                {:else if platform === 'linux'}
                  Keeps other apps responsive. Jobs take longer. Switching it off takes full effect
                  the next time the engine starts.
                {:else}
                  Keeps other apps responsive. Jobs take longer.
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
              on:change={(event) => setPreference('low_priority', event.currentTarget.checked)}
            />
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-keep-awake"
                >Keep the computer awake while working</label
              >
              <p class="setting-desc" id="settings-keep-awake-desc">
                Prevents idle sleep until the queue finishes. The display can still sleep.
                <br />Closing the lid still puts the computer to sleep.
              </p>
            </div>
            <input
              id="settings-keep-awake"
              class="switch"
              type="checkbox"
              role="switch"
              aria-describedby="settings-keep-awake-desc"
              checked={settings.keep_awake ?? true}
              on:change={(event) => setPreference('keep_awake', event.currentTarget.checked)}
            />
          </div>
        {:else if section === 'benchmark'}
          <h3 class="settings-section-heading">Benchmark</h3>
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
              <div class="setting-label">Hardware benchmark</div>
              <p class="setting-desc">
                Measures CPU, GPU, and Neural Engine throughput across LocalSR's upscaling and
                cleanup tasks.
              </p>
            </div>
          {/if}
        {:else if section === 'storage'}
          <h3 class="settings-section-heading">Storage</h3>
          {#if portable}
            <!-- Showing the folder changes nothing, so it is not locked while a job runs. -->
            <div class="setting-block settings-block">
              <span class="setting-label">Data folder</span>
              <p class="setting-desc" id="settings-data-folder-desc">
                This is a portable copy. LocalSR keeps its settings, recipes, queue, models,
                engines, logs and caches in this folder beside the app. Results are saved where you
                choose.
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
                <b>Reveal</b>
              </div>
              {#if portable.free_bytes !== null}
                <p class="settings-note">{formatBytes(portable.free_bytes)} free on this drive</p>
              {/if}
            </div>
          {/if}
          <div class="setting-block settings-block">
            <span class="setting-label">Model folder</span>
            <p class="setting-desc" id="settings-model-folder-desc">
              Where downloaded models are stored. Changing it moves installed models there.{portable
                ? ' A folder outside the data folder does not travel with this copy.'
                : ''}
            </p>
            <div class="directory-field">
              <button
                type="button"
                class="directory-hit"
                disabled={settingsLocked || movingModels}
                aria-label={`Model folder ${settings.model_directory || defaultModelDirectory || 'Default folder'}`}
                aria-describedby={lockDescribed('settings-model-folder-desc')}
                on:click={() => void chooseModelFolder()}
              ></button>
              <div class="directory-text">
                <span
                  class="directory-path"
                  title={movingModels
                    ? modelMoveProgress
                      ? `Moving ${modelMoveProgress.moved_files} of ${modelMoveProgress.total_files} files…`
                      : 'Moving files…'
                    : settings.model_directory || defaultModelDirectory || 'Default folder'}
                  >{movingModels
                    ? modelMoveProgress
                      ? `Moving ${modelMoveProgress.moved_files} of ${modelMoveProgress.total_files} files…`
                      : 'Moving files…'
                    : settings.model_directory || defaultModelDirectory || 'Default folder'}</span
                >
              </div>
              <b
                >{movingModels
                  ? modelMoveProgress
                    ? `${Math.round(modelMoveProgress.progress)}%`
                    : '0%'
                  : 'Choose…'}</b
              >
            </div>
            {#if movingModels}
              <Progress
                class="download-progress"
                gap="var(--space-3)"
                value={(modelMoveProgress?.progress ?? 0) / 100}
                label="Moving models"
              />
            {:else if !modelDirectoryMissing && settings.model_directory}
              <div class="eyebrow-actions">
                <button
                  type="button"
                  class="link-button"
                  disabled={settingsLocked}
                  on:click={() => void resetModelFolder()}>Reset to default</button
                >
              </div>
            {/if}
          </div>

          <div class="setting-block settings-block">
            <span class="setting-label">External FFmpeg</span>
            <p class="setting-desc" id="settings-ffmpeg-desc">
              {#if system}
                Optional. On this computer, H.264 and HEVC videos open and export through {system.label}'s
                own codecs. FFmpeg is only needed for other formats (WMV, DivX, FLV) and for
                H.264/HEVC in MKV; one found on this computer is used automatically.
              {:else}
                Optional. An FFmpeg found on this computer is used automatically; select one here to
                use a different build. It is needed for H.264/HEVC export and for opening most phone
                and camera videos.
              {/if}
              LocalSR never downloads or bundles FFmpeg.
            </p>
            <div class="directory-field">
              <button
                id="settings-ffmpeg"
                type="button"
                class="directory-hit"
                disabled={settingsLocked}
                data-autofocus={focusTarget === 'ffmpeg' ? '' : undefined}
                aria-label="Choose FFmpeg"
                aria-describedby={lockDescribed('settings-ffmpeg-desc')}
                on:click={() => void pickFFmpeg()}
              ></button>
              <div class="directory-text">
                <span class="directory-path"
                  ><FileName
                    name={settings.external_ffmpeg_path ||
                      (foundFfmpeg.length ? `Found automatically: ${foundFfmpeg[0]}` : 'Not used')}
                  /></span
                >
              </div>
              <b>Choose…</b>
            </div>
            <div class="eyebrow-actions">
              <button
                type="button"
                class="button"
                disabled={settingsLocked}
                on:click={() => void findFFmpeg()}>Find installed</button
              >
              {#if settings.external_ffmpeg_path}
                <button
                  type="button"
                  class="link-button"
                  disabled={settingsLocked}
                  on:click={() => updateSettings({ external_ffmpeg_path: '' })}>Don’t use</button
                >
              {/if}
            </div>
            {#if ffmpegNote}
              <p class="settings-note" role="status">{ffmpegNote}</p>
            {/if}
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <span class="setting-label"
                >Model cache · {cacheSize === null
                  ? 'unavailable'
                  : cacheSize === 0
                    ? '0 B'
                    : formatBytes(cacheSize)}</span
              >
              <p class="setting-desc" id="settings-cache-desc">
                Compiled copies of models that make later runs start faster. Clearing is safe; they
                are rebuilt on the next run.
              </p>
            </div>
            <button
              type="button"
              class="button"
              aria-describedby={lockDescribed('settings-cache-desc')}
              disabled={cacheBusy || cacheSize === null || settingsLocked}
              on:click={() => void clearCache()}>Clear cache</button
            >
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-auto-cache"
                >Remove unused caches automatically</label
              >
              <p class="setting-desc" id="settings-auto-cache-desc">
                Removes compiled model copies not used for 30 days, and the oldest ones above 5 GB,
                when LocalSR starts.
              </p>
            </div>
            <input
              id="settings-auto-cache"
              class="switch"
              type="checkbox"
              role="switch"
              aria-describedby="settings-auto-cache-desc"
              checked={settings.auto_cache_cleanup ?? true}
              on:change={(event) =>
                setPreference('auto_cache_cleanup', event.currentTarget.checked)}
            />
          </div>
        {:else if section === 'privacy'}
          <h3 class="settings-section-heading">{storeBuild ? 'Privacy' : 'Privacy & updates'}</h3>
          {#if !storeBuild}
            <div class="setting-row">
              <div class="setting-copy">
                <span class="label-with-tip">
                  <label class="setting-label" for="settings-check-updates"
                    >Check for updates when LocalSR starts</label
                  >
                  <HelpTip
                    label="Check for updates when LocalSR starts"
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
                checked={activeUpdateStatus.configured &&
                  (settings.check_updates_at_launch ?? true)}
                on:change={(event) =>
                  setPreference('check_updates_at_launch', event.currentTarget.checked)}
              />
            </div>

            <div class="setting-row">
              <div class="setting-copy">
                <span class="label-with-tip">
                  <label class="setting-label" for="settings-anonymous-count"
                    >Send an anonymous count with each update check</label
                  >
                  <HelpTip
                    label="Send an anonymous count with each update check"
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
                checked={activeUpdateStatus.configured &&
                  (settings.anonymous_update_count ?? false)}
                on:change={(event) =>
                  setPreference('anonymous_update_count', event.currentTarget.checked)}
              />
            </div>
            {#if !activeUpdateStatus.configured}
              <p class="settings-note" id="settings-no-feed">
                This build was made without an update feed, so these two stay off. LocalSR from the
                website checks for updates as set here.
              </p>
            {/if}
          {/if}

          {#if !storeBuild}
            <div class="setting-row">
              <div class="setting-copy">
                <span class="setting-label" id="settings-software-update-label"
                  >Software update</span
                >
                <p class="setting-desc" id="settings-software-update-desc">
                  {portable
                    ? 'Checks for a new version. A portable copy is updated by hand with the new zip from the download page.'
                    : 'Opens the updater, where you also choose the release channel.'}
                </p>
              </div>
              <button
                type="button"
                class="button"
                aria-describedby="settings-software-update-desc"
                on:click={onOpenUpdates}>Check for Updates…</button
              >
            </div>
          {/if}

          <div class="setting-row">
            <div class="setting-copy">
              <span class="label-with-tip">
                <label class="setting-label" for="settings-crash-reports"
                  >Offer to report crashes</label
                >
                <HelpTip label="Offer to report crashes" text={privacy.crashReports.full} />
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
              on:change={(event) => setPreference('crash_reports', event.currentTarget.checked)}
            />
          </div>

          {#if appVersion}
            <div class="setting-row">
              <div class="setting-copy">
                <span class="setting-label">Version</span>
              </div>
              <div class="engine-value">
                <span class="engine-active-label"
                  >{appVersion}{#if armLabsBuild}{' '}· Windows on ARM{/if}</span
                >
                {#if armLabsBuild}
                  <span class="pill labs" title={LABS_BUILD_TITLE}>Labs</span>
                {/if}
              </div>
            </div>
          {/if}
        {:else if section === 'labs' && labsShown}
          <h3 class="settings-section-heading">Labs</h3>
          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-suggestions">Suggestions</label>
              <p class="setting-desc" id="settings-suggestions-desc">
                Inspects photos and videos for content domain, scale, faces, noise, compression,
                blur, low light, and video scan or shake to suggest a full recipe. Nothing changes
                until you press Use.
              </p>
            </div>
            <input
              id="settings-suggestions"
              class="switch"
              type="checkbox"
              role="switch"
              aria-label="Suggestions"
              aria-describedby="settings-suggestions-desc"
              checked={settings.suggestions ?? false}
              on:change={(event) => setPreference('suggestions', event.currentTarget.checked)}
            />
          </div>

          <div class="setting-row">
            <div class="setting-copy">
              <label class="setting-label" for="settings-auto-recipe-open"
                >Run Suggest automatically on open</label
              >
              <p class="setting-desc" id="settings-auto-recipe-open-desc">
                {settings.suggestions
                  ? 'Automatically inspects each newly opened photo or video without clicking Suggest first. Still waits for Use before changing settings.'
                  : 'Turn on Suggestions above to inspect newly opened files automatically.'}
              </p>
            </div>
            <input
              id="settings-auto-recipe-open"
              class="switch"
              type="checkbox"
              role="switch"
              aria-label="Run Suggest automatically on open"
              aria-describedby="settings-auto-recipe-open-desc"
              disabled={!settings.suggestions}
              checked={Boolean(settings.suggestions && settings.auto_recipe_on_open)}
              on:change={(event) =>
                setPreference('auto_recipe_on_open', event.currentTarget.checked)}
            />
          </div>
        {/if}
      </div>
    </div>

    <div class="settings-footer">
      {#if movingModels}
        <span class="settings-footer-note" role="status">Wait for the model move to finish.</span>
      {/if}
      <button type="button" class="button primary" disabled={movingModels} on:click={requestClose}
        >Done</button
      >
    </div>
  </div>
</div>

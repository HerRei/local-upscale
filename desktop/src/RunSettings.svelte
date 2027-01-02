<script lang="ts">
  import { onDestroy } from 'svelte';
  import HelpTip from './HelpTip.svelte';
  import {
    automaticHardwareDevice,
    autoSkippedCrashedNote,
    cpuFasterNote,
    gpuFallbackNote,
    groupedHardware,
    hardwareHelpText,
    optionLabel,
  } from './lib/hardwareRoutes';
  import { t } from './lib/i18n';
  import { hardwareChoices, hardwarePreferencePatch, selectedHardware } from './lib/neuralEngine';
  import { speedChoice, speedModeEffects } from './lib/speedModes';
  import { detectPlatform } from './lib/platform';
  import { editingDevices, editDevice, editRunsOnCpu } from './lib/editing';
  import type {
    AppSnapshot,
    CapabilityInfo,
    CatalogModel,
    EditModel,
    SpeedMode,
    UiSettings,
  } from './lib/types';

  export let settings: UiSettings;
  export let selectedModel: CatalogModel | undefined;
  export let cpuEditModel: EditModel | undefined = undefined;
  export let capabilities: CapabilityInfo;
  export let build: AppSnapshot['build'] = undefined;
  export let usingTemporalVideo: boolean;
  /** The chosen model works in tiles of its own (Kandinsky ImageSR), as a video model does. */
  export let ownTiles = false;

  $: ownEngine = usingTemporalVideo || ownTiles;
  export let updateSettings: (patch: Partial<UiSettings>) => void;
  /** The saved defaults from Settings; hardware and low priority here apply to this session. */
  export let defaults: UiSettings | undefined = undefined;
  export let onUseDefaults: () => void = () => undefined;
  /** Resolves true when the host took the request, false when it refused (and said so). */
  export let refreshCapabilities: () => Promise<boolean>;
  export let disabled = false;

  const platform = detectPlatform();
  let devicePickedManually = false;

  // ONNX Runtime GPU routes always run FP32, whatever the saved precision says.
  $: onnxGpu =
    settings.device_id.startsWith('directml:') || settings.device_id.startsWith('openvino:');
  $: npuSelected = capabilities.devices.some(
    (device) => device.id === settings.device_id && device.type === 'npu',
  );
  // An NPU computes in FP16 whatever the saved precision says; a model it does not
  // run goes to the CPU, which runs FP32.
  $: npuRunning =
    npuSelected && selectedHardware(settings, capabilities, selectedModel) === settings.device_id;

  // Speed changes what Auto picks on a GPU (FP16 or FP32, Neural Engine or not). The engine
  // says per device whether Faster and Finest change anything there (none on the CPU, an ONNX
  // Runtime GPU route, an NPU or an Intel GPU; on NVIDIA past Turing only Finest, and only with
  // the TensorRT pack). An older engine does not say: then only those routes are fixed.
  $: speedEffects = speedModeEffects(capabilities, settings.device_id, onnxGpu || npuSelected);
  $: speedFixed = !speedEffects.faster && !speedEffects.finest;
  $: speedValue = speedChoice(settings.speed_mode, speedEffects);

  $: automaticDevice =
    settings.task === 'edit' || ownEngine ? undefined : automaticHardwareDevice(capabilities);

  function hardwareGroupsFor(
    choice: UiSettings,
    model: EditModel | undefined,
    automaticLabel?: string,
  ) {
    return groupedHardware(
      choice.task === 'edit'
        ? editingDevices(capabilities, model)
        : ownEngine
          ? capabilities.devices
          : hardwareChoices(capabilities, selectedModel),
      automaticLabel,
    );
  }

  function hardwareValueFor(
    choice: UiSettings,
    model: EditModel | undefined,
    automatic?: string,
  ): string {
    return choice.task === 'edit'
      ? ((editRunsOnCpu(model)
          ? editingDevices(capabilities, model)[0]
          : editDevice(capabilities, choice)
        )?.id ?? '')
      : ownEngine
        ? choice.device_id
        : automatic && choice.automatic_device
          ? 'auto'
          : selectedHardware(choice, capabilities, selectedModel);
  }

  $: hardwareGroups = hardwareGroupsFor(
    settings,
    cpuEditModel,
    automaticDevice ? $t('settings.performance.hardware.automatic') : undefined,
  );
  $: hardwareValue = hardwareValueFor(settings, cpuEditModel, automaticDevice);
  // A long entry (a GPU with its route) takes the row's full width, so the closed menu shows
  // the whole name and route instead of cutting them.
  $: hardwareStacked = hardwareGroups.some((group) =>
    group.options.some((option) => option.label.length > 22),
  );
  $: defaultHardware = defaults
    ? optionLabel(hardwareGroups, hardwareValueFor(defaults, cpuEditModel, automaticDevice)) ||
      hardwareValueFor(defaults, cpuEditModel, automaticDevice)
    : '';
  $: hardwareDiffers =
    Boolean(defaults) &&
    hardwareValueFor(defaults!, cpuEditModel, automaticDevice) !== hardwareValue;
  $: priorityDiffers =
    Boolean(defaults) && Boolean(defaults!.low_priority) !== Boolean(settings.low_priority);
  $: hardwareHelpTip = hardwareHelpText(capabilities, platform, build, $t);
  $: cpuFaster =
    devicePickedManually || hardwareDiffers
      ? ''
      : cpuFasterNote(
          capabilities,
          hardwareValue === 'auto' ? settings.device_id : hardwareValue,
          $t,
        );
  $: skippedCrashed =
    devicePickedManually || hardwareDiffers
      ? ''
      : autoSkippedCrashedNote(
          capabilities,
          Boolean(settings.automatic_device),
          $t,
          selectedModel?.architecture,
        );
  $: gpuFallback =
    devicePickedManually && capabilities.gpu_fallback?.reason !== 'legacy_macos'
      ? ''
      : gpuFallbackNote(capabilities, $t);
  $: pressureLabel = (() => {
    const level = capabilities.system_memory_pressure_level;
    if (level === 'unknown') return $t('runSettings.memory.hardwareReady');
    const levelText =
      level === 'low'
        ? $t('runSettings.memory.levelLow')
        : level === 'moderate'
          ? $t('runSettings.memory.levelModerate')
          : level === 'high'
            ? $t('runSettings.memory.levelHigh')
            : level;
    return $t('runSettings.memory.pressureLevel', { level: levelText });
  })();

  let refreshing = false;
  let refreshed = false;
  let refreshedTimer: ReturnType<typeof setTimeout> | undefined;

  // The line says so for a moment once the host has taken the request; a refusal shows the
  // host's own message instead and no confirmation.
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

  onDestroy(() => clearTimeout(refreshedTimer));
</script>

<div class="run-settings" class:locked={disabled}>
  <div class="field-row" class:stacked={hardwareStacked}>
    <span class="label-with-tip">
      <label for="device">{$t('settings.performance.hardware.label')}</label><HelpTip
        label={$t('settings.performance.hardware.label')}
        text={hardwareHelpTip}
      />
    </span><select
      id="device"
      disabled={disabled || Boolean(cpuEditModel)}
      title={skippedCrashed ||
        gpuFallback ||
        cpuFaster ||
        optionLabel(hardwareGroups, hardwareValue) ||
        undefined}
      value={hardwareValue}
      on:change={(event) => {
        devicePickedManually = event.currentTarget.value !== 'auto';
        updateSettings(
          settings.task === 'edit' || ownEngine
            ? {
                device_id: event.currentTarget.value,
                ...(settings.automatic_device ? { automatic_device: false } : {}),
              }
            : {
                ...hardwarePreferencePatch(
                  event.currentTarget.value,
                  automaticDevice,
                  selectedModel,
                ),
                ...(settings.automatic_device && event.currentTarget.value !== 'auto'
                  ? { automatic_device: false }
                  : {}),
              },
        );
      }}
    >
      {#each hardwareGroups as group}{#if group.options.length > 1}<optgroup label={group.name}>
            {#each group.options as option}<option value={option.id}>{option.label}</option>{/each}
          </optgroup>{:else}<option value={group.options[0].id}>{group.name}</option>{/if}{/each}
    </select>
  </div>
  <!-- Not an <input> or <label>: this stays clickable and full-strength while a job locks the settings above. -->
  <div class="check-line">
    <span
      id="low-priority"
      role="checkbox"
      tabindex="0"
      aria-checked={Boolean(settings.low_priority)}
      class="check-row live-setting"
      on:click={() => updateSettings({ low_priority: !settings.low_priority })}
      on:keydown={(event) => {
        if (event.key === ' ' || event.key === 'Enter') {
          event.preventDefault();
          updateSettings({ low_priority: !settings.low_priority });
        }
      }}
    >
      <span class="live-checkbox" class:checked={Boolean(settings.low_priority)} aria-hidden="true"
      ></span><span class="live-setting-label">{$t('settings.performance.lowPriority.label')}</span>
    </span><HelpTip
      label={$t('settings.performance.lowPriority.label')}
      text={platform === 'linux'
        ? $t('runSettings.lowPriority.tipLinux')
        : $t('runSettings.lowPriority.tip')}
    />
  </div>
  {#if hardwareDiffers || priorityDiffers}
    <p class="model-description" id="advanced-session-choice">
      {$t('runSettings.sessionOnly', {
        defaults: [
          hardwareDiffers ? defaultHardware : '',
          priorityDiffers
            ? defaults?.low_priority
              ? $t('runSettings.priorityLow')
              : $t('runSettings.priorityNormal')
            : '',
        ]
          .filter(Boolean)
          .join(', '),
      })}
      <button type="button" class="link-button" {disabled} on:click={onUseDefaults}>
        {$t('runSettings.useDefault')}
      </button>
    </p>
  {/if}
  {#if settings.task !== 'edit'}
    <div class="field-row">
      <span class="label-with-tip">
        <label for="speed-mode">{$t('runSettings.speed.label')}</label><HelpTip
          label={$t('runSettings.speed.label')}
          text={$t('runSettings.speed.tip')}
        />
      </span><select
        id="speed-mode"
        disabled={disabled || speedFixed}
        title={speedFixed ? $t('runSettings.speed.fixed') : undefined}
        value={speedValue}
        on:change={(event) =>
          updateSettings({ speed_mode: event.currentTarget.value as SpeedMode })}
      >
        <option value="faster" disabled={!speedEffects.faster}>
          {$t('runSettings.speed.faster')}
        </option><option value="balanced">
          {$t('runSettings.speed.balanced')}
        </option><option value="finest" disabled={!speedEffects.finest}>
          {$t('runSettings.speed.finest')}
        </option>
      </select>
    </div>
  {/if}
  {#if !ownEngine && settings.task !== 'edit'}
    <div class="field-grid">
      <div>
        <label for="tile-size">{$t('performance.live.tile')}</label><HelpTip
          label={$t('performance.live.tile')}
          text={$t('runSettings.tile.tip')}
        /><select
          id="tile-size"
          {disabled}
          value={settings.tile_size}
          on:change={(event) => updateSettings({ tile_size: Number(event.currentTarget.value) })}
        >
          {#each [64, 128, 192, 256, 384, 512] as size}<option value={size}>{size}</option>{/each}
        </select>
      </div>
      <div>
        <label for="halo-size">{$t('runSettings.halo.label')}</label><HelpTip
          label={$t('runSettings.halo.label')}
          text={$t('runSettings.halo.tip')}
        /><select
          id="halo-size"
          {disabled}
          value={settings.halo}
          on:change={(event) => updateSettings({ halo: Number(event.currentTarget.value) })}
        >
          {#each [8, 16, 32, 64] as halo}<option value={halo}>{halo}</option>{/each}
        </select>
      </div>
      <div>
        <label for="precision">{$t('runSettings.precision.label')}</label><HelpTip
          label={$t('runSettings.precision.label')}
          text={$t('runSettings.precision.tip')}
        /><select
          id="precision"
          disabled={disabled ||
            onnxGpu ||
            (settings.task === 'video' && settings.video_hdr_mode === 'preserve')}
          value={npuRunning ? 'fp16' : onnxGpu ? 'fp32' : settings.precision}
          on:change={(event) => updateSettings({ precision: event.currentTarget.value })}
        >
          <option value="auto">{$t('recipes.precision.auto')}</option><option value="fp32">
            FP32
          </option><option value="fp16"> FP16 </option>
        </select>
      </div>
    </div>
  {/if}
  {#if !ownEngine && settings.task !== 'edit'}<div class="check-line">
      <label class="check-row">
        <input
          type="checkbox"
          {disabled}
          checked={settings.safe_memory}
          on:change={(event) => updateSettings({ safe_memory: event.currentTarget.checked })}
        />
        {$t('runSettings.safeMemory.label')}
      </label><HelpTip
        label={$t('runSettings.safeMemory.label')}
        text={$t('runSettings.safeMemory.tip')}
      />
    </div>{/if}
  <slot />
  <div class="hardware-card">
    <span class="label-with-tip">
      {pressureLabel}<HelpTip
        label={$t('performance.live.memoryPressure')}
        text={$t('runSettings.memory.pressureTip')}
      />
    </span><!-- Not a <button>: this stays usable while the settings above are locked. The wider
         word is laid out hidden, so the line does not move when the label changes. -->
    <span
      role="button"
      tabindex="0"
      class="memory-refresh"
      aria-disabled={refreshing}
      on:click={refresh}
      on:keydown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          void refresh();
        }
      }}
    >
      <span class="refresh-ghost" aria-hidden="true">
        {$t('settings.performance.hardware.refreshed')}
      </span><span class="refresh-now">
        {refreshed
          ? $t('settings.performance.hardware.refreshed')
          : $t('settings.performance.hardware.refresh')}
      </span>
    </span><span class="visually-hidden" role="status" aria-live="polite">
      {refreshed ? $t('runSettings.memory.refreshedAnnouncement') : ''}
    </span>
    <!-- Without a reading there is no share to show, and a minimum-width stub would read as one. -->
    {#if capabilities.system_memory_pressure_level !== 'unknown'}
      <div class="meter-clip">
        <i style={`width:${Math.max(3, capabilities.system_memory_pressure_percent)}%`}></i>
      </div>
    {/if}
  </div>
</div>

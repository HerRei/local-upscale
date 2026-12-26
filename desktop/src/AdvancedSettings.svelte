<script lang="ts">
  import { tick } from 'svelte';
  import HelpTip from './HelpTip.svelte';
  import RunSettings from './RunSettings.svelte';
  import SaveDestination from './SaveDestination.svelte';
  import {
    editDevice,
    editExpert,
    editExpertChanges,
    editFamilyLabel,
    editOnCpuRoute,
    editRecommendedSize,
    editRunsOnCpu,
    editSizeAssessment,
    editSizeFor,
    editVramOptions,
  } from './lib/editing';
  import { t, type Translator } from './lib/i18n';
  import type {
    CapabilityInfo,
    EditModel,
    EditPlacement,
    EditSpeed,
    UiSettings,
  } from './lib/types';

  export let settings: UiSettings;
  export let editModel: EditModel | undefined = undefined;
  export let editMemoryPreview: import('./lib/editing').EditMemoryPreview | null | undefined =
    undefined;
  export let editingDevice: import('./lib/types').DeviceInfo | undefined = undefined;
  /** The speed an edit runs, null when the Quality row is not offered. */
  export let speed: EditSpeed | null = null;
  /** The speed add-on of the chosen model; its steps are what Quick runs. */
  export let addon: EditModel | undefined = undefined;
  /** Summed file sizes of active user LoRA adapters, for static size recommendations. */
  export let extraLoraBytes = 0;
  export let capabilities: CapabilityInfo;
  export let updateSettings: (patch: Partial<UiSettings>) => void;
  export let chooseOutput: () => Promise<void>;
  /** The saved defaults from Settings; hardware and low priority here apply to this session. */
  export let defaults: UiSettings | undefined = undefined;
  export let onUseDefaults: () => void = () => undefined;
  /** Resolves true when the host took the request, false when it refused (and said so). */
  export let refreshCapabilities: () => Promise<boolean>;
  export let features: string[] = [];
  export let liveAvailableRam = 0;
  export let mediaId: string | null = null;

  $: placementOptions = [
    { value: 'auto' as EditPlacement, label: $t('settings.general.previewPatch.auto') },
    { value: 'gpu' as EditPlacement, label: 'GPU' },
    { value: 'cpu' as EditPlacement, label: 'CPU' },
  ];

  let advanced = false;
  let expertOpen = false;
  let expertCard: HTMLDivElement | undefined;
  let expertHit: HTMLButtonElement | undefined;
  let expertDone: HTMLButtonElement | undefined;
  let textEncoderGroup: HTMLDivElement | undefined;

  $: device = editingDevice ?? editDevice(capabilities, settings);
  $: expert = editExpert(settings, editModel, device, features);
  $: expertChanges = editExpertChanges(expert, $t);
  $: quick = speed === 'lightning' && Boolean(addon);
  $: quickSteps = addon?.default_steps ?? 4;
  $: editRecommended = editRecommendedSize(
    editModel,
    capabilities,
    device,
    expert,
    quick ? addon : undefined,
    extraLoraBytes,
  );
  $: editSizeShown = editSizeFor(settings.edit_max_dimension, editRecommended, expert);
  $: sizeAssessments = [512, 768, 1024].map((size) =>
    editSizeAssessment(
      editModel,
      capabilities,
      device,
      size,
      expert,
      quick ? addon : undefined,
      liveAvailableRam,
      extraLoraBytes,
    ),
  );
  $: hasPlacement = Boolean(device) && features.includes('edit_placement');
  $: hasExpert = Boolean(device) && features.includes('edit_expert');
  $: isMac = device?.id === 'mps';
  // FLUX.2 klein 4B and FLUX.3 klein: Automatic puts the text encoder and the VAE on a Mac's GPU
  // when they fit (core/edit_memory.py UNIFIED_STAGED_GPU_FAMILIES); Qwen keeps them on the CPU.
  $: macStaged =
    isMac && ['flux2-klein-4b', 'flux-3-image-klein'].includes(editModel?.family ?? '');
  // A CPU-only bundle (Mage-Flow) runs on the CPU on every computer: its parts stay there.
  $: cpuOnly = editRunsOnCpu(editModel);
  // FLUX.2 klein 4B where no GPU can edit: on the CPU here, not on every computer.
  $: cpuRoute = editOnCpuRoute(editModel);
  $: cpuModel = cpuRoute ? editFamilyLabel(editModel?.family ?? '') : 'Mage-Flow';
  $: cpuTitle = cpuRoute
    ? $t('edit.expert.cpuFallbackTitle', { model: cpuModel })
    : $t('edit.expert.mageFlowCpuTitle');
  $: vramOptions = editVramOptions(device, $t);
  $: displayedTextEncoder = cpuOnly ? ('cpu' as const) : expert.textEncoder;
  $: displayedVae = cpuOnly ? ('cpu' as const) : expert.vae;
  $: expertSummary = cpuOnly
    ? [$t('edit.expert.runsOnCpu'), ...expertChanges].join(' · ')
    : expertChanges.length
      ? expertChanges.join(' · ')
      : $t('settings.general.previewPatch.auto');

  function editSizeOptionLabel(item: (typeof sizeAssessments)[number], tr: Translator): string {
    if (item.size <= editRecommended) {
      return tr('edit.advanced.sizeLongestEdge', { px: item.size });
    }
    if (expert.allowAnySize) return tr('edit.advanced.sizeMayNotFit', { px: item.size });
    if (isMac) return tr('edit.advanced.sizeNeedsMoreMemory', { px: item.size });
    if (item.system.exceedsTotal || item.system.exceedsShare) {
      return tr('edit.advanced.sizeNeedsMoreSystemMemory', { px: item.size });
    }
    return tr('edit.advanced.sizeNeedsMoreGpuMemory', { px: item.size });
  }

  async function openExpert(): Promise<void> {
    expertOpen = true;
    await tick();
    if (cpuOnly) {
      expertDone?.focus();
    } else {
      textEncoderGroup
        ?.querySelector<HTMLButtonElement>('button[role="radio"][aria-checked="true"]')
        ?.focus();
    }
    expertCard?.scrollIntoView?.({ block: 'nearest' });
  }

  async function closeExpert(): Promise<void> {
    expertOpen = false;
    await tick();
    expertHit?.focus();
  }

  function placementKeydown(event: KeyboardEvent): void {
    const step =
      event.key === 'ArrowRight' || event.key === 'ArrowDown'
        ? 1
        : event.key === 'ArrowLeft' || event.key === 'ArrowUp'
          ? -1
          : 0;
    if (!step && event.key !== 'Home' && event.key !== 'End') return;
    const button = event.currentTarget as HTMLButtonElement;
    const group = button.closest('[role="radiogroup"]');
    if (!group) return;
    const buttons = Array.from(
      group.querySelectorAll<HTMLButtonElement>('button[role="radio"]:not(:disabled)'),
    );
    if (!buttons.length) return;
    event.preventDefault();
    const current = buttons.indexOf(button);
    const nextIndex =
      event.key === 'Home'
        ? 0
        : event.key === 'End'
          ? buttons.length - 1
          : ((current < 0 ? 0 : current) + step + buttons.length) % buttons.length;
    buttons[nextIndex].focus();
    buttons[nextIndex].click();
  }
</script>

<section class="control-section">
  <button class="disclosure" on:click={() => (advanced = !advanced)}>
    <span>{$t('edit.advanced.heading')}</span><b aria-hidden="true">
      <svg
        viewBox="0 0 12 12"
        width="10"
        height="10"
        fill="none"
        stroke="currentColor"
        stroke-width="1.5"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <path d={advanced ? 'M3 7.5 6 4.5 9 7.5' : 'M3 4.5 6 7.5 9 4.5'} />
      </svg>
    </b><small>{$t('edit.advanced.summary')}</small>
  </button>
  {#if advanced}
    <div class="advanced-controls">
      <div class="field-row">
        <span class="label-with-tip">
          <label for="edit-size">{$t('modelLibrary.fact.editSize')}</label><HelpTip
            label={$t('modelLibrary.fact.editSize')}
            text={hasExpert && !isMac
              ? $t('edit.advanced.sizeTip')
              : $t('edit.advanced.sizeTipNoExpert')}
          />
        </span><select
          id="edit-size"
          value={editMemoryPreview !== undefined ? settings.edit_max_dimension : editSizeShown}
          on:change={(event) =>
            updateSettings({ edit_max_dimension: Number(event.currentTarget.value) })}
        >
          {#if editMemoryPreview !== undefined}
            <option value={0}>
              {editMemoryPreview?.plan && !settings.edit_max_dimension
                ? $t('edit.advanced.sizeAutoWithPx', { px: editMemoryPreview.plan.max_dimension })
                : $t('settings.general.previewPatch.auto')}
            </option>
            {#each [512, 768, 1024] as size (size)}
              <option
                value={size}
                disabled={size !== settings.edit_max_dimension &&
                  !editMemoryPreview?.sizes.includes(size)}
              >
                {size} px
              </option>
            {/each}
          {:else}
            {#each sizeAssessments as item (item.size)}<option
                value={item.size}
                disabled={!expert.allowAnySize && item.size > editRecommended}
              >
                {editSizeOptionLabel(item, $t)}
              </option>{/each}
          {/if}
        </select>
      </div>
      <div class="field-grid">
        <div>
          <label for="edit-steps">{$t('recipes.stepsAria')}</label><HelpTip
            label={$t('recipes.stepsAria')}
            text={addon
              ? `${$t('edit.advanced.stepsTipBase')} ${$t('edit.advanced.stepsTipLightning', { steps: quickSteps })}`
              : $t('edit.advanced.stepsTipBase')}
          /><input
            id="edit-steps"
            type="number"
            min="1"
            max="60"
            disabled={quick}
            title={quick
              ? $t('edit.advanced.stepsLightningTitle', { steps: quickSteps })
              : undefined}
            value={quick ? quickSteps : settings.edit_steps || editModel?.default_steps || 40}
            on:change={(event) =>
              updateSettings({
                edit_steps: Math.min(
                  60,
                  Math.max(1, Math.round(Number(event.currentTarget.value)) || 40),
                ),
              })}
          />
        </div>
        <div>
          <label for="edit-seed">{$t('output.name.part.seed')}</label><HelpTip
            label={$t('output.name.part.seed')}
            text={$t('edit.advanced.seedTip')}
          /><input
            id="edit-seed"
            type="number"
            min="0"
            max="2147483647"
            value={settings.edit_seed}
            on:change={(event) =>
              updateSettings({
                edit_seed: Math.min(
                  2147483647,
                  Math.max(0, Math.round(Number(event.currentTarget.value)) || 0),
                ),
              })}
          />
        </div>
      </div>
      <p class="model-description">
        {#if quick}{$t('edit.advanced.descLightning', {
            steps: quickSteps,
          })}{:else if editModel}{$t('edit.advanced.descTuned', {
            model: editModel.name,
            steps: editModel.default_steps,
          })}{:else}{$t('edit.advanced.descDefault')}{/if}
        {$t('edit.advanced.descRepeat')}
      </p>
      <SaveDestination
        outputDirectory={settings.output_directory}
        {chooseOutput}
        {settings}
        {updateSettings}
        {mediaId}
      />
      <RunSettings
        {settings}
        cpuEditModel={editMemoryPreview?.plan && cpuOnly ? editModel : undefined}
        selectedModel={undefined}
        {capabilities}
        usingTemporalVideo={false}
        {updateSettings}
        {defaults}
        {onUseDefaults}
        {refreshCapabilities}
      >
        {#if hasPlacement}
          <div class="expert-card" bind:this={expertCard}>
            {#if !expertOpen}
              <div class="directory-field">
                <button
                  bind:this={expertHit}
                  id="edit-expert"
                  type="button"
                  class="directory-hit"
                  aria-expanded="false"
                  aria-label={$t('edit.expert.changeAria', { summary: expertSummary })}
                  on:click={openExpert}
                ></button>
                <div class="directory-text">
                  <span class="label-with-tip">
                    <small>{$t('edit.expert.label')}</small><HelpTip
                      label={$t('edit.expert.label')}
                      text={$t('edit.expert.tip')}
                    />
                  </span><span
                    class="directory-path expert-summary"
                    class:changed={expertChanges.length > 0}
                  >
                    {expertSummary}
                  </span>
                </div>
                <b>{$t('settings.performance.engine.change')}</b>
              </div>
            {:else}
              <!-- svelte-ignore a11y-no-static-element-interactions -->
              <div
                class="expert-editor"
                on:keydown={(event) => {
                  if (event.key === 'Escape') {
                    event.preventDefault();
                    event.stopPropagation();
                    void closeExpert();
                  }
                }}
              >
                <div class="name-editor-head">
                  <span class="label-with-tip">
                    <small>{$t('edit.expert.label')}</small><HelpTip
                      label={$t('edit.expert.label')}
                      text={$t('edit.expert.tip')}
                    />
                  </span>
                  <button
                    bind:this={expertDone}
                    id="edit-expert-done"
                    type="button"
                    class="link-button"
                    on:click={closeExpert}
                  >
                    {$t('settings.footer.done')}
                  </button>
                </div>
                <div class="expert-grid">
                  <div class="expert-row">
                    <span class="label-with-tip">
                      <span class="field-label" id="edit-text-encoder-label">
                        {$t('customEditModel.role.textEncoder')}
                      </span><HelpTip
                        label={$t('customEditModel.role.textEncoder')}
                        text={cpuOnly
                          ? $t('edit.expert.textEncoderCpuTip', { model: cpuModel })
                          : macStaged
                            ? $t('edit.expert.textEncoderMacStagedTip')
                            : isMac
                              ? $t('edit.expert.textEncoderMacTip')
                              : $t('edit.expert.textEncoderGpuTip')}
                      />
                    </span>
                    <div
                      bind:this={textEncoderGroup}
                      id="edit-text-encoder"
                      class="seg-inline placement"
                      role="radiogroup"
                      aria-labelledby="edit-text-encoder-label"
                      title={cpuOnly ? cpuTitle : undefined}
                    >
                      {#each placementOptions as option (option.value)}
                        {@const chosen = displayedTextEncoder === option.value}
                        <button
                          type="button"
                          role="radio"
                          aria-checked={chosen}
                          tabindex={chosen ? 0 : -1}
                          class:active={chosen}
                          disabled={cpuOnly}
                          title={cpuOnly ? cpuTitle : undefined}
                          on:keydown={placementKeydown}
                          on:click={() => updateSettings({ edit_text_encoder: option.value })}
                        >
                          {option.label}
                        </button>
                      {/each}
                    </div>
                  </div>
                  <div class="expert-row">
                    <span class="label-with-tip">
                      <span class="field-label" id="edit-vae-label">VAE</span><HelpTip
                        label="VAE"
                        text={cpuOnly
                          ? $t('edit.expert.vaeCpuTip', { model: cpuModel })
                          : macStaged
                            ? $t('edit.expert.vaeMacStagedTip')
                            : isMac
                              ? $t('edit.expert.vaeMacTip')
                              : $t('edit.expert.vaeGpuTip')}
                      />
                    </span>
                    <div
                      id="edit-vae"
                      class="seg-inline placement"
                      role="radiogroup"
                      aria-labelledby="edit-vae-label"
                      title={cpuOnly ? cpuTitle : undefined}
                    >
                      {#each placementOptions as option (option.value)}
                        {@const chosen = displayedVae === option.value}
                        <button
                          type="button"
                          role="radio"
                          aria-checked={chosen}
                          tabindex={chosen ? 0 : -1}
                          class:active={chosen}
                          disabled={cpuOnly}
                          title={cpuOnly ? cpuTitle : undefined}
                          on:keydown={placementKeydown}
                          on:click={() => updateSettings({ edit_vae: option.value })}
                        >
                          {option.label}
                        </button>
                      {/each}
                    </div>
                  </div>
                  {#if hasExpert && !isMac && !cpuOnly}
                    <div class="expert-row">
                      <span class="label-with-tip">
                        <label for="edit-vram-limit">
                          {$t('enhance.fix.memoryKindGpu')}
                        </label><HelpTip
                          label={$t('enhance.fix.memoryKindGpu')}
                          text={$t('edit.expert.vramTip')}
                        />
                      </span><select
                        id="edit-vram-limit"
                        value={expert.vramLimitMb}
                        on:change={(event) =>
                          updateSettings({ edit_vram_limit_mb: Number(event.currentTarget.value) })}
                      >
                        {#each vramOptions as option}<option value={option.value}>
                            {option.label}
                          </option>{/each}
                      </select>
                    </div>
                  {/if}
                </div>
                {#if hasExpert && !isMac}
                  <div class="expert-checks">
                    <div class="check-line">
                      <label class="check-row">
                        <input
                          id="edit-any-size"
                          type="checkbox"
                          checked={expert.allowAnySize}
                          on:change={(event) => {
                            const checked = event.currentTarget.checked;
                            updateSettings(
                              checked
                                ? { edit_allow_any_size: true, edit_max_dimension: editSizeShown }
                                : { edit_allow_any_size: false },
                            );
                          }}
                        />
                        {$t('edit.expert.allowAnySizeLabel')}
                      </label><HelpTip
                        label={$t('edit.expert.allowAnySizeLabel')}
                        text={$t('edit.expert.allowAnySizeTip')}
                      />
                    </div>
                    <div class="check-line">
                      <label class="check-row">
                        <input
                          id="edit-over-minimum"
                          type="checkbox"
                          checked={expert.allowOverMinimum}
                          on:change={(event) =>
                            updateSettings({
                              edit_allow_over_minimum: event.currentTarget.checked,
                            })}
                        />
                        {$t('edit.expert.allowOverMinLabel')}
                      </label><HelpTip
                        label={$t('edit.expert.allowOverMinLabel')}
                        text={$t('edit.expert.allowOverMinTip')}
                      />
                    </div>
                  </div>
                {/if}
                <p class="expert-foot">
                  <button
                    id="edit-expert-reset"
                    type="button"
                    class="link-button"
                    disabled={!expertChanges.length}
                    on:click={() =>
                      updateSettings({
                        edit_text_encoder: 'auto',
                        edit_vae: 'auto',
                        edit_vram_limit_mb: 0,
                        edit_allow_any_size: false,
                        edit_allow_over_minimum: false,
                      })}
                  >
                    {$t('edit.expert.reset')}
                  </button>
                </p>
              </div>
            {/if}
          </div>
        {/if}
      </RunSettings>
    </div>
  {/if}
</section>

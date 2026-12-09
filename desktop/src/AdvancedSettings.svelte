<script lang="ts">
  import { tick } from 'svelte';
  import HelpTip from './HelpTip.svelte';
  import RunSettings from './RunSettings.svelte';
  import SaveDestination from './SaveDestination.svelte';
  import {
    editDevice,
    editExpert,
    editExpertChanges,
    editRecommendedSize,
    editRunsOnCpu,
    editSizeAssessment,
    editSizeFor,
    editVramOptions,
  } from './lib/editing';
  import type {
    CapabilityInfo,
    EditModel,
    EditPlacement,
    EditSpeed,
    UiSettings,
  } from './lib/types';

  export let settings: UiSettings;
  export let editModel: EditModel | undefined = undefined;
  /** The speed an edit runs, null when the Quality row is not offered. */
  export let speed: EditSpeed | null = null;
  /** The speed add-on of the chosen model; its steps are what Quick runs. */
  export let addon: EditModel | undefined = undefined;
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

  const EXPERT_TIP =
    'Where the parts of the edit model run and how much GPU memory an edit may take. Automatic suits almost every computer; change these when an edit is slow or runs out of memory.';

  const PLACEMENT_OPTIONS: { value: EditPlacement; label: string }[] = [
    { value: 'auto', label: 'Automatic' },
    { value: 'gpu', label: 'GPU' },
    { value: 'cpu', label: 'CPU' },
  ];

  let advanced = false;
  let expertOpen = false;
  let expertCard: HTMLDivElement | undefined;
  let expertHit: HTMLButtonElement | undefined;
  let expertDone: HTMLButtonElement | undefined;
  let textEncoderGroup: HTMLDivElement | undefined;

  $: editingDevice = editDevice(capabilities, settings);
  $: expert = editExpert(settings, editModel, editingDevice, features);
  $: expertChanges = editExpertChanges(expert);
  $: quick = speed === 'lightning' && Boolean(addon);
  $: quickSteps = addon?.default_steps ?? 4;
  $: editRecommended = editRecommendedSize(
    editModel,
    capabilities,
    editingDevice,
    expert,
    quick ? addon : undefined,
  );
  $: editSizeShown = editSizeFor(settings.edit_max_dimension, editRecommended, expert);
  $: sizeAssessments = [512, 768, 1024].map((size) =>
    editSizeAssessment(
      editModel,
      capabilities,
      editingDevice,
      size,
      expert,
      quick ? addon : undefined,
      liveAvailableRam,
    ),
  );
  $: shownAssessment =
    sizeAssessments.find((item) => item.size === editSizeShown) ?? sizeAssessments[0];
  $: blockedSystemAssessment = sizeAssessments.find(
    (item) =>
      item.reason === 'cannot_system' ||
      item.reason === 'may_not_fit_now' ||
      item.reason === 'needs_more_system',
  );
  $: hasPlacement = Boolean(editingDevice) && features.includes('edit_placement');
  $: hasExpert = Boolean(editingDevice) && features.includes('edit_expert');
  $: isMac = editingDevice?.id === 'mps';
  // A CPU-only bundle (Mage-Flow) runs on the CPU on every computer: its parts stay there.
  $: cpuOnly = editRunsOnCpu(editModel);
  $: vramOptions = editVramOptions(editingDevice);
  $: displayedTextEncoder = cpuOnly ? ('cpu' as const) : expert.textEncoder;
  $: displayedVae = cpuOnly ? ('cpu' as const) : expert.vae;
  $: expertSummary = cpuOnly
    ? ['Runs on the CPU', ...expertChanges].join(' · ')
    : expertChanges.length
      ? expertChanges.join(' · ')
      : 'Automatic';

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
  <button class="disclosure" on:click={() => (advanced = !advanced)}
    ><span>Advanced</span><b aria-hidden="true"
      ><svg
        viewBox="0 0 12 12"
        width="10"
        height="10"
        fill="none"
        stroke="currentColor"
        stroke-width="1.5"
        stroke-linecap="round"
        stroke-linejoin="round"
        ><path d={advanced ? 'M3 7.5 6 4.5 9 7.5' : 'M3 4.5 6 7.5 9 4.5'} /></svg
      ></b
    ><small>Size, steps, seed</small></button
  >
  {#if advanced}
    <div class="advanced-controls">
      <div class="field-row">
        <span class="label-with-tip"
          ><label for="edit-size">Edit size</label><HelpTip
            label="Edit size"
            text="Scales the photo down to this longest edge before editing and gives the result that size, where larger sizes keep more detail and need more memory. Expert unlocks larger sizes."
          /></span
        ><select
          id="edit-size"
          value={editSizeShown}
          on:change={(event) =>
            updateSettings({ edit_max_dimension: Number(event.currentTarget.value) })}
          >{#each sizeAssessments as item (item.size)}<option
              value={item.size}
              disabled={!expert.allowAnySize && item.size > editRecommended}
              >{item.size} px{item.size > editRecommended
                ? expert.allowAnySize
                  ? item.reason === 'may_not_fit_now'
                    ? ' · may not fit right now'
                    : item.reason === 'cannot_system' || item.reason === 'needs_more_system'
                      ? ' · may not fit system memory'
                      : ' · may not fit'
                  : item.reason === 'may_not_fit_now'
                    ? ' · longest edge · may not fit right now'
                    : item.reason === 'cannot_system' || item.reason === 'needs_more_system'
                      ? ' · longest edge · needs more system memory'
                      : ' · longest edge · needs more memory'
                : item.reason === 'may_not_fit_now'
                  ? ' · may not fit right now'
                  : item.reason === 'cannot_system'
                    ? ' · needs more system memory'
                    : ' · longest edge'}</option
            >{/each}</select
        >
      </div>
      {#if shownAssessment.reason === 'cannot_system' || shownAssessment.reason === 'needs_more_system'}
        <p class="inline-warning" role="status">
          {shownAssessment.size} px needs about {shownAssessment.system.neededGb} GB of system memory;
          this computer has {shownAssessment.system.totalGb} GB.
        </p>
      {:else if shownAssessment.reason === 'may_not_fit_now'}
        <p class="inline-warning" role="status">
          {shownAssessment.size} px may not fit right now: needs about {shownAssessment.system
            .neededGb} GB of system memory; about {shownAssessment.system.availableGbText} GB is available.
        </p>
      {:else if blockedSystemAssessment}
        <p class="model-description">
          {#if blockedSystemAssessment.reason === 'may_not_fit_now'}
            {blockedSystemAssessment.size} px may not fit right now: needs about {blockedSystemAssessment
              .system.neededGb} GB of system memory; about {blockedSystemAssessment.system
              .availableGbText} GB is available.
          {:else}
            {blockedSystemAssessment.size} px needs about {blockedSystemAssessment.system.neededGb} GB
            of system memory; this computer has {blockedSystemAssessment.system.totalGb} GB.
          {/if}
        </p>
      {/if}
      <div class="field-grid">
        <div>
          <label for="edit-steps">Steps</label><HelpTip
            label="Steps"
            text={`How many passes the model makes, from 1 to 60. More steps take longer, and switching models resets to that model's default.${
              addon
                ? ` Lightning always runs ${quickSteps} steps, so turn Lightning off to use this number.`
                : ''
            }`}
          /><input
            id="edit-steps"
            type="number"
            min="1"
            max="60"
            disabled={quick}
            title={quick ? `Lightning always runs ${quickSteps} steps.` : undefined}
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
          <label for="edit-seed">Seed</label><HelpTip
            label="Seed"
            text="Starting number for the model's random choices. Pick another number for a different version of the same edit. A batch uses this seed for every photo."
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
        {#if quick}Lightning runs {quickSteps} steps.{:else if editModel}{`${editModel.name} is tuned for ${editModel.default_steps} steps.`}{:else}More
          steps take longer.{/if}
        The same seed with the same prompt and image repeats a result.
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
                  aria-label={`Expert: ${expertSummary}. Change`}
                  on:click={openExpert}
                ></button>
                <div class="directory-text">
                  <span class="label-with-tip"
                    ><small>Expert</small><HelpTip label="Expert" text={EXPERT_TIP} /></span
                  ><span
                    class="directory-path expert-summary"
                    class:changed={expertChanges.length > 0}>{expertSummary}</span
                  >
                </div>
                <b>Change…</b>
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
                  <span class="label-with-tip"
                    ><small>Expert</small><HelpTip label="Expert" text={EXPERT_TIP} /></span
                  >
                  <button
                    bind:this={expertDone}
                    id="edit-expert-done"
                    type="button"
                    class="link-button"
                    on:click={closeExpert}>Done</button
                  >
                </div>
                <div class="expert-grid">
                  <div class="expert-row">
                    <span class="label-with-tip"
                      ><span class="field-label" id="edit-text-encoder-label">Text encoder</span
                      ><HelpTip
                        label="Text encoder"
                        text={cpuOnly
                          ? 'Reads your prompt. Mage-Flow runs on the CPU, so the text encoder stays there.'
                          : isMac
                            ? 'Reads your prompt. Automatic keeps it on the CPU to save memory, and GPU is faster when the Mac has enough free memory.'
                            : 'Reads your prompt. Automatic puts it on the GPU when it fits and falls back to the CPU when memory is tight. CPU saves GPU memory at a slower speed.'}
                      /></span
                    >
                    <div
                      bind:this={textEncoderGroup}
                      id="edit-text-encoder"
                      class="seg-inline placement"
                      role="radiogroup"
                      aria-labelledby="edit-text-encoder-label"
                      title={cpuOnly ? 'Mage-Flow runs on the CPU on every computer.' : undefined}
                    >
                      {#each PLACEMENT_OPTIONS as option (option.value)}
                        {@const chosen = displayedTextEncoder === option.value}
                        <button
                          type="button"
                          role="radio"
                          aria-checked={chosen}
                          tabindex={chosen ? 0 : -1}
                          class:active={chosen}
                          disabled={cpuOnly}
                          title={cpuOnly
                            ? 'Mage-Flow runs on the CPU on every computer.'
                            : undefined}
                          on:keydown={placementKeydown}
                          on:click={() => updateSettings({ edit_text_encoder: option.value })}
                          >{option.label}</button
                        >
                      {/each}
                    </div>
                  </div>
                  <div class="expert-row">
                    <span class="label-with-tip"
                      ><span class="field-label" id="edit-vae-label">VAE</span><HelpTip
                        label="VAE"
                        text={cpuOnly
                          ? 'Encodes the photo and decodes the result. Mage-Flow runs on the CPU, so the VAE stays there.'
                          : isMac
                            ? 'Encodes the photo and decodes the result. Automatic keeps it on the CPU to save memory, and GPU is faster when enough memory is free.'
                            : 'Encodes the photo and decodes the result. Automatic uses the GPU when it fits, which helps most at large sizes, and CPU saves GPU memory.'}
                      /></span
                    >
                    <div
                      id="edit-vae"
                      class="seg-inline placement"
                      role="radiogroup"
                      aria-labelledby="edit-vae-label"
                      title={cpuOnly ? 'Mage-Flow runs on the CPU on every computer.' : undefined}
                    >
                      {#each PLACEMENT_OPTIONS as option (option.value)}
                        {@const chosen = displayedVae === option.value}
                        <button
                          type="button"
                          role="radio"
                          aria-checked={chosen}
                          tabindex={chosen ? 0 : -1}
                          class:active={chosen}
                          disabled={cpuOnly}
                          title={cpuOnly
                            ? 'Mage-Flow runs on the CPU on every computer.'
                            : undefined}
                          on:keydown={placementKeydown}
                          on:click={() => updateSettings({ edit_vae: option.value })}
                          >{option.label}</button
                        >
                      {/each}
                    </div>
                  </div>
                  {#if hasExpert && !isMac && !cpuOnly}
                    <div class="expert-row">
                      <span class="label-with-tip"
                        ><label for="edit-vram-limit">GPU memory</label><HelpTip
                          label="GPU memory"
                          text="Caps how much graphics memory an edit can take, where Automatic uses what is free and keeps at least 1 GB back for the screen and other apps."
                        /></span
                      ><select
                        id="edit-vram-limit"
                        value={expert.vramLimitMb}
                        on:change={(event) =>
                          updateSettings({ edit_vram_limit_mb: Number(event.currentTarget.value) })}
                        >{#each vramOptions as option}<option value={option.value}
                            >{option.label}</option
                          >{/each}</select
                      >
                    </div>
                  {/if}
                </div>
                {#if hasExpert && !isMac}
                  <div class="expert-checks">
                    <div class="check-line">
                      <label class="check-row"
                        ><input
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
                        /> Allow any edit size</label
                      ><HelpTip
                        label="Allow any edit size"
                        text="Unlocks Edit sizes above what LocalSR recommends for this computer, where running short of memory slows the edit down a lot or stops it with an out-of-memory error."
                      />
                    </div>
                    <div class="check-line">
                      <label class="check-row"
                        ><input
                          id="edit-over-minimum"
                          type="checkbox"
                          checked={expert.allowOverMinimum}
                          on:change={(event) =>
                            updateSettings({
                              edit_allow_over_minimum: event.currentTarget.checked,
                            })}
                        /> Allow models larger than the GPU</label
                      ><HelpTip
                        label="Allow models larger than the GPU"
                        text="Unlocks edit models larger than the GPU, using the smallest edit size with the text encoder and VAE on the CPU. It may be very slow or fail with an out-of-memory error. On Windows with an NVIDIA card, the driver can borrow system memory."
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
                      })}>Reset to automatic</button
                  >
                </p>
              </div>
            {/if}
          </div>
        {/if}
      </RunSettings>
    </div>
  {/if}
</section>

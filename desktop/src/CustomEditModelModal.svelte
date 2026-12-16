<script lang="ts">
  import HelpTip from './HelpTip.svelte';
  import { chooseEditModelFile, saveCustomEditModel } from './lib/api';
  import {
    CUSTOM_EDIT_FAMILIES,
    EDIT_FIT_LABELS,
    EDIT_GIB,
    customEditFamilySpec,
    customEditPreviewModel,
    editCapacity,
    editFamilyLabel,
    editFitFor,
    editHardwareLabel,
    editModelOverMinimum,
    editNeededMemory,
    editRecommendedSize,
    editRunsOnCpu,
    editSystemMemoryState,
    type EditExpertState,
    type EditSystemMemoryState,
  } from './lib/editing';
  import type { Fit } from './lib/plan';
  import { formatBytes } from './lib/format';
  import Dialog from './Dialog.svelte';
  import InlineMessage from './InlineMessage.svelte';
  import { formatActionErrorLine, type ActionError } from './lib/actionError';
  import type { CapabilityInfo, CustomEditModel, DeviceInfo, EditModel } from './lib/types';

  export let initial: CustomEditModel | undefined = undefined;
  export let customModel: EditModel | undefined = undefined;
  export let capabilities: CapabilityInfo | undefined = undefined;
  export let device: DeviceInfo | undefined = undefined;
  export let expert: EditExpertState | undefined = undefined;
  export let liveAvailableRam = 0;
  export let editRuntime = '';
  export let chooseRuntime: () => Promise<void>;
  export let saved: () => Promise<void>;
  export let close: () => void;
  export let actionError: ActionError | null = null;
  export let onShowErrorDetails: ((error: ActionError) => void) | undefined = undefined;

  function initialSizes(): Record<string, number> {
    if (!initial || !customModel || initial.family !== customModel.family) return {};
    const paths: Record<string, string> = {
      diffusion: initial.diffusion_path,
      text_encoder: initial.text_encoder_path,
      vision: initial.vision_path,
      vae: initial.vae_path,
    };
    const out: Record<string, number> = {};
    for (const file of customModel.files) {
      if (file.size_bytes > 0 && paths[file.role]) {
        out[file.role] = file.size_bytes;
      }
    }
    return out;
  }

  let family = initial?.family || CUSTOM_EDIT_FAMILIES[0].id;
  let diffusionPath = initial?.diffusion_path || '';
  let textEncoderPath = initial?.text_encoder_path || '';
  let visionPath = initial?.vision_path || '';
  let vaePath = initial?.vae_path || '';
  let sizes: Record<string, number> = initialSizes();
  let detectedNote = '';
  let errorMessage = '';
  let checking = false;

  $: spec = customEditFamilySpec(family);
  $: allPicked = Boolean(
    diffusionPath && textEncoderPath && vaePath && (!spec.needsVision || visionPath),
  );
  $: previewReady =
    allPicked &&
    (sizes.diffusion ?? 0) > 0 &&
    (sizes.text_encoder ?? 0) > 0 &&
    (sizes.vae ?? 0) > 0 &&
    (!spec.needsVision || (sizes.vision ?? 0) > 0);
  $: previewModel = previewReady ? customEditPreviewModel(spec.id, sizes) : undefined;
  $: previewExpert = expert ?? {
    textEncoder: 'auto' as const,
    vae: 'auto' as const,
    vramLimitMb: 0,
    allowAnySize: false,
    allowOverMinimum: false,
  };
  $: previewFit =
    previewModel && capabilities
      ? editFitFor(previewModel, capabilities, device, false, previewExpert)
      : 'unknown';
  $: previewOverMinimum =
    previewModel && capabilities
      ? editModelOverMinimum(previewModel, capabilities, device, previewExpert)
      : false;
  $: previewRecommended =
    previewModel && capabilities
      ? editRecommendedSize(previewModel, capabilities, device, previewExpert, undefined)
      : 512;
  $: previewSys =
    previewModel && capabilities
      ? editSystemMemoryState(
          previewModel,
          capabilities,
          device,
          previewRecommended,
          previewExpert,
          undefined,
          liveAvailableRam,
        )
      : undefined;
  $: previewNeeds = previewModel
    ? editNeededMemory(previewModel, device, capabilities, previewExpert)
    : undefined;
  $: previewFitLine =
    previewModel && capabilities
      ? buildFitLine(
          previewModel,
          capabilities,
          device,
          previewFit,
          previewOverMinimum,
          previewRecommended,
          previewSys,
          previewNeeds,
        )
      : null;

  function buildFitLine(
    model: EditModel,
    caps: CapabilityInfo,
    dev: DeviceInfo | undefined,
    fit: Fit | 'unknown',
    overMinimum: boolean,
    recommended: number,
    sys: EditSystemMemoryState | undefined,
    needs: { gb: number; where: 'unified' | 'system' | 'gpu' } | undefined,
  ): { warn: boolean; text: string } {
    const isMac = dev?.id === 'mps';
    const hostLabel = isMac ? 'this Mac' : 'the card';
    const memoryKind = isMac ? 'memory' : 'GPU memory';
    const sysTooHeavy = Boolean(sys?.minimumExceedsTotal);
    const cardGb = Math.round(editCapacity(caps, dev, model) / EDIT_GIB);

    if (sysTooHeavy && sys) {
      return {
        warn: true,
        text: isMac
          ? `Too heavy for this computer · needs about ${sys.neededGb} GB of memory, this Mac has ${sys.totalGb} GB`
          : `Too heavy for this computer · needs about ${sys.neededGb} GB of system memory, this computer has ${sys.totalGb} GB`,
      };
    }
    if (fit === 'too_heavy' && !overMinimum) {
      if (!dev) {
        return {
          warn: true,
          text: `Too heavy for this computer · ${editHardwareLabel(caps, dev, model)}`,
        };
      }
      const needGb = needs?.gb ?? 0;
      return {
        warn: true,
        text: isMac
          ? `Too heavy for this computer · needs about ${needGb} GB of memory, this Mac has ${cardGb} GB`
          : `Too heavy for this computer · needs about ${needGb} GB of GPU memory, the card has ${cardGb} GB`,
      };
    }

    const freeSuffix = sys?.exceedsAvailable
      ? ` · about ${sys.availableGbText} GB free right now`
      : '';

    if (overMinimum) {
      const needGb = needs?.gb ?? 0;
      return {
        warn: true,
        text: `Larger than this GPU · needs about ${needGb} GB of ${memoryKind}, ${hostLabel} has ${cardGb} GB · edits at ${recommended} px${freeSuffix}`,
      };
    }
    if (fit === 'heavy') {
      const systemTight =
        !isMac &&
        sys &&
        (editRunsOnCpu(model) || sys.neededBytes > caps.system_ram_total * (2 / 3));
      const needsPart = systemTight
        ? `needs about ${sys.neededGb} GB of system memory, this computer has ${sys.totalGb} GB`
        : `needs about ${needs?.gb ?? 0} GB of ${memoryKind}, ${hostLabel} has ${cardGb} GB`;
      return {
        warn: true,
        text: `${EDIT_FIT_LABELS.heavy} · ${needsPart} · edits at ${recommended} px${freeSuffix}`,
      };
    }
    if (fit === 'runs') {
      const needsPart =
        !isMac && needs?.where === 'system'
          ? `needs about ${sys?.neededGb ?? needs.gb} GB of system memory`
          : `needs about ${needs?.gb ?? 0} GB of ${memoryKind}`;
      return {
        warn: Boolean(sys?.exceedsAvailable),
        text: `${EDIT_FIT_LABELS.runs} · ${needsPart} · edits at ${recommended} px${freeSuffix}`,
      };
    }
    return {
      warn: true,
      text: editHardwareLabel(caps, dev, model),
    };
  }

  function fileName(path: string): string {
    return path.split(/[/\\]/).pop() || path;
  }

  async function pickFile(role: 'diffusion' | 'text_encoder' | 'vision' | 'vae'): Promise<void> {
    errorMessage = '';
    try {
      const pick = await chooseEditModelFile(role);
      if (!pick) return;
      if (role === 'diffusion') {
        diffusionPath = pick.path;
        if (pick.detected_family) {
          family = pick.detected_family;
          detectedNote = `Detected ${editFamilyLabel(pick.detected_family)} from GGUF metadata.`;
        } else {
          detectedNote = '';
        }
      } else if (role === 'text_encoder') {
        textEncoderPath = pick.path;
      } else if (role === 'vision') {
        visionPath = pick.path;
      } else {
        vaePath = pick.path;
      }
      if (pick.size_bytes > 0) {
        sizes = { ...sizes, [role]: pick.size_bytes };
      }
    } catch (error) {
      errorMessage = String(error);
    }
  }

  async function checkAndSave(): Promise<void> {
    if (!allPicked || !editRuntime || checking) return;
    checking = true;
    errorMessage = '';
    try {
      const custom: CustomEditModel = {
        family: spec.id,
        diffusion_path: diffusionPath,
        text_encoder_path: textEncoderPath,
        vision_path: spec.needsVision ? visionPath : '',
        vae_path: vaePath,
      };
      await saveCustomEditModel(custom, editRuntime);
      await saved();
    } catch (error) {
      errorMessage = String(error);
    } finally {
      checking = false;
    }
  }
</script>

<Dialog
  dialogClass="custom-edit-modal"
  titleId="custom-edit-title"
  canClose={!checking}
  onClose={close}
>
  <h2 id="custom-edit-title">Use your own edit model</h2>
  <p>
    You are responsible for the model's licence. LocalSR does not download or share it, and your
    files stay where they are.
  </p>

  <div class="custom-edit-form">
    <div class="field-row">
      <span class="label-with-tip"
        ><label for="custom-edit-family">Model family</label><HelpTip
          label="Model family"
          text={`Tells LocalSR how to run your files and sets defaults (${spec.defaultSteps} steps, CFG ${spec.cfgScale}).`}
        /></span
      >
      <select
        id="custom-edit-family"
        bind:value={family}
        disabled={checking}
        on:change={() => {
          errorMessage = '';
          detectedNote = '';
        }}
      >
        {#each CUSTOM_EDIT_FAMILIES as item (item.id)}
          <option value={item.id}>{item.label}</option>
        {/each}
      </select>
    </div>
    {#if detectedNote}<p class="custom-edit-meta">{detectedNote}</p>{/if}

    <div class="custom-edit-files">
      <div class="custom-edit-file">
        <div class="custom-edit-file-info">
          <span class="custom-edit-role">Diffusion model</span>
          <span class="custom-edit-path" title={diffusionPath || undefined}>
            {diffusionPath ? fileName(diffusionPath) : 'No file chosen'}{#if sizes.diffusion}
              {' · '}{formatBytes(sizes.diffusion)}
            {/if}
          </span>
        </div>
        <button
          class="button"
          type="button"
          disabled={checking}
          on:click={() => void pickFile('diffusion')}
          >{diffusionPath ? 'Change…' : 'Choose…'}</button
        >
      </div>

      <div class="custom-edit-file">
        <div class="custom-edit-file-info">
          <span class="custom-edit-role">Text encoder</span>
          <span class="custom-edit-path" title={textEncoderPath || undefined}>
            {textEncoderPath ? fileName(textEncoderPath) : 'No file chosen'}{#if sizes.text_encoder}
              {' · '}{formatBytes(sizes.text_encoder)}
            {/if}
          </span>
        </div>
        <button
          class="button"
          type="button"
          disabled={checking}
          on:click={() => void pickFile('text_encoder')}
          >{textEncoderPath ? 'Change…' : 'Choose…'}</button
        >
      </div>

      {#if spec.needsVision}
        <div class="custom-edit-file">
          <div class="custom-edit-file-info">
            <span class="custom-edit-role">Vision projector</span>
            <span class="custom-edit-path" title={visionPath || undefined}>
              {visionPath ? fileName(visionPath) : 'No file chosen'}{#if sizes.vision}
                {' · '}{formatBytes(sizes.vision)}
              {/if}
            </span>
          </div>
          <button
            class="button"
            type="button"
            disabled={checking}
            on:click={() => void pickFile('vision')}>{visionPath ? 'Change…' : 'Choose…'}</button
          >
        </div>
      {/if}

      <div class="custom-edit-file">
        <div class="custom-edit-file-info">
          <span class="custom-edit-role">VAE</span>
          <span class="custom-edit-path" title={vaePath || undefined}>
            {vaePath ? fileName(vaePath) : 'No file chosen'}{#if sizes.vae}
              {' · '}{formatBytes(sizes.vae)}
            {/if}
          </span>
        </div>
        <button
          class="button"
          type="button"
          disabled={checking}
          on:click={() => void pickFile('vae')}>{vaePath ? 'Change…' : 'Choose…'}</button
        >
      </div>
    </div>
  </div>

  {#if previewModel}
    {#if previewFitLine}
      <div class="fit" role="status">
        <i class:warn={previewFitLine.warn}></i>{previewFitLine.text}
      </div>
    {:else if previewNeeds}
      <p class="custom-edit-meta">
        Estimated memory: {formatBytes(previewModel.total_size_bytes)} on disk · {previewNeeds.gb}
        GB {previewNeeds.where === 'unified'
          ? 'unified memory'
          : previewNeeds.where === 'system'
            ? 'system memory'
            : 'GPU memory'}
      </p>
    {/if}
  {/if}

  {#if !editRuntime}
    <p class="inline-warning" role="status">
      Select the sd-cli editing runtime before checking the model.
      <button class="link-button" type="button" on:click={() => void chooseRuntime()}
        >Choose runtime…</button
      >
    </p>
  {/if}

  {#if errorMessage}
    <InlineMessage raw={errorMessage} />
  {:else if actionError}
    {@const activeError = actionError}
    <InlineMessage
      raw={activeError.details || activeError.message}
      message={formatActionErrorLine(activeError)}
      context={activeError.context ?? ''}
      onDetails={onShowErrorDetails && (activeError.details || activeError.context)
        ? () => onShowErrorDetails?.(activeError)
        : undefined}
    />
  {/if}

  <div class="modal-actions">
    <button class="button" type="button" disabled={checking} on:click={close}>Cancel</button>
    <button
      class="button primary"
      type="button"
      disabled={checking || !allPicked || !editRuntime}
      on:click={() => void checkAndSave()}>{checking ? 'Checking model…' : 'Check and save'}</button
    >
  </div>
</Dialog>

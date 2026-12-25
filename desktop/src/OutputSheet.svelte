<script lang="ts">
  import HelpTip from './HelpTip.svelte';
  import SaveDestination from './SaveDestination.svelte';
  import { savedPhotoFormat, setsAlpha } from './lib/enhancePanel';
  import { automaticSystemCodec, detectedFfmpeg, systemCodecs } from './lib/ffmpeg';
  import { t, type Translator } from './lib/i18n';
  import { formatOptionLimit, resultEdge } from './lib/targetSize';
  import {
    av1FilmGrainOffered,
    bitDepthState,
    codecPatch,
    codecsForContainer,
    colourOutputChoices,
    colourOutputValue,
    hdrPatch,
    hdrStrength,
    highDepthBlockReason,
    sdrOnlyFormat,
    sdrToHdrOffered,
    containerChoices,
    movNeedsUserFfmpeg,
    containerPatch,
    imageFormatChoices,
    imageQualityName,
    isRawName,
    outputFormatPatch,
    photoBitDepthPatch,
    photoDepthRow,
    type PhotoBitDepth,
  } from './lib/outputFormats';
  import type { CapabilityInfo, MediaItem, UiSettings, VideoCodec } from './lib/types';

  export let settings: UiSettings;
  export let selectedMedia: MediaItem | undefined = undefined;
  /** A camera RAW photo is in the queue: DNG is a format for it. */
  export let rawQueued = false;
  /** A FITS astronomy photo is in the queue: FITS is a format for it. */
  export let fitsQueued = false;
  /** `engine.features`: 10-bit SDR export is on offer when it lists it. */
  export let features: readonly string[] = [];
  /** Arrow keys between the segments of a row (the panel's own handler). */
  export let radioGroupKeydown: (event: KeyboardEvent) => void = () => undefined;
  export let capabilities: CapabilityInfo;
  export let usingTemporalVideo = false;
  export let preservingHdr = false;
  export let hdrPreservationAvailable = false;
  export let disabled = false;
  export let updateSettings: (patch: Partial<UiSettings>) => void;
  export let chooseOutput: () => Promise<void>;
  export let onOpenFfmpegSettings: () => void = () => undefined;

  $: codec = settings.video_codec ?? 'auto';
  // Mirrors automatic_video_codec in the worker: the system's hardware HEVC
  // encoder for SDR MP4 (on Windows only with a HEVC decoder, else H.264),
  // LocalSR's AV1 otherwise.
  $: automaticHardware =
    (settings.video_container ?? 'mp4') === 'mp4' &&
    settings.video_hdr_mode !== 'preserve' &&
    (Boolean(selectedMedia?.hdr_format) ||
      !(settings.step_stages ?? []).some((stage) => stage.step === 'sdr_to_hdr'))
      ? automaticSystemCodec(system)
      : null;
  $: externalCodec = codec === 'h264' || codec === 'hevc';
  $: system = systemCodecs(capabilities);
  $: foundFfmpeg = detectedFfmpeg(capabilities);
  $: ffmpegDisplay =
    settings.external_ffmpeg_path ||
    (foundFfmpeg.length
      ? $t('output.ffmpeg.found', { path: foundFfmpeg[0] })
      : $t('enhance.panel.fits.none'));
  $: userFfmpeg = settings.external_ffmpeg_path ?? '';
  $: ffmpegSuffix =
    userFfmpeg.trim() || foundFfmpeg.length
      ? $t('output.videoCodec.viaFfmpeg')
      : $t('output.videoCodec.needsFfmpeg');
  $: codecSuffix = system
    ? $t('output.videoCodec.viaSystem', { system: system.label })
    : ffmpegSuffix;
  // ProRes 422 HQ comes from the system codecs only where they write ProRes (macOS); elsewhere
  // the FFmpeg the user selected writes it.
  $: proresHqSuffix = system?.encode?.includes('prores') ? codecSuffix : ffmpegSuffix;

  $: imageFormats = imageFormatChoices(
    capabilities,
    settings.output_format,
    rawQueued,
    fitsQueued,
    features,
    $t,
  );
  // The long edge of the result of the open photo, or the size asked for in pixels: a format that
  // cannot store it is not offered. Nothing is known without a photo, so nothing is limited.
  $: limitEdge = ((): number => {
    if (settings.task !== 'upscale') return 0;
    const target = settings.target_size;
    const mediaEdge =
      selectedMedia?.kind === 'image' && selectedMedia.width > 0 && selectedMedia.height > 0
        ? resultEdge(settings, selectedMedia.width, selectedMedia.height)
        : 0;
    if (target && target.kind !== 'print') return Math.max(target.pixels ?? 0, mediaEdge);
    return mediaEdge;
  })();
  $: transparent = setsAlpha(settings);
  $: savedFormat = savedPhotoFormat(settings);
  $: photoDepth = photoDepthRow(settings, selectedMedia);
  $: dngFallback =
    savedFormat === 'dng' && selectedMedia?.kind === 'image' && !isRawName(selectedMedia.path);
  $: qualityName = imageQualityName(savedFormat);
  $: photoDepthOptions = [
    { value: 'auto' as PhotoBitDepth, label: $t('settings.general.previewPatch.auto') },
    { value: '8' as PhotoBitDepth, label: $t('output.bitDepth.bits', { bits: 8 }) },
    { value: '16' as PhotoBitDepth, label: $t('output.bitDepth.bits', { bits: 16 }) },
  ];
  $: containers = containerChoices(
    capabilities,
    settings.video_container,
    features,
    $t,
    userFfmpeg,
  );
  $: codecs = codecsForContainer(settings.video_container ?? 'mp4', capabilities, userFfmpeg);
  // Lossless FFV1, ProRes and the image sequences have no quality setting.
  $: hasCrf =
    settings.video_container !== 'sequence' &&
    codec !== 'ffv1' &&
    codec !== 'prores' &&
    codec !== 'prores_hq';
  $: sourceHdr = Boolean(selectedMedia?.hdr_format);
  $: bitDepth = bitDepthState(
    settings,
    { features, usingTemporalVideo, preservingHdr, sourceHdr },
    $t,
  );
  $: depthBlock = !usingTemporalVideo && !preservingHdr ? highDepthBlockReason(settings, $t) : null;
  $: av1GrainOffered = av1FilmGrainOffered(settings, {
    capabilities,
    features,
    usingTemporalVideo,
    preservingHdr,
  });
  // SDR to HDR: the Colour output row of an SDR video. While HDR is chosen the formats that
  // cannot hold it are disabled.
  $: hdrOffered = sdrToHdrOffered(settings, {
    features,
    usingTemporalVideo,
    sourceHdr,
    hasVideo: selectedMedia?.kind === 'video',
  });
  $: hdrChoice = colourOutputValue(settings);
  $: hdrOn = hdrOffered && hdrChoice !== 'sdr';
  let hdrDraft: number | null = null;
  $: hdrPercent = hdrDraft ?? hdrStrength(settings);

  $: formatTip = [
    $t('output.format.tipBase'),
    transparent ? $t('output.format.tipTransparent') : '',
    imageFormats.some((choice) => choice.value === 'dng') ? $t('output.format.tipDng') : '',
    imageFormats.some((choice) => choice.value === 'fits') ? $t('output.format.tipFits') : '',
  ]
    .filter(Boolean)
    .join(' ');

  $: containerTip = [
    $t('output.container.tipBase'),
    containers.some((choice) => choice.value === 'sequence')
      ? $t('output.container.tipSequence')
      : '',
    movNeedsUserFfmpeg(capabilities, userFfmpeg) ? $t('output.container.tipMovFfmpeg') : '',
  ]
    .filter(Boolean)
    .join(' ');

  $: colourOutputTip = selectedMedia?.hdr_format
    ? [
        preservingHdr
          ? $t('output.colourOutput.preserveTip', { hdrFormat: selectedMedia.hdr_format })
          : $t('output.colourOutput.toneMapTip', { hdrFormat: selectedMedia.hdr_format }),
        settings.selected_model_id === '__custom__' && !usingTemporalVideo
          ? $t('output.colourOutput.customHatNote')
          : '',
      ]
        .filter(Boolean)
        .join(' ')
    : '';

  function codecLabel(value: VideoCodec, tr: Translator): string {
    switch (value) {
      case 'auto':
        return tr(
          automaticHardware === 'hevc'
            ? 'output.videoCodec.autoHardware'
            : automaticHardware === 'h264'
              ? 'output.videoCodec.autoHardwareH264'
              : 'output.videoCodec.autoAv1',
        );
      case 'ffv1':
        return tr('output.videoCodec.ffv1');
      case 'h264':
        return tr('output.videoCodec.h264', { suffix: codecSuffix });
      case 'hevc':
        return tr('output.videoCodec.hevc', { suffix: codecSuffix });
      case 'prores':
        return tr('output.videoCodec.prores', { suffix: codecSuffix });
      case 'prores_hq':
        return tr('output.videoCodec.proresHq', { suffix: proresHqSuffix });
      case 'png16':
        return tr('output.videoCodec.png16');
      case 'tiff16':
        return tr('output.videoCodec.tiff16');
      default:
        return value.toUpperCase();
    }
  }

  function chooseCodec(value: VideoCodec): void {
    updateSettings(codecPatch(value, settings.video_bit_depth === 10 ? 10 : 8));
  }

  function chooseContainer(value: UiSettings['video_container']): void {
    updateSettings(
      containerPatch(value, codec, codecsForContainer(value ?? 'mp4', capabilities, userFfmpeg)),
    );
  }
</script>

<span class="eyebrow">{$t('recipes.field.output')}</span>
<div class="output-settings" class:locked={disabled}>
  {#if settings.task !== 'video'}
    <div class="field-row">
      <span class="label-with-tip">
        <label for="format">{$t('modelLibrary.kv.format')}</label><HelpTip
          label={$t('modelLibrary.kv.format')}
          text={formatTip}
        />
      </span><select
        id="format"
        {disabled}
        value={savedFormat}
        on:change={(event) =>
          updateSettings(
            outputFormatPatch(
              event.currentTarget.value as UiSettings['output_format'],
              settings.output_bit_depth,
            ),
          )}
      >
        {#each imageFormats as choice}{@const noAlpha =
            transparent && (choice.value === 'jpg' || choice.value === 'heic')}{@const tooSmall =
            formatOptionLimit(choice.value, limitEdge, $t)}<option
            value={choice.value}
            title={choice.title}
            disabled={noAlpha || Boolean(tooSmall) || choice.disabled}
          >
            {noAlpha
              ? $t('output.format.noTransparency', { label: choice.label })
              : tooSmall
                ? `${choice.label} · ${tooSmall}`
                : choice.label}
          </option>{/each}
      </select>
    </div>
    {#if dngFallback}
      <!-- DNG holds camera RAW photos only: the open photo is saved as a 16-bit TIFF (A2-16). -->
      <p class="model-description">{$t('output.format.tipDng')}</p>
    {/if}
    {#if photoDepth.shown}
      <div class="field-row">
        <span class="label-with-tip">
          <span class="field-label" id="bit-depth-label">
            {$t('output.bitDepth.label')}
          </span><HelpTip
            label={$t('output.bitDepth.label')}
            text={$t('output.bitDepth.photoTip')}
          />
        </span>
        <div
          class="seg-inline photo-depth-switch"
          role="radiogroup"
          aria-labelledby="bit-depth-label"
        >
          {#each photoDepthOptions as option (option.value)}
            <button
              type="button"
              role="radio"
              aria-checked={photoDepth.value === option.value}
              tabindex={photoDepth.value === option.value ? 0 : -1}
              class:active={photoDepth.value === option.value}
              {disabled}
              on:keydown={radioGroupKeydown}
              on:click={() =>
                updateSettings(photoBitDepthPatch(option.value, settings.output_format))}
            >
              {option.label}
            </button>
          {/each}
        </div>
      </div>
    {/if}
    {#if qualityName}<div class="range-row">
        <div class="range-head">
          <span class="label-with-tip">
            <label for="quality">
              {$t('output.photoQuality.label', { format: qualityName })}
            </label><HelpTip
              label={$t('output.photoQuality.label', { format: qualityName })}
              text={$t('output.photoQuality.tip')}
            />
          </span><b>{settings.jpeg_quality}</b>
        </div>
        <input
          id="quality"
          type="range"
          min="70"
          max="100"
          {disabled}
          value={settings.jpeg_quality}
          on:change={(event) => updateSettings({ jpeg_quality: Number(event.currentTarget.value) })}
        />
      </div>{/if}
    <div class="check-line">
      <label class="check-row">
        <input
          type="checkbox"
          {disabled}
          checked={settings.preserve_metadata}
          on:change={(event) => updateSettings({ preserve_metadata: event.currentTarget.checked })}
        />
        {$t('output.metadata.label')}
      </label><HelpTip label={$t('output.metadata.tipLabel')} text={$t('output.metadata.tip')} />
    </div>
  {:else}
    <div class="field-row">
      <span class="label-with-tip">
        <label for="container">{$t('output.container.label')}</label><HelpTip
          label={$t('output.container.label')}
          text={containerTip}
        />
      </span><select
        id="container"
        {disabled}
        value={settings.video_container}
        on:change={(event) =>
          chooseContainer(event.currentTarget.value as UiSettings['video_container'])}
      >
        {#each containers as choice}{@const sdrOnly =
            (hdrOn || preservingHdr) && choice.value === 'sequence'}{@const depthBlocked =
            choice.value === 'sequence' &&
            settings.video_container !== 'sequence' &&
            Boolean(depthBlock)}<option
            value={choice.value}
            title={depthBlocked ? (depthBlock ?? undefined) : undefined}
            disabled={(choice.value === 'mp4' && codec === 'ffv1') || sdrOnly || depthBlocked}
          >
            {sdrOnly ? $t('output.container.sdrOnly', { label: choice.label }) : choice.label}
          </option>{/each}
      </select>
    </div>
    <div class="field-row">
      <span class="label-with-tip">
        <label for="video-codec">{$t('output.videoCodec.label')}</label><HelpTip
          label={$t('output.videoCodec.label')}
          text={$t('output.videoCodec.tip')}
        />
      </span><select
        id="video-codec"
        {disabled}
        value={codec}
        on:change={(event) => chooseCodec(event.currentTarget.value as VideoCodec)}
      >
        {#each codecs as value}{@const sdrOnly =
            hdrOn && sdrOnlyFormat(value, undefined)}{@const depthBlocked =
            value === 'prores_hq' && codec !== 'prores_hq' && Boolean(depthBlock)}{@const label =
            codecLabel(value, $t)}<option
            {value}
            title={depthBlocked ? (depthBlock ?? undefined) : undefined}
            disabled={sdrOnly || depthBlocked}
          >
            {sdrOnly ? $t('output.container.sdrOnly', { label }) : label}
          </option>{/each}
      </select>
    </div>
    {#if bitDepth.shown}
      <div class="field-row">
        <span class="label-with-tip">
          <span class="field-label" id="bit-depth-label">
            {$t('output.bitDepth.label')}
          </span><HelpTip
            label={$t('output.bitDepth.label')}
            text={$t('output.bitDepth.videoTip')}
          />
        </span>
        <div class="seg-inline" role="radiogroup" aria-labelledby="bit-depth-label">
          {#each [8, 10] as const as depth (depth)}
            {@const blocked = bitDepth.disabled?.segment === depth}
            <button
              type="button"
              role="radio"
              aria-checked={bitDepth.value === depth}
              tabindex={bitDepth.value === depth ? 0 : -1}
              class:active={bitDepth.value === depth}
              disabled={disabled || blocked}
              title={blocked ? bitDepth.disabled?.reason : undefined}
              on:keydown={radioGroupKeydown}
              on:click={() => updateSettings({ video_bit_depth: depth })}
            >
              {$t('output.bitDepth.bits', { bits: depth })}
            </button>
          {/each}
        </div>
      </div>
    {/if}
    {#if codec === 'prores'}
      <p class="model-description">
        {$t('output.videoCodec.proresDesc', { system: system?.label ?? '' })}
      </p>
    {:else if externalCodec && system}
      <p class="model-description">
        {$t('output.videoCodec.externalSystemDesc', {
          system: system.label,
          container: settings.video_container === 'mov' ? 'MOV' : 'MP4',
        })}
      </p>
    {:else if externalCodec}
      <p class="model-description">
        {$t('output.videoCodec.externalFfmpegDesc')}
      </p>
    {/if}
    <div class="field-row">
      <span class="label-with-tip">
        <span class="field-label">{$t('settings.storage.ffmpeg.label')}</span><HelpTip
          label={$t('settings.storage.ffmpeg.label')}
          text={$t('output.ffmpeg.tip')}
        />
      </span>
      <div class="engine-value">
        <span class="engine-active-label" title={ffmpegDisplay}>{ffmpegDisplay}</span>
        <button type="button" class="link-button" {disabled} on:click={onOpenFfmpegSettings}>
          {$t('settings.performance.engine.change')}
        </button>
      </div>
    </div>
    {#if hasCrf}<div class="range-row">
        <div class="range-head">
          <span class="label-with-tip">
            <label for="crf">{$t('output.crf.label')}</label><HelpTip
              label={$t('output.crf.tipLabel')}
              text={$t('output.crf.tip')}
            />
          </span><b>{settings.video_crf}</b>
        </div>
        <input
          id="crf"
          type="range"
          min="12"
          max="30"
          {disabled}
          value={settings.video_crf}
          on:change={(event) => updateSettings({ video_crf: Number(event.currentTarget.value) })}
        />
      </div>{/if}
    {#if av1GrainOffered}
      <div class="check-line">
        <label class="check-row">
          <input
            type="checkbox"
            {disabled}
            checked={Boolean(settings.video_av1_film_grain)}
            on:change={(event) =>
              updateSettings({ video_av1_film_grain: event.currentTarget.checked })}
          />
          {$t('output.av1Grain.label')}
        </label><HelpTip label={$t('output.av1Grain.label')} text={$t('output.av1Grain.tip')} />
      </div>
    {/if}
    {#if selectedMedia?.hdr_format}
      <div class="field-row">
        <span class="label-with-tip">
          <label for="hdr-output">{$t('output.colourOutput.label')}</label><HelpTip
            label={$t('output.colourOutput.label')}
            text={colourOutputTip}
          />
        </span><select
          id="hdr-output"
          {disabled}
          value={usingTemporalVideo ? 'tone_map' : (settings.video_hdr_mode ?? 'tone_map')}
          on:change={(event) =>
            updateSettings({
              video_hdr_mode: event.currentTarget.value as 'tone_map' | 'preserve',
              ...(event.currentTarget.value === 'preserve'
                ? { precision: 'fp32', deflicker: false }
                : {}),
            })}
        >
          <option value="preserve" disabled={!hdrPreservationAvailable}>
            {$t(
              hdrPreservationAvailable
                ? 'output.colourOutput.preserveOption'
                : 'output.colourOutput.preserveOptionUnavailable',
              { hdrFormat: selectedMedia.hdr_format },
            )}
          </option>
          <option value="tone_map">{$t('output.colourOutput.convertSdr')}</option>
        </select>
      </div>
    {/if}
    {#if hdrOffered}
      <div class="field-row">
        <span class="label-with-tip">
          <label for="hdr-output">{$t('output.colourOutput.label')}</label><HelpTip
            label={$t('output.colourOutput.label')}
            text={$t('output.colourOutput.sdrTip')}
          />
        </span><select
          id="hdr-output"
          {disabled}
          value={hdrChoice}
          on:change={(event) =>
            updateSettings(hdrPatch(settings, event.currentTarget.value as 'sdr' | 'pq' | 'hlg'))}
        >
          {#each colourOutputChoices($t) as choice (choice.value)}
            <option value={choice.value}>{choice.label}</option>
          {/each}
        </select>
      </div>
      {#if hdrOn}
        <div class="range-row">
          <div class="range-head">
            <span class="label-with-tip">
              <label for="hdr-strength">{$t('output.hdrStrength.label')}</label><HelpTip
                label={$t('output.hdrStrength.label')}
                text={$t('output.hdrStrength.tip')}
              />
            </span><b>{hdrPercent}</b>
          </div>
          <input
            id="hdr-strength"
            type="range"
            min="0"
            max="100"
            step="5"
            {disabled}
            value={hdrPercent}
            on:input={(event) => (hdrDraft = Number(event.currentTarget.value))}
            on:change={(event) => {
              updateSettings(hdrPatch(settings, hdrChoice, Number(event.currentTarget.value)));
              hdrDraft = null;
            }}
          />
        </div>
      {/if}
    {/if}
  {/if}
  <SaveDestination
    outputDirectory={settings.output_directory}
    {chooseOutput}
    {disabled}
    {settings}
    {updateSettings}
    mediaId={selectedMedia?.id ?? null}
  />
</div>

<style>
  .photo-depth-switch {
    grid-template-columns: minmax(max-content, 1.45fr) minmax(0, 1fr) minmax(0, 1fr);
  }
  .photo-depth-switch button {
    padding: 0 var(--space-2);
    white-space: nowrap;
  }
</style>

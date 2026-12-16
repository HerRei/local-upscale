<script lang="ts">
  import HelpTip from './HelpTip.svelte';
  import SaveDestination from './SaveDestination.svelte';
  import { savedPhotoFormat, setsAlpha } from './lib/enhancePanel';
  import { detectedFfmpeg, systemCodecs } from './lib/ffmpeg';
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
    containerPatch,
    imageFormatChoices,
    imageQualityName,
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
  // Mirrors automatic_video_codec in the worker: the Mac's hardware HEVC
  // encoder for SDR MP4, LocalSR's AV1 otherwise.
  $: automaticHardware =
    Boolean(system) &&
    (settings.video_container ?? 'mp4') === 'mp4' &&
    settings.video_hdr_mode !== 'preserve' &&
    (Boolean(selectedMedia?.hdr_format) ||
      !(settings.step_stages ?? []).some((stage) => stage.step === 'sdr_to_hdr'));
  $: externalCodec = codec === 'h264' || codec === 'hevc';
  $: system = systemCodecs(capabilities);
  $: foundFfmpeg = detectedFfmpeg(capabilities);
  $: ffmpegDisplay =
    settings.external_ffmpeg_path || (foundFfmpeg.length ? `Found (${foundFfmpeg[0]})` : 'None');
  $: codecSuffix = system
    ? `via ${system.label}`
    : foundFfmpeg.length
      ? 'via FFmpeg'
      : 'needs your FFmpeg';

  $: imageFormats = imageFormatChoices(
    capabilities,
    settings.output_format,
    rawQueued,
    fitsQueued,
    features,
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
  $: qualityName = imageQualityName(savedFormat);
  const PHOTO_DEPTH_OPTIONS: readonly { value: PhotoBitDepth; label: string }[] = [
    { value: 'auto', label: 'Automatic' },
    { value: '8', label: '8-bit' },
    { value: '16', label: '16-bit' },
  ];
  $: containers = containerChoices(capabilities, settings.video_container, features);
  $: codecs = codecsForContainer(settings.video_container ?? 'mp4', capabilities);
  // ProRes and the image sequences have no quality setting.
  $: hasCrf =
    settings.video_container !== 'sequence' && codec !== 'prores' && codec !== 'prores_hq';
  $: sourceHdr = Boolean(selectedMedia?.hdr_format);
  $: bitDepth = bitDepthState(settings, { features, usingTemporalVideo, preservingHdr, sourceHdr });
  $: depthBlock = !usingTemporalVideo && !preservingHdr ? highDepthBlockReason(settings) : null;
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
  const sdrOnlyNote = ' · SDR only';

  $: colourOutputTip = selectedMedia?.hdr_format
    ? [
        preservingHdr
          ? `Keeps ${selectedMedia.hdr_format} in float precision through HAT and exports 10-bit BT.2020 HEVC. Thumbnails and live tiles are tone-mapped to SDR, and Dolby Vision dynamic metadata is not kept.`
          : `Converts this ${selectedMedia.hdr_format} video to 8-bit SDR before enhancing, matching the preview.`,
        settings.selected_model_id === '__custom__' && !usingTemporalVideo
          ? 'Custom checkpoints need a HAT model, checked when the file loads.'
          : '',
      ]
        .filter(Boolean)
        .join(' ')
    : '';

  function codecLabel(value: VideoCodec): string {
    switch (value) {
      case 'auto':
        return `Automatic · ${automaticHardware ? 'HEVC, hardware encoder' : 'AV1'}`;
      case 'ffv1':
        return 'FFV1 · lossless, MKV';
      case 'h264':
        return `H.264 · ${codecSuffix}`;
      case 'hevc':
        return `HEVC · ${codecSuffix}`;
      case 'prores':
        return `Apple ProRes 422 · ${codecSuffix}`;
      case 'prores_hq':
        return `Apple ProRes 422 HQ · 10-bit · ${codecSuffix}`;
      case 'png16':
        return 'PNG 16-bit';
      case 'tiff16':
        return 'TIFF 16-bit';
      default:
        return value.toUpperCase();
    }
  }

  function chooseCodec(value: VideoCodec): void {
    updateSettings(codecPatch(value, settings.video_bit_depth === 10 ? 10 : 8));
  }

  function chooseContainer(value: UiSettings['video_container']): void {
    updateSettings(containerPatch(value, codec, codecsForContainer(value ?? 'mp4', capabilities)));
  }
</script>

<span class="eyebrow">Output</span>
<div class="output-settings" class:locked={disabled}>
  {#if settings.task !== 'video'}
    <div class="field-row">
      <span class="label-with-tip">
        <label for="format">Format</label><HelpTip
          label="Format"
          text={`PNG and TIFF are lossless. JPEG, WebP, and HEIC make smaller files, and the quality slider sets how much detail they keep. HEIC is Mac only.${transparent ? ' With Remove background on, JPEG and HEIC are off because they cannot store transparency.' : ''}${imageFormats.some((choice) => choice.value === 'dng') ? ' DNG writes a 16-bit Linear DNG from camera RAW photos for Lightroom, Capture One, or darktable, and non-RAW files save as 16-bit TIFF.' : ''}${imageFormats.some((choice) => choice.value === 'fits') ? " FITS writes 32-bit values for stacking and astro programs and keeps the file's header." : ''}`}
        />
      </span><select
        id="format"
        {disabled}
        value={savedFormat}
        on:change={(event) =>
          updateSettings({
            output_format: event.currentTarget.value as UiSettings['output_format'],
          })}
      >
        {#each imageFormats as choice}{@const noAlpha =
            transparent && (choice.value === 'jpg' || choice.value === 'heic')}{@const tooSmall =
            formatOptionLimit(choice.value, limitEdge)}<option
            value={choice.value}
            title={choice.title}
            disabled={noAlpha || Boolean(tooSmall) || choice.disabled}
          >
            {choice.label}{noAlpha ? ' · no transparency' : tooSmall ? ` · ${tooSmall}` : ''}
          </option>{/each}
      </select>
    </div>
    {#if photoDepth.shown}
      <div class="field-row">
        <span class="label-with-tip">
          <span class="field-label" id="bit-depth-label">Bit depth</span><HelpTip
            label="Bit depth"
            text="Automatic keeps 16 bits when the photo has them, such as a 16-bit TIFF, a RAW or a FITS, and writes 8 bits otherwise. 16-bit files are about twice as large and hold smoother gradients for further editing."
          />
        </span>
        <div
          class="seg-inline photo-depth-switch"
          role="radiogroup"
          aria-labelledby="bit-depth-label"
        >
          {#each PHOTO_DEPTH_OPTIONS as option (option.value)}
            <button
              type="button"
              role="radio"
              aria-checked={photoDepth.value === option.value}
              tabindex={photoDepth.value === option.value ? 0 : -1}
              class:active={photoDepth.value === option.value}
              {disabled}
              on:keydown={radioGroupKeydown}
              on:click={() => updateSettings({ photo_bit_depth: option.value })}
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
            <label for="quality">{qualityName} quality</label><HelpTip
              label={`${qualityName} quality`}
              text="Higher numbers keep more detail and make larger files, and lower numbers compress harder. Default is 98."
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
        /> Preserve safe metadata and colour profile
      </label><HelpTip
        label="Metadata and colour profile"
        text="Keeps date, artist, and copyright tags plus the colour profile converted to sRGB. GPS coordinates and camera serial numbers are never copied."
      />
    </div>
  {:else}
    <div class="field-row">
      <span class="label-with-tip">
        <label for="container">Container</label><HelpTip
          label="Container"
          text={`MP4 is the default. MKV keeps decoded audio untouched, and MOV on a Mac holds HEVC or ProRes.${containers.some((choice) => choice.value === 'sequence') ? ' Image sequence writes one 16-bit frame per file into a folder, with WAV audio beside it.' : ''}`}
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
            {choice.label}{sdrOnly ? sdrOnlyNote : ''}
          </option>{/each}
      </select>
    </div>
    <div class="field-row">
      <span class="label-with-tip">
        <label for="video-codec">Video format</label><HelpTip
          label="Video format"
          text="AV1, VP9, and lossless FFV1 are built in. H.264 and HEVC come from macOS or an installed FFmpeg, and Automatic picks what this computer supports."
        />
      </span><select
        id="video-codec"
        {disabled}
        value={codec}
        on:change={(event) => chooseCodec(event.currentTarget.value as VideoCodec)}
      >
        {#each codecs as value}{@const sdrOnly =
            hdrOn && sdrOnlyFormat(value, undefined)}{@const depthBlocked =
            value === 'prores_hq' && codec !== 'prores_hq' && Boolean(depthBlock)}<option
            {value}
            title={depthBlocked ? (depthBlock ?? undefined) : undefined}
            disabled={sdrOnly || depthBlocked}
          >
            {codecLabel(value)}{sdrOnly ? sdrOnlyNote : ''}
          </option>{/each}
      </select>
    </div>
    {#if bitDepth.shown}
      <div class="field-row">
        <span class="label-with-tip">
          <span class="field-label" id="bit-depth-label">Bit depth</span><HelpTip
            label="Bit depth"
            text="10-bit keeps smoother gradients in skies and shadows for editing, and runs in full precision so it needs more time and memory. Needs AV1, VP9, FFV1, or HEVC. De-flicker, added frames, and Colour work in 8-bit and turn off."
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
              {depth}-bit
            </button>
          {/each}
        </div>
      </div>
    {/if}
    {#if codec === 'prores'}
      <p class="model-description">
        Apple ProRes 422 is written by {system?.label}'s own encoder into MOV. It is made for
        editing: files are many times larger than HEVC, and the quality setting does not apply.
      </p>
    {:else if externalCodec && system}
      <p class="model-description">
        LocalSR does not include patent-licensed H.264/HEVC encoders. This export is written by
        {system.label}'s own encoder into {settings.video_container === 'mov' ? 'MOV' : 'MP4'}, from
        a temporary lossless copy that needs extra disk space. MKV output needs an FFmpeg installed
        on your computer.
      </p>
    {:else if externalCodec}
      <p class="model-description">
        LocalSR does not include patent-licensed H.264/HEVC encoders. This export is written by the
        FFmpeg installed on your computer, from a temporary lossless copy that needs extra disk
        space.
      </p>
    {/if}
    <div class="field-row">
      <span class="label-with-tip">
        <span class="field-label">External FFmpeg</span><HelpTip
          label="External FFmpeg"
          text="Free video tool you install yourself. Leave this empty unless a video will not open or an export format asks for it, since LocalSR finds an installed copy automatically."
        />
      </span>
      <div class="engine-value">
        <span class="engine-active-label" title={ffmpegDisplay}>{ffmpegDisplay}</span>
        <button type="button" class="link-button" {disabled} on:click={onOpenFfmpegSettings}>
          Change…
        </button>
      </div>
    </div>
    {#if hasCrf}<div class="range-row">
        <div class="range-head">
          <span class="label-with-tip">
            <label for="crf">Video quality · CRF</label><HelpTip
              label="Video quality"
              text="Lower numbers keep more detail and make larger files, and higher numbers make smaller files. Lossless FFV1 and ProRes ignore it. Default is 18."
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
          /> AV1 film-grain synthesis
        </label><HelpTip
          label="AV1 film-grain synthesis"
          text="Stores Film grain as AV1 parameters instead of encoding every grain speck, which makes medium or strong grain smaller. Your video player generates the grain at playback."
        />
      </div>
    {/if}
    {#if selectedMedia?.hdr_format}
      <div class="field-row">
        <span class="label-with-tip">
          <label for="hdr-output">Colour output</label><HelpTip
            label="Colour output"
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
            Preserve {selectedMedia.hdr_format} · 10-bit HEVC · Labs{!hdrPreservationAvailable
              ? ' · unavailable for this model'
              : ''}
          </option>
          <option value="tone_map">Convert to SDR · 8-bit H.264</option>
        </select>
      </div>
    {/if}
    {#if hdrOffered}
      <div class="field-row">
        <span class="label-with-tip">
          <label for="hdr-output">Colour output</label><HelpTip
            label="Colour output"
            text="SDR keeps the brightness range as it is. HDR10 and HLG lift highlights for HDR screens in 10-bit, and shadows, mid-tones, and skin keep their brightness."
          />
        </span><select
          id="hdr-output"
          {disabled}
          value={hdrChoice}
          on:change={(event) =>
            updateSettings(hdrPatch(settings, event.currentTarget.value as 'sdr' | 'pq' | 'hlg'))}
        >
          {#each colourOutputChoices() as choice (choice.value)}
            <option value={choice.value}>{choice.label}</option>
          {/each}
        </select>
      </div>
      {#if hdrOn}
        <div class="range-row">
          <div class="range-head">
            <span class="label-with-tip">
              <label for="hdr-strength">HDR strength</label><HelpTip
                label="HDR strength"
                text="Sets how bright full white gets on an HDR screen, from about 330 nits at 0 to 1000 nits at 100."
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

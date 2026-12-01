// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import OutputSheet from './OutputSheet.svelte';
import { demoSnapshot } from './lib/demo';
import { outputSummary, outputTitle } from './lib/enhancePanel';
import type { CapabilityInfo, UiSettings } from './lib/types';

vi.mock('./lib/api', () => ({}));

afterEach(cleanup);

const base = demoSnapshot().capabilities;
const mac: CapabilityInfo = {
  ...base,
  media: {
    system_codecs: {
      label: 'macOS',
      decode: ['h264', 'hevc', 'aac'],
      encode: ['h264', 'hevc', 'prores', 'aac'],
      containers: ['mp4', 'mov'],
    },
    image_output: ['heic'],
    external_ffmpeg: { detected: [], candidates: [] },
  },
};

function renderSheet(
  settings: Partial<UiSettings>,
  capabilities: CapabilityInfo = base,
  extra: Partial<{
    updateSettings: (patch: Partial<UiSettings>) => void;
    chooseOutput: () => Promise<void>;
    onOpenFfmpegSettings: () => void;
    selectedMedia: ReturnType<typeof demoSnapshot>['media'][number];
    rawQueued: boolean;
    features: string[];
    usingTemporalVideo: boolean;
    preservingHdr: boolean;
    hdrPreservationAvailable: boolean;
    audioDisabled: boolean;
    disabled: boolean;
  }> = {},
) {
  const snapshot = demoSnapshot();
  const fullSettings = { ...snapshot.settings, ...settings };
  const updateSettings = extra.updateSettings ?? vi.fn();
  const audioModels = snapshot.catalog.audio_models ?? [];
  const selectedAudioModel =
    audioModels.find((m) => m.model_id === fullSettings.video_audio_model) ?? audioModels[0];
  render(OutputSheet, {
    settings: fullSettings,
    selectedMedia: extra.selectedMedia,
    rawQueued: extra.rawQueued ?? false,
    features: extra.features ?? [],
    capabilities,
    usingTemporalVideo: extra.usingTemporalVideo ?? false,
    preservingHdr: extra.preservingHdr ?? false,
    hdrPreservationAvailable: extra.hdrPreservationAvailable ?? false,
    audioDisabled: extra.audioDisabled ?? false,
    audioModels,
    selectedAudioModel,
    disabled: extra.disabled ?? false,
    updateSettings,
    chooseOutput: extra.chooseOutput ?? (async () => undefined),
    onOpenFfmpegSettings: extra.onOpenFfmpegSettings,
  });
  return updateSettings;
}

function options(label: string): string[] {
  return Array.from(screen.getByLabelText(label).querySelectorAll('option')).map(
    (option) => option.value,
  );
}

describe('outputSummary', () => {
  const baseSettings = {
    ...demoSnapshot().settings,
    output_directory: '/Users/hermes/Desktop',
  };

  it('formats photo summaries for lossless, lossy, and unset folders', () => {
    expect(outputSummary({ ...baseSettings, task: 'upscale', output_format: 'png' })).toBe(
      'PNG · Desktop',
    );
    expect(
      outputSummary({
        ...baseSettings,
        task: 'upscale',
        output_format: 'jpg',
        jpeg_quality: 98,
      }),
    ).toBe('JPEG 98 · Desktop');
    expect(
      outputSummary({
        ...baseSettings,
        task: 'upscale',
        output_format: 'png',
        output_directory: '',
      }),
    ).toBe('PNG · choose a folder');
  });

  it('formats video summaries with codec names, HDR, audio cleanup, and CRF', () => {
    expect(
      outputSummary({
        ...baseSettings,
        task: 'video',
        video_container: 'mp4',
        video_codec: 'av1',
        video_crf: 18,
      }),
    ).toBe('MP4 · AV1 · CRF 18 · Desktop');

    expect(
      outputSummary(
        {
          ...baseSettings,
          task: 'video',
          video_container: 'mp4',
          video_codec: 'hevc',
          video_crf: 18,
          video_clean_audio: true,
        },
        { preservingHdr: true, audioDisabled: false },
      ),
    ).toBe('MP4 · HEVC · HDR · CRF 18 · sound cleaned · Desktop');

    expect(
      outputSummary(
        {
          ...baseSettings,
          task: 'video',
          video_container: 'mp4',
          video_codec: 'auto',
          video_crf: 20,
          video_clean_audio: true,
        },
        { audioDisabled: true },
      ),
    ).toBe('MP4 · Automatic · CRF 20 · Desktop');

    expect(
      outputSummary({
        ...baseSettings,
        task: 'video',
        video_container: 'mkv',
        video_codec: 'ffv1',
      }),
    ).toBe('MKV · FFV1 · Desktop');
  });
});

describe('DNG output line', () => {
  const dngSettings = {
    ...demoSnapshot().settings,
    task: 'upscale' as const,
    output_format: 'dng' as const,
    output_directory: '/Users/hermes/Desktop',
  };

  it('reads TIFF 16-bit for a JPEG and DNG for a .CR3', () => {
    expect(outputSummary(dngSettings, { photoName: 'lake.jpg' })).toBe('TIFF 16-bit · Desktop');
    expect(outputSummary(dngSettings, { photoName: 'IMG_0007.CR3' })).toBe('DNG · Desktop');
    expect(outputSummary(dngSettings, { photoName: 'photo.dng' })).toBe('DNG · Desktop');
  });

  it('reads DNG when no photo is open, and leaves other formats alone', () => {
    expect(outputSummary(dngSettings)).toBe('DNG · Desktop');
    expect(outputSummary({ ...dngSettings, output_format: 'png' }, { photoName: 'a.jpg' })).toBe(
      'PNG · Desktop',
    );
  });

  it('the title says why the photo is saved as a TIFF', () => {
    expect(outputTitle(dngSettings, { photoName: 'lake.jpg' })).toBe(
      'TIFF 16-bit · Desktop · This photo is not a camera RAW, so it is saved as a 16-bit TIFF.',
    );
    expect(outputTitle(dngSettings, { photoName: 'IMG_0007.CR3' })).toBe('DNG · Desktop');
    expect(outputTitle(dngSettings)).toBe('DNG · Desktop');
  });

  it('a cut-out still wins: it is saved as PNG', () => {
    const cutOut = { ...dngSettings, step_stages: [{ step: 'remove_background' }] };
    expect(outputSummary(cutOut, { photoName: 'a.jpg' })).toBe('PNG · transparent · Desktop');
  });
});

describe('DNG in the Format list', () => {
  const dngEngine: CapabilityInfo = {
    ...base,
    media: { ...base.media!, image_output: ['dng'] },
  };
  const dngOption = () =>
    Array.from((screen.getByLabelText('Format') as HTMLSelectElement).options).find(
      (option) => option.value === 'dng',
    )!;

  it('is enabled with a RAW in the queue', () => {
    renderSheet({ task: 'upscale', output_format: 'png' }, dngEngine, { rawQueued: true });
    expect(dngOption().textContent).toBe('DNG');
    expect(dngOption().disabled).toBe(false);
  });

  it('reads RAW photos only and is disabled without one', () => {
    renderSheet({ task: 'upscale', output_format: 'png' }, dngEngine, { rawQueued: false });
    expect(dngOption().textContent).toBe('DNG · RAW photos only');
    expect(dngOption().disabled).toBe(true);
  });

  it('a stored DNG stays chosen', () => {
    renderSheet({ task: 'upscale', output_format: 'dng' }, dngEngine, { rawQueued: false });
    expect((screen.getByLabelText('Format') as HTMLSelectElement).value).toBe('dng');
    expect(dngOption().disabled).toBe(false);
  });

  it('a stored DNG of an engine that cannot save one keeps its option and says why', () => {
    renderSheet({ task: 'upscale', output_format: 'dng' }, base, { rawQueued: true });
    expect(dngOption().disabled).toBe(false);
    expect(dngOption().getAttribute('title')).toBe(
      'This engine cannot save DNG files. Update LocalSR or choose another format.',
    );
  });

  it('has no quality slider', () => {
    renderSheet({ task: 'upscale', output_format: 'dng' }, dngEngine, { rawQueued: true });
    expect(screen.queryByLabelText(/quality/)).toBeNull();
  });

  it('the Format tip describes DNG only where it is listed', async () => {
    renderSheet({ task: 'upscale', output_format: 'png' }, dngEngine, { rawQueued: true });
    const tip = document.getElementById('help-format')?.textContent ?? '';
    expect(tip).toContain(
      'DNG is for camera RAW photos: the result is a Linear DNG that Lightroom, Capture One or darktable keep editing as a RAW file. It is always 16-bit. A photo that is not a RAW is saved as a 16-bit TIFF instead.',
    );
    cleanup();
    renderSheet({ task: 'upscale', output_format: 'png' }, base);
    expect(document.getElementById('help-format')?.textContent ?? '').not.toContain('DNG');
  });
});

describe('HEIC image output', () => {
  it('is offered with a quality slider where the engine announces it', async () => {
    const update = renderSheet({ task: 'upscale', output_format: 'heic' }, mac);
    expect(options('Format')).toEqual(['png', 'jpg', 'tif', 'webp', 'heic']);
    const slider = screen.getByLabelText(/^HEIC quality/);
    await fireEvent.change(slider, { target: { value: '85' } });
    expect(update).toHaveBeenCalledWith({ jpeg_quality: 85 });
  });

  it('is hidden everywhere else, and PNG shows no quality slider', () => {
    renderSheet({ task: 'upscale', output_format: 'png' }, base);
    expect(options('Format')).toEqual(['png', 'jpg', 'tif', 'webp']);
    expect(screen.queryByLabelText(/quality/)).toBeNull();
  });
});

describe('Format limits', () => {
  const photo = (width: number, height: number) => ({
    ...demoSnapshot().media[0],
    kind: 'image' as const,
    width,
    height,
  });
  const format = () => screen.getByLabelText('Format') as HTMLSelectElement;
  const option = (value: string) =>
    Array.from(format().options).find((entry) => entry.value === value)!;

  it('WebP is disabled in the Format list and reads up to 16383 px', () => {
    renderSheet(
      { task: 'upscale', output_scale: 4, output_format: 'png', target_size: null },
      base,
      {
        selectedMedia: photo(6000, 4000),
      },
    );
    expect(option('webp').textContent).toBe('WebP · up to 16383 px');
    expect(option('webp').disabled).toBe(true);
    // 24000 px is inside what JPEG and the others store.
    expect(option('jpg').disabled).toBe(false);
    expect(option('jpg').textContent).toBe('JPEG');
    expect(option('png').disabled).toBe(false);
  });

  it('a size that fits leaves every option alone', () => {
    renderSheet(
      { task: 'upscale', output_scale: 2, output_format: 'png', target_size: null },
      base,
      {
        selectedMedia: photo(6000, 4000),
      },
    );
    expect(option('webp').disabled).toBe(false);
    expect(option('webp').textContent).toBe('WebP');
  });

  it('without a photo nothing is known, so nothing is disabled', () => {
    renderSheet(
      { task: 'upscale', output_scale: 4, output_format: 'png', target_size: null },
      base,
    );
    expect(option('webp').disabled).toBe(false);
  });

  it('a size in pixels disables the formats that cannot store it, with no photo needed', () => {
    renderSheet(
      {
        task: 'upscale',
        output_scale: 4,
        output_format: 'png',
        target_size: { kind: 'long_edge', pixels: 20_000 },
      },
      base,
    );
    expect(option('webp').textContent).toBe('WebP · up to 16383 px');
    expect(option('webp').disabled).toBe(true);
    expect(option('jpg').disabled).toBe(false);
  });

  it('a print size is judged by the photo it is fitted to', () => {
    renderSheet(
      {
        task: 'upscale',
        output_scale: 4,
        output_format: 'png',
        target_size: { kind: 'print', width: 100, height: 150, unit: 'cm', ppi: 300 },
      },
      base,
      { selectedMedia: photo(4000, 6000) },
    );
    expect(option('webp').disabled).toBe(true);
  });

  it('a chosen format stays chosen, with its limit shown', () => {
    renderSheet(
      { task: 'upscale', output_scale: 4, output_format: 'webp', target_size: null },
      base,
      {
        selectedMedia: photo(6000, 4000),
      },
    );
    expect(format().value).toBe('webp');
    expect(option('webp').textContent).toBe('WebP · up to 16383 px');
  });

  it('a video has no image formats to limit', () => {
    renderSheet({ task: 'video' }, base, { selectedMedia: photo(6000, 4000) });
    expect(screen.queryByLabelText('Format')).toBeNull();
  });
});

describe('MOV video output', () => {
  it('lists only HEVC and the ProRes codecs for MOV and switches the pair together', async () => {
    const update = renderSheet({ task: 'video', video_container: 'mov', video_codec: 'hevc' }, mac);
    expect(options('Container')).toEqual(['mp4', 'mkv', 'mov']);
    expect(options('Video format')).toEqual(['hevc', 'prores', 'prores_hq']);
    await fireEvent.change(screen.getByLabelText('Video format'), { target: { value: 'prores' } });
    expect(update).toHaveBeenLastCalledWith({ video_codec: 'prores', video_container: 'mov' });
    await fireEvent.change(screen.getByLabelText('Container'), { target: { value: 'mp4' } });
    expect(update).toHaveBeenLastCalledWith({ video_container: 'mp4' });
  });

  it('keeps the existing codecs for MP4 and moves to a MOV codec on choosing MOV', async () => {
    const update = renderSheet({ task: 'video', video_container: 'mp4', video_codec: 'av1' }, mac);
    expect(options('Video format')).toEqual(['auto', 'av1', 'vp9', 'ffv1', 'h264', 'hevc']);
    await fireEvent.change(screen.getByLabelText('Container'), { target: { value: 'mov' } });
    expect(update).toHaveBeenLastCalledWith({ video_container: 'mov', video_codec: 'hevc' });
  });

  it('is hidden where the system codecs are missing', () => {
    renderSheet({ task: 'video', video_container: 'mp4', video_codec: 'av1' }, base);
    expect(options('Container')).toEqual(['mp4', 'mkv']);
    expect(options('Video format')).not.toContain('prores');
  });
});

describe('Image sequence and ProRes 422 HQ output', () => {
  const FEATURES = ['video_sequence_output'];
  const video = (patch: Partial<UiSettings> = {}) => ({
    task: 'video' as const,
    video_container: 'mp4' as const,
    video_codec: 'av1' as const,
    ...patch,
  });
  const labels = (label: string) =>
    Array.from(screen.getByLabelText(label).querySelectorAll('option')).map(
      (option) => option.textContent,
    );

  it('Image sequence is a Container option where the engine lists it', () => {
    renderSheet(video(), base, { features: FEATURES });
    expect(labels('Container')).toEqual(['MP4', 'MKV', 'Image sequence']);
    cleanup();
    renderSheet(video(), base, { features: [] });
    expect(labels('Container')).toEqual(['MP4', 'MKV']);
  });

  it('choosing it writes PNG 16-bit in the same update, and leaving it writes Automatic', async () => {
    const update = renderSheet(video(), base, { features: FEATURES });
    await fireEvent.change(screen.getByLabelText('Container'), { target: { value: 'sequence' } });
    expect(update).toHaveBeenLastCalledWith({ video_container: 'sequence', video_codec: 'png16' });
    cleanup();
    const back = renderSheet(video({ video_container: 'sequence', video_codec: 'tiff16' }), base, {
      features: FEATURES,
    });
    await fireEvent.change(screen.getByLabelText('Container'), { target: { value: 'mp4' } });
    expect(back).toHaveBeenLastCalledWith({ video_container: 'mp4', video_codec: 'auto' });
  });

  it('lists PNG 16-bit and TIFF 16-bit and nothing else for it, with no quality slider', () => {
    renderSheet(video({ video_container: 'sequence', video_codec: 'png16' }), base, {
      features: FEATURES,
    });
    expect(labels('Video format')).toEqual(['PNG 16-bit', 'TIFF 16-bit']);
    expect(document.getElementById('crf')).toBeNull();
  });

  it('the Container tip describes the sequence only where it is listed', () => {
    renderSheet(video(), base, { features: FEATURES });
    expect(document.getElementById('help-container')?.textContent).toContain(
      ' Image sequence writes one 16-bit picture per frame into a folder, with the sound beside it as WAV, for editing programs.',
    );
    cleanup();
    renderSheet(video(), base, { features: [] });
    expect(document.getElementById('help-container')?.textContent).not.toContain('Image sequence');
  });

  it('ProRes 422 HQ is listed in MOV with its suffix, and has no quality slider', () => {
    renderSheet(video({ video_container: 'mov', video_codec: 'prores_hq' }), mac, {
      features: [],
    });
    expect(labels('Video format')).toEqual([
      'HEVC · via macOS',
      'Apple ProRes 422 · via macOS',
      'Apple ProRes 422 HQ · 10-bit · via macOS',
    ]);
    expect(document.getElementById('crf')).toBeNull();
  });

  it('Apple ProRes 422 has no quality slider either', () => {
    renderSheet(video({ video_container: 'mov', video_codec: 'prores' }), mac);
    expect(document.getElementById('crf')).toBeNull();
  });

  it('the quality slider stays for the codecs that use it', () => {
    renderSheet(video(), base);
    expect(document.getElementById('crf')).not.toBeNull();
  });

  it('choosing ProRes 422 HQ writes it with the MOV container', async () => {
    const update = renderSheet(video({ video_container: 'mov', video_codec: 'hevc' }), mac);
    await fireEvent.change(screen.getByLabelText('Video format'), {
      target: { value: 'prores_hq' },
    });
    expect(update).toHaveBeenLastCalledWith({ video_codec: 'prores_hq', video_container: 'mov' });
  });
});

describe('Bit depth row', () => {
  const FEATURES = ['video_high_depth_sdr'];
  const video = (patch: Partial<UiSettings> = {}) => ({
    task: 'video' as const,
    video_container: 'mp4' as const,
    video_codec: 'av1' as const,
    video_bit_depth: 8 as const,
    deflicker: false,
    video_interpolation: 'off' as const,
    fix_stages: [],
    step_stages: [],
    ...patch,
  });
  const row = () => screen.queryByRole('radiogroup', { name: 'Bit depth' });
  const segment = (name: string) => screen.getByRole('radio', { name }) as HTMLButtonElement;

  it('is hidden without the engine feature', () => {
    renderSheet(video(), mac);
    expect(row()).toBeNull();
  });

  it('sits after Video format and before the quality, with 8-bit pressed', () => {
    renderSheet(video(), mac, { features: FEATURES });
    expect(row()).toBeTruthy();
    expect(segment('8-bit').getAttribute('aria-checked')).toBe('true');
    expect(segment('10-bit').getAttribute('aria-checked')).toBe('false');
    expect(segment('10-bit').disabled).toBe(false);
    const codecField = screen.getByLabelText('Video format');
    const crf = document.getElementById('crf')!;
    expect(
      codecField.compareDocumentPosition(row()!) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(row()!.compareDocumentPosition(crf) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(document.getElementById('help-bit-depth')?.textContent).toBe(
      '10-bit keeps smoother gradients in skies and shadows and is what an editing program expects from an intermediate. The video is worked on in full precision, which takes more memory and time. It needs AV1, VP9, FFV1 or HEVC. De-flicker, added frames and Colour work on 8-bit pictures and are off with it.',
    );
  });

  it('10-bit writes video_bit_depth 10, and 8-bit writes 8', async () => {
    const update = renderSheet(video(), mac, { features: FEATURES });
    await fireEvent.click(segment('10-bit'));
    expect(update).toHaveBeenLastCalledWith({ video_bit_depth: 10 });
    cleanup();
    const back = renderSheet(video({ video_bit_depth: 10 }), mac, { features: FEATURES });
    expect(segment('10-bit').getAttribute('aria-checked')).toBe('true');
    await fireEvent.click(segment('8-bit'));
    expect(back).toHaveBeenLastCalledWith({ video_bit_depth: 8 });
  });

  it('H.264 disables 10-bit with its reason, and choosing it afterwards writes 8 in the same update', async () => {
    renderSheet(video({ video_codec: 'h264' }), mac, { features: FEATURES });
    expect(segment('10-bit').disabled).toBe(true);
    expect(segment('10-bit').getAttribute('title')).toBe(
      'H.264 is written in 8-bit here. Choose HEVC, AV1, VP9 or FFV1.',
    );
    cleanup();
    const update = renderSheet(video({ video_bit_depth: 10, video_codec: 'hevc' }), mac, {
      features: FEATURES,
    });
    await fireEvent.change(screen.getByLabelText('Video format'), { target: { value: 'h264' } });
    expect(update).toHaveBeenLastCalledWith({ video_codec: 'h264', video_bit_depth: 8 });
  });

  it('Apple ProRes 422 disables 10-bit', () => {
    renderSheet(video({ video_container: 'mov', video_codec: 'prores' }), mac, {
      features: FEATURES,
    });
    expect(segment('10-bit').disabled).toBe(true);
    expect(segment('10-bit').getAttribute('title')).toBe(
      'Apple ProRes 422 is written in 8-bit here. Choose ProRes 422 HQ.',
    );
  });

  it('ProRes 422 HQ presses 10-bit and disables 8-bit', () => {
    renderSheet(video({ video_container: 'mov', video_codec: 'prores_hq' }), mac, {
      features: FEATURES,
    });
    expect(segment('10-bit').getAttribute('aria-checked')).toBe('true');
    expect(segment('8-bit').disabled).toBe(true);
    expect(segment('8-bit').getAttribute('title')).toBe('ProRes 422 HQ is always 10-bit.');
  });

  it('SDR to HDR presses 10-bit and disables 8-bit', () => {
    renderSheet(video({ step_stages: [{ step: 'sdr_to_hdr', params: { format: 'pq' } }] }), mac, {
      features: FEATURES,
    });
    expect(segment('10-bit').getAttribute('aria-checked')).toBe('true');
    expect(segment('8-bit').disabled).toBe(true);
    expect(segment('8-bit').getAttribute('title')).toBe('HDR video is always 10-bit.');
  });

  it('De-flicker, added frames and Colour disable 10-bit, naming the ones that are on', () => {
    renderSheet(video({ deflicker: true, video_interpolation: 'x2' }), mac, {
      features: FEATURES,
    });
    expect(segment('10-bit').disabled).toBe(true);
    expect(segment('10-bit').getAttribute('title')).toBe(
      'Turn off De-flicker and added frames first: they work on 8-bit pictures.',
    );
  });

  it('is hidden for a temporal video model, with HDR preserved and for an image sequence', () => {
    renderSheet(video(), mac, { features: FEATURES, usingTemporalVideo: true });
    expect(row()).toBeNull();
    cleanup();
    renderSheet(video(), mac, { features: FEATURES, preservingHdr: true });
    expect(row()).toBeNull();
    cleanup();
    renderSheet(video({ video_container: 'sequence', video_codec: 'png16' }), mac, {
      features: FEATURES,
    });
    expect(row()).toBeNull();
  });

  it('a photo has no Bit depth row', () => {
    renderSheet({ task: 'upscale' }, mac, { features: FEATURES });
    expect(row()).toBeNull();
  });
});

describe('the Output line of a sequence and ProRes 422 HQ', () => {
  const settings = {
    ...demoSnapshot().settings,
    task: 'video' as const,
    video_crf: 18,
    output_directory: '/Users/hermes/Desktop',
  };
  it('reads Image sequence · PNG 16-bit · folder', () => {
    expect(outputSummary({ ...settings, video_container: 'sequence', video_codec: 'png16' })).toBe(
      'Image sequence · PNG 16-bit · Desktop',
    );
    expect(outputSummary({ ...settings, video_container: 'sequence', video_codec: 'tiff16' })).toBe(
      'Image sequence · TIFF 16-bit · Desktop',
    );
  });
  it('has no quality for ProRes 422 HQ', () => {
    expect(outputSummary({ ...settings, video_container: 'mov', video_codec: 'prores_hq' })).toBe(
      'MOV · ProRes 422 HQ · Desktop',
    );
  });
});

describe('the Output line with 10-bit', () => {
  const settings = {
    ...demoSnapshot().settings,
    task: 'video' as const,
    video_container: 'mp4' as const,
    video_codec: 'av1' as const,
    video_crf: 18,
    video_bit_depth: 10 as const,
    output_directory: '/Users/hermes/Desktop',
  };
  it('adds 10-bit after the format when the row is on', () => {
    expect(outputSummary(settings, { highDepth: true })).toBe(
      'MP4 · AV1 · 10-bit · CRF 18 · Desktop',
    );
    expect(outputSummary(settings)).toBe('MP4 · AV1 · CRF 18 · Desktop');
  });
});

describe('External FFmpeg shortcut', () => {
  it('shows detected or chosen FFmpeg status and opens Storage settings on Change…', async () => {
    const onOpenFfmpegSettings = vi.fn();
    renderSheet({ task: 'video', external_ffmpeg_path: '/usr/bin/ffmpeg' }, mac, {
      onOpenFfmpegSettings,
    });
    expect(screen.getByText('/usr/bin/ffmpeg')).toBeTruthy();
    const row = screen.getByText('External FFmpeg').closest('.field-row') as HTMLElement;
    const change = row.querySelector('button.link-button') as HTMLButtonElement;
    expect(change.textContent).toBe('Change…');
    await fireEvent.click(change);
    expect(onOpenFfmpegSettings).toHaveBeenCalledTimes(1);

    cleanup();
    renderSheet({ task: 'video', external_ffmpeg_path: '' }, mac);
    expect(screen.getByText('None')).toBeTruthy();
  });
});

describe('HDR colour output and audio cleanup', () => {
  it('shows Colour output only for an HDR source and updates HDR mode with FP32 and deflicker off', async () => {
    renderSheet({ task: 'video' }, mac);
    expect(screen.queryByLabelText('Colour output')).toBeNull();

    cleanup();
    const update = renderSheet({ task: 'video', video_hdr_mode: 'tone_map' }, mac, {
      hdrPreservationAvailable: true,
      selectedMedia: {
        id: 'hdr',
        name: 'hdr.mp4',
        path: '/hdr.mp4',
        kind: 'video',
        width: 1920,
        height: 1080,
        frame_count: 240,
        fps: 24,
        duration_seconds: 10,
        preview_data_url: '',
        probe_status: 'ready',
        error: '',
        selected: true,
        hdr_format: 'HLG',
      },
    });
    const select = screen.getByLabelText('Colour output') as HTMLSelectElement;
    await fireEvent.change(select, { target: { value: 'preserve' } });
    expect(update).toHaveBeenCalledWith({
      video_hdr_mode: 'preserve',
      precision: 'fp32',
      deflicker: false,
    });
  });

  it('disables Clean up audio when a video has no audio track', () => {
    renderSheet({ task: 'video', video_clean_audio: true }, mac, { audioDisabled: true });
    const checkbox = screen.getByRole('checkbox', { name: 'Clean up audio' }) as HTMLInputElement;
    expect(checkbox.disabled).toBe(true);
    expect(checkbox.checked).toBe(false);
    expect(screen.getByText('This video has no audio track.')).toBeTruthy();
  });
});

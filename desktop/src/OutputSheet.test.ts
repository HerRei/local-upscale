// @vitest-environment jsdom

import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';

import OutputSheet from './OutputSheet.svelte';
import { demoSnapshot } from './lib/demo';
import { outputSummary, outputTitle } from './lib/enhancePanel';
import { radioGroupKeydown } from './lib/keyboard';
import { photoDepthRow } from './lib/outputFormats';
import { recipeSettingsPatch } from './lib/recipes';
import { buildStartInput } from './lib/startInput';
import type { CapabilityInfo, Recipe, UiSettings } from './lib/types';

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
    fitsQueued: boolean;
    features: string[];
    radioGroupKeydown: (event: KeyboardEvent) => void;
    usingTemporalVideo: boolean;
    preservingHdr: boolean;
    hdrPreservationAvailable: boolean;
    disabled: boolean;
  }> = {},
) {
  const snapshot = demoSnapshot();
  const fullSettings = { ...snapshot.settings, ...settings };
  const updateSettings = extra.updateSettings ?? vi.fn();
  render(OutputSheet, {
    settings: fullSettings,
    selectedMedia: extra.selectedMedia,
    rawQueued: extra.rawQueued ?? false,
    fitsQueued: extra.fitsQueued ?? false,
    features: extra.features ?? [],
    ...(extra.radioGroupKeydown ? { radioGroupKeydown: extra.radioGroupKeydown } : {}),
    capabilities,
    usingTemporalVideo: extra.usingTemporalVideo ?? false,
    preservingHdr: extra.preservingHdr ?? false,
    hdrPreservationAvailable: extra.hdrPreservationAvailable ?? false,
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
    ).toBe('MP4 · HEVC · HDR · CRF 18 · Desktop');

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
    expect(outputSummary(cutOut, { photoName: 'a.jpg' })).toBe('PNG, not DNG · transparent');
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

  it('says under Format that a photo that is not RAW is saved as 16-bit TIFF (A2-16)', () => {
    const photo = (path: string) => ({
      ...demoSnapshot().media[0],
      kind: 'image' as const,
      width: 800,
      height: 600,
      path,
    });
    const note = () => document.querySelector('.output-settings > p.model-description');
    renderSheet({ task: 'upscale', output_format: 'dng' }, dngEngine, {
      rawQueued: true,
      selectedMedia: photo('/photos/png_rgb8.png'),
    });
    expect(note()?.textContent).toBe(
      'DNG is for camera RAW photos; other files save as 16-bit TIFF.',
    );
    cleanup();
    renderSheet({ task: 'upscale', output_format: 'dng' }, dngEngine, {
      rawQueued: true,
      selectedMedia: photo('/photos/shot.ARW'),
    });
    expect(note()).toBeNull();
  });

  it('has no quality slider', () => {
    renderSheet({ task: 'upscale', output_format: 'dng' }, dngEngine, { rawQueued: true });
    expect(screen.queryByLabelText(/quality/)).toBeNull();
  });

  it('the Format tip describes DNG only where it is listed', async () => {
    renderSheet({ task: 'upscale', output_format: 'png' }, dngEngine, { rawQueued: true });
    const tip = document.getElementById('help-format')?.textContent ?? '';
    expect(tip).toContain('DNG is for camera RAW photos; other files save as 16-bit TIFF.');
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

  it('disables WebP when a height target makes a wide photo exceed 16383 px', () => {
    renderSheet(
      {
        task: 'upscale',
        output_scale: 4,
        output_format: 'png',
        target_size: { kind: 'height', pixels: 10_000 },
      },
      base,
      { selectedMedia: photo(3000, 1500) },
    );
    expect(option('webp').disabled).toBe(true);
    expect(option('webp').textContent).toBe('WebP · up to 16383 px');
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
      ' Image sequence writes one 16-bit file per frame plus WAV audio.',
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

  it('lossless FFV1 has no quality slider (GUI campaign B07)', () => {
    renderSheet(video({ video_container: 'mkv', video_codec: 'ffv1' }), base);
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

  it('disables Image sequence in Container while De-flicker, added frames, slow motion or Colour is on', () => {
    const cases: [Partial<UiSettings>, string][] = [
      [{ deflicker: true }, 'Turn off De-flicker first: it only works in 8-bit.'],
      [{ video_interpolation: 'x2' }, 'Turn off added frames first: they only work in 8-bit.'],
      [
        { video_interpolation: 'x2', video_slow_motion: true },
        'Turn off added frames first: they only work in 8-bit.',
      ],
      [
        { fix_stages: [{ fix: 'colour', model_id: 'ddcolor_modelscope' }] },
        'Turn off Colour first: it only works in 8-bit.',
      ],
      [
        { deflicker: true, video_interpolation: 'fps60' },
        'Turn off De-flicker and added frames first: they only work in 8-bit.',
      ],
    ];
    for (const [patch, expected] of cases) {
      cleanup();
      renderSheet(video(patch), base, { features: FEATURES });
      const select = screen.getByLabelText('Container') as HTMLSelectElement;
      const option = Array.from(select.options).find((o) => o.value === 'sequence')!;
      expect(option.disabled).toBe(true);
      expect(option.getAttribute('title')).toBe(expected);
    }
    // When Image sequence is already chosen, it stays selectable so the user can see it and switch away.
    cleanup();
    renderSheet(
      video({ video_container: 'sequence', video_codec: 'png16', deflicker: true }),
      base,
      { features: FEATURES },
    );
    const select = screen.getByLabelText('Container') as HTMLSelectElement;
    const option = Array.from(select.options).find((o) => o.value === 'sequence')!;
    expect(option.disabled).toBe(false);
  });
});

describe('SDR to HDR in Colour output', () => {
  const FEATURES = ['video_sdr_to_hdr', 'video_high_depth_sdr', 'video_sequence_output'];
  const sdrClip = {
    ...demoSnapshot().media[0],
    kind: 'video' as const,
    width: 1920,
    height: 1080,
    fps: 24,
  };
  const hdrClip = { ...sdrClip, hdr_format: 'HLG' as const };
  const video = (patch: Partial<UiSettings> = {}) => ({
    task: 'video' as const,
    video_container: 'mp4' as const,
    video_codec: 'av1' as const,
    step_stages: [],
    ...patch,
  });
  const colour = () => screen.queryByLabelText('Colour output') as HTMLSelectElement | null;
  const optionTexts = (select: HTMLSelectElement) =>
    Array.from(select.options).map((option) => option.textContent);

  it('an SDR video with the feature lists SDR, HDR10 and HLG', () => {
    renderSheet(video(), mac, { features: FEATURES, selectedMedia: sdrClip });
    expect(optionTexts(colour()!)).toEqual([
      'SDR',
      'HDR10 (PQ) · 10-bit · Labs',
      'HLG · 10-bit · Labs',
    ]);
    expect(colour()!.value).toBe('sdr');
    expect(screen.queryByLabelText('HDR strength')).toBeNull();
    expect(document.getElementById('help-colour-output')?.textContent).toBe(
      'SDR keeps the brightness range as it is. HDR10 and HLG lift highlights for HDR screens; shadows, mid-tones and skin keep their brightness.',
    );
  });

  it('is not there without the feature, for a temporal model or with no video open', () => {
    renderSheet(video(), mac, { features: [], selectedMedia: sdrClip });
    expect(colour()).toBeNull();
    cleanup();
    renderSheet(video(), mac, {
      features: FEATURES,
      selectedMedia: sdrClip,
      usingTemporalVideo: true,
    });
    expect(colour()).toBeNull();
    cleanup();
    renderSheet(video(), mac, { features: FEATURES });
    expect(colour()).toBeNull();
  });

  it('an HDR source keeps today’s two options', () => {
    renderSheet(video(), mac, {
      features: FEATURES,
      selectedMedia: hdrClip,
      hdrPreservationAvailable: true,
    });
    expect(optionTexts(colour()!)).toEqual([
      'Preserve HLG · 10-bit · Labs',
      'Convert to SDR · 8-bit',
    ]);
  });

  it('HDR10 stores the step with format pq and strength 0.5', async () => {
    const update = renderSheet(video(), mac, { features: FEATURES, selectedMedia: sdrClip });
    await fireEvent.change(colour()!, { target: { value: 'pq' } });
    expect(update).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } }],
    });
  });

  it('it moves H.264 to Automatic in the same update', async () => {
    const update = renderSheet(video({ video_codec: 'h264' }), mac, {
      features: FEATURES,
      selectedMedia: sdrClip,
    });
    await fireEvent.change(colour()!, { target: { value: 'hlg' } });
    expect(update).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'sdr_to_hdr', params: { format: 'hlg', strength: 0.5 } }],
      video_codec: 'auto',
      video_container: 'mp4',
    });
  });

  it('SDR removes the step', async () => {
    const update = renderSheet(
      video({ step_stages: [{ step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } }] }),
      mac,
      { features: FEATURES, selectedMedia: sdrClip },
    );
    expect(colour()!.value).toBe('pq');
    await fireEvent.change(colour()!, { target: { value: 'sdr' } });
    expect(update).toHaveBeenLastCalledWith({ step_stages: [] });
  });

  it('HDR strength shows only with an HDR choice, and 80 stores 0.8', async () => {
    const update = renderSheet(
      video({ step_stages: [{ step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } }] }),
      mac,
      { features: FEATURES, selectedMedia: sdrClip },
    );
    const slider = screen.getByLabelText('HDR strength') as HTMLInputElement;
    expect(slider.min).toBe('0');
    expect(slider.max).toBe('100');
    expect(slider.step).toBe('5');
    expect(slider.value).toBe('50');
    expect(document.getElementById('help-hdr-strength')?.textContent).toBe(
      'Sets how bright full white gets on an HDR screen, from about 330 nits at 0 to 1000 nits at 100.',
    );
    await fireEvent.input(slider, { target: { value: '80' } });
    expect(update).not.toHaveBeenCalled();
    await fireEvent.change(slider, { target: { value: '80' } });
    expect(update).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.8 } }],
    });
  });

  it('while HDR is chosen the formats that cannot hold it are disabled and read SDR only', () => {
    renderSheet(
      video({
        video_container: 'mov',
        video_codec: 'hevc',
        step_stages: [{ step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } }],
      }),
      mac,
      { features: FEATURES, selectedMedia: sdrClip },
    );
    const codec = screen.getByLabelText('Video format') as HTMLSelectElement;
    const byValue = (value: string) => Array.from(codec.options).find((o) => o.value === value)!;
    expect(byValue('prores').disabled).toBe(true);
    expect(byValue('prores').textContent).toBe('Apple ProRes 422 · via macOS · SDR only');
    expect(byValue('prores_hq').disabled).toBe(true);
    expect(byValue('prores_hq').textContent).toBe(
      'Apple ProRes 422 HQ · 10-bit · via macOS · SDR only',
    );
    expect(byValue('hevc').disabled).toBe(false);
    const container = screen.getByLabelText('Container') as HTMLSelectElement;
    const sequence = Array.from(container.options).find((o) => o.value === 'sequence')!;
    expect(sequence.disabled).toBe(true);
    expect(sequence.textContent).toBe('Image sequence · SDR only');
    expect(Array.from(container.options).find((o) => o.value === 'mov')!.disabled).toBe(false);
  });

  it('H.264 reads SDR only too', () => {
    renderSheet(
      video({ step_stages: [{ step: 'sdr_to_hdr', params: { format: 'hlg', strength: 0.5 } }] }),
      mac,
      { features: FEATURES, selectedMedia: sdrClip },
    );
    const h264 = Array.from(
      (screen.getByLabelText('Video format') as HTMLSelectElement).options,
    ).find((o) => o.value === 'h264')!;
    expect(h264.disabled).toBe(true);
    expect(h264.textContent).toBe('H.264 · via macOS · SDR only');
  });

  it('Bit depth shows 10-bit, fixed', () => {
    renderSheet(
      video({ step_stages: [{ step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } }] }),
      mac,
      { features: FEATURES, selectedMedia: sdrClip },
    );
    expect(screen.getByRole('radio', { name: '10-bit' }).getAttribute('aria-checked')).toBe('true');
    const eight = screen.getByRole('radio', { name: '8-bit' }) as HTMLButtonElement;
    expect(eight.disabled).toBe(true);
    expect(eight.getAttribute('title')).toBe('HDR video is always 10-bit.');
  });

  it('formats stay enabled while the output is SDR', () => {
    renderSheet(video({ video_codec: 'h264' }), mac, {
      features: FEATURES,
      selectedMedia: sdrClip,
    });
    const h264 = Array.from(
      (screen.getByLabelText('Video format') as HTMLSelectElement).options,
    ).find((o) => o.value === 'h264')!;
    expect(h264.disabled).toBe(false);
    expect(h264.textContent).toBe('H.264 · via macOS');
  });
});

describe('the Output line with SDR to HDR', () => {
  const settings = {
    ...demoSnapshot().settings,
    task: 'video' as const,
    video_container: 'mp4' as const,
    video_codec: 'av1' as const,
    video_crf: 18,
    output_directory: '/Users/hermes/Desktop',
  };
  it('adds HDR10 or HLG after the format', () => {
    expect(outputSummary(settings, { sdrToHdr: 'pq' })).toBe(
      'MP4 · AV1 · HDR10 · CRF 18 · Desktop',
    );
    expect(outputSummary(settings, { sdrToHdr: 'hlg', highDepth: true })).toBe(
      'MP4 · AV1 · 10-bit · HLG · CRF 18 · Desktop',
    );
    expect(outputSummary(settings, { sdrToHdr: null })).toBe('MP4 · AV1 · CRF 18 · Desktop');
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
      '10-bit keeps smoother gradients and needs more time and memory. It needs AV1, VP9, FFV1, HEVC or ProRes 422 HQ, and turns off De-flicker, Temporal denoise, added frames and Colour.',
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
      'Apple ProRes 422 is written from 8-bit frames here. For 10-bit, choose ProRes 422 HQ.',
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
      'Turn off De-flicker and added frames first: they only work in 8-bit.',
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

  it('a photo does not show the video 10-bit row, and a JPEG photo has no Bit depth row', () => {
    renderSheet({ task: 'upscale', output_format: 'png' }, mac, { features: FEATURES });
    expect(screen.queryByRole('radio', { name: '10-bit' })).toBeNull();
    cleanup();
    renderSheet({ task: 'upscale', output_format: 'jpg' }, mac, { features: FEATURES });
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

  it('does not render Clean up audio or #audio-model for a video', () => {
    renderSheet({ task: 'video', video_clean_audio: true }, mac);
    expect(screen.queryByText(/Clean up audio/i)).toBeNull();
    expect(document.getElementById('audio-model')).toBeNull();
  });

  it('labels Automatic as AV1 on macOS when SDR to HDR is enabled on an SDR MP4', () => {
    renderSheet(
      {
        task: 'video',
        video_container: 'mp4',
        video_codec: 'auto',
        video_hdr_mode: 'tone_map',
        step_stages: [{ step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } }],
      },
      mac,
      { features: ['video_sdr_to_hdr'] },
    );
    const select = screen.getByLabelText('Video format') as HTMLSelectElement;
    const auto = Array.from(select.options).find((entry) => entry.value === 'auto')!;
    expect(auto.textContent).toBe('Automatic · AV1');
  });

  it.each([
    // Lane 464 P5c-1: Automatic takes a system codec only when Windows can also decode it.
    {
      decode: ['h264', 'hevc', 'aac'],
      encode: ['h264', 'aac'],
      label: 'Automatic · H.264, hardware encoder',
    },
    {
      decode: ['h264', 'aac'],
      encode: ['h264', 'hevc', 'aac'],
      label: 'Automatic · H.264, hardware encoder',
    },
    { decode: ['hevc', 'aac'], encode: ['aac'], label: 'Automatic · AV1' },
  ])(
    'labels Automatic on Windows by what it can encode and decode ($label)',
    ({ decode, encode, label }) => {
      const windows: CapabilityInfo = {
        ...mac,
        media: {
          ...mac.media!,
          system_codecs: { label: 'Windows', decode, encode, containers: ['mp4'] },
        },
      };
      renderSheet({ task: 'video', video_container: 'mp4', video_codec: 'auto' }, windows);
      const select = screen.getByLabelText('Video format') as HTMLSelectElement;
      const auto = Array.from(select.options).find((entry) => entry.value === 'auto')!;
      expect(auto.textContent).toBe(label);
    },
  );
});

describe('AV1 film-grain synthesis option in OutputSheet', () => {
  it('stays hidden until Film grain is ticked and output is AV1, defaults off, and updates settings', async () => {
    renderSheet({ task: 'video', video_codec: 'av1' }, mac, {
      features: ['video_av1_film_grain'],
    });
    expect(screen.queryByRole('checkbox', { name: 'AV1 film-grain synthesis' })).toBeNull();

    cleanup();
    renderSheet(
      {
        task: 'video',
        video_codec: 'vp9',
        step_stages: [{ step: 'grain', params: { strength: 25, size: 1, colour: false } }],
      },
      mac,
      { features: ['video_av1_film_grain'] },
    );
    expect(screen.queryByRole('checkbox', { name: 'AV1 film-grain synthesis' })).toBeNull();

    cleanup();
    const update = renderSheet(
      {
        task: 'video',
        video_codec: 'av1',
        step_stages: [{ step: 'grain', params: { strength: 25, size: 1, colour: false } }],
      },
      mac,
      { features: ['video_av1_film_grain'] },
    );
    const checkbox = screen.getByRole('checkbox', {
      name: 'AV1 film-grain synthesis',
    }) as HTMLInputElement;
    expect(checkbox.checked).toBe(false);
    await fireEvent.click(checkbox);
    expect(update).toHaveBeenCalledWith({ video_av1_film_grain: true });
  });
});

describe('SaveDestination in OutputSheet', () => {
  it('renders Save to and Name inside the joined card and triggers chooseOutput', async () => {
    const chooseOutput = vi.fn(async () => undefined);
    renderSheet({ task: 'upscale', output_directory: '/Users/demo/Desktop' }, base, {
      chooseOutput,
    });
    const saveTo = screen.getByRole('button', { name: 'Save to /Users/demo/Desktop' });
    const card = saveTo.closest('.destination');
    expect(card).toBeTruthy();
    expect(card?.contains(screen.getByRole('button', { name: /Name: .*Change/ }))).toBe(true);
    await fireEvent.click(saveTo);
    expect(chooseOutput).toHaveBeenCalledTimes(1);
  });
});

it('offers all three Save to modes and writes the selected mode', async () => {
  const update = renderSheet({ output_directory: '/Users/demo/Desktop' });
  const select = screen.getByLabelText('Save to') as HTMLSelectElement;
  expect(Array.from(select.options).map((option) => option.textContent)).toEqual([
    'Next to each original',
    'One folder',
    'Ask when I start',
  ]);
  expect(select.value).toBe('folder');
  expect(document.getElementById('help-save-to')?.textContent).toBe(
    'Where results are saved. They always get new names: existing files are never replaced and originals stay untouched.',
  );
  await fireEvent.change(select, { target: { value: 'beside' } });
  expect(update).toHaveBeenCalledWith({ output_location: 'beside' });
});

it('summarises the folder for each mode and the open file', () => {
  const settings = {
    ...demoSnapshot().settings,
    task: 'upscale' as const,
    output_format: 'png' as const,
    output_directory: '/out/Stored',
  };
  expect(outputSummary(settings)).toBe('PNG · Stored');
  expect(
    outputSummary({ ...settings, output_location: 'beside' }, { besideFolder: '/photos/Trip' }),
  ).toBe('PNG · Trip');
  expect(
    outputTitle({ ...settings, output_location: 'beside' }, { besideFolder: '/photos/Trip' }),
  ).toBe('Saved next to the original, in /photos/Trip');
  expect(outputSummary({ ...settings, output_location: 'ask' })).toBe('PNG · asks at start');
  expect(
    outputSummary(
      { ...settings, output_location: 'ask' },
      { runBusy: true, activeAskFolder: '/out/Active' },
    ),
  ).toBe('PNG · Active');
});

it('shows the parent of an image sequence opened from its first frame', () => {
  const settings = {
    ...demoSnapshot().settings,
    task: 'video' as const,
    output_location: 'beside' as const,
  };
  // The host saves a sequence beside its folder, including when the accepted input is a frame.
  const firstFrame = {
    ...demoSnapshot().media[0],
    path: '/photos/sequence/frame0001.png',
    image_sequence: true,
    beside_folder: '/photos',
  };
  const folder = { ...firstFrame, path: '/photos/sequence.png', beside_folder: '/photos' };
  expect(outputSummary(settings, { besideFolder: firstFrame.beside_folder })).toMatch(/ · photos$/);
  expect(outputSummary(settings, { besideFolder: folder.beside_folder })).toMatch(/ · photos$/);
  expect(outputSummary(settings, { besideFolder: '/photos/sequence.png' })).toMatch(
    / · sequence\.png$/,
  );
  expect(outputSummary(settings)).toMatch(/ · next to each original$/);
  expect(outputTitle(settings)).toBe('Saved next to each original');
});

describe('photo Bit depth row (W-07)', () => {
  const row = () => screen.queryByRole('radiogroup', { name: 'Bit depth' });
  const segment = (name: string) => screen.getByRole('radio', { name }) as HTMLButtonElement;

  it('Bit depth writes photo_bit_depth', async () => {
    const update = renderSheet({
      task: 'upscale',
      output_format: 'tif',
      photo_bit_depth: 'auto',
    });
    expect(row()).toBeTruthy();
    const format = screen.getByLabelText('Format');
    expect(format.compareDocumentPosition(row()!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    const radios = Array.from(row()!.querySelectorAll<HTMLButtonElement>('button[role="radio"]'));
    expect(radios.map((button) => button.textContent)).toEqual(['Automatic', '8-bit', '16-bit']);
    expect(segment('Automatic').getAttribute('aria-checked')).toBe('true');
    expect(segment('Automatic').tabIndex).toBe(0);
    expect(segment('8-bit').getAttribute('aria-checked')).toBe('false');
    expect(segment('8-bit').tabIndex).toBe(-1);
    expect(segment('16-bit').getAttribute('aria-checked')).toBe('false');
    expect(segment('16-bit').tabIndex).toBe(-1);
    expect(document.getElementById('help-bit-depth')?.textContent).toBe(
      'Automatic keeps 16 bits when the photo has them, otherwise 8. 16-bit files are about twice as large and better for further editing.',
    );

    await fireEvent.click(segment('8-bit'));
    expect(update).toHaveBeenLastCalledWith({ photo_bit_depth: '8', output_bit_depth: 8 });
    await fireEvent.click(segment('16-bit'));
    expect(update).toHaveBeenLastCalledWith({ photo_bit_depth: '16', output_bit_depth: 16 });

    cleanup();
    const back = renderSheet({
      task: 'upscale',
      output_format: 'png',
      photo_bit_depth: '16',
    });
    expect(segment('16-bit').getAttribute('aria-checked')).toBe('true');
    expect(segment('16-bit').tabIndex).toBe(0);
    expect(segment('Automatic').tabIndex).toBe(-1);
    await fireEvent.click(segment('Automatic'));
    expect(back).toHaveBeenLastCalledWith({ photo_bit_depth: 'auto', output_bit_depth: 8 });

    for (const output_format of ['jpg', 'webp', 'heic', 'dng', 'fits'] as const) {
      cleanup();
      renderSheet({ task: 'upscale', output_format, photo_bit_depth: 'auto' }, mac);
      expect(row()).toBeNull();
    }

    // Remove background keeps the row for PNG and TIFF.
    cleanup();
    renderSheet({
      task: 'upscale',
      output_format: 'tif',
      photo_bit_depth: 'auto',
      step_stages: [{ step: 'remove_background' }],
    });
    expect(row()).toBeTruthy();

    // Arrow keys move focus and activate the next segment with roving tabindex.
    cleanup();
    const keyUpdate = renderSheet(
      { task: 'upscale', output_format: 'tif', photo_bit_depth: 'auto' },
      base,
      { radioGroupKeydown },
    );
    segment('Automatic').focus();
    await fireEvent.keyDown(segment('Automatic'), { key: 'ArrowRight' });
    expect(document.activeElement).toBe(segment('8-bit'));
    expect(keyUpdate).toHaveBeenLastCalledWith({ photo_bit_depth: '8', output_bit_depth: 8 });
  });

  // Mirrors job_plan.rs resolve_photo_bit_depth, the host side of every photo job.
  function hostResolve(format: string, photo: string | undefined, legacy: number, bits: number) {
    if (format === 'dng' || format === 'fits') return 16;
    if (format !== 'png' && format !== 'tif') return 8;
    if (photo === '16') return 16;
    if (photo === '8') return 8;
    return legacy === 16 || bits > 8 ? 16 : 8;
  }

  it('Automatic after a 16-bit preset saves what the row says (bug hunt F2)', async () => {
    const snap = demoSnapshot();
    const start: UiSettings = {
      ...snap.settings,
      task: 'upscale',
      output_format: 'png',
      output_bit_depth: 8,
      photo_bit_depth: 'auto',
    };
    const preset = {
      id: 'p16',
      name: '16-bit PNG',
      task: 'upscale',
      model_id: start.selected_model_id,
      output_scale: 4,
      tile_size: 256,
      halo: 32,
      precision: 'auto',
      safe_memory: false,
      video_model_id: 'frame_by_frame',
      output_format: 'png',
      output_bit_depth: 16,
      photo_bit_depth: '16',
      stages: [],
    } as unknown as Recipe;
    const applied: UiSettings = { ...start, ...recipeSettingsPatch(preset, snap, start) };
    expect(applied.output_bit_depth).toBe(16);

    const update = renderSheet(applied);
    await fireEvent.click(segment('Automatic'));
    const automatic: UiSettings = { ...applied, ...vi.mocked(update).mock.lastCall![0] };
    const shown = photoDepthRow(automatic, { bits: 8, kind: 'image' });
    const input = buildStartInput(automatic, {
      mediaIds: ['m'],
      task: 'upscale',
      batchMode: false,
    });
    expect(shown.value).toBe('auto');
    expect(
      hostResolve(input.output_format, input.photo_bit_depth, input.output_bit_depth ?? 8, 8),
    ).toBe(shown.resolved);
  });

  it('a format without 16 bits drops a 16-bit output_bit_depth the host would refuse', async () => {
    const update = renderSheet({
      task: 'upscale',
      output_format: 'png',
      output_bit_depth: 16,
      photo_bit_depth: '16',
    });
    await fireEvent.change(screen.getByLabelText('Format'), { target: { value: 'jpg' } });
    expect(update).toHaveBeenLastCalledWith({ output_format: 'jpg', output_bit_depth: 8 });
    await fireEvent.change(screen.getByLabelText('Format'), { target: { value: 'tif' } });
    expect(update).toHaveBeenLastCalledWith({ output_format: 'tif' });
  });

  it('FITS is listed for a FITS photo and disabled without one', () => {
    // Without engine feature image_fits, FITS is not offered.
    renderSheet({ task: 'upscale', output_format: 'png' }, base, { features: [] });
    expect(options('Format')).not.toContain('fits');
    expect(document.getElementById('help-format')?.textContent).not.toContain(
      'FITS keeps 32-bit values',
    );
    cleanup();

    // With image_fits and no FITS photo queued: disabled with exact copy.
    renderSheet({ task: 'upscale', output_format: 'png' }, base, {
      features: ['image_fits'],
      fitsQueued: false,
    });
    const disabledOpt = screen
      .getByLabelText('Format')
      .querySelector<HTMLOptionElement>('option[value="fits"]');
    expect(disabledOpt).toBeTruthy();
    expect(disabledOpt?.textContent).toBe('FITS · FITS photos only');
    expect(disabledOpt?.disabled).toBe(true);
    expect(document.getElementById('help-format')?.textContent).toContain(
      'FITS keeps 32-bit values for astro programs.',
    );
    cleanup();

    // With image_fits and a FITS photo queued: enabled and labelled FITS.
    const update = renderSheet({ task: 'upscale', output_format: 'png' }, base, {
      features: ['image_fits'],
      fitsQueued: true,
    });
    const enabledOpt = screen
      .getByLabelText('Format')
      .querySelector<HTMLOptionElement>('option[value="fits"]');
    expect(enabledOpt?.textContent).toBe('FITS');
    expect(enabledOpt?.disabled).toBe(false);
    fireEvent.change(screen.getByLabelText('Format'), { target: { value: 'fits' } });
    expect(update).toHaveBeenLastCalledWith({ output_format: 'fits' });
  });
});

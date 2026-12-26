import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { mediaFacts, outputSummary, outputTitle } from './enhancePanel';
import { translate, type Translator } from './i18n';
import type { MediaItem } from './types';

function makeMedia(overrides: Partial<MediaItem> = {}): MediaItem {
  return {
    id: 'm1',
    path: '/tmp/photo.jpg',
    name: 'photo.jpg',
    kind: 'image',
    width: 1600,
    height: 1067,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    probe_status: 'ready',
    error: '',
    selected: true,
    ...overrides,
  };
}

describe('mediaFacts', () => {
  it('returns empty before probe is ready', () => {
    expect(mediaFacts(undefined)).toBe('');
    expect(mediaFacts(makeMedia({ probe_status: 'pending' }))).toBe('');
    expect(mediaFacts(makeMedia({ probe_status: 'failed' }))).toBe('');
  });

  it('formats photo format and bit depth without duplicating viewer dimensions', () => {
    expect(mediaFacts(makeMedia({ name: 'lake.jpg' }))).toBe('JPEG');
    expect(mediaFacts(makeMedia({ name: 'lake.jpeg' }))).toBe('JPEG');
    expect(mediaFacts(makeMedia({ name: 'lake.png' }))).toBe('PNG');
    expect(mediaFacts(makeMedia({ name: 'lake.tiff', bits: 16 }))).toBe('TIFF · 16-bit');
    expect(mediaFacts(makeMedia({ name: 'DSC0001.ARW', bits: 16 }))).toBe('ARW · 16-bit');
    expect(mediaFacts(makeMedia({ name: 'lake.webp' }))).toBe('WebP');
    expect(mediaFacts(makeMedia({ name: 'lake.heic' }))).toBe('HEIC');
    expect(mediaFacts(makeMedia({ name: 'lake.bmp' }))).toBe('BMP');
    expect(
      mediaFacts(
        makeMedia({
          name: 'M31.fits',
          width: 4144,
          height: 2822,
          source_format: 'fits',
          bits: 32,
          fits: { linear: true, mono: false },
        }),
      ),
    ).toBe('FITS · 32-bit');
    expect(
      mediaFacts(
        makeMedia({
          name: 'M31_Ha.fits',
          width: 4144,
          height: 2822,
          source_format: 'fits',
          bits: 16,
          fits: { linear: true, mono: true },
        }),
      ),
    ).toBe('FITS · 16-bit · mono');
  });

  it('formats video rate, duration and optional HDR format without duplicating viewer dimensions', () => {
    expect(
      mediaFacts(
        makeMedia({
          kind: 'video',
          name: 'clip.mp4',
          width: 1920,
          height: 1080,
          fps: 24,
          duration_seconds: 12,
        }),
      ),
    ).toBe('24 fps · 12 s');

    expect(
      mediaFacts(
        makeMedia({
          kind: 'video',
          name: 'clip.mov',
          width: 3840,
          height: 2160,
          fps: 23.976024,
          duration_seconds: 75,
          hdr_format: 'HLG',
        }),
      ),
    ).toBe('23.976 fps · 1:15 · HLG');
  });
});

describe('outputSummary and slow motion', () => {
  const video = () => {
    const { settings } = demoSnapshot();
    settings.task = 'video';
    settings.video_container = 'mp4';
    settings.video_codec = 'av1';
    settings.video_crf = 18;
    settings.output_directory = '/tmp/Desktop';
    return settings;
  };

  it('says no sound for a file with sound, and never beside sound cleaned', () => {
    const settings = video();
    expect(outputSummary(settings, { slowMotion: true })).toBe(
      'MP4 · AV1 · CRF 18 · no sound · Desktop',
    );
    settings.video_clean_audio = true;
    expect(outputSummary(settings, { slowMotion: true })).toBe(
      'MP4 · AV1 · CRF 18 · no sound · Desktop',
    );
    expect(outputSummary(settings, {})).toBe('MP4 · AV1 · CRF 18 · Desktop');
    expect(outputTitle(settings, {})).toContain('Audio is cleaned.');
    expect(outputTitle(settings, { audioDisabled: true })).not.toContain('Audio is cleaned.');
    expect(outputTitle(settings, { slowMotion: true })).not.toContain('Audio is cleaned.');
  });

  it('says nothing about sound for a file without any', () => {
    expect(outputSummary(video(), { slowMotion: true, audioDisabled: true })).toBe(
      'MP4 · AV1 · CRF 18 · Desktop',
    );
  });
});

describe('outputSummary', () => {
  it('with Remove background and JPEG the Output row says PNG, not JPEG', () => {
    const { settings } = demoSnapshot();
    settings.task = 'upscale';
    settings.output_directory = '/tmp/Desktop';
    settings.step_stages = [{ step: 'remove_background', model_id: 'birefnet_general' }];
    settings.output_format = 'jpg';
    expect(outputSummary(settings)).toBe('PNG, not JPEG · transparent');
    expect(outputTitle(settings)).toBe(
      'PNG, not JPEG · transparent · Desktop · Saved as PNG to keep the transparent background.',
    );
    settings.output_format = 'heic';
    expect(outputSummary(settings)).toBe('PNG, not HEIC · transparent');
    expect(outputTitle(settings)).toBe(
      'PNG, not HEIC · transparent · Desktop · Saved as PNG to keep the transparent background.',
    );
    settings.output_format = 'png';
    expect(outputSummary(settings)).toBe('PNG · transparent · Desktop');
    expect(outputTitle(settings)).toBe('PNG · transparent · Desktop');
    settings.output_format = 'tif';
    expect(outputSummary(settings)).toBe('TIFF · transparent · Desktop');
    expect(outputTitle(settings)).toBe('TIFF · transparent · Desktop');
    settings.output_format = 'webp';
    expect(outputSummary(settings)).toBe(`WebP ${settings.jpeg_quality} · transparent · Desktop`);
  });

  it('omits the folder when includeFolder is false', () => {
    const { settings } = demoSnapshot();
    settings.task = 'upscale';
    settings.output_format = 'png';
    settings.output_directory = '/tmp/Results';
    expect(outputSummary(settings)).toBe('PNG · Results');
    expect(outputSummary(settings, { includeFolder: false })).toBe('PNG');
  });

  it('writes the bit depth in the UI language in the header and the Output line (D2-08)', () => {
    const de: Translator = (key, params) => translate(key, params, 'de');
    const zh: Translator = (key, params) => translate(key, params, 'zh-CN');
    expect(mediaFacts(makeMedia({ name: 'lake.png', bits: 16 }), de)).toBe('PNG · 16-Bit');
    expect(mediaFacts(makeMedia({ name: 'lake.png', bits: 16 }), zh)).toBe('PNG · 16 位');
    const { settings } = demoSnapshot();
    settings.task = 'upscale';
    settings.output_directory = '/Users/hermes/Desktop';
    settings.output_format = 'png';
    settings.photo_bit_depth = 'auto';
    expect(outputSummary(settings, { photoBits: 16 }, de)).toBe('PNG · 16-Bit · Desktop');
    expect(outputSummary(settings, { photoBits: 16 }, zh)).toBe('PNG · 16 位 · Desktop');
  });

  it('the Output row says 16-bit when the open photo keeps it', () => {
    const { settings } = demoSnapshot();
    settings.task = 'upscale';
    settings.output_directory = '/Users/hermes/Desktop';
    settings.output_format = 'tif';
    settings.photo_bit_depth = 'auto';

    expect(outputSummary(settings, { photoBits: 16 })).toBe('TIFF · 16-bit · Desktop');
    expect(outputSummary({ ...settings, output_format: 'png' }, { photoBits: 32 })).toBe(
      'PNG · 16-bit · Desktop',
    );
    expect(outputSummary(settings, { photoBits: 8 })).toBe('TIFF · Desktop');
    // 8-bit chosen for a 16-bit photo is named, beside the header's source depth (D2-09).
    expect(outputSummary({ ...settings, photo_bit_depth: '8' }, { photoBits: 16 })).toBe(
      'TIFF · 8-bit · Desktop',
    );
    expect(
      outputSummary({ ...settings, output_format: 'png', photo_bit_depth: '16' }, { photoBits: 8 }),
    ).toBe('PNG · 16-bit · Desktop');
    expect(
      outputSummary(
        { ...settings, output_format: 'jpg', photo_bit_depth: '16' },
        { photoBits: 16 },
      ),
    ).toBe(`JPEG ${settings.jpeg_quality} · Desktop`);
    expect(
      outputSummary(
        {
          ...settings,
          output_format: 'png',
          step_stages: [{ step: 'remove_background', model_id: 'birefnet_general' }],
        },
        { photoBits: 16 },
      ),
    ).toBe('PNG · 16-bit · transparent · Desktop');
  });

  it('a JPEG under FITS output is noted as 16-bit TIFF', () => {
    const { settings } = demoSnapshot();
    settings.task = 'upscale';
    settings.output_format = 'fits';
    settings.output_directory = '/Users/hermes/Desktop';

    expect(outputSummary(settings, { photoName: 'M31.fits', sourceFormat: 'fits' })).toBe(
      'FITS · Desktop',
    );
    expect(outputTitle(settings, { photoName: 'M31.fits', sourceFormat: 'fits' })).toBe(
      'FITS · Desktop',
    );
    expect(outputSummary(settings, { photoName: 'photo.jpg' })).toBe('TIFF 16-bit · Desktop');
    expect(outputTitle(settings, { photoName: 'photo.jpg' })).toBe(
      'TIFF 16-bit · Desktop · This photo is not a FITS file, so it is saved as a 16-bit TIFF.',
    );
  });
});

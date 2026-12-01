import { describe, expect, it } from 'vitest';

import { demoSnapshot } from './demo';
import {
  codecsForContainer,
  containerChoices,
  containerPatch,
  codecPatch,
  imageFormatChoices,
  isRawName,
  imageQualityName,
} from './outputFormats';
import type { CapabilityInfo } from './types';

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
const linuxWithFfmpeg: CapabilityInfo = {
  ...base,
  media: {
    system_codecs: null,
    image_output: [],
    external_ffmpeg: { detected: ['/usr/bin/ffmpeg'], candidates: [] },
  },
};

describe('image formats', () => {
  it('offer DNG only where the engine announces it, after the formats that work everywhere', () => {
    const withDng: CapabilityInfo = {
      ...linuxWithFfmpeg,
      media: { ...linuxWithFfmpeg.media!, image_output: ['dng'] },
    };
    expect(imageFormatChoices(withDng).map((choice) => choice.value)).toEqual([
      'png',
      'jpg',
      'tif',
      'webp',
      'dng',
    ]);
    expect(
      imageFormatChoices(withDng, undefined, true).find((choice) => choice.value === 'dng')?.label,
    ).toBe('DNG');
    expect(imageQualityName('dng')).toBeNull();
    const both: CapabilityInfo = {
      ...mac,
      media: { ...mac.media!, image_output: ['heic', 'dng'] },
    };
    expect(imageFormatChoices(both).map((choice) => choice.value)).toEqual([
      'png',
      'jpg',
      'tif',
      'webp',
      'heic',
      'dng',
    ]);
  });

  it('offer HEIC only where the engine announces it', () => {
    expect(imageFormatChoices(mac).map((choice) => choice.value)).toEqual([
      'png',
      'jpg',
      'tif',
      'webp',
      'heic',
    ]);
    for (const capabilities of [base, linuxWithFfmpeg, undefined]) {
      expect(imageFormatChoices(capabilities).map((choice) => choice.value)).toEqual([
        'png',
        'jpg',
        'tif',
        'webp',
      ]);
    }
  });

  it('keep a saved choice in the menu so it never shows blank', () => {
    expect(imageFormatChoices(base, 'heic').map((choice) => choice.value)).toContain('heic');
  });

  it('name the lossy formats whose quality slider is shown', () => {
    expect(imageQualityName('jpg')).toBe('JPEG');
    expect(imageQualityName('webp')).toBe('WebP');
    expect(imageQualityName('heic')).toBe('HEIC');
    expect(imageQualityName('png')).toBeNull();
    expect(imageQualityName('tif')).toBeNull();
  });
});

describe('DNG output', () => {
  const dngEngine: CapabilityInfo = {
    ...linuxWithFfmpeg,
    media: { ...linuxWithFfmpeg.media!, image_output: ['dng'] },
  };
  const dng = (capabilities: CapabilityInfo | undefined, current?: 'dng' | 'png', raw = false) =>
    imageFormatChoices(capabilities, current, raw).find((choice) => choice.value === 'dng');

  it("every extension of the host's list is a RAW name, in any case", () => {
    const list =
      'dng cr2 cr3 nef nrw arw srf sr2 raf orf rw2 pef srw 3fr iiq erf rwl mrw mef mos dcr kdc'.split(
        ' ',
      );
    expect(list).toHaveLength(22);
    for (const extension of list) {
      expect(isRawName(`IMG_0001.${extension}`)).toBe(true);
      expect(isRawName(`img_0001.${extension.toUpperCase()}`)).toBe(true);
      expect(isRawName(`/Users/me/Photos/a.b.${extension}`)).toBe(true);
    }
  });

  it('is not a RAW name for anything else', () => {
    for (const name of ['a.jpg', 'a.png', 'a.tif', 'a.heic', 'a.mp4', 'raw', 'cr2', '.cr2x', '']) {
      expect(isRawName(name)).toBe(false);
    }
  });

  it('DNG is enabled with a RAW in the queue and reads RAW photos only without one', () => {
    expect(dng(dngEngine, undefined, true)).toEqual({ value: 'dng', label: 'DNG' });
    expect(dng(dngEngine, undefined, false)).toMatchObject({
      value: 'dng',
      label: 'DNG · RAW photos only',
      disabled: true,
    });
    // The other formats are never limited by the queue.
    const png = imageFormatChoices(dngEngine, undefined, false).find((c) => c.value === 'png');
    expect(png).toEqual({ value: 'png', label: 'PNG' });
  });

  it('a stored DNG stays chosen, enabled, even without a RAW in the queue', () => {
    const stored = dng(dngEngine, 'dng', false)!;
    expect(stored.label).toBe('DNG · RAW photos only');
    expect(stored.disabled).toBeUndefined();
  });

  it('an engine that cannot save DNG keeps a stored choice, with its reason', () => {
    const stored = dng(linuxWithFfmpeg, 'dng', true)!;
    expect(stored.label).toBe('DNG');
    expect(stored.disabled).toBeUndefined();
    expect(stored.title).toBe(
      'This engine cannot save DNG files. Update LocalSR or choose another format.',
    );
    expect(dng(linuxWithFfmpeg, 'png', true)).toBeUndefined();
  });

  it('shows no quality slider for DNG', () => {
    expect(imageQualityName('dng')).toBeNull();
  });
});

describe('video containers and codecs', () => {
  it('offer MOV only with the macOS ProRes and MOV encoders', () => {
    expect(containerChoices(mac).map((choice) => choice.value)).toEqual(['mp4', 'mkv', 'mov']);
    for (const capabilities of [base, linuxWithFfmpeg, undefined]) {
      expect(containerChoices(capabilities).map((choice) => choice.value)).toEqual(['mp4', 'mkv']);
    }
    const withoutProres: CapabilityInfo = {
      ...mac,
      media: {
        ...mac.media,
        system_codecs: {
          label: 'macOS',
          decode: [],
          encode: ['h264', 'hevc'],
          containers: ['mp4'],
        },
      },
    };
    expect(containerChoices(withoutProres).map((choice) => choice.value)).toEqual(['mp4', 'mkv']);
  });

  it('list only the codecs the chosen container holds', () => {
    expect(codecsForContainer('mov')).toEqual(['hevc', 'prores']);
    expect(codecsForContainer('mp4')).toEqual(['auto', 'av1', 'vp9', 'ffv1', 'h264', 'hevc']);
    expect(codecsForContainer('mkv')).toEqual(['auto', 'av1', 'vp9', 'ffv1', 'h264', 'hevc']);
    expect(codecsForContainer('mp4')).not.toContain('prores');
  });

  it('change both settings together so the host never sees a pair it rejects', () => {
    expect(containerPatch('mov', 'auto')).toEqual({ video_container: 'mov', video_codec: 'hevc' });
    expect(containerPatch('mov', 'av1')).toEqual({ video_container: 'mov', video_codec: 'hevc' });
    expect(containerPatch('mov', 'prores')).toEqual({ video_container: 'mov' });
    expect(containerPatch('mov', 'hevc')).toEqual({ video_container: 'mov' });
    expect(containerPatch('mp4', 'prores')).toEqual({
      video_container: 'mp4',
      video_codec: 'auto',
    });
    expect(containerPatch('mkv', 'prores')).toEqual({
      video_container: 'mkv',
      video_codec: 'auto',
    });
    expect(containerPatch('mkv', 'h264')).toEqual({ video_container: 'mkv' });
    expect(codecPatch('ffv1')).toEqual({ video_codec: 'ffv1', video_container: 'mkv' });
    expect(codecPatch('prores')).toEqual({ video_codec: 'prores', video_container: 'mov' });
    expect(codecPatch('hevc')).toEqual({ video_codec: 'hevc' });
  });
});

import { describe, expect, it } from 'vitest';

import { demoSnapshot } from './demo';
import {
  bitDepthState,
  codecsForContainer,
  containerChoices,
  containerPatch,
  codecPatch,
  highDepthBlocks,
  HIGH_DEPTH_FEATURE,
  highDepthLock,
  imageFormatChoices,
  isRawName,
  imageQualityName,
} from './outputFormats';
import type { CapabilityInfo, UiSettings } from './types';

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

describe('Bit depth', () => {
  const settings = (patch: Partial<UiSettings> = {}): UiSettings =>
    ({
      ...demoSnapshot().settings,
      task: 'video',
      video_container: 'mp4',
      video_codec: 'av1',
      video_bit_depth: 8,
      deflicker: false,
      video_interpolation: 'off',
      fix_stages: [],
      step_stages: [],
      ...patch,
    }) as UiSettings;
  const context = (
    extra: Partial<{ usingTemporalVideo: boolean; preservingHdr: boolean }> = {},
  ) => ({
    features: [HIGH_DEPTH_FEATURE],
    usingTemporalVideo: false,
    preservingHdr: false,
    ...extra,
  });

  it('the feature of the engine is one constant', () => {
    expect(HIGH_DEPTH_FEATURE).toBe('video_high_depth_sdr');
  });

  it('is shown for a frame-by-frame SDR video with the feature, on 8-bit', () => {
    expect(bitDepthState(settings(), context())).toEqual({
      shown: true,
      value: 8,
      disabled: null,
    });
    expect(bitDepthState(settings({ video_bit_depth: 10 }), context())).toEqual({
      shown: true,
      value: 10,
      disabled: null,
    });
  });

  it('is hidden for a temporal video model, with HDR preserved, without the feature, for a photo', () => {
    expect(bitDepthState(settings(), context({ usingTemporalVideo: true })).shown).toBe(false);
    expect(bitDepthState(settings(), context({ preservingHdr: true })).shown).toBe(false);
    expect(bitDepthState(settings(), { ...context(), features: [] }).shown).toBe(false);
    expect(bitDepthState(settings({ task: 'upscale' }), context()).shown).toBe(false);
  });

  it('is hidden for an image sequence', () => {
    expect(
      bitDepthState(settings({ video_container: 'sequence', video_codec: 'png16' }), context())
        .shown,
    ).toBe(false);
  });

  it('H.264 disables 10-bit with its reason', () => {
    expect(bitDepthState(settings({ video_codec: 'h264' }), context())).toEqual({
      shown: true,
      value: 8,
      disabled: {
        segment: 10,
        reason: 'H.264 is written in 8-bit here. Choose HEVC, AV1, VP9 or FFV1.',
      },
    });
  });

  it('Apple ProRes 422 disables 10-bit and points to ProRes 422 HQ', () => {
    expect(
      bitDepthState(settings({ video_container: 'mov', video_codec: 'prores' }), context())
        .disabled,
    ).toEqual({
      segment: 10,
      reason: 'Apple ProRes 422 is written in 8-bit here. Choose ProRes 422 HQ.',
    });
  });

  it('ProRes 422 HQ presses 10-bit and disables 8-bit', () => {
    expect(
      bitDepthState(settings({ video_container: 'mov', video_codec: 'prores_hq' }), context()),
    ).toEqual({
      shown: true,
      value: 10,
      disabled: { segment: 8, reason: 'ProRes 422 HQ is always 10-bit.' },
    });
  });

  it('SDR to HDR presses 10-bit and disables 8-bit', () => {
    const hdr = settings({
      step_stages: [{ step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } }],
    });
    expect(bitDepthState(hdr, context())).toEqual({
      shown: true,
      value: 10,
      disabled: { segment: 8, reason: 'HDR video is always 10-bit.' },
    });
  });

  it('De-flicker, added frames and Colour disable 10-bit, naming only the ones that are on', () => {
    const reason = (patch: Partial<UiSettings>) =>
      bitDepthState(settings(patch), context()).disabled;
    expect(reason({ deflicker: true })).toEqual({
      segment: 10,
      reason: 'Turn off De-flicker first: it works on 8-bit pictures.',
    });
    expect(reason({ video_interpolation: 'x2' })?.reason).toBe(
      'Turn off added frames first: they work on 8-bit pictures.',
    );
    expect(
      reason({ fix_stages: [{ fix: 'colour', model_id: 'ddcolor_modelscope' }] })?.reason,
    ).toBe('Turn off Colour first: it works on 8-bit pictures.');
    expect(reason({ deflicker: true, video_interpolation: 'fps60' })?.reason).toBe(
      'Turn off De-flicker and added frames first: they work on 8-bit pictures.',
    );
    expect(
      reason({
        deflicker: true,
        video_interpolation: 'x2',
        fix_stages: [{ fix: 'colour', model_id: 'ddcolor_modelscope' }],
      })?.reason,
    ).toBe('Turn off De-flicker, added frames and Colour first: they work on 8-bit pictures.');
    expect(highDepthBlocks(settings())).toEqual([]);
  });

  it('a stored 10-bit with one of them on stays pressed and can be turned back', () => {
    const state = bitDepthState(settings({ video_bit_depth: 10, deflicker: true }), context());
    expect(state.value).toBe(10);
    expect(state.disabled).toBeNull();
  });

  it('10-bit locks De-flicker, Colour and added frames, and 8-bit does not', () => {
    expect(highDepthLock(settings({ video_bit_depth: 10 }), context())).toBe(true);
    expect(highDepthLock(settings(), context())).toBe(false);
    expect(
      highDepthLock(settings({ video_container: 'mov', video_codec: 'prores_hq' }), context()),
    ).toBe(true);
    // A stored 10-bit the engine cannot show is not a lock: nothing could unlock it.
    expect(highDepthLock(settings({ video_bit_depth: 10 }), { ...context(), features: [] })).toBe(
      false,
    );
    expect(highDepthLock(settings({ video_bit_depth: 10 }), context({ preservingHdr: true }))).toBe(
      false,
    );
  });

  it('choosing H.264 or ProRes 422 afterwards writes 8 in the same update', () => {
    expect(codecPatch('h264', 10)).toEqual({ video_codec: 'h264', video_bit_depth: 8 });
    expect(codecPatch('prores', 10)).toEqual({
      video_codec: 'prores',
      video_container: 'mov',
      video_bit_depth: 8,
    });
    expect(codecPatch('h264', 8)).toEqual({ video_codec: 'h264' });
    expect(codecPatch('hevc', 10)).toEqual({ video_codec: 'hevc' });
  });
});

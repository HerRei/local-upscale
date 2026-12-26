import { describe, expect, it } from 'vitest';

import { demoSnapshot } from './demo';
import {
  evenSizeBlockReason,
  AV1_FILM_GRAIN_FEATURE,
  av1ExportSelected,
  av1FilmGrainOffered,
  bitDepthState,
  colourOutputChoices,
  colourOutputValue,
  hdrPatch,
  hdrStrength,
  HDR_STRENGTH_DEFAULT,
  sdrOnlyFormat,
  SDR_TO_HDR_FEATURE,
  sdrToHdrOffered,
  codecsForContainer,
  containerChoices,
  movNeedsUserFfmpeg,
  containerLabel,
  SEQUENCE_OUTPUT_FEATURE,
  isSequenceName,
  resultActionLabels,
  trashName,
  containerPatch,
  codecPatch,
  highDepthBlockReason,
  highDepthBlocks,
  HIGH_DEPTH_FEATURE,
  highDepthLock,
  highDepthLockReason,
  imageFormatChoices,
  isRawName,
  imageQualityName,
  photoDepthRow,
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
// The engine never reports an FFmpeg it would use by itself (17351adfe): `detected` stays empty,
// and the FFmpeg the user selected under Settings → Storage arrives as `external_ffmpeg_path`.
const linux: CapabilityInfo = {
  ...base,
  media: {
    system_codecs: null,
    image_output: [],
    external_ffmpeg: { detected: [], candidates: ['/usr/bin/ffmpeg'] },
  },
};
const windows: CapabilityInfo = {
  ...base,
  media: {
    system_codecs: {
      label: 'Windows',
      decode: ['h264', 'aac'],
      encode: ['h264', 'hevc', 'aac'],
      containers: ['mp4'],
    },
    image_output: [],
    external_ffmpeg: { detected: [], candidates: [] },
  },
};
const userFfmpeg = '/usr/bin/ffmpeg';

describe('image formats', () => {
  it('offer DNG only where the engine announces it, after the formats that work everywhere', () => {
    const withDng: CapabilityInfo = {
      ...linux,
      media: { ...linux.media!, image_output: ['dng'] },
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
    for (const capabilities of [base, linux, undefined]) {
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

  it('names Trash on macOS and Linux and Recycle Bin on Windows', () => {
    expect(trashName('macos')).toBe('Trash');
    expect(trashName('linux')).toBe('Trash');
    expect(trashName('windows')).toBe('Recycle Bin');
  });
});

describe('DNG output', () => {
  const dngEngine: CapabilityInfo = {
    ...linux,
    media: { ...linux.media!, image_output: ['dng'] },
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
    const stored = dng(linux, 'dng', true)!;
    expect(stored.label).toBe('DNG');
    expect(stored.disabled).toBeUndefined();
    expect(stored.title).toBe(
      'This engine cannot save DNG files. Update LocalSR or choose another format.',
    );
    expect(dng(linux, 'png', true)).toBeUndefined();
  });

  it('shows no quality slider for DNG', () => {
    expect(imageQualityName('dng')).toBeNull();
  });
});

describe('video containers and codecs', () => {
  it('offer MOV only with the macOS ProRes and MOV encoders, or an FFmpeg for ProRes 422 HQ', () => {
    expect(containerChoices(mac).map((choice) => choice.value)).toEqual(['mp4', 'mkv', 'mov']);
    for (const capabilities of [base, undefined]) {
      expect(containerChoices(capabilities).map((choice) => choice.value)).toEqual(['mp4', 'mkv']);
    }
    // The FFmpeg the user selected writes ProRes 422 HQ into MOV where the system codecs are
    // missing; one LocalSR only found (a candidate) is never used, so it offers nothing.
    for (const capabilities of [linux, windows]) {
      expect(
        containerChoices(capabilities, undefined, [], undefined, userFfmpeg).map(
          (choice) => choice.value,
        ),
      ).toEqual(['mp4', 'mkv', 'mov']);
      expect(containerChoices(capabilities).map((choice) => choice.value)).toEqual(['mp4', 'mkv']);
      expect(
        containerChoices(capabilities, undefined, [], undefined, '  ').map(
          (choice) => choice.value,
        ),
      ).toEqual(['mp4', 'mkv']);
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

  it('say how to get MOV where only a selected FFmpeg would write it', () => {
    expect(movNeedsUserFfmpeg(linux)).toBe(true);
    expect(movNeedsUserFfmpeg(windows, ' ')).toBe(true);
    expect(movNeedsUserFfmpeg(linux, userFfmpeg)).toBe(false);
    expect(movNeedsUserFfmpeg(windows, userFfmpeg)).toBe(false);
    expect(movNeedsUserFfmpeg(mac)).toBe(false);
  });

  it('ProRes 422 HQ is listed in MOV when the system codecs or an FFmpeg offer it', () => {
    expect(codecsForContainer('mov', mac)).toEqual(['hevc', 'prores', 'prores_hq']);
    expect(codecsForContainer('mov', linux, userFfmpeg)).toEqual(['prores_hq']);
    expect(codecsForContainer('mov', windows, userFfmpeg)).toEqual(['prores_hq']);
    // Without a selected FFmpeg a stored MOV still lists what it held.
    expect(codecsForContainer('mov', linux)).toEqual(['hevc', 'prores']);
    expect(codecsForContainer('mov', base)).toEqual(['hevc', 'prores']);
    expect(codecsForContainer('mp4', mac)).not.toContain('prores_hq');
  });

  it('Image sequence lists PNG 16-bit and TIFF 16-bit and nothing else', () => {
    expect(codecsForContainer('sequence')).toEqual(['png16', 'tiff16']);
    expect(codecsForContainer('sequence', mac)).toEqual(['png16', 'tiff16']);
  });

  it('Image sequence is offered where the engine lists the feature, or when it is stored', () => {
    expect(SEQUENCE_OUTPUT_FEATURE).toBe('video_sequence_output');
    const values = (features: string[], current?: 'sequence') =>
      containerChoices(base, current, features).map((choice) => choice.value);
    expect(values([SEQUENCE_OUTPUT_FEATURE])).toEqual(['mp4', 'mkv', 'sequence']);
    expect(values([])).toEqual(['mp4', 'mkv']);
    expect(values([], 'sequence')).toEqual(['mp4', 'mkv', 'sequence']);
    expect(containerChoices(mac, undefined, [SEQUENCE_OUTPUT_FEATURE]).map((c) => c.value)).toEqual(
      ['mp4', 'mkv', 'mov', 'sequence'],
    );
    expect(
      containerChoices(base, undefined, [SEQUENCE_OUTPUT_FEATURE]).find(
        (choice) => choice.value === 'sequence',
      )?.label,
    ).toBe('Image sequence');
  });

  it('names a container as the Output line writes it', () => {
    expect(containerLabel('mp4')).toBe('MP4');
    expect(containerLabel('sequence')).toBe('Image sequence');
    expect(containerLabel(undefined)).toBe('MP4');
  });

  it('knows an image sequence result by its .frames folder name', () => {
    expect(isSequenceName('clip_x4.frames')).toBe(true);
    expect(isSequenceName('/Users/me/clip_x4.FRAMES')).toBe(true);
    expect(isSequenceName('clip.mp4')).toBe(false);
    expect(isSequenceName('frames')).toBe(false);
    expect(isSequenceName('')).toBe(false);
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

  it('choosing Image sequence moves the format to PNG 16-bit in one update, and leaving it to Automatic', () => {
    expect(containerPatch('sequence', 'av1')).toEqual({
      video_container: 'sequence',
      video_codec: 'png16',
    });
    expect(containerPatch('sequence', 'tiff16')).toEqual({ video_container: 'sequence' });
    expect(containerPatch('mp4', 'png16')).toEqual({ video_container: 'mp4', video_codec: 'auto' });
    expect(containerPatch('mkv', 'tiff16')).toEqual({
      video_container: 'mkv',
      video_codec: 'auto',
    });
    expect(containerPatch('mov', 'png16')).toEqual({ video_container: 'mov', video_codec: 'hevc' });
  });

  it('choosing PNG or TIFF 16-bit, or ProRes 422 HQ, moves the container with it', () => {
    expect(codecPatch('png16')).toEqual({ video_codec: 'png16', video_container: 'sequence' });
    expect(codecPatch('tiff16')).toEqual({ video_codec: 'tiff16', video_container: 'sequence' });
    expect(codecPatch('prores_hq')).toEqual({ video_codec: 'prores_hq', video_container: 'mov' });
    expect(containerPatch('mp4', 'prores_hq')).toEqual({
      video_container: 'mp4',
      video_codec: 'auto',
    });
    expect(containerPatch('mov', 'prores_hq')).toEqual({ video_container: 'mov' });
  });

  it('MOV without HEVC falls to the first codec it holds', () => {
    expect(containerPatch('mov', 'auto', ['prores_hq'])).toEqual({
      video_container: 'mov',
      video_codec: 'prores_hq',
    });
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
      reason:
        'Apple ProRes 422 is written from 8-bit frames here. For 10-bit, choose ProRes 422 HQ.',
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
      reason: 'Turn off De-flicker first: it only works in 8-bit.',
    });
    expect(reason({ video_interpolation: 'x2' })?.reason).toBe(
      'Turn off added frames first: they only work in 8-bit.',
    );
    expect(
      reason({ fix_stages: [{ fix: 'colour', model_id: 'ddcolor_modelscope' }] })?.reason,
    ).toBe('Turn off Colour first: it only works in 8-bit.');
    expect(
      reason({ step_stages: [{ step: 'temporal_denoise', params: { strength: 75 } }] })?.reason,
    ).toBe('Turn off Temporal denoise first: it only works in 8-bit.');
    expect(reason({ deflicker: true, video_interpolation: 'fps60' })?.reason).toBe(
      'Turn off De-flicker and added frames first: they only work in 8-bit.',
    );
    expect(
      reason({
        deflicker: true,
        video_interpolation: 'x2',
        fix_stages: [{ fix: 'colour', model_id: 'ddcolor_modelscope' }],
      })?.reason,
    ).toBe('Turn off De-flicker, added frames and Colour first: they only work in 8-bit.');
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
    expect(
      highDepthLock(settings({ video_container: 'sequence', video_codec: 'png16' }), context()),
    ).toBe(true);
    // A stored 10-bit the engine cannot show is not a lock: nothing could unlock it.
    expect(highDepthLock(settings({ video_bit_depth: 10 }), { ...context(), features: [] })).toBe(
      false,
    );
    expect(highDepthLock(settings({ video_bit_depth: 10 }), context({ preservingHdr: true }))).toBe(
      false,
    );
  });

  it('image sequence (PNG16/TIFF16) engages highDepthLock and reports 16-bit sequence reasons', () => {
    for (const video_codec of ['png16', 'tiff16'] as const) {
      expect(highDepthLock(settings({ video_container: 'sequence', video_codec }), context())).toBe(
        true,
      );
      expect(
        highDepthLock(settings({ video_container: 'sequence', video_codec }), {
          ...context(),
          features: [],
        }),
      ).toBe(true);
      expect(highDepthLockReason(settings({ video_container: 'sequence', video_codec }))).toBe(
        'Not available with 16-bit image sequence.',
      );
    }
    expect(highDepthLockReason(settings({ video_bit_depth: 10 }))).toBe(
      'Not available with 10-bit output.',
    );
    expect(highDepthBlockReason(settings())).toBeNull();
    expect(highDepthBlockReason(settings({ deflicker: true }))).toBe(
      'Turn off De-flicker first: it only works in 8-bit.',
    );
    expect(
      highDepthBlockReason(settings({ video_interpolation: 'x2', video_slow_motion: true })),
    ).toBe('Turn off added frames first: they only work in 8-bit.');
    expect(
      highDepthLock(
        settings({ video_container: 'sequence', video_codec: 'png16' }),
        context({ usingTemporalVideo: true }),
      ),
    ).toBe(false);
    expect(
      highDepthLock(
        settings({ video_container: 'sequence', video_codec: 'png16' }),
        context({ preservingHdr: true }),
      ),
    ).toBe(false);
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

describe('the actions of a sequence result', () => {
  it('uses Show in Finder on macOS and Show in folder elsewhere, with Open folder for sequences', () => {
    expect(resultActionLabels('/out/clip_x4.frames', 'Finder')).toEqual({
      open: 'Open folder',
      reveal: 'Show in Finder',
    });
    expect(resultActionLabels('/out/clip_x4.frames', 'the file manager').reveal).toBe(
      'Show in folder',
    );
    expect(resultActionLabels('/out/clip_x4.mp4', 'Finder')).toEqual({
      open: 'Open',
      reveal: 'Show in Finder',
    });
  });
});

describe('SDR to HDR', () => {
  const settings = (patch: Partial<UiSettings> = {}): UiSettings =>
    ({
      ...demoSnapshot().settings,
      task: 'video',
      video_container: 'mp4',
      video_codec: 'av1',
      step_stages: [],
      ...patch,
    }) as UiSettings;
  const offered = (
    extra: Partial<{
      sourceHdr: boolean;
      usingTemporalVideo: boolean;
      features: string[];
      hasVideo: boolean;
    }> = {},
  ) =>
    sdrToHdrOffered(settings(), {
      features: [SDR_TO_HDR_FEATURE],
      usingTemporalVideo: false,
      sourceHdr: false,
      hasVideo: true,
      ...extra,
    });

  it('the engine feature is one constant', () => {
    expect(SDR_TO_HDR_FEATURE).toBe('video_sdr_to_hdr');
  });

  it('an SDR video with the feature lists SDR, HDR10 and HLG', () => {
    expect(offered()).toBe(true);
    expect(colourOutputChoices()).toEqual([
      { value: 'sdr', label: 'SDR' },
      { value: 'pq', label: 'HDR10 (PQ) · 10-bit · Labs' },
      { value: 'hlg', label: 'HLG · 10-bit · Labs' },
    ]);
  });

  it('is not offered for an HDR source, a temporal model, no feature, a photo or no video', () => {
    expect(offered({ sourceHdr: true })).toBe(false);
    expect(offered({ usingTemporalVideo: true })).toBe(false);
    expect(offered({ features: [] })).toBe(false);
    expect(offered({ hasVideo: false })).toBe(false);
    expect(
      sdrToHdrOffered(settings({ task: 'upscale' }), {
        features: [SDR_TO_HDR_FEATURE],
        usingTemporalVideo: false,
        sourceHdr: false,
        hasVideo: true,
      }),
    ).toBe(false);
  });

  it('reads the chosen output from the step', () => {
    expect(colourOutputValue(settings())).toBe('sdr');
    expect(
      colourOutputValue(
        settings({ step_stages: [{ step: 'sdr_to_hdr', params: { format: 'hlg' } }] }),
      ),
    ).toBe('hlg');
    expect(
      colourOutputValue(
        settings({ step_stages: [{ step: 'sdr_to_hdr', params: { format: 'pq' } }] }),
      ),
    ).toBe('pq');
    expect(colourOutputValue(settings({ step_stages: [{ step: 'sdr_to_hdr' }] }))).toBe('pq');
  });

  it('HDR10 stores the step with format pq and strength 0.5', () => {
    expect(hdrPatch(settings(), 'pq')).toEqual({
      step_stages: [{ step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } }],
    });
    expect(HDR_STRENGTH_DEFAULT).toBe(0.5);
    expect(hdrPatch(settings(), 'hlg').step_stages).toEqual([
      { step: 'sdr_to_hdr', params: { format: 'hlg', strength: 0.5 } },
    ]);
  });

  it('keeps the other steps and the strength when the format changes', () => {
    const current = settings({
      step_stages: [
        { step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.8 } },
        { step: 'dehalo', params: { strength: 1 } },
      ],
    });
    expect(hdrPatch(current, 'hlg').step_stages).toEqual([
      { step: 'sdr_to_hdr', params: { format: 'hlg', strength: 0.8 } },
      { step: 'dehalo', params: { strength: 1 } },
    ]);
  });

  it('it moves H.264, ProRes and sequences to Automatic in MP4 in the same update', () => {
    expect(hdrPatch(settings({ video_codec: 'h264' }), 'pq')).toMatchObject({
      video_codec: 'auto',
      video_container: 'mp4',
    });
    expect(
      hdrPatch(settings({ video_container: 'mov', video_codec: 'prores' }), 'pq'),
    ).toMatchObject({ video_codec: 'auto', video_container: 'mp4' });
    expect(
      hdrPatch(settings({ video_container: 'mov', video_codec: 'prores_hq' }), 'hlg'),
    ).toMatchObject({ video_codec: 'auto', video_container: 'mp4' });
    expect(
      hdrPatch(settings({ video_container: 'sequence', video_codec: 'png16' }), 'pq'),
    ).toMatchObject({ video_codec: 'auto', video_container: 'mp4' });
    // A format that holds HDR stays.
    expect(hdrPatch(settings({ video_codec: 'hevc' }), 'pq')).not.toHaveProperty('video_codec');
    expect(
      hdrPatch(settings({ video_container: 'mov', video_codec: 'hevc' }), 'pq'),
    ).not.toHaveProperty('video_container');
    expect(hdrPatch(settings(), 'pq')).not.toHaveProperty('video_codec');
  });

  it('SDR removes the step and leaves the format alone', () => {
    const current = settings({
      step_stages: [
        { step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } },
        { step: 'sharpen', params: { strength: 0.5 } },
      ],
    });
    expect(hdrPatch(current, 'sdr')).toEqual({
      step_stages: [{ step: 'sharpen', params: { strength: 0.5 } }],
    });
  });

  it('HDR strength 80 stores 0.8, and reads back as 80', () => {
    const current = settings({
      step_stages: [{ step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } }],
    });
    expect(hdrPatch(current, 'pq', 80).step_stages).toEqual([
      { step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.8 } },
    ]);
    expect(hdrStrength(settings())).toBe(50);
    expect(
      hdrStrength(settings({ step_stages: [{ step: 'sdr_to_hdr', params: { strength: 0.8 } }] })),
    ).toBe(80);
    expect(
      hdrStrength(settings({ step_stages: [{ step: 'sdr_to_hdr', params: { strength: 7 } }] })),
    ).toBe(50);
  });

  it('knows the formats that cannot hold HDR', () => {
    for (const [container, codec] of [
      ['mp4', 'h264'],
      ['mov', 'prores'],
      ['mov', 'prores_hq'],
      ['sequence', 'png16'],
      ['sequence', 'tiff16'],
    ] as const) {
      expect(sdrOnlyFormat(codec, container), `${container} ${codec}`).toBe(true);
    }
    expect(sdrOnlyFormat('hevc', 'mov')).toBe(false);
    expect(sdrOnlyFormat('av1', 'mp4')).toBe(false);
    expect(sdrOnlyFormat('auto', 'mp4')).toBe(false);
    // The container alone: the option Image sequence.
    expect(sdrOnlyFormat(undefined, 'sequence')).toBe(true);
  });
});

describe('AV1 film-grain synthesis option', () => {
  const settings = (overrides: Partial<UiSettings> = {}): UiSettings => ({
    ...demoSnapshot().settings,
    task: 'video',
    video_container: 'mp4',
    video_codec: 'av1',
    step_stages: [{ step: 'grain', params: { strength: 25, size: 1, colour: false } }],
    ...overrides,
  });
  const grainCtx = (
    overrides: Partial<Parameters<typeof av1FilmGrainOffered>[1]> = {},
  ): Parameters<typeof av1FilmGrainOffered>[1] => ({
    capabilities: mac,
    features: [AV1_FILM_GRAIN_FEATURE],
    usingTemporalVideo: false,
    preservingHdr: false,
    ...overrides,
  });

  it('recognises when video output resolves to AV1', () => {
    expect(av1ExportSelected(settings({ video_codec: 'av1' }), mac)).toBe(true);
    expect(av1ExportSelected(settings({ video_codec: 'auto' }), mac)).toBe(false);
    expect(av1ExportSelected(settings({ video_codec: 'auto' }), linux)).toBe(true);
    expect(av1ExportSelected(settings({ video_codec: 'auto', video_container: 'mkv' }), mac)).toBe(
      true,
    );
    expect(
      av1ExportSelected(
        settings({
          video_codec: 'auto',
          step_stages: [{ step: 'sdr_to_hdr', params: { format: 'pq', strength: 0.5 } }],
        }),
        mac,
      ),
    ).toBe(true);
    expect(av1ExportSelected(settings({ video_codec: 'vp9' }), mac)).toBe(false);
    expect(av1ExportSelected(settings({ video_container: 'mov', video_codec: 'hevc' }), mac)).toBe(
      false,
    );
  });

  it('is offered only behind the Film grain step for AV1 frame-by-frame SDR/tone-mapped output', () => {
    expect(AV1_FILM_GRAIN_FEATURE).toBe('video_av1_film_grain');
    expect(av1FilmGrainOffered(settings(), grainCtx())).toBe(true);
    expect(av1FilmGrainOffered(settings({ task: 'upscale' }), grainCtx())).toBe(false);
    expect(av1FilmGrainOffered(settings({ step_stages: [] }), grainCtx())).toBe(false);
    expect(av1FilmGrainOffered(settings({ video_codec: 'vp9' }), grainCtx())).toBe(false);
    expect(av1FilmGrainOffered(settings(), grainCtx({ usingTemporalVideo: true }))).toBe(false);
    expect(av1FilmGrainOffered(settings(), grainCtx({ preservingHdr: true }))).toBe(false);
    expect(av1FilmGrainOffered(settings(), grainCtx({ features: [] }))).toBe(false);
    expect(
      av1FilmGrainOffered(settings({ video_av1_film_grain: true }), grainCtx({ features: [] })),
    ).toBe(true);
  });
});

describe('photo bit depth row (W-07)', () => {
  const photoSettings = (patch: Partial<UiSettings> = {}): UiSettings => ({
    ...demoSnapshot().settings,
    task: 'upscale',
    output_format: 'tif',
    photo_bit_depth: 'auto',
    step_stages: [],
    ...patch,
  });

  it('Automatic keeps 16 bits for a 16-bit TIFF and writes 8 for a JPEG', () => {
    expect(photoDepthRow(photoSettings({ output_format: 'tif' }), { bits: 16 })).toEqual({
      shown: true,
      value: 'auto',
      resolved: 16,
    });
    expect(photoDepthRow(photoSettings({ output_format: 'png' }), { bits: 32 })).toEqual({
      shown: true,
      value: 'auto',
      resolved: 16,
    });
    // A 10-bit AVIF is high bit depth too (R1-03).
    expect(photoDepthRow(photoSettings({ output_format: 'png' }), { bits: 10 })).toEqual({
      shown: true,
      value: 'auto',
      resolved: 16,
    });
    expect(photoDepthRow(photoSettings({ output_format: 'png' }), { bits: 8 })).toEqual({
      shown: true,
      value: 'auto',
      resolved: 8,
    });
    expect(photoDepthRow(photoSettings({ output_format: 'tif' }), undefined)).toEqual({
      shown: true,
      value: 'auto',
      resolved: 8,
    });
    expect(photoDepthRow(photoSettings({ output_format: 'jpg' }), { bits: 16 })).toEqual({
      shown: false,
      value: 'auto',
      resolved: 8,
    });
    expect(
      photoDepthRow(photoSettings({ output_format: 'tif', photo_bit_depth: '8' }), { bits: 16 }),
    ).toEqual({
      shown: true,
      value: '8',
      resolved: 8,
    });
    expect(
      photoDepthRow(photoSettings({ output_format: 'png', photo_bit_depth: '16' }), { bits: 8 }),
    ).toEqual({
      shown: true,
      value: '16',
      resolved: 16,
    });
  });

  it('the row is offered for PNG and TIFF only', () => {
    for (const output_format of ['png', 'tif'] as const) {
      expect(photoDepthRow(photoSettings({ output_format }), { bits: 16 }).shown).toBe(true);
    }
    for (const output_format of ['jpg', 'webp', 'heic', 'dng', 'fits'] as const) {
      expect(photoDepthRow(photoSettings({ output_format }), { bits: 16 }).shown).toBe(false);
    }
    // Remove background keeps the row on PNG/TIFF and turns JPEG into PNG.
    expect(
      photoDepthRow(
        photoSettings({ output_format: 'png', step_stages: [{ step: 'remove_background' }] }),
        { bits: 16 },
      ).shown,
    ).toBe(true);
    expect(
      photoDepthRow(
        photoSettings({ output_format: 'tif', step_stages: [{ step: 'remove_background' }] }),
        { bits: 16 },
      ).shown,
    ).toBe(true);
    expect(
      photoDepthRow(
        photoSettings({ output_format: 'jpg', step_stages: [{ step: 'remove_background' }] }),
        { bits: 16 },
      ).shown,
    ).toBe(true);
    expect(
      photoDepthRow(photoSettings({ task: 'video', output_format: 'png' }), { bits: 16 }).shown,
    ).toBe(false);
  });
});

describe('evenSizeBlockReason (GUI campaign B13)', () => {
  it('refuses an odd H.264 or HEVC output before the engine does', () => {
    expect(evenSizeBlockReason('h264', 1923, 1437)).toBe(
      'H.264 needs an even width and height; this output would be 1923 × 1437. Choose another scale, or AV1, VP9 or FFV1.',
    );
    expect(evenSizeBlockReason('hevc', 1922, 1437)).toMatch(/^HEVC needs an even width/);
  });

  it('lets even sizes, other codecs and Automatic through (Automatic picks AV1 for odd sizes)', () => {
    expect(evenSizeBlockReason('h264', 1922, 1438)).toBeNull();
    for (const codec of ['auto', 'av1', 'vp9', 'ffv1', 'prores'] as const) {
      expect(evenSizeBlockReason(codec, 1923, 1437)).toBeNull();
    }
    expect(evenSizeBlockReason('h264', 0, 0)).toBeNull();
  });
});

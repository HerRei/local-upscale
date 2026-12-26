import type { UiSettings } from './types';

type LabsSettings = Pick<
  UiSettings,
  | 'suggestions'
  | 'hardware_video_encode'
  | 'hardware_video_decode'
  | 'photo_recover'
  | 'photo_flash'
  | 'live_video'
  | 'expand'
>;

export interface LabsVisibility {
  hardwareEncodeShown: boolean;
  hardwareDecodeShown: boolean;
  hardwareVideoShown: boolean;
  photoRecoverShown: boolean;
  photoFlashShown: boolean;
  liveVideoShown: boolean;
  expandShown: boolean;
  labsAvailable: boolean;
}

/**
 * Computes which Settings > Labs rows and whether the Labs section itself are available
 * for the given engine features and settings. Shared by SettingsSheet and WhatsNewDialog.
 */
export function labsVisibility(
  features: readonly string[] | null | undefined,
  settings: LabsSettings,
  suggestionsAvailable = Boolean(features?.includes('diagnosis')),
): LabsVisibility {
  const has = (feature: string): boolean => Boolean(features?.includes(feature));
  const hardwareEncodeShown = Boolean(
    has('hardware_video_encode_labs') || settings.hardware_video_encode,
  );
  const hardwareDecodeShown = Boolean(
    has('hardware_video_decode_labs') || settings.hardware_video_decode,
  );
  const hardwareVideoShown = hardwareEncodeShown || hardwareDecodeShown;
  const photoRecoverShown = Boolean(has('image_seedvr2_recover_labs') || settings.photo_recover);
  const photoFlashShown = Boolean(has('image_kandinsky_sr_flash_labs') || settings.photo_flash);
  const liveVideoShown = Boolean(has('video_live_ane_labs') || settings.live_video);
  const expandShown = Boolean(has('edit_expand') || settings.expand);
  const labsAvailable =
    suggestionsAvailable ||
    Boolean(settings.suggestions) ||
    hardwareVideoShown ||
    photoRecoverShown ||
    photoFlashShown ||
    liveVideoShown ||
    expandShown;

  return {
    hardwareEncodeShown,
    hardwareDecodeShown,
    hardwareVideoShown,
    photoRecoverShown,
    photoFlashShown,
    liveVideoShown,
    expandShown,
    labsAvailable,
  };
}

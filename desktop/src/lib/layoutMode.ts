import type { UiSettings } from './types';

export type InterfaceScale = UiSettings['interface_scale'];
export type LayoutShellMode = 'wide' | 'drawer' | 'single';
export type MediaTabsPlacement = 'inline' | 'stacked';

export interface LayoutDecision {
  /** Three-column shell ('wide'), Media + Viewer + Enhance drawer ('drawer'), or single page ('single'). */
  mode: LayoutShellMode;
  /** True whenever Enhance is not permanently docked beside the viewer ('drawer' or 'single'). */
  compact: boolean;
  /** Clamped Media column width in CSS px (before scrollbar gutter). */
  mediaWidth: number;
  /** Clamped Enhance column width in CSS px (before scrollbar gutter). */
  enhanceWidth: number;
  /** Resulting viewer column width in CSS px (overlay-scrollbar baseline). */
  viewerWidth: number;
  /** On macOS in wide mode, whether Media tabs sit inline in the 52 px header strip or stacked below it. */
  mediaTabs: MediaTabsPlacement;
  /** W-19 Compare Media-list fold toggle: offered below 1280 px where Compare benefits from extra width. */
  compareMediaToggle: boolean;
}

const SINGLE_MAX_WIDTH = 919;
const VIEWER_MIN_WIDTH = 380;
const MEDIA_MIN_WIDTH = 232;
const MEDIA_MAX_WIDTH = 276;
const MEDIA_VW = 0.216;
const ENHANCE_MIN_WIDTH = 312;
const ENHANCE_MAX_WIDTH = 340;
const ENHANCE_VW = 0.266;
/** Minimum Enhance width per unit scale so the Size segment ("Custom") never clips (M-1). */
const ENHANCE_MIN_UNSCALED_WIDTH = 272;
/** On macOS the 52 px strip needs 84 px for traffic lights plus room for Inputs/Outputs tabs. */
const MEDIA_INLINE_MIN_WIDTH = 264;
const MEDIA_INLINE_MAX_SCALE = 110;
const WIDE_COMPARE_MEDIA_TOGGLE_MAX_WIDTH = 1279;

function minWideWidthForScale(scale: InterfaceScale): number {
  if (scale <= 100) return 1000;
  if (scale <= 110) return 1024;
  return 1280;
}

function clamp(min: number, value: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

/**
 * Pure shell-layout decision shared between Svelte and CSS (exported via root data attributes).
 * Column widths follow `clamp(232px, 21.6vw, 276px)` and `clamp(312px, 26.6vw, 340px)`,
 * scaled by `max(1, scale / 125)` so 150% text widens text-holding columns while 100-125%
 * stays exact 276 / 340 px from 1280 px up.
 */
export function layoutFor(width: number, scale: InterfaceScale = 100): LayoutDecision {
  const safeWidth = Number.isFinite(width) && width > 0 ? width : 1440;
  const colScale = Math.max(1, scale / 125);
  const mediaWidth = clamp(MEDIA_MIN_WIDTH, safeWidth * MEDIA_VW, MEDIA_MAX_WIDTH) * colScale;
  const enhanceWidth =
    clamp(ENHANCE_MIN_WIDTH, safeWidth * ENHANCE_VW, ENHANCE_MAX_WIDTH) * colScale;
  const viewerWidth = Math.max(0, safeWidth - mediaWidth - enhanceWidth);
  const compareMediaToggle = safeWidth <= WIDE_COMPARE_MEDIA_TOGGLE_MAX_WIDTH;

  if (safeWidth <= SINGLE_MAX_WIDTH) {
    return {
      mode: 'single',
      compact: true,
      mediaWidth,
      enhanceWidth,
      viewerWidth,
      mediaTabs: 'stacked',
      compareMediaToggle,
    };
  }

  // Three columns only for M-1 passing cells: viewer >= 380 px, Enhance wide enough for
  // the active text scale without clipping controls, and Compare header clear on classic scrollbars.
  const canFitThreeColumns =
    safeWidth >= minWideWidthForScale(scale) &&
    viewerWidth >= VIEWER_MIN_WIDTH &&
    enhanceWidth >= ENHANCE_MIN_UNSCALED_WIDTH * (scale / 100);
  if (!canFitThreeColumns) {
    return {
      mode: 'drawer',
      compact: true,
      mediaWidth,
      enhanceWidth,
      viewerWidth,
      mediaTabs: 'stacked',
      compareMediaToggle,
    };
  }

  const mediaTabs: MediaTabsPlacement =
    mediaWidth >= MEDIA_INLINE_MIN_WIDTH && scale <= MEDIA_INLINE_MAX_SCALE ? 'inline' : 'stacked';

  return {
    mode: 'wide',
    compact: false,
    mediaWidth,
    enhanceWidth,
    viewerWidth,
    mediaTabs,
    compareMediaToggle,
  };
}

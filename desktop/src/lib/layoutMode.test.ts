import { describe, expect, it } from 'vitest';
import {
  layoutFor,
  type InterfaceScale,
  type LayoutShellMode,
  type MediaTabsPlacement,
} from './layoutMode';

describe('layoutFor(width, scale)', () => {
  const table: readonly {
    width: number;
    scale: InterfaceScale;
    mode: LayoutShellMode;
    compact: boolean;
    mediaTabs: MediaTabsPlacement;
    mediaWidth: number;
    enhanceWidth: number;
    compareMediaToggle: boolean;
  }[] = [
    // Single-page layout below 920 px at every scale.
    {
      width: 880,
      scale: 100,
      mode: 'single',
      compact: true,
      mediaTabs: 'stacked',
      mediaWidth: 232,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    {
      width: 880,
      scale: 110,
      mode: 'single',
      compact: true,
      mediaTabs: 'stacked',
      mediaWidth: 232,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    {
      width: 880,
      scale: 125,
      mode: 'single',
      compact: true,
      mediaTabs: 'stacked',
      mediaWidth: 232,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    {
      width: 919,
      scale: 100,
      mode: 'single',
      compact: true,
      mediaTabs: 'stacked',
      mediaWidth: 232,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    // Drawer between 920 and 999 px.
    {
      width: 920,
      scale: 100,
      mode: 'drawer',
      compact: true,
      mediaTabs: 'stacked',
      mediaWidth: 232,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    {
      width: 999,
      scale: 100,
      mode: 'drawer',
      compact: true,
      mediaTabs: 'stacked',
      mediaWidth: 232,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    // M-1 measured 1000 px cells: 100% passes three columns; 110% (tight Compare header on classic SB) and 125% (Custom clips at 312 px) keep drawer.
    {
      width: 1000,
      scale: 100,
      mode: 'wide',
      compact: false,
      mediaTabs: 'stacked',
      mediaWidth: 232,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    {
      width: 1000,
      scale: 110,
      mode: 'drawer',
      compact: true,
      mediaTabs: 'stacked',
      mediaWidth: 232,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    {
      width: 1000,
      scale: 125,
      mode: 'drawer',
      compact: true,
      mediaTabs: 'stacked',
      mediaWidth: 232,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    // M-1 measured 1024 px cells: 100% and 110% pass three columns; 125% and 150% keep drawer.
    {
      width: 1024,
      scale: 100,
      mode: 'wide',
      compact: false,
      mediaTabs: 'stacked',
      mediaWidth: 232,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    {
      width: 1024,
      scale: 110,
      mode: 'wide',
      compact: false,
      mediaTabs: 'stacked',
      mediaWidth: 232,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    {
      width: 1024,
      scale: 125,
      mode: 'drawer',
      compact: true,
      mediaTabs: 'stacked',
      mediaWidth: 232,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    {
      width: 1024,
      scale: 150,
      mode: 'drawer',
      compact: true,
      mediaTabs: 'stacked',
      mediaWidth: 232 * 1.2,
      enhanceWidth: 312 * 1.2,
      compareMediaToggle: true,
    },
    // M-1 measured 1100 px cells: 100% and 110% pass three columns; 125% and 150% keep drawer.
    {
      width: 1100,
      scale: 100,
      mode: 'wide',
      compact: false,
      mediaTabs: 'stacked',
      mediaWidth: 237.6,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    {
      width: 1100,
      scale: 110,
      mode: 'wide',
      compact: false,
      mediaTabs: 'stacked',
      mediaWidth: 237.6,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    {
      width: 1100,
      scale: 125,
      mode: 'drawer',
      compact: true,
      mediaTabs: 'stacked',
      mediaWidth: 237.6,
      enhanceWidth: 312,
      compareMediaToggle: true,
    },
    {
      width: 1100,
      scale: 150,
      mode: 'drawer',
      compact: true,
      mediaTabs: 'stacked',
      mediaWidth: 237.6 * 1.2,
      enhanceWidth: 312 * 1.2,
      compareMediaToggle: true,
    },
    // Media reaches 264 px at ~1223 px: inline macOS tabs turn on at 100/110%, stacked at 125%.
    {
      width: 1222,
      scale: 100,
      mode: 'wide',
      compact: false,
      mediaTabs: 'stacked',
      mediaWidth: 1222 * 0.216,
      enhanceWidth: 1222 * 0.266,
      compareMediaToggle: true,
    },
    {
      width: 1223,
      scale: 100,
      mode: 'wide',
      compact: false,
      mediaTabs: 'inline',
      mediaWidth: 1223 * 0.216,
      enhanceWidth: 1223 * 0.266,
      compareMediaToggle: true,
    },
    // From 1280 px up: exact 276 / 340 at 100-125% (zero width diff at 1440 px).
    {
      width: 1280,
      scale: 100,
      mode: 'wide',
      compact: false,
      mediaTabs: 'inline',
      mediaWidth: 276,
      enhanceWidth: 340,
      compareMediaToggle: false,
    },
    {
      width: 1280,
      scale: 110,
      mode: 'wide',
      compact: false,
      mediaTabs: 'inline',
      mediaWidth: 276,
      enhanceWidth: 340,
      compareMediaToggle: false,
    },
    {
      width: 1280,
      scale: 125,
      mode: 'wide',
      compact: false,
      mediaTabs: 'stacked',
      mediaWidth: 276,
      enhanceWidth: 340,
      compareMediaToggle: false,
    },
    {
      width: 1280,
      scale: 150,
      mode: 'wide',
      compact: false,
      mediaTabs: 'stacked',
      mediaWidth: 276 * 1.2,
      enhanceWidth: 340 * 1.2,
      compareMediaToggle: false,
    },
    {
      width: 1440,
      scale: 100,
      mode: 'wide',
      compact: false,
      mediaTabs: 'inline',
      mediaWidth: 276,
      enhanceWidth: 340,
      compareMediaToggle: false,
    },
    {
      width: 1440,
      scale: 110,
      mode: 'wide',
      compact: false,
      mediaTabs: 'inline',
      mediaWidth: 276,
      enhanceWidth: 340,
      compareMediaToggle: false,
    },
    {
      width: 1440,
      scale: 125,
      mode: 'wide',
      compact: false,
      mediaTabs: 'stacked',
      mediaWidth: 276,
      enhanceWidth: 340,
      compareMediaToggle: false,
    },
  ];

  it('decides shell mode, column widths, and tab alignment across the width x scale table', () => {
    for (const row of table) {
      const got = layoutFor(row.width, row.scale);
      const label = `${row.width}x@${row.scale}`;
      expect(got.mode, `${label} mode`).toBe(row.mode);
      expect(got.compact, `${label} compact`).toBe(row.compact);
      expect(got.mediaTabs, `${label} mediaTabs`).toBe(row.mediaTabs);
      expect(got.mediaWidth, `${label} mediaWidth`).toBeCloseTo(row.mediaWidth, 4);
      expect(got.enhanceWidth, `${label} enhanceWidth`).toBeCloseTo(row.enhanceWidth, 4);
      expect(got.viewerWidth, `${label} viewerWidth`).toBeCloseTo(
        row.width - row.mediaWidth - row.enhanceWidth,
        4,
      );
      expect(got.compareMediaToggle, `${label} compareMediaToggle`).toBe(row.compareMediaToggle);
    }
  });
});

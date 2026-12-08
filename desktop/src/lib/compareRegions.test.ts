import { describe, expect, it } from 'vitest';
import {
  clipUnderCrop,
  cropHasAlpha,
  cropStyle,
  regionHasAlpha,
  previewRegionsFor,
  sameRegion,
  visibleRegion,
} from './compareRegions';

const base = {
  cell: { width: 800, height: 600 },
  fit: { width: 800, height: 600 },
  pan: { x: 0, y: 0 },
};

describe('visibleRegion', () => {
  it('asks for nothing while a slot has no decoded preview, and never produces NaN', () => {
    for (const image of [
      { width: 4000, height: 3000 },
      { width: 0, height: 0 },
    ]) {
      expect(
        visibleRegion({ ...base, image, preview: { width: 0, height: 0 }, zoom: 4 }),
      ).toBeNull();
    }
    expect(
      visibleRegion({
        ...base,
        image: { width: 0, height: 0 },
        preview: { width: 100, height: 100 },
        zoom: 4,
      }),
    ).toBeNull();
  });

  it('maps the same view of a 1x and a 4x output to the same part of the image', () => {
    const view = { ...base, zoom: 4, pan: { x: 0, y: 0 } };
    const small = visibleRegion({
      ...view,
      image: { width: 1000, height: 750 },
      preview: { width: 500, height: 375 },
    });
    const large = visibleRegion({
      ...view,
      image: { width: 4000, height: 3000 },
      preview: { width: 2048, height: 1536 },
    });
    expect(small && large).toBeTruthy();
    // Both cover the visible quarter to five eighths of the width, plus their few pixels
    // of edge margin.
    for (const [region, width] of [
      [small!, 1000],
      [large!, 4000],
    ] as const) {
      expect(region.x / width).toBeLessThanOrEqual(0.375);
      expect((region.x + region.width) / width).toBeGreaterThanOrEqual(0.625);
      expect(0.375 - region.x / width).toBeLessThan(0.005);
    }
  });

  it('reaches a few screen pixels past every edge of the view, never past the picture', () => {
    // WebKit draws the outermost pixel of a scaled image off-colour: that pixel must lie
    // outside the view.
    for (const pan of [
      { x: 0, y: 0 },
      { x: 333.3, y: -217.7 },
      { x: -1190, y: 890 },
    ]) {
      const view = { ...base, zoom: 4, pan };
      const image = { width: 1003, height: 751 };
      const region = visibleRegion({ ...view, image, preview: { width: 500, height: 375 } })!;
      const scaleX = (base.fit.width * 4) / image.width;
      const scaleY = (base.fit.height * 4) / image.height;
      const left = (base.cell.width - base.fit.width * 4) / 2 + pan.x;
      const top = (base.cell.height - base.fit.height * 4) / 2 + pan.y;
      const edges = {
        left: left + region.x * scaleX,
        right: left + (region.x + region.width) * scaleX,
        top: top + region.y * scaleY,
        bottom: top + (region.y + region.height) * scaleY,
      };
      if (region.x > 0) expect(edges.left).toBeLessThanOrEqual(-4);
      if (region.x + region.width < image.width)
        expect(edges.right).toBeGreaterThanOrEqual(base.cell.width + 4);
      if (region.y > 0) expect(edges.top).toBeLessThanOrEqual(-4);
      if (region.y + region.height < image.height)
        expect(edges.bottom).toBeGreaterThanOrEqual(base.cell.height + 4);
      expect(region.x).toBeGreaterThanOrEqual(0);
      expect(region.y).toBeGreaterThanOrEqual(0);
      expect(region.x + region.width).toBeLessThanOrEqual(image.width);
      expect(region.y + region.height).toBeLessThanOrEqual(image.height);
    }
  });
});

describe('previewRegionsFor and alignment helpers', () => {
  it('aligns Original and 4x result crops to identical stage percentages and respects devicePixelRatio', () => {
    const originalImage = { width: 3264, height: 4896 };
    const resultImage = { width: 13056, height: 19584 };
    const preview = { width: 1365, height: 2048 };
    const cell = { width: 800, height: 800 };
    const fit = { width: 496, height: 744 };

    // At 1x zoom with pixelRatio=2, 744 * 2 = 1488 <= 2048 -> null.
    expect(
      previewRegionsFor({
        cell,
        fit,
        zoom: 1,
        pan: { x: 0, y: 0 },
        pixelRatio: 2,
        comparisonView: 'split',
        peeking: false,
        singleFrame: false,
        referenceIsResult: false,
        original: { image: originalImage, preview },
        showing: { image: resultImage, preview },
      }),
    ).toEqual({ original: null, showing: null, against: null });

    // At 2x zoom with pixelRatio=2, 744 * 2 * 2 = 2976 > 2048 -> requests both sides!
    const regions = previewRegionsFor({
      cell,
      fit,
      zoom: 2,
      pan: { x: 0, y: 0 },
      pixelRatio: 2,
      comparisonView: 'split',
      peeking: false,
      singleFrame: false,
      referenceIsResult: false,
      original: { image: originalImage, preview },
      showing: { image: resultImage, preview },
    });
    expect(regions.original).not.toBeNull();
    expect(regions.showing).not.toBeNull();
    expect(regions.against).toBeNull();
    const percents = (style: string) => [...style.matchAll(/([\d.]+)%/g)].map((m) => Number(m[1]));
    const origPct = percents(cropStyle(regions.original!, originalImage));
    const showPct = percents(cropStyle(regions.showing!, resultImage));
    for (let i = 0; i < 4; i++) {
      expect(showPct[i]).toBeCloseTo(origPct[i], 1);
    }
    expect(sameRegion(regions.original, { ...regions.original! })).toBe(true);
    expect(sameRegion(regions.original, { ...regions.original!, x: regions.original!.x + 1 })).toBe(
      false,
    );
  });

  it('requests against and showing when comparing two results, and original only when peeking', () => {
    const original = {
      image: { width: 3264, height: 4896 },
      preview: { width: 1365, height: 2048 },
    };
    const showing = {
      image: { width: 13056, height: 19584 },
      preview: { width: 1365, height: 2048 },
    };
    const against = {
      image: { width: 6528, height: 9792 },
      preview: { width: 1365, height: 2048 },
    };
    const baseInput = {
      cell: { width: 800, height: 800 },
      fit: { width: 496, height: 744 },
      zoom: 4,
      pan: { x: 0, y: 0 },
      pixelRatio: 1,
      comparisonView: 'split' as const,
      singleFrame: false,
      referenceIsResult: true,
      original,
      showing,
      against,
    };

    const split = previewRegionsFor({ ...baseInput, peeking: false });
    expect(split.original).toBeNull();
    expect(split.showing).not.toBeNull();
    expect(split.against).not.toBeNull();

    const peek = previewRegionsFor({ ...baseInput, peeking: true });
    expect(peek.original).not.toBeNull();
    expect(peek.showing).not.toBeNull();
    expect(peek.against).not.toBeNull();
  });
});

// PNG headers as Pillow writes them for a 2 × 2 picture in RGBA, RGB and LA.
const RGBA_CROP = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABy';
const RGB_CROP = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD9';
const LA_CROP = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAQAAADY';

describe('crops with transparency', () => {
  it('reads the alpha channel from the PNG header', () => {
    expect(cropHasAlpha(RGBA_CROP)).toBe(true);
    expect(cropHasAlpha(LA_CROP)).toBe(true);
    expect(cropHasAlpha(RGB_CROP)).toBe(false);
    expect(cropHasAlpha('data:image/jpeg;base64,/9j/4AAQSkZJRgABAQ')).toBe(false);
    expect(cropHasAlpha('data:image/png;base64,origcrop')).toBe(false);
    expect(cropHasAlpha(undefined)).toBe(false);
  });

  it('takes the host flag for a crop file and reads a data URL itself', () => {
    const file = 'http://asset.localhost/previews/ab12.png';
    expect(regionHasAlpha({ data_url: file, has_alpha: true })).toBe(true);
    expect(regionHasAlpha({ data_url: file, has_alpha: false })).toBe(false);
    expect(regionHasAlpha({ data_url: file })).toBe(false);
    expect(regionHasAlpha({ data_url: RGBA_CROP })).toBe(true);
    expect(regionHasAlpha(null)).toBe(false);
  });

  const crop = (alpha: boolean) => ({
    bounds: { x: 250, y: 100, width: 500, height: 600, target_width: 500, target_height: 600 },
    image: { width: 1000, height: 1000 },
    alpha,
  });

  it('cuts the crop out of the picture under a crop with transparency', () => {
    expect(clipUnderCrop('', { left: 0, right: 100 }, crop(true))).toBe(
      'clip-path: polygon(evenodd, 0% 0%, 100% 0%, 100% 100%, 0% 100%, 0% 0%, calc(25% + 1px) calc(10% + 1px), calc(75% - 1px) calc(10% + 1px), calc(75% - 1px) calc(70% - 1px), calc(25% + 1px) calc(70% - 1px), calc(25% + 1px) calc(10% + 1px))',
    );
  });

  it('keeps the hole inside the drawn band', () => {
    const left = clipUnderCrop('clip-path: inset(0 60% 0 0)', { left: 0, right: 40 }, crop(true));
    // The crop's own edges move 1 px in (the browser places the crop on whole pixels, a
    // clip in percent is not: a gap would show the background); the band edge stays.
    expect(left).toContain(
      '0% 0%, 40% 0%, 40% 100%, 0% 100%, 0% 0%, calc(25% + 1px) calc(10% + 1px), 40% calc(10% + 1px), 40% calc(70% - 1px), calc(25% + 1px) calc(70% - 1px)',
    );
    // A crop at the picture's edge keeps that edge.
    const edge = clipUnderCrop(
      '',
      { left: 0, right: 100 },
      { ...crop(true), bounds: { ...crop(true).bounds, x: 0, y: 0, height: 1000 } },
    );
    expect(edge).toContain('0% 0%, calc(50% - 1px) 0%, calc(50% - 1px) 100%, 0% 100%, 0% 0%)');
    // The band ends before the crop starts: nothing to cut.
    expect(clipUnderCrop('clip-path: inset(0 80% 0 0)', { left: 0, right: 20 }, crop(true))).toBe(
      'clip-path: inset(0 80% 0 0)',
    );
  });

  it('leaves an opaque crop, a missing crop and an unknown size alone', () => {
    const clip = 'clip-path: inset(0 0 0 30%)';
    expect(clipUnderCrop(clip, { left: 30, right: 100 }, crop(false))).toBe(clip);
    expect(clipUnderCrop(clip, { left: 30, right: 100 }, null)).toBe(clip);
    expect(
      clipUnderCrop(
        clip,
        { left: 30, right: 100 },
        { ...crop(true), image: { width: 0, height: 0 } },
      ),
    ).toBe(clip);
  });
});

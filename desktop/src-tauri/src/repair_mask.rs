//! The paint of Dust & scratches: the strokes the window sends, and the mask the host draws
//! from them for the worker. The worker never sees a stroke and the window never sees a mask.

use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
};

use flate2::{write::ZlibEncoder, Compression, Crc};
use serde::{Deserialize, Serialize};

use crate::error::{AppError, AppResult};

/// At most this many strokes on one photo.
pub const MAX_STROKES: usize = 2000;
/// At most this many coordinates over all strokes of one photo.
pub const MAX_NUMBERS: usize = 100_000;
const MAX_BRUSH: f64 = 1024.0;
/// Coordinates are held to this reach so a hostile number cannot overflow the drawing.
const REACH: f64 = 1.0e6;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum StrokeMode {
    Paint,
    Exclude,
    Erase,
}

#[derive(Clone, Debug, PartialEq, Deserialize, Serialize)]
pub struct RepairStroke {
    pub mode: StrokeMode,
    /// The brush's width in source pixels.
    pub size: f64,
    /// x0, y0, x1, y1, ... in source pixels; two numbers are a dot.
    pub points: Vec<f64>,
}

/// The folder the host keeps the drawn masks in.
pub fn masks_root(next_root: &Path) -> PathBuf {
    next_root.join("masks")
}

/// Checks a photo's whole list of strokes for one step; `exclude` is accepted only for `text`.
pub fn validate_strokes_for_step(step: &str, strokes: &[RepairStroke]) -> Result<(), String> {
    if step != "text"
        && strokes
            .iter()
            .any(|stroke| stroke.mode == StrokeMode::Exclude)
    {
        return Err("Exclude strokes are only for Text.".into());
    }
    validate_strokes(strokes)
}

/// Checks a photo's whole list of strokes.
pub fn validate_strokes(strokes: &[RepairStroke]) -> Result<(), String> {
    if strokes.len() > MAX_STROKES {
        return Err("There is too much paint on this photo. Clear some of it.".into());
    }
    let mut numbers = 0_usize;
    for stroke in strokes {
        numbers = numbers.saturating_add(stroke.points.len());
        if !(1.0..=MAX_BRUSH).contains(&stroke.size) {
            return Err("A brush size must be between 1 and 1024 pixels.".into());
        }
        if stroke.points.len() < 2
            || stroke.points.len() % 2 != 0
            || stroke.points.iter().any(|value| !value.is_finite())
        {
            return Err("A stroke needs pairs of finite coordinates.".into());
        }
    }
    if numbers > MAX_NUMBERS {
        return Err("There is too much paint on this photo. Clear some of it.".into());
    }
    Ok(())
}

/// The strokes that paint (or for `text`, also exclude), which is what the window counts.
pub fn count_marks_for_step(step: &str, strokes: &[RepairStroke]) -> u32 {
    let marks = strokes
        .iter()
        .filter(|stroke| match stroke.mode {
            StrokeMode::Paint => true,
            StrokeMode::Exclude => step == "text",
            StrokeMode::Erase => false,
        })
        .count();
    u32::try_from(marks).unwrap_or(u32::MAX)
}

/// The strokes that paint, which is what the window counts as marks.
#[cfg(test)]
pub fn count_marks(strokes: &[RepairStroke]) -> u32 {
    count_marks_for_step("repair", strokes)
}

/// The mask of `strokes` for a photo of `width` x `height`: 255 where the centre of a pixel is
/// within half the brush of a paint stroke's line and no later erase stroke covers it, else 0.
#[cfg(test)]
pub fn draw_mask(strokes: &[RepairStroke], width: u32, height: u32) -> Vec<u8> {
    draw_mask_over(None, strokes, width, height)
}

/// The same drawn over `base`, a mask of the marks the engine found (255 or 0 per pixel, the
/// photo's size): a paint stroke adds to them and an erase stroke takes pixels out, in the
/// order the strokes were drawn, so the result is found, plus painted, minus erased.
pub fn draw_mask_over(
    base: Option<Vec<u8>>,
    strokes: &[RepairStroke],
    width: u32,
    height: u32,
) -> Vec<u8> {
    let (w, h) = (width as usize, height as usize);
    let mut pixels = base
        .filter(|base| base.len() == w * h)
        .unwrap_or_else(|| vec![0_u8; w * h]);
    rasterize_strokes(&mut pixels, strokes, w, h, |mode| match mode {
        StrokeMode::Paint => 255,
        StrokeMode::Exclude | StrokeMode::Erase => 0,
    });
    pixels
}

fn rasterize_strokes(
    pixels: &mut [u8],
    strokes: &[RepairStroke],
    w: usize,
    h: usize,
    value_of: impl Fn(StrokeMode) -> u8,
) {
    for stroke in strokes {
        let value = value_of(stroke.mode);
        let radius = stroke.size / 2.0;
        let points: Vec<(f64, f64)> = stroke
            .points
            .chunks_exact(2)
            .map(|pair| (pair[0].clamp(-REACH, REACH), pair[1].clamp(-REACH, REACH)))
            .collect();
        match points.as_slice() {
            [] => {}
            [only] => fill_capsule(pixels, w, h, *only, *only, radius, value),
            _ => {
                for pair in points.windows(2) {
                    fill_capsule(pixels, w, h, pair[0], pair[1], radius, value);
                }
            }
        }
    }
}

/// Sets `value` on every pixel whose centre is within `radius` of the segment `a`-`b`. Each
/// row's covered stretch is one interval, found from the two end discs and the strip between.
fn fill_capsule(
    pixels: &mut [u8],
    w: usize,
    h: usize,
    a: (f64, f64),
    b: (f64, f64),
    radius: f64,
    value: u8,
) {
    let top = (a.1.min(b.1) - radius).floor().max(0.0) as usize;
    let bottom = (a.1.max(b.1) + radius).ceil().min(h as f64);
    if bottom <= 0.0 {
        return;
    }
    let (dx, dy) = (b.0 - a.0, b.1 - a.1);
    let length = dx.hypot(dy);
    for row in top..bottom as usize {
        let yc = row as f64 + 0.5;
        let mut lo = f64::INFINITY;
        let mut hi = f64::NEG_INFINITY;
        for centre in [a, b] {
            let across = radius * radius - (yc - centre.1).powi(2);
            if across >= 0.0 {
                let half = across.sqrt();
                lo = lo.min(centre.0 - half);
                hi = hi.max(centre.0 + half);
            }
        }
        if length > 0.0 {
            if let Some((strip_lo, strip_hi)) =
                strip_interval(a, (dx / length, dy / length), length, radius, yc)
            {
                lo = lo.min(strip_lo);
                hi = hi.max(strip_hi);
            }
        }
        if lo > hi {
            continue;
        }
        let first = (lo - 0.5).ceil().max(0.0);
        let last = (hi - 0.5).floor().min(w as f64 - 1.0);
        if first > last {
            continue;
        }
        pixels[row * w + first as usize..=row * w + last as usize].fill(value);
    }
}

/// The part of the row at height `yc` inside the strip of half-width `radius` around the
/// segment from `a` along `u` for `length`, as an interval of x.
fn strip_interval(
    a: (f64, f64),
    u: (f64, f64),
    length: f64,
    radius: f64,
    yc: f64,
) -> Option<(f64, f64)> {
    let ry = yc - a.1;
    let mut lo = f64::NEG_INFINITY;
    let mut hi = f64::INFINITY;
    // Along the segment: 0 <= (x - a.x) * u.x + ry * u.y <= length, and across it:
    // -radius <= -(x - a.x) * u.y + ry * u.x <= radius. Each is `low <= k * t + c <= high`
    // in t = x - a.x.
    for (k, c, low, high) in [
        (u.0, ry * u.1, 0.0, length),
        (-u.1, ry * u.0, -radius, radius),
    ] {
        if k.abs() < 1e-12 {
            if c < low || c > high {
                return None;
            }
            continue;
        }
        let (t0, t1) = ((low - c) / k, (high - c) / k);
        lo = lo.max(t0.min(t1));
        hi = hi.min(t0.max(t1));
    }
    (lo <= hi).then_some((a.0 + lo, a.0 + hi))
}

/// An 8-bit grey PNG of `pixels`.
pub fn encode_grey_png(pixels: &[u8], width: u32, height: u32) -> AppResult<Vec<u8>> {
    let mut raw = Vec::with_capacity(pixels.len() + height as usize);
    for row in pixels.chunks_exact(width as usize) {
        raw.push(0);
        raw.extend_from_slice(row);
    }
    let mut compressed = ZlibEncoder::new(Vec::new(), Compression::fast());
    compressed.write_all(&raw)?;
    let compressed = compressed.finish()?;

    fn chunk(out: &mut Vec<u8>, tag: &[u8; 4], data: &[u8]) {
        out.extend_from_slice(&u32::try_from(data.len()).unwrap_or(u32::MAX).to_be_bytes());
        out.extend_from_slice(tag);
        out.extend_from_slice(data);
        let mut crc = Crc::new();
        crc.update(tag);
        crc.update(data);
        out.extend_from_slice(&crc.sum().to_be_bytes());
    }
    let mut header = Vec::with_capacity(13);
    header.extend_from_slice(&width.to_be_bytes());
    header.extend_from_slice(&height.to_be_bytes());
    // 8 bits, grey, deflate, no filter beyond the per-row byte, not interlaced.
    header.extend_from_slice(&[8, 0, 0, 0, 0]);
    let mut png = vec![0x89, b'P', b'N', b'G', 0x0d, 0x0a, 0x1a, 0x0a];
    chunk(&mut png, b"IHDR", &header);
    chunk(&mut png, b"IDAT", &compressed);
    chunk(&mut png, b"IEND", &[]);
    Ok(png)
}

/// Writes the mask of `strokes` to `path` as an 8-bit grey PNG of the photo's size.
#[cfg(test)]
pub fn write_mask(path: &Path, strokes: &[RepairStroke], width: u32, height: u32) -> AppResult<()> {
    write_mask_over(path, None, strokes, width, height)
}

/// Writes the mask of `strokes` drawn over the found marks `base` (see `draw_mask_over`).
pub fn write_mask_over(
    path: &Path,
    base: Option<Vec<u8>>,
    strokes: &[RepairStroke],
    width: u32,
    height: u32,
) -> AppResult<()> {
    if width == 0 || height == 0 {
        return Err(AppError::Validation("the photo has no size".into()));
    }
    let png = encode_grey_png(&draw_mask_over(base, strokes, width, height), width, height)?;
    write_png_atomically(path, &png)
}

/// Written whole beside its name and renamed, so a worker never reads half a mask.
fn write_png_atomically(path: &Path, png: &[u8]) -> AppResult<()> {
    let directory = path
        .parent()
        .ok_or_else(|| AppError::Config("the mask has no folder".into()))?;
    fs::create_dir_all(directory)?;
    let partial = path.with_extension("png.part");
    fs::write(&partial, png)?;
    fs::rename(&partial, path)?;
    Ok(())
}

/// Whether a photo keeps its own paint for a step: Dust & scratches and Remove objects (marks
/// they need), and the area of any other step that takes a mask.
pub fn keeps_paint(step: &str) -> bool {
    crate::steps::registry()
        .step(step)
        .is_some_and(crate::steps::StepDefinition::takes_paint)
}

/// Whether `stroke` (regardless of its mode) covers every pixel of `width` x `height`, as
/// `inverted()`'s full-photo covering stroke does.
fn stroke_covers_canvas(stroke: &RepairStroke, width: u32, height: u32) -> bool {
    if width == 0 || height == 0 || stroke.points.len() < 2 {
        return false;
    }
    let radius = stroke.size / 2.0;
    let (mut min_x, mut min_y, mut max_x, mut max_y) = (
        f64::INFINITY,
        f64::INFINITY,
        f64::NEG_INFINITY,
        f64::NEG_INFINITY,
    );
    for pair in stroke.points.chunks_exact(2) {
        let x = pair[0].clamp(-REACH, REACH);
        let y = pair[1].clamp(-REACH, REACH);
        min_x = min_x.min(x);
        min_y = min_y.min(y);
        max_x = max_x.max(x);
        max_y = max_y.max(y);
    }
    // Cheap reject: the stroke's expanded bounding box must reach all four corner pixel centres.
    if min_x - radius > 0.5
        || min_y - radius > 0.5
        || max_x + radius < f64::from(width) - 0.5
        || max_y + radius < f64::from(height) - 0.5
    {
        return false;
    }
    let (w, h) = (width as usize, height as usize);
    let mut probe = vec![0_u8; w * h];
    rasterize_strokes(&mut probe, std::slice::from_ref(stroke), w, h, |_| 255);
    probe.iter().all(|&pixel| pixel != 0)
}

/// Whether `strokes` leave at least one painted pixel inside `width` x `height`.
pub fn has_painted_pixels(strokes: &[RepairStroke], width: u32, height: u32) -> bool {
    if width == 0 || height == 0 || !strokes.iter().any(|s| s.mode == StrokeMode::Paint) {
        return false;
    }
    if !strokes.iter().any(|s| s.mode == StrokeMode::Erase) {
        let (max_x, max_y) = (f64::from(width) - 0.5, f64::from(height) - 0.5);
        for stroke in strokes.iter().filter(|s| s.mode == StrokeMode::Paint) {
            let radius = stroke.size / 2.0;
            let points: Vec<(f64, f64)> = stroke
                .points
                .chunks_exact(2)
                .map(|pair| (pair[0].clamp(-REACH, REACH), pair[1].clamp(-REACH, REACH)))
                .collect();
            for pair in points
                .windows(2)
                .chain((points.len() == 1).then_some(points.as_slice()))
            {
                let a = pair[0];
                let b = pair.last().copied().unwrap_or(a);
                let cx = ((a.0 + b.0) * 0.5).clamp(0.5, max_x).floor() + 0.5;
                let cy = ((a.1 + b.1) * 0.5).clamp(0.5, max_y).floor() + 0.5;
                let (dx, dy) = (b.0 - a.0, b.1 - a.1);
                let len2 = dx * dx + dy * dy;
                for (px, py) in [
                    (cx, cy),
                    (a.0.clamp(0.5, max_x), a.1.clamp(0.5, max_y)),
                    (b.0.clamp(0.5, max_x), b.1.clamp(0.5, max_y)),
                ] {
                    let qx = (px - 0.5).round().clamp(0.0, f64::from(width - 1)) + 0.5;
                    let qy = (py - 0.5).round().clamp(0.0, f64::from(height - 1)) + 0.5;
                    let t = if len2 > 0.0 {
                        (((qx - a.0) * dx + (qy - a.1) * dy) / len2).clamp(0.0, 1.0)
                    } else {
                        0.0
                    };
                    if (qx - (a.0 + t * dx)).hypot(qy - (a.1 + t * dy)) <= radius {
                        return true;
                    }
                }
            }
        }
        return draw_mask_over(None, strokes, width, height)
            .iter()
            .any(|&pixel| pixel != 0);
    }
    draw_mask_over(None, strokes, width, height)
        .iter()
        .any(|&pixel| pixel != 0)
}

/// The mask of the area a step works on: the same strokes, drawn with a soft edge. Painted is
/// 255 and the edge falls to 0 over a distance that follows the brush (`feather_sigma`), so the
/// step fades into the rest of the photo instead of stopping on a line. What the person erased
/// is feathered on its own, by the erase brush (`erase_feather_sigma`), and taken out of the
/// softened paint: a small erased hole in a wide paint stays clear instead of being filled back
/// in by the paint's wide blur.
pub fn draw_area_mask(strokes: &[RepairStroke], width: u32, height: u32) -> Vec<u8> {
    let (w, h) = (width as usize, height as usize);
    // A full-photo covering stroke (such as Invert's) overwrites everything before it and has no
    // internal edge of its own, so it must not inflate feather_sigma or erase_feather_sigma.
    let last_cover = strokes
        .iter()
        .rposition(|stroke| stroke_covers_canvas(stroke, width, height));
    let (base_filled, active) = match last_cover {
        Some(index) => (
            strokes[index].mode == StrokeMode::Paint,
            &strokes[index + 1..],
        ),
        None => (false, strokes),
    };
    let base = base_filled.then(|| vec![255_u8; w * h]);
    let mut pixels = draw_mask_over(base, active, width, height);
    // The erased pixels that stayed erased (a later paint stroke over them cancels the erase).
    let erasers: Vec<RepairStroke> = active
        .iter()
        .filter(|stroke| stroke.mode == StrokeMode::Erase)
        .map(|stroke| RepairStroke {
            mode: StrokeMode::Paint,
            size: stroke.size,
            points: stroke.points.clone(),
        })
        .collect();
    let mut holes = if erasers.is_empty() {
        Vec::new()
    } else {
        draw_mask_over(None, &erasers, width, height)
    };
    for (hole, painted) in holes.iter_mut().zip(&pixels) {
        if *painted != 0 {
            *hole = 0;
        }
    }
    let has_active_paint = active.iter().any(|stroke| stroke.mode == StrokeMode::Paint);
    if base_filled && !has_active_paint {
        // Pure inverted mask (solid canvas minus erased strokes): feather only the erased holes
        // with the erase brush, so the result is the exact soft complement of the original strokes.
        pixels.fill(255);
    } else {
        soften(&mut pixels, w, h, feather_sigma(active));
    }
    if holes.iter().any(|hole| *hole != 0) {
        soften(&mut holes, w, h, erase_feather_sigma(active));
        for (pixel, hole) in pixels.iter_mut().zip(&holes) {
            *pixel = ((u32::from(*pixel) * u32::from(255 - *hole) + 127) / 255) as u8;
        }
    }
    pixels
}

/// The softness of an area's edge, as the standard deviation of the blur in photo pixels: an
/// eighth of the usual (median) brush width, so a wide brush fades wide and a fine one stays
/// crisp. Held between 1 and 48 pixels.
pub fn feather_sigma(strokes: &[RepairStroke]) -> f64 {
    sigma_of_brush(strokes, StrokeMode::Paint)
}

/// The same for the edge of what was erased, from the erase brush.
pub fn erase_feather_sigma(strokes: &[RepairStroke]) -> f64 {
    sigma_of_brush(strokes, StrokeMode::Erase)
}

fn sigma_of_brush(strokes: &[RepairStroke], mode: StrokeMode) -> f64 {
    let mut sizes: Vec<f64> = strokes
        .iter()
        .filter(|stroke| stroke.mode == mode)
        .map(|stroke| stroke.size)
        .collect();
    if sizes.is_empty() {
        return 1.0;
    }
    sizes.sort_by(f64::total_cmp);
    (sizes[sizes.len() / 2] / 8.0).clamp(1.0, 48.0)
}

/// A Gaussian blur of `pixels` (`width` x `height`, one byte each) of about `sigma`, as three
/// box blurs along the rows and the columns; the picture's edge repeats, so paint that reaches
/// the edge of the photo stays solid there.
fn soften(pixels: &mut [u8], width: usize, height: usize, sigma: f64) {
    if pixels.is_empty() || sigma <= 0.0 {
        return;
    }
    let mut scratch = vec![0_u8; pixels.len()];
    for radius in box_radii(sigma, 3) {
        for (from, to) in pixels
            .chunks_exact(width)
            .zip(scratch.chunks_exact_mut(width))
        {
            blur_row(from, to, radius);
        }
        blur_columns(&scratch, pixels, width, height, radius);
    }
}

/// The radii of `passes` box blurs that together approximate a Gaussian of `sigma` (Kovesi's
/// widths: two odd sizes around the ideal one, chosen so the variances add up).
fn box_radii(sigma: f64, passes: usize) -> Vec<usize> {
    let count = passes as f64;
    let ideal = (12.0 * sigma * sigma / count + 1.0).sqrt();
    let mut lower = ideal.floor() as usize;
    if lower % 2 == 0 {
        lower -= 1;
    }
    let lower = lower.max(1);
    let upper = lower + 2;
    let low = lower as f64;
    let wide = ((12.0 * sigma * sigma - count * low * low - 4.0 * count * low - 3.0 * count)
        / (-4.0 * low - 4.0))
        .round()
        .clamp(0.0, count) as usize;
    (0..passes)
        .map(|index| if index < wide { lower } else { upper })
        .map(|size| (size - 1) / 2)
        .collect()
}

/// One row blurred by a box of `2 * radius + 1`, the ends repeating.
fn blur_row(from: &[u8], to: &mut [u8], radius: usize) {
    let (last, reach) = (from.len() as isize - 1, radius as isize);
    let at = |index: isize| u32::from(from[index.clamp(0, last) as usize]);
    let size = 2 * radius as u32 + 1;
    let mut sum: u32 = (-reach..=reach).map(at).sum();
    for (x, out) in to.iter_mut().enumerate() {
        *out = ((sum + size / 2) / size) as u8;
        sum = sum + at(x as isize + reach + 1) - at(x as isize - reach);
    }
}

/// The columns of `from` (a picture of `width` x `height`) blurred by a box of `2 * radius + 1`
/// into `to`, one row at a time.
fn blur_columns(from: &[u8], to: &mut [u8], width: usize, height: usize, radius: usize) {
    let (last, reach) = (height as isize - 1, radius as isize);
    let row = |index: isize| index.clamp(0, last) as usize * width;
    let size = 2 * radius as u32 + 1;
    let mut sums = vec![0_u32; width];
    for index in -reach..=reach {
        let start = row(index);
        for (sum, value) in sums.iter_mut().zip(&from[start..start + width]) {
            *sum += u32::from(*value);
        }
    }
    for y in 0..height as isize {
        let out = &mut to[y as usize * width..(y as usize + 1) * width];
        for (value, sum) in out.iter_mut().zip(&sums) {
            *value = ((sum + size / 2) / size) as u8;
        }
        let (add, drop) = (row(y + reach + 1), row(y - reach));
        for (x, sum) in sums.iter_mut().enumerate() {
            *sum = *sum + u32::from(from[add + x]) - u32::from(from[drop + x]);
        }
    }
}

/// Writes the mask of an area's strokes (`draw_area_mask`) to `path` as an 8-bit grey PNG of the
/// photo's size, and tells whether anything is painted. A mask that paints nothing (everything
/// erased, or off the photo) is not written: the step then runs on the whole photo.
pub fn write_area_mask(
    path: &Path,
    strokes: &[RepairStroke],
    width: u32,
    height: u32,
) -> AppResult<bool> {
    if width == 0 || height == 0 {
        return Err(AppError::Validation("the photo has no size".into()));
    }
    let pixels = draw_area_mask(strokes, width, height);
    if pixels.iter().all(|value| *value == 0) {
        return Ok(false);
    }
    write_png_atomically(path, &encode_grey_png(&pixels, width, height)?)?;
    Ok(true)
}

/// The edit mask for Text (`mask_edits_detection`): ground 128 (leave detection alone), `paint`
/// 255 (add text), `exclude` 0 (not text), `erase` back to 128, drawn in stroke order with the
/// soft edge of an area mask (`draw_area_mask`).
pub fn draw_text_edit_mask(strokes: &[RepairStroke], width: u32, height: u32) -> Vec<u8> {
    let (w, h) = (width as usize, height as usize);
    let len = w * h;
    let mut pixels = vec![128_u8; len];
    rasterize_strokes(&mut pixels, strokes, w, h, |mode| match mode {
        StrokeMode::Paint => 255,
        StrokeMode::Exclude => 0,
        StrokeMode::Erase => 128,
    });
    let mut added: Vec<u8> = pixels
        .iter()
        .map(|&value| if value == 255 { 255 } else { 0 })
        .collect();
    let mut excluded: Vec<u8> = pixels
        .iter()
        .map(|&value| if value == 0 { 255 } else { 0 })
        .collect();
    let has_erase = strokes
        .iter()
        .any(|stroke| stroke.mode == StrokeMode::Erase);
    let mut holes = if has_erase {
        let mut erased = vec![0_u8; len];
        rasterize_strokes(&mut erased, strokes, w, h, |mode| match mode {
            StrokeMode::Erase => 255,
            StrokeMode::Paint | StrokeMode::Exclude => 0,
        });
        for (hole, &state) in erased.iter_mut().zip(&pixels) {
            if state != 128 {
                *hole = 0;
            }
        }
        erased
    } else {
        Vec::new()
    };
    if added.iter().any(|&value| value != 0) {
        soften(&mut added, w, h, sigma_of_brush(strokes, StrokeMode::Paint));
    }
    if excluded.iter().any(|&value| value != 0) {
        soften(
            &mut excluded,
            w,
            h,
            sigma_of_brush(strokes, StrokeMode::Exclude),
        );
    }
    if holes.iter().any(|&hole| hole != 0) {
        soften(&mut holes, w, h, erase_feather_sigma(strokes));
        for ((add, sub), &hole) in added.iter_mut().zip(&mut excluded).zip(&holes) {
            let keep = u32::from(255 - hole);
            *add = ((u32::from(*add) * keep + 127) / 255) as u8;
            *sub = ((u32::from(*sub) * keep + 127) / 255) as u8;
        }
    }
    for ((out, &add), &sub) in pixels.iter_mut().zip(&added).zip(&excluded) {
        let (add_eff, sub_eff) = if sub >= add {
            let keep = ((255_u32.saturating_sub(u32::from(sub))) * 255 / 127).min(255);
            ((u32::from(add) * keep + 127) / 255, u32::from(sub))
        } else {
            let keep = ((255_u32.saturating_sub(u32::from(add))) * 255 / 127).min(255);
            (u32::from(add), (u32::from(sub) * keep + 127) / 255)
        };
        let up = ((add_eff * 127 + 127) / 255) as i32;
        let down = ((sub_eff * 128 + 127) / 255) as i32;
        *out = (128 + up - down).clamp(0, 255) as u8;
    }
    pixels
}

/// Writes the Text edit mask (`draw_text_edit_mask`) to `path` as an 8-bit grey PNG; returns
/// `false` without writing when every pixel stays at 128 ("leave alone").
pub fn write_text_edit_mask(
    path: &Path,
    strokes: &[RepairStroke],
    width: u32,
    height: u32,
) -> AppResult<bool> {
    if width == 0 || height == 0 {
        return Err(AppError::Validation("the photo has no size".into()));
    }
    let pixels = draw_text_edit_mask(strokes, width, height);
    if pixels.iter().all(|value| *value == 128) {
        return Ok(false);
    }
    write_png_atomically(path, &encode_grey_png(&pixels, width, height)?)?;
    Ok(true)
}

/// Every mask this build draws starts with this, so the files of a build that numbers its paint
/// revisions on its own (the older test builds named `<photo>-<revision>.png`) can never be
/// taken for ours, nor ours for theirs.
const MASK_PREFIX: &str = "paint-";

/// The file name of a step's mask at one revision of its paint.
pub fn step_mask_file_name(step: &str, media_id: &str, revision: u32) -> String {
    format!("{MASK_PREFIX}{media_id}-{step}-{revision}.png")
}

/// Deletes the drawn masks of a photo, of every step, except the one named `keep`.
pub fn remove_masks_of(root: &Path, media_id: &str, keep: Option<&str>) {
    let Ok(entries) = fs::read_dir(root) else {
        return;
    };
    let prefix = format!("{MASK_PREFIX}{media_id}-");
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(name) = name.to_str() else { continue };
        let ours = name.strip_prefix(&prefix).is_some_and(|rest| {
            // `<step>-<revision>`.
            let rest = rest.trim_end_matches(".png").trim_end_matches(".png.part");
            let (step, revision) = rest.rsplit_once('-').unwrap_or(("", rest));
            !step.is_empty()
                && !revision.is_empty()
                && revision.bytes().all(|byte| byte.is_ascii_digit())
                && step
                    .bytes()
                    .all(|byte| byte.is_ascii_lowercase() || byte == b'_')
        });
        if ours && Some(name) != keep {
            let _ = fs::remove_file(entry.path());
        }
    }
}

/// Deletes the drawn masks of one step on a photo, except the ones named in `keep`.
pub fn remove_step_masks_except(root: &Path, step: &str, media_id: &str, keep: &[&str]) {
    let Ok(entries) = fs::read_dir(root) else {
        return;
    };
    let prefix = format!("{MASK_PREFIX}{media_id}-{step}-");
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(name) = name.to_str() else { continue };
        let ours = name.strip_prefix(&prefix).is_some_and(|rest| {
            let digits = rest.trim_end_matches(".png").trim_end_matches(".png.part");
            !digits.is_empty() && digits.bytes().all(|byte| byte.is_ascii_digit())
        });
        if ours && !keep.contains(&name) {
            let _ = fs::remove_file(entry.path());
        }
    }
}

/// Default maximum share of photo pixels a single connected painted object may cover for
/// Remove objects' Generative fill (15%, C12 / W-15).
pub const REMOVE_GENERATIVE_LIMIT: f64 = 0.15;

/// Cap rasterization for connected-component measurement so 50+ MP photos finish in milliseconds
/// while preserving share accuracy.
const SHARE_MAX_PIXELS: u64 = 2_000_000;

/// Largest 4-connected painted object's share of the photo's pixels (`0.0..=1.0`).
pub fn largest_component_share(strokes: &[RepairStroke], width: u32, height: u32) -> f64 {
    if width == 0 || height == 0 || strokes.is_empty() {
        return 0.0;
    }
    let total_src = u64::from(width) * u64::from(height);
    let (w, h, mut pixels) = if total_src <= SHARE_MAX_PIXELS {
        let w = width as usize;
        let h = height as usize;
        let pixels = draw_mask_over(None, strokes, width, height);
        (w, h, pixels)
    } else {
        let scale = (SHARE_MAX_PIXELS as f64 / total_src as f64).sqrt();
        let sw = ((f64::from(width) * scale).round() as u32).max(1);
        let sh = ((f64::from(height) * scale).round() as u32).max(1);
        let sx = f64::from(sw) / f64::from(width);
        let sy = f64::from(sh) / f64::from(height);
        let size_scale = sx.min(sy);
        let scaled: Vec<RepairStroke> = strokes
            .iter()
            .map(|stroke| RepairStroke {
                mode: stroke.mode,
                size: (stroke.size * size_scale).max(1.0),
                points: stroke
                    .points
                    .chunks_exact(2)
                    .flat_map(|pair| [pair[0] * sx, pair[1] * sy])
                    .collect(),
            })
            .collect();
        let pixels = draw_mask_over(None, &scaled, sw, sh);
        (sw as usize, sh as usize, pixels)
    };
    let mut largest = 0_usize;
    let mut stack = Vec::new();
    for start in 0..pixels.len() {
        if pixels[start] == 0 {
            continue;
        }
        pixels[start] = 0;
        stack.push(start);
        let mut count = 0_usize;
        while let Some(idx) = stack.pop() {
            count += 1;
            let x = idx % w;
            let y = idx / w;
            if x > 0 && pixels[idx - 1] != 0 {
                pixels[idx - 1] = 0;
                stack.push(idx - 1);
            }
            if x + 1 < w && pixels[idx + 1] != 0 {
                pixels[idx + 1] = 0;
                stack.push(idx + 1);
            }
            if y > 0 && pixels[idx - w] != 0 {
                pixels[idx - w] = 0;
                stack.push(idx - w);
            }
            if y + 1 < h && pixels[idx + w] != 0 {
                pixels[idx + w] = 0;
                stack.push(idx + w);
            }
        }
        if count > largest {
            largest = count;
        }
    }
    largest as f64 / (w * h) as f64
}

/// Returns `Some({ share, limit })` when `strokes` contain a single connected painted object
/// covering more than `REMOVE_GENERATIVE_LIMIT` of the photo, else `None` (C12).
#[cfg(test)]
pub fn remove_generative_limit(
    strokes: &[RepairStroke],
    width: u32,
    height: u32,
) -> Option<crate::types::RemoveGenerativeLimit> {
    let share = largest_component_share(strokes, width, height);
    (share > REMOVE_GENERATIVE_LIMIT).then_some(crate::types::RemoveGenerativeLimit {
        share,
        limit: REMOVE_GENERATIVE_LIMIT,
    })
}

/// Deletes every drawn mask.
pub fn remove_all_masks(root: &Path) {
    let _ = fs::remove_dir_all(root);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn stroke(mode: StrokeMode, size: f64, points: &[f64]) -> RepairStroke {
        RepairStroke {
            mode,
            size,
            points: points.to_vec(),
        }
    }

    fn at(mask: &[u8], width: usize, x: usize, y: usize) -> u8 {
        mask[y * width + x]
    }

    /// The distance from a pixel's centre to the segment, by the definition.
    fn distance(x: usize, y: usize, a: (f64, f64), b: (f64, f64)) -> f64 {
        let (px, py) = (x as f64 + 0.5, y as f64 + 0.5);
        let (dx, dy) = (b.0 - a.0, b.1 - a.1);
        let squared = dx * dx + dy * dy;
        let t = if squared == 0.0 {
            0.0
        } else {
            (((px - a.0) * dx + (py - a.1) * dy) / squared).clamp(0.0, 1.0)
        };
        (px - (a.0 + t * dx)).hypot(py - (a.1 + t * dy))
    }

    #[test]
    fn a_dot_is_a_filled_circle() {
        let mask = draw_mask(&[stroke(StrokeMode::Paint, 10.0, &[20.0, 20.0])], 40, 40);
        for y in 0..40 {
            for x in 0..40 {
                let inside = distance(x, y, (20.0, 20.0), (20.0, 20.0)) <= 5.0;
                assert_eq!(at(&mask, 40, x, y), if inside { 255 } else { 0 }, "{x},{y}");
            }
        }
    }

    #[test]
    fn a_line_has_round_ends_and_joins() {
        let points = [10.0, 10.0, 50.0, 14.5, 50.0, 40.0];
        let mask = draw_mask(&[stroke(StrokeMode::Paint, 7.0, &points)], 64, 64);
        for y in 0..64 {
            for x in 0..64 {
                let near = distance(x, y, (10.0, 10.0), (50.0, 14.5)).min(distance(
                    x,
                    y,
                    (50.0, 14.5),
                    (50.0, 40.0),
                ));
                // Pixels on the border may fall either way by rounding.
                if (near - 3.5).abs() < 1e-6 {
                    continue;
                }
                assert_eq!(
                    at(&mask, 64, x, y),
                    if near < 3.5 { 255 } else { 0 },
                    "{x},{y}"
                );
            }
        }
        // The ends are round: the corner of the box around the first point stays clear.
        assert_eq!(at(&mask, 64, 7, 7), 0);
        assert_eq!(at(&mask, 64, 8, 10), 255);
        // Beside the line, past its half width, is clear.
        assert_eq!(at(&mask, 64, 30, 20), 0);
        // The bend is filled round, not cut square.
        assert_eq!(at(&mask, 64, 52, 12), 255);
        assert_eq!(at(&mask, 64, 53, 11), 0);
    }

    #[test]
    fn a_stroke_off_the_photo_is_held_to_its_edge() {
        let mask = draw_mask(
            &[stroke(StrokeMode::Paint, 6.0, &[-30.0, 5.0, 2.0, 5.0])],
            10,
            10,
        );
        assert_eq!(at(&mask, 10, 0, 5), 255);
        assert_eq!(at(&mask, 10, 6, 5), 0);
    }

    #[test]
    fn erase_takes_paint_away_and_later_paint_returns() {
        let paint = stroke(StrokeMode::Paint, 8.0, &[5.0, 20.0, 35.0, 20.0]);
        let erase = stroke(StrokeMode::Erase, 4.0, &[20.0, 5.0, 20.0, 35.0]);
        let again = stroke(StrokeMode::Paint, 2.0, &[20.0, 20.0]);
        let width = 40;
        let mask = draw_mask(&[paint.clone(), erase.clone()], 40, 40);
        assert_eq!(at(&mask, width, 10, 20), 255);
        assert_eq!(at(&mask, width, 20, 18), 0, "erased across the paint");
        assert_eq!(at(&mask, width, 20, 5), 0, "erase alone paints nothing");
        let mask = draw_mask(&[paint, erase, again], 40, 40);
        assert_eq!(
            at(&mask, width, 20, 20),
            255,
            "paint after the erase returns"
        );
        assert_eq!(at(&mask, width, 20, 17), 0);
    }

    #[test]
    fn the_mask_has_the_photos_size_and_one_channel() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("masks").join("paint-m-repair-1.png");
        write_mask(
            &path,
            &[stroke(StrokeMode::Paint, 6.0, &[10.0, 5.0])],
            23,
            11,
        )
        .unwrap();
        let bytes = fs::read(&path).unwrap();
        assert_eq!(
            &bytes[..8],
            &[0x89, b'P', b'N', b'G', 0x0d, 0x0a, 0x1a, 0x0a]
        );
        assert_eq!(&bytes[12..16], b"IHDR");
        assert_eq!(u32::from_be_bytes(bytes[16..20].try_into().unwrap()), 23);
        assert_eq!(u32::from_be_bytes(bytes[20..24].try_into().unwrap()), 11);
        // 8 bits, colour type 0 (grey).
        assert_eq!(&bytes[24..26], &[8, 0]);
        assert!(!path.with_extension("png.part").exists());
    }

    #[test]
    fn strokes_are_checked() {
        let good = stroke(StrokeMode::Paint, 5.0, &[1.0, 2.0]);
        assert!(validate_strokes(std::slice::from_ref(&good)).is_ok());
        for bad in [
            stroke(StrokeMode::Paint, 0.5, &[1.0, 2.0]),
            stroke(StrokeMode::Paint, 1025.0, &[1.0, 2.0]),
            stroke(StrokeMode::Paint, f64::NAN, &[1.0, 2.0]),
            stroke(StrokeMode::Paint, 5.0, &[1.0]),
            stroke(StrokeMode::Paint, 5.0, &[]),
            stroke(StrokeMode::Paint, 5.0, &[1.0, f64::INFINITY]),
        ] {
            assert!(validate_strokes(&[bad]).is_err());
        }
        assert!(validate_strokes(&vec![good.clone(); MAX_STROKES + 1]).is_err());
        let long = stroke(StrokeMode::Paint, 5.0, &vec![1.0; 60_000]);
        assert!(validate_strokes(std::slice::from_ref(&long)).is_ok());
        assert!(validate_strokes(&[long.clone(), long]).is_err());
    }

    #[test]
    fn marks_are_the_paint_strokes() {
        let strokes = [
            stroke(StrokeMode::Paint, 5.0, &[1.0, 2.0]),
            stroke(StrokeMode::Erase, 5.0, &[1.0, 2.0]),
            stroke(StrokeMode::Paint, 5.0, &[3.0, 4.0]),
        ];
        assert_eq!(count_marks(&strokes), 2);
    }

    #[test]
    fn old_masks_of_one_photo_are_removed_and_others_stay() {
        let directory = tempfile::tempdir().unwrap();
        let names = [
            "paint-a-repair-1.png",
            "paint-a-repair-2.png",
            "paint-a-repair-3.png.part",
            "paint-ab-repair-1.png",
            "paint-b-repair-1.png",
            "paint-a-repair-x.png",
            // An older build's names are not ours, whatever their revision.
            "a-1.png",
            "a-remove-2.png",
        ];
        for name in names {
            fs::write(directory.path().join(name), b"x").unwrap();
        }
        remove_masks_of(directory.path(), "a", Some("paint-a-repair-2.png"));
        let mut left: Vec<String> = fs::read_dir(directory.path())
            .unwrap()
            .map(|entry| entry.unwrap().file_name().into_string().unwrap())
            .collect();
        left.sort();
        assert_eq!(
            left,
            [
                "a-1.png",
                "a-remove-2.png",
                "paint-a-repair-2.png",
                "paint-a-repair-x.png",
                "paint-ab-repair-1.png",
                "paint-b-repair-1.png"
            ]
        );
    }

    #[test]
    fn a_mask_of_this_build_never_has_the_name_of_an_older_builds_mask() {
        // The older builds named a mask `<photo>-<revision>.png` (Dust & scratches) or
        // `<photo>-<step>-<revision>.png`; their revisions run on their own.
        for revision in 0..50 {
            for step in ["repair", "remove", "noise"] {
                let ours = step_mask_file_name(step, "a", revision);
                assert_ne!(ours, format!("a-{revision}.png"));
                assert_ne!(ours, format!("a-{step}-{revision}.png"));
                assert!(ours.starts_with("paint-"), "{ours}");
            }
        }
    }

    #[test]
    fn an_area_mask_has_a_solid_middle_a_soft_edge_and_nothing_far_away() {
        let (width, height) = (400_usize, 300_usize);
        // A wide strip (its edges are straight, so the blur's profile is the Gaussian's step) ...
        let strip = [stroke(
            StrokeMode::Paint,
            160.0,
            &[-100.0, 150.0, 500.0, 150.0],
        )];
        let hard = draw_mask(&strip, 400, 300);
        let soft = draw_area_mask(&strip, 400, 300);
        let sigma = feather_sigma(&strip);
        assert_eq!(sigma, 20.0);
        let column: Vec<u8> = (0..height).map(|y| at(&soft, width, 200, y)).collect();
        // Solid in the middle, clear at the photo's edge, half-way on the stroke's own edge.
        assert_eq!(column[150], 255);
        assert_eq!((column[0], column[height - 1]), (0, 0));
        assert!((i32::from(column[70]) - 128).abs() <= 6, "{}", column[70]);
        assert!((i32::from(column[229]) - 128).abs() <= 6, "{}", column[229]);
        // The value falls steadily across the edge, over 2.56 sigma between a tenth and nine
        // tenths, as a Gaussian edge does.
        assert!(column[10..130].windows(2).all(|pair| pair[0] <= pair[1]));
        let between = column[..150]
            .iter()
            .filter(|value| (26..230).contains(*value))
            .count() as f64;
        assert!(
            (between / sigma - 2.56).abs() < 0.35,
            "10-90 % edge is {between} px for sigma {sigma}"
        );
        // The same area as the hard stroke, to the rounding of the blur.
        let sum = |mask: &[u8]| mask.iter().map(|value| f64::from(*value)).sum::<f64>();
        assert!((sum(&soft) / sum(&hard) - 1.0).abs() < 0.01);
        // A dot has a solid middle and nothing beyond its edge and a few sigma.
        let dot = [stroke(StrokeMode::Paint, 160.0, &[200.0, 150.0])];
        let round = draw_area_mask(&dot, 400, 300);
        assert!(at(&round, width, 200, 150) >= 250);
        for y in 0..height {
            for x in 0..width {
                if distance(x, y, (200.0, 150.0), (200.0, 150.0)) > 80.0 + 4.0 * sigma {
                    assert_eq!(at(&round, width, x, y), 0, "{x},{y}");
                }
            }
        }
    }

    #[test]
    fn an_erased_hole_in_wide_paint_stays_clear() {
        // Paint of a 384 px brush (blur sigma 48) with a 60 px hole erased in its middle: the
        // paint's wide blur alone would fill the hole back to about 82 %.
        let width = 1200_usize;
        let strokes = [
            stroke(StrokeMode::Paint, 384.0, &[600.0, 600.0]),
            stroke(StrokeMode::Erase, 60.0, &[600.0, 600.0]),
        ];
        assert_eq!(feather_sigma(&strokes), 48.0);
        let soft = draw_area_mask(&strokes, 1200, 1200);
        // At most 5 of 255 (2 %) at the hole's centre; the paint away from it stays solid.
        assert!(
            at(&soft, width, 600, 600) <= 5,
            "{}",
            at(&soft, width, 600, 600)
        );
        // The paint away from the hole is what it is without one, to a few levels.
        let plain = draw_area_mask(&strokes[..1], 1200, 1200);
        for (x, y) in [(700, 600), (500, 600), (600, 700)] {
            let (with, without) = (at(&soft, width, x, y), at(&plain, width, x, y));
            assert!(
                i32::from(without) - i32::from(with) <= 15 && with >= 200,
                "{x},{y}: {with} vs {without}"
            );
        }
        // A hole painted over again is paint again, and an erase beside the paint costs it
        // nothing far away.
        let repainted = [
            stroke(StrokeMode::Paint, 384.0, &[600.0, 600.0]),
            stroke(StrokeMode::Erase, 60.0, &[600.0, 600.0]),
            stroke(StrokeMode::Paint, 120.0, &[600.0, 600.0]),
        ];
        let soft = draw_area_mask(&repainted, 1200, 1200);
        assert!(at(&soft, width, 600, 600) >= 250);
    }

    #[test]
    fn paint_that_reaches_the_edge_of_the_photo_stays_solid_there() {
        // A disc over the left of a 300 x 100 photo, cut by the photo's left, top and bottom.
        let disc = [stroke(StrokeMode::Paint, 200.0, &[0.0, 50.0, 100.0, 50.0])];
        let soft = draw_area_mask(&disc, 300, 100);
        for (x, y) in [(0, 0), (0, 50), (0, 99), (60, 0), (60, 99)] {
            assert_eq!(at(&soft, 300, x, y), 255, "{x},{y}");
        }
        // Its right side is an edge like any other.
        assert!(at(&soft, 300, 290, 50) == 0 && at(&soft, 300, 200, 50) > 80);
    }

    #[test]
    fn the_blur_follows_the_brush_and_is_held_to_its_bounds() {
        let sized = |size: f64| [stroke(StrokeMode::Paint, size, &[10.0, 10.0])];
        assert_eq!(feather_sigma(&sized(4.0)), 1.0);
        assert_eq!(feather_sigma(&sized(80.0)), 10.0);
        assert_eq!(feather_sigma(&sized(1024.0)), 48.0);
        assert_eq!(feather_sigma(&[]), 1.0);
        // The usual brush is the median, not the one stroke that is wider.
        let mixed = [
            stroke(StrokeMode::Paint, 40.0, &[1.0, 1.0]),
            stroke(StrokeMode::Paint, 40.0, &[2.0, 2.0]),
            stroke(StrokeMode::Paint, 800.0, &[3.0, 3.0]),
            stroke(StrokeMode::Erase, 8.0, &[4.0, 4.0]),
        ];
        assert_eq!(feather_sigma(&mixed), 5.0);
    }

    #[test]
    fn the_box_blurs_make_the_variance_of_a_gaussian() {
        for sigma in [1.0_f64, 2.5, 5.0, 12.0, 48.0] {
            let variance: f64 = box_radii(sigma, 3)
                .iter()
                .map(|radius| {
                    let size = (2 * radius + 1) as f64;
                    (size * size - 1.0) / 12.0
                })
                .sum();
            // Two odd widths cannot hit a very small sigma exactly.
            let tolerance = if sigma < 2.0 { 0.2 } else { 0.12 };
            assert!(
                (variance.sqrt() / sigma - 1.0).abs() < tolerance,
                "sigma {sigma}: {}",
                variance.sqrt()
            );
        }
    }

    #[test]
    fn an_area_that_paints_nothing_writes_no_mask() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("masks").join("paint-m-noise-1.png");
        let off = [stroke(StrokeMode::Paint, 20.0, &[-500.0, -500.0])];
        assert!(!write_area_mask(&path, &off, 50, 50).unwrap());
        assert!(!path.exists());
        let erased = [
            stroke(StrokeMode::Paint, 20.0, &[25.0, 25.0]),
            stroke(StrokeMode::Erase, 60.0, &[25.0, 25.0]),
        ];
        assert!(!write_area_mask(&path, &erased, 50, 50).unwrap());
        let on = [stroke(StrokeMode::Paint, 20.0, &[25.0, 25.0])];
        assert!(write_area_mask(&path, &on, 50, 50).unwrap());
        let bytes = fs::read(&path).unwrap();
        assert_eq!(u32::from_be_bytes(bytes[16..20].try_into().unwrap()), 50);
        assert!(!path.with_extension("png.part").exists());
    }

    #[test]
    fn inverted_area_mask_keeps_brush_feathering_and_fine_strokes() {
        let (w, h) = (800_u32, 600_u32);
        let cover_pts = vec![0.0, 300.0, 800.0, 300.0];
        let cover_paint = stroke(StrokeMode::Paint, 600.0, &cover_pts);
        let cover_erase = stroke(StrokeMode::Erase, 600.0, &cover_pts);
        let fine_paint = stroke(StrokeMode::Paint, 20.0, &[300.0, 300.0, 500.0, 300.0]);
        let fine_erase = stroke(StrokeMode::Erase, 20.0, &[300.0, 300.0, 500.0, 300.0]);

        // 1x invert: [cover(paint), erase(20)] should feather with the 20 px brush (sigma 2.5),
        // not the 600 px cover stroke (sigma 48): center is 0 and 40 px away stays solid 255.
        let once = draw_area_mask(&[cover_paint.clone(), fine_erase], w, h);
        assert_eq!(at(&once, w as usize, 400, 300), 0);
        assert_eq!(at(&once, w as usize, 400, 260), 255);

        // Legacy 2x invert [cover(paint), cover(erase), paint(20)] must keep the fine stroke solid
        // (255), not erase 97.6% of it down to ~6/255.
        let twice = draw_area_mask(&[cover_paint, cover_erase, fine_paint.clone()], w, h);
        let orig = draw_area_mask(&[fine_paint], w, h);
        assert_eq!(at(&twice, w as usize, 400, 300), 255);
        assert_eq!(at(&twice, w as usize, 400, 260), 0);
        assert_eq!(twice, orig);
    }

    #[test]
    fn the_masks_of_every_step_of_a_photo_are_removed_with_it() {
        let directory = tempfile::tempdir().unwrap();
        for name in [
            "paint-a-repair-1.png",
            "paint-a-remove-2.png",
            "paint-a-noise-3.png",
            "paint-a-sdr_to_hdr-3.png.part",
            "paint-a-repair-2.png",
            "paint-ab-repair-1.png",
            "paint-ab-noise-1.png",
            "paint-a-x.png",
            "paint-a-Noise-1.png",
        ] {
            fs::write(directory.path().join(name), b"x").unwrap();
        }
        remove_masks_of(directory.path(), "a", Some("paint-a-repair-2.png"));
        let mut left: Vec<String> = fs::read_dir(directory.path())
            .unwrap()
            .map(|entry| entry.unwrap().file_name().into_string().unwrap())
            .collect();
        left.sort();
        assert_eq!(
            left,
            [
                "paint-a-Noise-1.png",
                "paint-a-repair-2.png",
                "paint-a-x.png",
                "paint-ab-noise-1.png",
                "paint-ab-repair-1.png"
            ]
        );
    }

    #[test]
    fn the_steps_that_keep_paint_are_the_ones_that_take_a_mask() {
        for step in [
            "repair", "remove", "noise", "blur", "jpeg", "colour", "dehalo", "text", "sharpen",
            "grain", "edit",
        ] {
            assert!(keeps_paint(step), "{step}");
        }
        for step in ["upscale", "dereflect", "deinterlace", "unknown"] {
            assert!(!keeps_paint(step), "{step}");
        }
    }

    #[test]
    fn exclude_strokes_are_accepted_only_for_text_and_counted_there() {
        let strokes = [
            stroke(StrokeMode::Paint, 10.0, &[1.0, 2.0]),
            stroke(StrokeMode::Exclude, 10.0, &[3.0, 4.0]),
            stroke(StrokeMode::Erase, 10.0, &[5.0, 6.0]),
        ];
        assert!(validate_strokes_for_step("text", &strokes).is_ok());
        assert_eq!(count_marks_for_step("text", &strokes), 2);
        for other in ["repair", "remove", "noise", "sharpen"] {
            let error = validate_strokes_for_step(other, &strokes).unwrap_err();
            assert!(error.contains("Text"), "{other}: {error}");
        }
    }

    #[test]
    fn the_text_edit_mask_has_ground_128_paint_255_exclude_0_and_soft_edges() {
        let width = 400_usize;
        let strokes = [
            stroke(StrokeMode::Paint, 120.0, &[100.0, 150.0]),
            stroke(StrokeMode::Exclude, 120.0, &[300.0, 150.0]),
        ];
        let mask = draw_text_edit_mask(&strokes, 400, 300);
        // Untouched ground stays at 128.
        assert_eq!(at(&mask, width, 200, 20), 128);
        assert_eq!(at(&mask, width, 0, 0), 128);
        // Paint middle is 255, exclude middle is 0.
        assert!(at(&mask, width, 100, 150) >= 250);
        assert!(at(&mask, width, 300, 150) <= 5);
        // Soft edge transitions between 128 and 255 / 0.
        assert!((140..250).contains(&at(&mask, width, 160, 150)));
        assert!((6..115).contains(&at(&mask, width, 240, 150)));

        // Stroke order wins, and erase returns a hole to 128 cleanly.
        let ordered = [
            stroke(StrokeMode::Paint, 160.0, &[0.0, 150.0, 220.0, 150.0]),
            stroke(StrokeMode::Exclude, 100.0, &[220.0, 150.0]),
            stroke(StrokeMode::Erase, 40.0, &[110.0, 150.0]),
        ];
        let mask = draw_text_edit_mask(&ordered, 400, 300);
        // Erased centre returns close to 128; exclude stays near 0; outer paint near 255.
        assert!((120..=136).contains(&at(&mask, width, 110, 150)));
        assert!(at(&mask, width, 225, 150) <= 5);
        assert!(at(&mask, width, 20, 150) >= 245);

        // A narrow Exclude stroke inside wide Paint stays near 0.
        let narrow_exclude = [
            stroke(StrokeMode::Paint, 300.0, &[200.0, 150.0]),
            stroke(StrokeMode::Exclude, 60.0, &[200.0, 150.0]),
        ];
        let mask = draw_text_edit_mask(&narrow_exclude, 400, 300);
        assert!(at(&mask, width, 200, 150) <= 5);

        // A mask with nothing painted (off photo or fully erased) writes no file.
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("masks").join("paint-m-text-1.png");
        let off = [stroke(StrokeMode::Exclude, 20.0, &[-500.0, -500.0])];
        assert!(!write_text_edit_mask(&path, &off, 50, 50).unwrap());
        assert!(!path.exists());
        let erased = [
            stroke(StrokeMode::Exclude, 20.0, &[25.0, 25.0]),
            stroke(StrokeMode::Erase, 60.0, &[25.0, 25.0]),
        ];
        assert!(!write_text_edit_mask(&path, &erased, 50, 50).unwrap());
        assert!(write_text_edit_mask(&path, &strokes, 400, 300).unwrap());
        assert!(path.is_file());
    }
}

//! Pure-Rust <= 96 px JPEG thumbnail generator for media list rows (lane TH).
//!
//! Decodes PNG (via `flate2`) and baseline JPEG without adding any Cargo crates,
//! downscales with an exact area-average box filter to fit within `THUMBNAIL_MAX_DIMENSION`,
//! and encodes a compact baseline JFIF JPEG.

use std::io::Read;

use flate2::read::ZlibDecoder;

use crate::error::{AppError, AppResult};

pub(crate) const THUMBNAIL_MAX_DIMENSION: u32 = 96;
const JPEG_QUALITY: u8 = 82;
const MAX_SOURCE_DIMENSION: u32 = 16_384;
const MAX_SOURCE_PIXELS: usize = 64_000_000;
const PNG_SIGNATURE: &[u8; 8] = b"\x89PNG\r\n\x1a\n";

struct RgbImage {
    width: u32,
    height: u32,
    pixels: Vec<u8>,
}

/// Reads the `(width, height)` from a JPEG's SOF header without decoding pixels.
#[cfg(test)]
pub(crate) fn jpeg_dimensions(bytes: &[u8]) -> Option<(u32, u32)> {
    if bytes.len() < 4 || bytes[0] != 0xFF || bytes[1] != 0xD8 {
        return None;
    }
    let mut i = 2usize;
    while i + 1 < bytes.len() {
        while i < bytes.len() && bytes[i] != 0xFF {
            i += 1;
        }
        while i < bytes.len() && bytes[i] == 0xFF {
            i += 1;
        }
        if i >= bytes.len() {
            return None;
        }
        let marker = bytes[i];
        i += 1;
        if marker == 0xD9 || marker == 0xDA {
            return None;
        }
        if marker == 0x01 || (0xD0..=0xD7).contains(&marker) {
            continue;
        }
        if i + 2 > bytes.len() {
            return None;
        }
        let seg_len = u16::from_be_bytes([bytes[i], bytes[i + 1]]) as usize;
        if seg_len < 2 || i + seg_len > bytes.len() {
            return None;
        }
        let is_sof = matches!(
            marker,
            0xC0..=0xC3 | 0xC5..=0xC7 | 0xC9..=0xCB | 0xCD..=0xCF
        );
        if is_sof {
            if seg_len < 7 {
                return None;
            }
            let height = u32::from(u16::from_be_bytes([bytes[i + 3], bytes[i + 4]]));
            let width = u32::from(u16::from_be_bytes([bytes[i + 5], bytes[i + 6]]));
            return (width > 0 && height > 0).then_some((width, height));
        }
        i += seg_len;
    }
    None
}

/// Decodes a PNG or baseline JPEG, resizes it so neither edge exceeds `max_dim`,
/// and returns a valid baseline JPEG.
pub(crate) fn make_thumbnail_jpeg(bytes: &[u8], max_dim: u32) -> AppResult<Vec<u8>> {
    if bytes.is_empty() || max_dim == 0 {
        return Err(AppError::Validation(
            "invalid thumbnail source image".into(),
        ));
    }
    let decoded = if bytes.starts_with(PNG_SIGNATURE) {
        decode_png(bytes)?
    } else if bytes.starts_with(&[0xFF, 0xD8]) {
        decode_jpeg(bytes)?
    } else {
        return Err(AppError::Validation(
            "unsupported thumbnail source image format".into(),
        ));
    };
    let resized = resize_to_fit(&decoded, max_dim);
    Ok(encode_jpeg(&resized, JPEG_QUALITY))
}

fn validate_dimensions(width: u32, height: u32) -> AppResult<usize> {
    if width == 0 || height == 0 || width > MAX_SOURCE_DIMENSION || height > MAX_SOURCE_DIMENSION {
        return Err(AppError::Validation("invalid image dimensions".into()));
    }
    let pixels = (width as usize)
        .checked_mul(height as usize)
        .ok_or_else(|| AppError::Validation("image dimensions overflow".into()))?;
    if pixels > MAX_SOURCE_PIXELS {
        return Err(AppError::Validation(
            "image exceeds thumbnail pixel limit".into(),
        ));
    }
    Ok(pixels)
}

fn target_dimensions(width: u32, height: u32, max_dim: u32) -> (u32, u32) {
    if width <= max_dim && height <= max_dim {
        return (width, height);
    }
    if width >= height {
        let th = ((u64::from(height) * u64::from(max_dim) + u64::from(width) / 2)
            / u64::from(width))
        .max(1) as u32;
        (max_dim, th.min(max_dim))
    } else {
        let tw = ((u64::from(width) * u64::from(max_dim) + u64::from(height) / 2)
            / u64::from(height))
        .max(1) as u32;
        (tw.min(max_dim), max_dim)
    }
}

/// Area-averaging box filter downsampler for crisp thumbnails at arbitrary aspect ratios.
fn resize_to_fit(src: &RgbImage, max_dim: u32) -> RgbImage {
    let (tw, th) = target_dimensions(src.width, src.height, max_dim);
    if tw == src.width && th == src.height {
        return RgbImage {
            width: src.width,
            height: src.height,
            pixels: src.pixels.clone(),
        };
    }
    let sw = src.width as usize;
    let sh = src.height as usize;
    let dw = tw as usize;
    let dh = th as usize;
    let scale_x = sw as f64 / dw as f64;
    let scale_y = sh as f64 / dh as f64;
    let mut out = vec![0u8; dw * dh * 3];

    for dy in 0..dh {
        let sy0 = dy as f64 * scale_y;
        let sy1 = ((dy + 1) as f64 * scale_y).min(sh as f64);
        let y_start = sy0.floor() as usize;
        let y_end = (sy1.ceil() as usize).min(sh);

        for dx in 0..dw {
            let sx0 = dx as f64 * scale_x;
            let sx1 = ((dx + 1) as f64 * scale_x).min(sw as f64);
            let x_start = sx0.floor() as usize;
            let x_end = (sx1.ceil() as usize).min(sw);

            let mut acc = [0.0f64; 3];
            let mut weight_sum = 0.0f64;

            for sy in y_start..y_end {
                let wy = (sy1.min((sy + 1) as f64) - sy0.max(sy as f64)).max(0.0);
                if wy == 0.0 {
                    continue;
                }
                let row_off = sy * sw * 3;
                for sx in x_start..x_end {
                    let wx = (sx1.min((sx + 1) as f64) - sx0.max(sx as f64)).max(0.0);
                    let w = wx * wy;
                    if w == 0.0 {
                        continue;
                    }
                    let idx = row_off + sx * 3;
                    acc[0] += f64::from(src.pixels[idx]) * w;
                    acc[1] += f64::from(src.pixels[idx + 1]) * w;
                    acc[2] += f64::from(src.pixels[idx + 2]) * w;
                    weight_sum += w;
                }
            }

            let dst_idx = (dy * dw + dx) * 3;
            if weight_sum > 0.0 {
                out[dst_idx] = (acc[0] / weight_sum).round().clamp(0.0, 255.0) as u8;
                out[dst_idx + 1] = (acc[1] / weight_sum).round().clamp(0.0, 255.0) as u8;
                out[dst_idx + 2] = (acc[2] / weight_sum).round().clamp(0.0, 255.0) as u8;
            }
        }
    }

    RgbImage {
        width: tw,
        height: th,
        pixels: out,
    }
}

// ---------------------------------------------------------------------------
// PNG decoder (non-interlaced 8/16-bit Grey, RGB, Indexed, Grey+Alpha, RGBA)
// ---------------------------------------------------------------------------

fn decode_png(bytes: &[u8]) -> AppResult<RgbImage> {
    if bytes.len() < 8 || &bytes[..8] != PNG_SIGNATURE {
        return Err(AppError::Validation("invalid PNG signature".into()));
    }
    let mut pos = 8usize;
    let mut ihdr: Option<(u32, u32, u8, u8)> = None;
    let mut palette: Vec<[u8; 3]> = Vec::new();
    let mut idat = Vec::new();
    let mut saw_iend = false;

    while pos + 12 <= bytes.len() {
        let len = u32::from_be_bytes([bytes[pos], bytes[pos + 1], bytes[pos + 2], bytes[pos + 3]])
            as usize;
        let kind = &bytes[pos + 4..pos + 8];
        let data_start = pos + 8;
        let Some(data_end) = data_start.checked_add(len) else {
            return Err(AppError::Validation("corrupt PNG chunk length".into()));
        };
        let Some(next_pos) = data_end.checked_add(4) else {
            return Err(AppError::Validation("corrupt PNG chunk bounds".into()));
        };
        if next_pos > bytes.len() {
            return Err(AppError::Validation("truncated PNG chunk".into()));
        }
        let data = &bytes[data_start..data_end];
        match kind {
            b"IHDR" => {
                if data.len() != 13 {
                    return Err(AppError::Validation("invalid PNG IHDR length".into()));
                }
                let width = u32::from_be_bytes([data[0], data[1], data[2], data[3]]);
                let height = u32::from_be_bytes([data[4], data[5], data[6], data[7]]);
                let bit_depth = data[8];
                let color_type = data[9];
                let compression = data[10];
                let filter = data[11];
                let interlace = data[12];
                if compression != 0 || filter != 0 || interlace != 0 {
                    return Err(AppError::Validation("unsupported PNG encoding".into()));
                }
                let _ = validate_dimensions(width, height)?;
                ihdr = Some((width, height, bit_depth, color_type));
            }
            b"PLTE" => {
                if data.len() % 3 != 0 {
                    return Err(AppError::Validation("invalid PNG palette".into()));
                }
                palette = data.chunks_exact(3).map(|c| [c[0], c[1], c[2]]).collect();
            }
            b"IDAT" => {
                idat.extend_from_slice(data);
            }
            b"IEND" => {
                saw_iend = true;
                break;
            }
            _ => {}
        }
        pos = next_pos;
    }

    let (width, height, bit_depth, color_type) =
        ihdr.ok_or_else(|| AppError::Validation("missing PNG IHDR".into()))?;
    if !saw_iend || idat.is_empty() {
        return Err(AppError::Validation("incomplete PNG stream".into()));
    }
    let channels: usize = match (color_type, bit_depth) {
        (0, 8 | 16) => 1,
        (2, 8 | 16) => 3,
        (3, 8) => 1,
        (4, 8 | 16) => 2,
        (6, 8 | 16) => 4,
        _ => {
            return Err(AppError::Validation(format!(
                "unsupported PNG format (color={color_type}, depth={bit_depth})"
            )))
        }
    };
    let bytes_per_sample = usize::from(bit_depth / 8);
    let bpp = channels * bytes_per_sample;
    let row_bytes = (width as usize)
        .checked_mul(bpp)
        .ok_or_else(|| AppError::Validation("PNG row size overflow".into()))?;
    let expected = (height as usize)
        .checked_mul(row_bytes + 1)
        .ok_or_else(|| AppError::Validation("PNG buffer size overflow".into()))?;

    let mut inflated = Vec::with_capacity(expected.min(16 * 1024 * 1024));
    let mut decoder = ZlibDecoder::new(idat.as_slice()).take(expected as u64 + 1);
    decoder
        .read_to_end(&mut inflated)
        .map_err(|error| AppError::Validation(format!("corrupt PNG zlib data: {error}")))?;
    if inflated.len() != expected {
        return Err(AppError::Validation("truncated PNG scanline data".into()));
    }

    let mut prev_row = vec![0u8; row_bytes];
    let mut curr_row = vec![0u8; row_bytes];
    let mut rgb = Vec::with_capacity((width as usize) * (height as usize) * 3);

    for y in 0..(height as usize) {
        let src_start = y * (row_bytes + 1);
        let filter_type = inflated[src_start];
        let raw_row = &inflated[src_start + 1..src_start + 1 + row_bytes];

        for i in 0..row_bytes {
            let x = raw_row[i];
            let a = if i >= bpp { curr_row[i - bpp] } else { 0 };
            let b = prev_row[i];
            let c = if i >= bpp { prev_row[i - bpp] } else { 0 };
            curr_row[i] = match filter_type {
                0 => x,
                1 => x.wrapping_add(a),
                2 => x.wrapping_add(b),
                3 => x.wrapping_add(((u16::from(a) + u16::from(b)) / 2) as u8),
                4 => x.wrapping_add(paeth_predictor(a, b, c)),
                _ => return Err(AppError::Validation("invalid PNG filter type".into())),
            };
        }

        let blend = |fg: u8, alpha: u8| -> u8 {
            let a = u16::from(alpha);
            ((u16::from(fg) * a + 255 * (255 - a) + 127) / 255) as u8
        };

        for x in 0..(width as usize) {
            let off = x * bpp;
            match (color_type, bit_depth) {
                (0, 8) => {
                    let g = curr_row[off];
                    rgb.extend_from_slice(&[g, g, g]);
                }
                (0, 16) => {
                    let g = curr_row[off];
                    rgb.extend_from_slice(&[g, g, g]);
                }
                (2, 8) => {
                    rgb.extend_from_slice(&[curr_row[off], curr_row[off + 1], curr_row[off + 2]]);
                }
                (2, 16) => {
                    rgb.extend_from_slice(&[curr_row[off], curr_row[off + 2], curr_row[off + 4]]);
                }
                (3, 8) => {
                    let entry = palette.get(usize::from(curr_row[off])).ok_or_else(|| {
                        AppError::Validation("PNG palette index out of range".into())
                    })?;
                    rgb.extend_from_slice(entry);
                }
                (4, 8) => {
                    let g = blend(curr_row[off], curr_row[off + 1]);
                    rgb.extend_from_slice(&[g, g, g]);
                }
                (4, 16) => {
                    let g = blend(curr_row[off], curr_row[off + 2]);
                    rgb.extend_from_slice(&[g, g, g]);
                }
                (6, 8) => {
                    let a = curr_row[off + 3];
                    rgb.extend_from_slice(&[
                        blend(curr_row[off], a),
                        blend(curr_row[off + 1], a),
                        blend(curr_row[off + 2], a),
                    ]);
                }
                (6, 16) => {
                    let a = curr_row[off + 6];
                    rgb.extend_from_slice(&[
                        blend(curr_row[off], a),
                        blend(curr_row[off + 2], a),
                        blend(curr_row[off + 4], a),
                    ]);
                }
                _ => unreachable!(),
            }
        }
        std::mem::swap(&mut prev_row, &mut curr_row);
    }

    Ok(RgbImage {
        width,
        height,
        pixels: rgb,
    })
}

fn paeth_predictor(a: u8, b: u8, c: u8) -> u8 {
    let a = i32::from(a);
    let b = i32::from(b);
    let c = i32::from(c);
    let p = a + b - c;
    let pa = (p - a).abs();
    let pb = (p - b).abs();
    let pc = (p - c).abs();
    if pa <= pb && pa <= pc {
        a as u8
    } else if pb <= pc {
        b as u8
    } else {
        c as u8
    }
}

// ---------------------------------------------------------------------------
// Shared DCT / Zigzag / Annex K tables for JPEG encode and decode
// ---------------------------------------------------------------------------

const ZIGZAG: [usize; 64] = [
    0, 1, 8, 16, 9, 2, 3, 10, 17, 24, 32, 25, 18, 11, 4, 5, 12, 19, 26, 33, 40, 48, 41, 34, 27, 20,
    13, 6, 7, 14, 21, 28, 35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51, 58, 59,
    52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63,
];

fn dct_basis() -> [[f32; 8]; 8] {
    let mut table = [[0.0f32; 8]; 8];
    let c0 = std::f32::consts::FRAC_1_SQRT_2;
    for (u, row) in table.iter_mut().enumerate() {
        let cu = if u == 0 { c0 } else { 1.0 };
        for (x, slot) in row.iter_mut().enumerate() {
            let angle = ((2 * x + 1) as f32) * (u as f32) * std::f32::consts::PI / 16.0;
            *slot = 0.5 * cu * angle.cos();
        }
    }
    table
}

fn idct_8x8(coeffs: &[f32; 64], basis: &[[f32; 8]; 8]) -> [u8; 64] {
    let mut tmp = [0.0f32; 64];
    for row in 0..8 {
        let off = row * 8;
        for x in 0..8 {
            let mut sum = 0.0f32;
            for u in 0..8 {
                sum += basis[u][x] * coeffs[off + u];
            }
            tmp[off + x] = sum;
        }
    }
    let mut out = [0u8; 64];
    for x in 0..8 {
        for y in 0..8 {
            let mut sum = 0.0f32;
            for v in 0..8 {
                sum += basis[v][y] * tmp[v * 8 + x];
            }
            out[y * 8 + x] = (sum + 128.0).round().clamp(0.0, 255.0) as u8;
        }
    }
    out
}

fn fdct_8x8(block: &[f32; 64], basis: &[[f32; 8]; 8]) -> [f32; 64] {
    let mut tmp = [0.0f32; 64];
    for y in 0..8 {
        let off = y * 8;
        for u in 0..8 {
            let mut sum = 0.0f32;
            for x in 0..8 {
                sum += basis[u][x] * block[off + x];
            }
            tmp[off + u] = sum;
        }
    }
    let mut out = [0.0f32; 64];
    for u in 0..8 {
        for v in 0..8 {
            let mut sum = 0.0f32;
            for y in 0..8 {
                sum += basis[v][y] * tmp[y * 8 + u];
            }
            out[v * 8 + u] = sum;
        }
    }
    out
}

// ---------------------------------------------------------------------------
// Baseline JPEG decoder (SOF0/SOF1, 1 or 3 components, 4:4:4 / 4:2:2 / 4:2:0)
// ---------------------------------------------------------------------------

#[derive(Clone, Default)]
struct HuffDecodeTable {
    min_code: [i32; 17],
    max_code: [i32; 17],
    val_ptr: [usize; 17],
    symbols: Vec<u8>,
}

impl HuffDecodeTable {
    fn from_counts_and_vals(counts: &[u8; 16], vals: &[u8]) -> AppResult<Self> {
        let total: usize = counts.iter().map(|&c| usize::from(c)).sum();
        if total != vals.len() {
            return Err(AppError::Validation("corrupt JPEG Huffman table".into()));
        }
        let mut min_code = [0i32; 17];
        let mut max_code = [-1i32; 17];
        let mut val_ptr = [0usize; 17];
        let mut code: u32 = 0;
        let mut idx = 0usize;
        for len in 1..=16usize {
            let count = usize::from(counts[len - 1]);
            if count > 0 {
                val_ptr[len] = idx;
                min_code[len] = code as i32;
                for _ in 0..count {
                    if code >= (1u32 << len) {
                        return Err(AppError::Validation("invalid JPEG Huffman code".into()));
                    }
                    code += 1;
                    idx += 1;
                }
                max_code[len] = (code - 1) as i32;
            }
            code <<= 1;
        }
        Ok(Self {
            min_code,
            max_code,
            val_ptr,
            symbols: vals.to_vec(),
        })
    }
}

struct JpegBitReader<'a> {
    data: &'a [u8],
    pos: usize,
    bit_buf: u32,
    bit_count: u8,
}

impl<'a> JpegBitReader<'a> {
    fn new(data: &'a [u8], pos: usize) -> Self {
        Self {
            data,
            pos,
            bit_buf: 0,
            bit_count: 0,
        }
    }

    fn next_byte(&mut self) -> AppResult<u8> {
        if self.pos >= self.data.len() {
            return Err(AppError::Validation("truncated JPEG entropy stream".into()));
        }
        let b = self.data[self.pos];
        self.pos += 1;
        if b == 0xFF {
            if self.pos >= self.data.len() {
                return Err(AppError::Validation("truncated JPEG marker escape".into()));
            }
            let next = self.data[self.pos];
            if next == 0x00 {
                self.pos += 1;
                return Ok(0xFF);
            }
            // Unexpected marker inside entropy stream (such as EOI); rewind so callers see EOF.
            self.pos -= 1;
            return Err(AppError::Validation(
                "unexpected JPEG marker in scan".into(),
            ));
        }
        Ok(b)
    }

    fn read_bit(&mut self) -> AppResult<u32> {
        if self.bit_count == 0 {
            let b = self.next_byte()?;
            self.bit_buf = u32::from(b);
            self.bit_count = 8;
        }
        self.bit_count -= 1;
        Ok((self.bit_buf >> self.bit_count) & 1)
    }

    fn read_bits(&mut self, n: u8) -> AppResult<u32> {
        let mut val = 0u32;
        for _ in 0..n {
            val = (val << 1) | self.read_bit()?;
        }
        Ok(val)
    }

    fn decode_symbol(&mut self, table: &HuffDecodeTable) -> AppResult<u8> {
        let mut code = 0i32;
        for len in 1..=16usize {
            code = (code << 1) | (self.read_bit()? as i32);
            if code <= table.max_code[len] {
                let offset = (code - table.min_code[len]) as usize;
                let sym_idx = table.val_ptr[len] + offset;
                return table
                    .symbols
                    .get(sym_idx)
                    .copied()
                    .ok_or_else(|| AppError::Validation("corrupt JPEG Huffman symbol".into()));
            }
        }
        Err(AppError::Validation("invalid JPEG Huffman code".into()))
    }

    fn consume_restart_marker(&mut self) -> AppResult<()> {
        self.bit_buf = 0;
        self.bit_count = 0;
        while self.pos < self.data.len() && self.data[self.pos] == 0xFF {
            self.pos += 1;
        }
        if self.pos < self.data.len() && (0xD0..=0xD7).contains(&self.data[self.pos]) {
            self.pos += 1;
            return Ok(());
        }
        Err(AppError::Validation("missing JPEG restart marker".into()))
    }
}

fn extend_signed(bits: u32, len: u8) -> i32 {
    if len == 0 {
        return 0;
    }
    let half = 1u32 << (len - 1);
    if bits < half {
        (bits as i32) - ((1i32 << len) - 1)
    } else {
        bits as i32
    }
}

#[derive(Clone, Copy)]
struct JpegComponent {
    id: u8,
    h_samp: u8,
    v_samp: u8,
    qt_id: u8,
    dc_id: u8,
    ac_id: u8,
}

fn decode_jpeg(bytes: &[u8]) -> AppResult<RgbImage> {
    if bytes.len() < 4 || bytes[0] != 0xFF || bytes[1] != 0xD8 {
        return Err(AppError::Validation("invalid JPEG SOI".into()));
    }
    let mut qtables: [Option<[u16; 64]>; 4] = [None; 4];
    let mut dc_tables: [Option<HuffDecodeTable>; 4] = Default::default();
    let mut ac_tables: [Option<HuffDecodeTable>; 4] = Default::default();
    let mut restart_interval: u16 = 0;
    let mut frame: Option<(u32, u32, Vec<JpegComponent>)> = None;

    let mut pos = 2usize;
    let scan_start: usize;
    let scan_order: Vec<usize>;

    loop {
        while pos < bytes.len() && bytes[pos] != 0xFF {
            pos += 1;
        }
        while pos < bytes.len() && bytes[pos] == 0xFF {
            pos += 1;
        }
        if pos >= bytes.len() {
            return Err(AppError::Validation("truncated JPEG header".into()));
        }
        let marker = bytes[pos];
        pos += 1;
        if marker == 0xD9 {
            return Err(AppError::Validation("JPEG ended before scan data".into()));
        }
        if marker == 0x01 || (0xD0..=0xD7).contains(&marker) {
            continue;
        }
        if pos + 2 > bytes.len() {
            return Err(AppError::Validation("truncated JPEG segment length".into()));
        }
        let seg_len = u16::from_be_bytes([bytes[pos], bytes[pos + 1]]) as usize;
        if seg_len < 2 || pos + seg_len > bytes.len() {
            return Err(AppError::Validation("invalid JPEG segment bounds".into()));
        }
        let seg = &bytes[pos + 2..pos + seg_len];
        pos += seg_len;

        match marker {
            0xDB => {
                // DQT
                let mut i = 0;
                while i < seg.len() {
                    let info = seg[i];
                    i += 1;
                    let prec = info >> 4;
                    let id = (info & 0x0F) as usize;
                    if id >= 4 {
                        return Err(AppError::Validation("invalid JPEG DQT id".into()));
                    }
                    let mut table = [0u16; 64];
                    if prec == 0 {
                        if i + 64 > seg.len() {
                            return Err(AppError::Validation("truncated JPEG DQT".into()));
                        }
                        for (dst, &val) in table.iter_mut().zip(&seg[i..i + 64]) {
                            *dst = u16::from(val);
                        }
                        i += 64;
                    } else if prec == 1 {
                        if i + 128 > seg.len() {
                            return Err(AppError::Validation("truncated JPEG 16-bit DQT".into()));
                        }
                        for (k, slot) in table.iter_mut().enumerate() {
                            *slot = u16::from_be_bytes([seg[i + k * 2], seg[i + k * 2 + 1]]);
                        }
                        i += 128;
                    } else {
                        return Err(AppError::Validation("invalid JPEG DQT precision".into()));
                    }
                    qtables[id] = Some(table);
                }
            }
            0xC4 => {
                // DHT
                let mut i = 0;
                while i < seg.len() {
                    if i + 17 > seg.len() {
                        return Err(AppError::Validation("truncated JPEG DHT".into()));
                    }
                    let info = seg[i];
                    let class = info >> 4;
                    let id = (info & 0x0F) as usize;
                    if class > 1 || id >= 4 {
                        return Err(AppError::Validation("invalid JPEG DHT header".into()));
                    }
                    let mut counts = [0u8; 16];
                    counts.copy_from_slice(&seg[i + 1..i + 17]);
                    let total: usize = counts.iter().map(|&c| usize::from(c)).sum();
                    if i + 17 + total > seg.len() {
                        return Err(AppError::Validation("truncated JPEG DHT symbols".into()));
                    }
                    let table = HuffDecodeTable::from_counts_and_vals(
                        &counts,
                        &seg[i + 17..i + 17 + total],
                    )?;
                    if class == 0 {
                        dc_tables[id] = Some(table);
                    } else {
                        ac_tables[id] = Some(table);
                    }
                    i += 17 + total;
                }
            }
            0xDD => {
                // DRI
                if seg.len() != 2 {
                    return Err(AppError::Validation("invalid JPEG DRI".into()));
                }
                restart_interval = u16::from_be_bytes([seg[0], seg[1]]);
            }
            0xC0 | 0xC1 => {
                // SOF0 (baseline) / SOF1 (extended sequential)
                if seg.len() < 6 {
                    return Err(AppError::Validation("truncated JPEG SOF".into()));
                }
                let precision = seg[0];
                if precision != 8 {
                    return Err(AppError::Validation("unsupported JPEG precision".into()));
                }
                let height = u32::from(u16::from_be_bytes([seg[1], seg[2]]));
                let width = u32::from(u16::from_be_bytes([seg[3], seg[4]]));
                let _ = validate_dimensions(width, height)?;
                let ncomp = usize::from(seg[5]);
                if (ncomp != 1 && ncomp != 3) || seg.len() != 6 + ncomp * 3 {
                    return Err(AppError::Validation(
                        "unsupported JPEG component count".into(),
                    ));
                }
                let mut comps = Vec::with_capacity(ncomp);
                for k in 0..ncomp {
                    let base = 6 + k * 3;
                    let id = seg[base];
                    let samp = seg[base + 1];
                    let h_samp = samp >> 4;
                    let v_samp = samp & 0x0F;
                    let qt_id = seg[base + 2];
                    if h_samp == 0 || h_samp > 2 || v_samp == 0 || v_samp > 2 || qt_id >= 4 {
                        return Err(AppError::Validation(
                            "unsupported JPEG sampling factors".into(),
                        ));
                    }
                    comps.push(JpegComponent {
                        id,
                        h_samp,
                        v_samp,
                        qt_id,
                        dc_id: 0,
                        ac_id: 0,
                    });
                }
                frame = Some((width, height, comps));
            }
            0xC2 => {
                return Err(AppError::Validation(
                    "progressive JPEG is not supported for host thumbnails".into(),
                ));
            }
            0xDA => {
                // SOS
                let (_, _, comps) = frame
                    .as_mut()
                    .ok_or_else(|| AppError::Validation("JPEG SOS before SOF".into()))?;
                if seg.is_empty() {
                    return Err(AppError::Validation("truncated JPEG SOS".into()));
                }
                let ns = usize::from(seg[0]);
                if ns != comps.len() || seg.len() != 1 + ns * 2 + 3 {
                    return Err(AppError::Validation("unsupported JPEG scan layout".into()));
                }
                let mut order = Vec::with_capacity(ns);
                for k in 0..ns {
                    let cid = seg[1 + k * 2];
                    let td_ta = seg[2 + k * 2];
                    let dc_id = td_ta >> 4;
                    let ac_id = td_ta & 0x0F;
                    if dc_id >= 4 || ac_id >= 4 {
                        return Err(AppError::Validation("invalid JPEG SOS table id".into()));
                    }
                    let comp_idx = comps.iter().position(|c| c.id == cid).ok_or_else(|| {
                        AppError::Validation("unknown JPEG scan component".into())
                    })?;
                    comps[comp_idx].dc_id = dc_id;
                    comps[comp_idx].ac_id = ac_id;
                    order.push(comp_idx);
                }
                scan_order = order;
                scan_start = pos;
                break;
            }
            _ => {}
        }
    }

    let (width, height, comps) =
        frame.ok_or_else(|| AppError::Validation("missing JPEG SOF".into()))?;
    let max_h = comps
        .iter()
        .map(|c| usize::from(c.h_samp))
        .max()
        .unwrap_or(1);
    let max_v = comps
        .iter()
        .map(|c| usize::from(c.v_samp))
        .max()
        .unwrap_or(1);
    let mcu_w = max_h * 8;
    let mcu_h = max_v * 8;
    let mcus_x = (width as usize).div_ceil(mcu_w);
    let mcus_y = (height as usize).div_ceil(mcu_h);

    // Allocate one plane per component at its native sampled resolution.
    let mut planes: Vec<(usize, usize, Vec<u8>)> = comps
        .iter()
        .map(|c| {
            let pw = mcus_x * usize::from(c.h_samp) * 8;
            let ph = mcus_y * usize::from(c.v_samp) * 8;
            (pw, ph, vec![128u8; pw * ph])
        })
        .collect();

    let basis = dct_basis();
    let mut reader = JpegBitReader::new(bytes, scan_start);
    let mut dc_pred = [0i32; 4];
    let mut mcu_count = 0usize;
    let total_mcus = mcus_x * mcus_y;

    for my in 0..mcus_y {
        for mx in 0..mcus_x {
            if restart_interval > 0
                && mcu_count > 0
                && mcu_count % usize::from(restart_interval) == 0
            {
                reader.consume_restart_marker()?;
                dc_pred = [0; 4];
            }
            for &ci in &scan_order {
                let comp = comps[ci];
                let qt = qtables[usize::from(comp.qt_id)]
                    .as_ref()
                    .ok_or_else(|| AppError::Validation("missing JPEG DQT".into()))?;
                let dc_tbl = dc_tables[usize::from(comp.dc_id)]
                    .as_ref()
                    .ok_or_else(|| AppError::Validation("missing JPEG DC DHT".into()))?;
                let ac_tbl = ac_tables[usize::from(comp.ac_id)]
                    .as_ref()
                    .ok_or_else(|| AppError::Validation("missing JPEG AC DHT".into()))?;
                let (pw, _, ref mut plane) = planes[ci];

                for bv in 0..usize::from(comp.v_samp) {
                    for bh in 0..usize::from(comp.h_samp) {
                        let mut coeffs = [0.0f32; 64];
                        let dc_cat = reader.decode_symbol(dc_tbl)?;
                        if dc_cat > 11 {
                            return Err(AppError::Validation("invalid JPEG DC category".into()));
                        }
                        let dc_bits = reader.read_bits(dc_cat)?;
                        let dc_diff = extend_signed(dc_bits, dc_cat);
                        dc_pred[ci] += dc_diff;
                        coeffs[0] = (dc_pred[ci] as f32) * f32::from(qt[0]);

                        let mut k = 1usize;
                        while k < 64 {
                            let sym = reader.decode_symbol(ac_tbl)?;
                            if sym == 0x00 {
                                break;
                            }
                            let run = usize::from(sym >> 4);
                            let size = sym & 0x0F;
                            if size == 0 {
                                if run == 15 {
                                    k += 16;
                                    continue;
                                }
                                break;
                            }
                            if size > 11 {
                                return Err(AppError::Validation(
                                    "invalid JPEG AC category".into(),
                                ));
                            }
                            k += run;
                            if k >= 64 {
                                return Err(AppError::Validation("JPEG AC block overflow".into()));
                            }
                            let ac_bits = reader.read_bits(size)?;
                            let ac_val = extend_signed(ac_bits, size);
                            coeffs[ZIGZAG[k]] = (ac_val as f32) * f32::from(qt[k]);
                            k += 1;
                        }

                        let block = idct_8x8(&coeffs, &basis);
                        let base_x = (mx * usize::from(comp.h_samp) + bh) * 8;
                        let base_y = (my * usize::from(comp.v_samp) + bv) * 8;
                        for py in 0..8 {
                            let dst_row = (base_y + py) * pw + base_x;
                            plane[dst_row..dst_row + 8].copy_from_slice(&block[py * 8..py * 8 + 8]);
                        }
                    }
                }
            }
            mcu_count += 1;
            if mcu_count == total_mcus {
                break;
            }
        }
    }

    let w = width as usize;
    let h = height as usize;
    let mut rgb = vec![0u8; w * h * 3];
    if comps.len() == 1 {
        let (pw, _, ref y_plane) = planes[0];
        for y in 0..h {
            for x in 0..w {
                let g = y_plane[y * pw + x];
                let idx = (y * w + x) * 3;
                rgb[idx] = g;
                rgb[idx + 1] = g;
                rgb[idx + 2] = g;
            }
        }
    } else {
        let (yw, _, ref y_plane) = planes[0];
        let (cbw, _, ref cb_plane) = planes[1];
        let (crw, _, ref cr_plane) = planes[2];
        let h0 = usize::from(comps[0].h_samp);
        let v0 = usize::from(comps[0].v_samp);
        let h1 = usize::from(comps[1].h_samp);
        let v1 = usize::from(comps[1].v_samp);
        let h2 = usize::from(comps[2].h_samp);
        let v2 = usize::from(comps[2].v_samp);

        for y in 0..h {
            let yy = y * v0 / max_v;
            let cby = y * v1 / max_v;
            let cry = y * v2 / max_v;
            for x in 0..w {
                let yx = x * h0 / max_h;
                let cbx = x * h1 / max_h;
                let crx = x * h2 / max_h;
                let yv = f32::from(y_plane[yy * yw + yx]);
                let cb = f32::from(cb_plane[cby * cbw + cbx]) - 128.0;
                let cr = f32::from(cr_plane[cry * crw + crx]) - 128.0;
                let r = (yv + 1.402 * cr).round().clamp(0.0, 255.0) as u8;
                let g = (yv - 0.344_136 * cb - 0.714_136 * cr)
                    .round()
                    .clamp(0.0, 255.0) as u8;
                let b = (yv + 1.772 * cb).round().clamp(0.0, 255.0) as u8;
                let idx = (y * w + x) * 3;
                rgb[idx] = r;
                rgb[idx + 1] = g;
                rgb[idx + 2] = b;
            }
        }
    }

    Ok(RgbImage {
        width,
        height,
        pixels: rgb,
    })
}

// ---------------------------------------------------------------------------
// Baseline JPEG encoder (4:4:4 JFIF, Annex K quantization + Huffman tables)
// ---------------------------------------------------------------------------

const STD_LUM_QT: [u16; 64] = [
    16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113,
    92, 49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99,
];

const STD_CHR_QT: [u16; 64] = [
    17, 18, 24, 47, 99, 99, 99, 99, 18, 21, 26, 66, 99, 99, 99, 99, 24, 26, 56, 99, 99, 99, 99, 99,
    47, 66, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99, 99,
];

const DC_LUM_BITS: [u8; 16] = [0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0];
const DC_LUM_VALS: [u8; 12] = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11];

const DC_CHR_BITS: [u8; 16] = [0, 3, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0];
const DC_CHR_VALS: [u8; 12] = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11];

const AC_LUM_BITS: [u8; 16] = [0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 0x7d];
const AC_LUM_VALS: [u8; 162] = [
    0x01, 0x02, 0x03, 0x00, 0x04, 0x11, 0x05, 0x12, 0x21, 0x31, 0x41, 0x06, 0x13, 0x51, 0x61, 0x07,
    0x22, 0x71, 0x14, 0x32, 0x81, 0x91, 0xa1, 0x08, 0x23, 0x42, 0xb1, 0xc1, 0x15, 0x52, 0xd1, 0xf0,
    0x24, 0x33, 0x62, 0x72, 0x82, 0x09, 0x0a, 0x16, 0x17, 0x18, 0x19, 0x1a, 0x25, 0x26, 0x27, 0x28,
    0x29, 0x2a, 0x34, 0x35, 0x36, 0x37, 0x38, 0x39, 0x3a, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49,
    0x4a, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59, 0x5a, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69,
    0x6a, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79, 0x7a, 0x83, 0x84, 0x85, 0x86, 0x87, 0x88, 0x89,
    0x8a, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9a, 0xa2, 0xa3, 0xa4, 0xa5, 0xa6, 0xa7,
    0xa8, 0xa9, 0xaa, 0xb2, 0xb3, 0xb4, 0xb5, 0xb6, 0xb7, 0xb8, 0xb9, 0xba, 0xc2, 0xc3, 0xc4, 0xc5,
    0xc6, 0xc7, 0xc8, 0xc9, 0xca, 0xd2, 0xd3, 0xd4, 0xd5, 0xd6, 0xd7, 0xd8, 0xd9, 0xda, 0xe1, 0xe2,
    0xe3, 0xe4, 0xe5, 0xe6, 0xe7, 0xe8, 0xe9, 0xea, 0xf1, 0xf2, 0xf3, 0xf4, 0xf5, 0xf6, 0xf7, 0xf8,
    0xf9, 0xfa,
];

const AC_CHR_BITS: [u8; 16] = [0, 2, 1, 2, 4, 4, 3, 4, 7, 5, 4, 4, 0, 1, 2, 0x77];
const AC_CHR_VALS: [u8; 162] = [
    0x00, 0x01, 0x02, 0x03, 0x11, 0x04, 0x05, 0x21, 0x31, 0x06, 0x12, 0x41, 0x51, 0x07, 0x61, 0x71,
    0x13, 0x22, 0x32, 0x81, 0x08, 0x14, 0x42, 0x91, 0xa1, 0xb1, 0xc1, 0x09, 0x23, 0x33, 0x52, 0xf0,
    0x15, 0x62, 0x72, 0xd1, 0x0a, 0x16, 0x24, 0x34, 0xe1, 0x25, 0xf1, 0x17, 0x18, 0x19, 0x1a, 0x26,
    0x27, 0x28, 0x29, 0x2a, 0x35, 0x36, 0x37, 0x38, 0x39, 0x3a, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48,
    0x49, 0x4a, 0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59, 0x5a, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68,
    0x69, 0x6a, 0x73, 0x74, 0x75, 0x76, 0x77, 0x78, 0x79, 0x7a, 0x82, 0x83, 0x84, 0x85, 0x86, 0x87,
    0x88, 0x89, 0x8a, 0x92, 0x93, 0x94, 0x95, 0x96, 0x97, 0x98, 0x99, 0x9a, 0xa2, 0xa3, 0xa4, 0xa5,
    0xa6, 0xa7, 0xa8, 0xa9, 0xaa, 0xb2, 0xb3, 0xb4, 0xb5, 0xb6, 0xb7, 0xb8, 0xb9, 0xba, 0xc2, 0xc3,
    0xc4, 0xc5, 0xc6, 0xc7, 0xc8, 0xc9, 0xca, 0xd2, 0xd3, 0xd4, 0xd5, 0xd6, 0xd7, 0xd8, 0xd9, 0xda,
    0xe2, 0xe3, 0xe4, 0xe5, 0xe6, 0xe7, 0xe8, 0xe9, 0xea, 0xf2, 0xf3, 0xf4, 0xf5, 0xf6, 0xf7, 0xf8,
    0xf9, 0xfa,
];

fn build_huff_encode_table(bits: &[u8; 16], vals: &[u8]) -> [(u16, u8); 256] {
    let mut table = [(0u16, 0u8); 256];
    let mut code = 0u32;
    let mut idx = 0usize;
    for (len_idx, &count) in bits.iter().enumerate() {
        let bit_len = (len_idx + 1) as u8;
        for _ in 0..count {
            let sym = usize::from(vals[idx]);
            table[sym] = (code as u16, bit_len);
            code += 1;
            idx += 1;
        }
        code <<= 1;
    }
    table
}

fn scale_qt(base: &[u16; 64], quality: u8) -> [u8; 64] {
    let q = u32::from(quality.clamp(1, 100));
    let scale = if q < 50 { 5000 / q } else { 200 - 2 * q };
    let mut out = [0u8; 64];
    for (dst, &val) in out.iter_mut().zip(base.iter()) {
        *dst = ((u32::from(val) * scale + 50) / 100).clamp(1, 255) as u8;
    }
    out
}

struct JpegBitWriter {
    out: Vec<u8>,
    bit_buf: u32,
    bit_count: u8,
}

impl JpegBitWriter {
    fn new(out: Vec<u8>) -> Self {
        Self {
            out,
            bit_buf: 0,
            bit_count: 0,
        }
    }

    fn write_bits(&mut self, value: u16, count: u8) {
        if count == 0 {
            return;
        }
        self.bit_buf = (self.bit_buf << count) | u32::from(value & ((1u32 << count) - 1) as u16);
        self.bit_count += count;
        while self.bit_count >= 8 {
            self.bit_count -= 8;
            let byte = ((self.bit_buf >> self.bit_count) & 0xFF) as u8;
            self.out.push(byte);
            if byte == 0xFF {
                self.out.push(0x00);
            }
        }
    }

    fn flush(mut self) -> Vec<u8> {
        if self.bit_count > 0 {
            let pad = 8 - self.bit_count;
            self.write_bits((1u16 << pad) - 1, pad);
        }
        self.out
    }
}

fn value_category_and_bits(v: i32) -> (u8, u16) {
    if v == 0 {
        return (0, 0);
    }
    let abs = v.unsigned_abs();
    let cat = (32 - abs.leading_zeros()) as u8;
    let bits = if v > 0 {
        v as u16
    } else {
        (((1i32 << cat) - 1) + v) as u16
    };
    (cat, bits)
}

fn encode_block(
    writer: &mut JpegBitWriter,
    block: &[f32; 64],
    basis: &[[f32; 8]; 8],
    qt_zz: &[u8; 64],
    dc_table: &[(u16, u8); 256],
    ac_table: &[(u16, u8); 256],
    prev_dc: &mut i32,
) {
    let dct = fdct_8x8(block, basis);
    let mut zz = [0i32; 64];
    for (k, slot) in zz.iter_mut().enumerate() {
        let q = f32::from(qt_zz[k]);
        *slot = (dct[ZIGZAG[k]] / q).round().clamp(-2047.0, 2047.0) as i32;
    }

    let dc_diff = zz[0] - *prev_dc;
    *prev_dc = zz[0];
    let (dc_cat, dc_bits) = value_category_and_bits(dc_diff);
    let (h_code, h_len) = dc_table[usize::from(dc_cat)];
    writer.write_bits(h_code, h_len);
    writer.write_bits(dc_bits, dc_cat);

    let mut zero_run = 0u8;
    for &ac in &zz[1..64] {
        if ac == 0 {
            zero_run += 1;
            continue;
        }
        while zero_run >= 16 {
            let (zrl_code, zrl_len) = ac_table[0xF0];
            writer.write_bits(zrl_code, zrl_len);
            zero_run -= 16;
        }
        let (ac_cat, ac_bits) = value_category_and_bits(ac);
        let sym = usize::from((zero_run << 4) | ac_cat);
        let (h_code, h_len) = ac_table[sym];
        writer.write_bits(h_code, h_len);
        writer.write_bits(ac_bits, ac_cat);
        zero_run = 0;
    }
    if zero_run > 0 {
        let (eob_code, eob_len) = ac_table[0x00];
        writer.write_bits(eob_code, eob_len);
    }
}

fn encode_jpeg(img: &RgbImage, quality: u8) -> Vec<u8> {
    let lum_nat = scale_qt(&STD_LUM_QT, quality);
    let chr_nat = scale_qt(&STD_CHR_QT, quality);
    let mut lum_zz = [0u8; 64];
    let mut chr_zz = [0u8; 64];
    for (k, (l, c)) in lum_zz.iter_mut().zip(chr_zz.iter_mut()).enumerate() {
        *l = lum_nat[ZIGZAG[k]];
        *c = chr_nat[ZIGZAG[k]];
    }

    let dc_lum = build_huff_encode_table(&DC_LUM_BITS, &DC_LUM_VALS);
    let dc_chr = build_huff_encode_table(&DC_CHR_BITS, &DC_CHR_VALS);
    let ac_lum = build_huff_encode_table(&AC_LUM_BITS, &AC_LUM_VALS);
    let ac_chr = build_huff_encode_table(&AC_CHR_BITS, &AC_CHR_VALS);

    let mut out = Vec::with_capacity(4096);
    // SOI
    out.extend_from_slice(&[0xFF, 0xD8]);
    // APP0 JFIF
    out.extend_from_slice(&[
        0xFF, 0xE0, 0x00, 0x10, b'J', b'F', b'I', b'F', 0x00, 0x01, 0x01, 0x00, 0x00, 0x01, 0x00,
        0x01, 0x00, 0x00,
    ]);
    // DQT 0 (luminance) and DQT 1 (chrominance)
    for (id, table) in [(0u8, &lum_zz), (1u8, &chr_zz)] {
        out.extend_from_slice(&[0xFF, 0xDB, 0x00, 67, id]);
        out.extend_from_slice(table);
    }
    // SOF0 (8-bit, 3 components, 4:4:4)
    out.extend_from_slice(&[0xFF, 0xC0, 0x00, 17, 8]);
    out.extend_from_slice(&(img.height as u16).to_be_bytes());
    out.extend_from_slice(&(img.width as u16).to_be_bytes());
    out.extend_from_slice(&[
        3, // components: Y, Cb, Cr
        1, 0x11, 0, // Y: 1x1, QT 0
        2, 0x11, 1, // Cb: 1x1, QT 1
        3, 0x11, 1, // Cr: 1x1, QT 1
    ]);
    // DHT
    for (tc_th, bits, vals) in [
        (0x00u8, &DC_LUM_BITS, DC_LUM_VALS.as_slice()),
        (0x10u8, &AC_LUM_BITS, AC_LUM_VALS.as_slice()),
        (0x01u8, &DC_CHR_BITS, DC_CHR_VALS.as_slice()),
        (0x11u8, &AC_CHR_BITS, AC_CHR_VALS.as_slice()),
    ] {
        let len = (2 + 1 + 16 + vals.len()) as u16;
        out.extend_from_slice(&[0xFF, 0xC4]);
        out.extend_from_slice(&len.to_be_bytes());
        out.push(tc_th);
        out.extend_from_slice(bits);
        out.extend_from_slice(vals);
    }
    // SOS
    out.extend_from_slice(&[0xFF, 0xDA, 0x00, 12, 3, 1, 0x00, 2, 0x11, 3, 0x11, 0, 63, 0]);

    let basis = dct_basis();
    let w = img.width as usize;
    let h = img.height as usize;
    let mut writer = JpegBitWriter::new(out);
    let mut prev_dc = [0i32; 3];

    let mut y_block = [0.0f32; 64];
    let mut cb_block = [0.0f32; 64];
    let mut cr_block = [0.0f32; 64];

    for by in (0..h).step_by(8) {
        for bx in (0..w).step_by(8) {
            for py in 0..8 {
                let sy = (by + py).min(h - 1);
                for px in 0..8 {
                    let sx = (bx + px).min(w - 1);
                    let idx = (sy * w + sx) * 3;
                    let r = f32::from(img.pixels[idx]);
                    let g = f32::from(img.pixels[idx + 1]);
                    let b = f32::from(img.pixels[idx + 2]);
                    let y = 0.299 * r + 0.587 * g + 0.114 * b - 128.0;
                    let cb = -0.168_736 * r - 0.331_264 * g + 0.5 * b;
                    let cr = 0.5 * r - 0.418_688 * g - 0.081_312 * b;
                    let bi = py * 8 + px;
                    y_block[bi] = y;
                    cb_block[bi] = cb;
                    cr_block[bi] = cr;
                }
            }
            encode_block(
                &mut writer,
                &y_block,
                &basis,
                &lum_zz,
                &dc_lum,
                &ac_lum,
                &mut prev_dc[0],
            );
            encode_block(
                &mut writer,
                &cb_block,
                &basis,
                &chr_zz,
                &dc_chr,
                &ac_chr,
                &mut prev_dc[1],
            );
            encode_block(
                &mut writer,
                &cr_block,
                &basis,
                &chr_zz,
                &dc_chr,
                &ac_chr,
                &mut prev_dc[2],
            );
        }
    }

    let mut final_bytes = writer.flush();
    // EOI
    final_bytes.extend_from_slice(&[0xFF, 0xD9]);
    final_bytes
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn jpeg_encode_and_decode_round_trip_preserves_dimensions_and_color() {
        let mut pixels = Vec::with_capacity(192 * 96 * 3);
        for y in 0..96u32 {
            for x in 0..192u32 {
                pixels.push(if x < 96 { 220 } else { 40 });
                pixels.push(if y < 48 { 180 } else { 60 });
                pixels.push(110);
            }
        }
        let src = RgbImage {
            width: 192,
            height: 96,
            pixels,
        };
        let encoded = encode_jpeg(&src, 85);
        assert_eq!(jpeg_dimensions(&encoded), Some((192, 96)));

        let thumb = make_thumbnail_jpeg(&encoded, THUMBNAIL_MAX_DIMENSION).unwrap();
        assert_eq!(jpeg_dimensions(&thumb), Some((96, 48)));

        let decoded = decode_jpeg(&thumb).unwrap();
        assert_eq!((decoded.width, decoded.height), (96, 48));
        // Top-left quadrant should stay bright reddish-green; bottom-right should stay dark.
        let tl = (12 * 96 + 24) * 3;
        let br = (36 * 96 + 72) * 3;
        assert!(decoded.pixels[tl] > 190 && decoded.pixels[tl + 1] > 150);
        assert!(decoded.pixels[br] < 70 && decoded.pixels[br + 1] < 90);
    }

    #[test]
    fn small_images_are_not_upscaled_and_corrupt_inputs_fail_safely() {
        let small = RgbImage {
            width: 40,
            height: 30,
            pixels: vec![120u8; 40 * 30 * 3],
        };
        let encoded = encode_jpeg(&small, 82);
        let thumb = make_thumbnail_jpeg(&encoded, THUMBNAIL_MAX_DIMENSION).unwrap();
        assert_eq!(jpeg_dimensions(&thumb), Some((40, 30)));

        for bad in [
            b"".as_slice(),
            b"not-an-image",
            b"\xff\xd8\xff\xc0\x00\x04",
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR\xff\xff\xff\xff\xff\xff\xff\xff\x08\x02\x00\x00\x00",
        ] {
            assert!(make_thumbnail_jpeg(bad, THUMBNAIL_MAX_DIMENSION).is_err());
        }
    }

    #[test]
    fn portrait_and_rgba_pngs_downscale_within_96px_bounds() {
        use flate2::{write::ZlibEncoder, Compression};
        use std::io::Write;

        // 80x200 RGBA PNG (portrait, 2:5 aspect -> expected 38x96).
        let (w, h) = (80u32, 200u32);
        let mut row = Vec::with_capacity(1 + w as usize * 4);
        row.push(0);
        for _ in 0..w {
            row.extend_from_slice(&[20, 40, 220, 128]);
        }
        let mut raw = Vec::with_capacity(row.len() * h as usize);
        for _ in 0..h {
            raw.extend_from_slice(&row);
        }
        let mut enc = ZlibEncoder::new(Vec::new(), Compression::fast());
        enc.write_all(&raw).unwrap();
        let idat = enc.finish().unwrap();

        let mut png = Vec::from(PNG_SIGNATURE.as_slice());
        let mut ihdr = Vec::new();
        ihdr.extend_from_slice(&w.to_be_bytes());
        ihdr.extend_from_slice(&h.to_be_bytes());
        ihdr.extend_from_slice(&[8, 6, 0, 0, 0]);
        for (kind, data) in [(*b"IHDR", ihdr), (*b"IDAT", idat), (*b"IEND", Vec::new())] {
            png.extend_from_slice(&(data.len() as u32).to_be_bytes());
            png.extend_from_slice(&kind);
            png.extend_from_slice(&data);
            png.extend_from_slice(&0u32.to_be_bytes());
        }

        let thumb = make_thumbnail_jpeg(&png, THUMBNAIL_MAX_DIMENSION).unwrap();
        assert_eq!(jpeg_dimensions(&thumb), Some((38, 96)));
    }
}

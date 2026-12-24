//! A photo's output size asked for in pixels or as a print size.
//!
//! `TargetSizeSetting` is what the window keeps (`UiSettings::target_size`) and a recipe stores;
//! `TargetBox` is the pixel box the host sends the engine (`target_size` of a photo job). The
//! resolution of a box for one photo (`TargetBox::plan`) mirrors `core/target_size.py` and
//! `desktop/src/lib/targetSize.ts`: all three assert `tests/fixtures/target-size-cases.json`,
//! and they use whole-number arithmetic so they agree to the pixel.
//!
//! Video has no target size: its encoders need even sides and a clip is sized by its model's
//! factor or its `target_resolution` (docs/models/target-size.md).

use serde::{Deserialize, Serialize};

/// The engine feature that lists `target_size` and `output_ppi`.
pub const FEATURE: &str = "image_target_size";
pub const MAX_EDGE: u32 = 65_535;
pub const MIN_PPI: u32 = 1;
pub const MAX_PPI: u32 = 2_400;
/// The largest enlargement a target may ask for (`MAX_FACTOR` in the engine).
pub const MAX_FACTOR: f64 = 16.0;
const MAX_OUTPUT_PIXELS: u64 = 1_000_000_000;
/// The largest print size in either unit (a 100 m sheet is no print).
const MAX_PRINT_SIDE: f64 = 100_000.0;

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct TargetSizeSetting {
    /// `long_edge`, `width`, `height` (all in `pixels`) or `print` (`width` x `height` in `unit`).
    pub kind: String,
    #[serde(default)]
    pub pixels: u32,
    #[serde(default)]
    pub width: f64,
    #[serde(default)]
    pub height: f64,
    /// `cm` or `in`, for `print`.
    #[serde(default)]
    pub unit: String,
    /// Written into the file; needed to turn a print size into pixels, optional otherwise.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ppi: Option<u32>,
}

/// The pixel box of a job: `target_size` of the engine's photo job request.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TargetBox {
    pub max_width: Option<u32>,
    pub max_height: Option<u32>,
    #[serde(default, skip_serializing_if = "is_false")]
    pub match_orientation: bool,
}

/// How one photo reaches its box (`TargetPlan` in the engine).
#[derive(Clone, Debug, PartialEq)]
pub struct TargetPlan {
    pub width: u32,
    pub height: u32,
    /// The enlargement asked for: under 1.05 when no model runs.
    pub factor: f64,
    pub resample_only: bool,
    /// The x2 or x4 mode of a main model that has modes of its own (1 for a resize).
    pub model_scale: u32,
}

fn is_false(value: &bool) -> bool {
    !value
}

fn in_ppi_range(ppi: u32) -> bool {
    (MIN_PPI..=MAX_PPI).contains(&ppi)
}

/// The largest side the writer of an output format stores, where it is below `MAX_EDGE`
/// (`FORMAT_MAX_EDGE` in the engine): Pillow refuses a WebP above 16383 pixels and a JPEG above
/// 65500, after the whole model run.
pub fn format_max_edge(format: &str) -> u32 {
    match format.to_ascii_lowercase().as_str() {
        "webp" => 16_383,
        "jpg" | "jpeg" => 65_500,
        _ => MAX_EDGE,
    }
}

/// Validate a photo's native scale (`scale` >= 1) against the output `format`'s side limit
/// before queuing any work.
pub fn validate_scale_for_photo(
    format: &str,
    scale: u32,
    width: u32,
    height: u32,
) -> Result<(), String> {
    let factor = u64::from(scale.max(1));
    let out_w = u64::from(width).saturating_mul(factor);
    let out_h = u64::from(height).saturating_mul(factor);
    let limit = u64::from(format_max_edge(format));
    // A native scale has the target size's and the command line's pixel limit too: a
    // 100 MP photo at 4x (1.6 gigapixels) was offered and ran out of memory (R1-08).
    if out_w.max(out_h) <= limit && out_w.saturating_mul(out_h) > MAX_OUTPUT_PIXELS {
        return Err(format!(
            "a photo of {width} \u{00d7} {height} px at {out_w} \u{00d7} {out_h} px is larger than LocalSR writes"
        ));
    }
    if out_w.max(out_h) > limit {
        if format.eq_ignore_ascii_case("webp")
            || format.eq_ignore_ascii_case("jpg")
            || format.eq_ignore_ascii_case("jpeg")
        {
            let name = if format.eq_ignore_ascii_case("webp") {
                "WebP"
            } else {
                "JPEG"
            };
            return Err(format!(
                "a {name} image holds at most {limit} pixels on a side, and this one would be {out_w} \u{00d7} {out_h} px; choose a smaller size or another format"
            ));
        }
        return Err(format!(
            "a photo of {width} \u{00d7} {height} px at {out_w} \u{00d7} {out_h} px is larger than LocalSR writes"
        ));
    }
    Ok(())
}

impl TargetSizeSetting {
    /// `validate`, and for a size in pixels that the output `format` cannot store (a long edge,
    /// a width or a height ends on exactly that many pixels, so no photo can fit it). A print
    /// size depends on each photo's shape, so the engine checks it per photo.
    pub fn validate_for_format(&self, format: &str) -> Result<(), String> {
        self.validate()?;
        let limit = format_max_edge(format);
        if matches!(self.kind.as_str(), "long_edge" | "width" | "height") && self.pixels > limit {
            let name = if format.eq_ignore_ascii_case("webp") {
                "WebP"
            } else {
                "JPEG"
            };
            return Err(format!(
                "a {name} image holds at most {limit} pixels on a side; choose a smaller size or another format"
            ));
        }
        Ok(())
    }

    /// Validate this target size for one photo (`width` x `height`) and its output `format`,
    /// checking both resolved axes against the format's limit.
    pub fn validate_for_photo(
        &self,
        format: &str,
        width: u32,
        height: u32,
    ) -> Result<TargetPlan, String> {
        self.validate_for_format(format)?;
        let plan = self.to_box()?.plan(width, height)?;
        let limit = format_max_edge(format);
        if plan.width.max(plan.height) > limit {
            let name = if format.eq_ignore_ascii_case("webp") {
                "WebP"
            } else {
                "JPEG"
            };
            return Err(format!(
                "a {name} image holds at most {limit} pixels on a side, and this one would be {} \u{00d7} {} px; choose a smaller size or another format",
                plan.width, plan.height
            ));
        }
        Ok(plan)
    }

    pub fn validate(&self) -> Result<(), String> {
        if let Some(ppi) = self.ppi {
            if !in_ppi_range(ppi) {
                return Err(format!("the PPI must be from {MIN_PPI} to {MAX_PPI}"));
            }
        }
        self.to_box().map(|_| ())
    }

    /// The box the engine is sent, or why this setting names none.
    pub fn to_box(&self) -> Result<TargetBox, String> {
        match self.kind.as_str() {
            "long_edge" | "width" | "height" => {
                if !(1..=MAX_EDGE).contains(&self.pixels) {
                    return Err(format!(
                        "the target size must be from 1 to {MAX_EDGE} pixels"
                    ));
                }
                let pixels = Some(self.pixels);
                Ok(match self.kind.as_str() {
                    "long_edge" => TargetBox {
                        max_width: pixels,
                        max_height: pixels,
                        match_orientation: false,
                    },
                    "width" => TargetBox {
                        max_width: pixels,
                        max_height: None,
                        match_orientation: false,
                    },
                    _ => TargetBox {
                        max_width: None,
                        max_height: pixels,
                        match_orientation: false,
                    },
                })
            }
            "print" => {
                let Some(ppi) = self.ppi.filter(|ppi| in_ppi_range(*ppi)) else {
                    return Err(format!(
                        "a print size needs a PPI from {MIN_PPI} to {MAX_PPI}"
                    ));
                };
                let per_inch = match self.unit.as_str() {
                    "in" => 1.0,
                    "cm" => 1.0 / 2.54,
                    _ => return Err("the print size unit must be cm or in".into()),
                };
                let side = |size: f64| -> Result<u32, String> {
                    if !(size.is_finite() && size > 0.0 && size <= MAX_PRINT_SIDE) {
                        return Err("the print size must be more than 0".into());
                    }
                    let pixels = (size * per_inch * f64::from(ppi)).round();
                    if !(1.0..=f64::from(MAX_EDGE)).contains(&pixels) {
                        return Err(format!(
                            "a print size of {size} {} at {ppi} PPI is {pixels} pixels; the most is {MAX_EDGE}",
                            self.unit
                        ));
                    }
                    Ok(pixels as u32)
                };
                Ok(TargetBox {
                    max_width: Some(side(self.width)?),
                    max_height: Some(side(self.height)?),
                    match_orientation: true,
                })
            }
            _ => Err("the target size must be long_edge, width, height or print".into()),
        }
    }

    /// The pixel density the file is to carry.
    pub fn ppi(&self) -> Option<u32> {
        self.ppi
    }

    /// What the plan row says without a photo: `3000 px`, `3000 px wide`, `2000 px high` or
    /// `20 × 30 cm at 300 PPI`.
    pub fn describe(&self) -> String {
        match self.kind.as_str() {
            "width" => format!("{} px wide", self.pixels),
            "height" => format!("{} px high", self.pixels),
            "print" => format!(
                "{} \u{00d7} {} {} at {} PPI",
                number(self.width),
                number(self.height),
                self.unit,
                self.ppi.unwrap_or(0)
            ),
            _ => format!("{} px", self.pixels),
        }
    }

    /// The ending of an output file's name: `_3000px`, `_w3000px`, `_h2000px` or `_20x30cm`.
    pub fn name_suffix(&self) -> String {
        match self.kind.as_str() {
            "width" => format!("_w{}px", self.pixels),
            "height" => format!("_h{}px", self.pixels),
            "print" => format!(
                "_{}x{}{}",
                number(self.width),
                number(self.height),
                self.unit
            ),
            _ => format!("_{}px", self.pixels),
        }
    }
}

/// A size as it is written: `20`, `20.5`, never `20.0`.
pub fn number(value: f64) -> String {
    let text = format!("{:.2}", value);
    text.trim_end_matches('0').trim_end_matches('.').to_owned()
}

impl TargetBox {
    /// A box as a job's name says it: `3000 px` (a long edge), `3000 px wide`, `2000 px high`,
    /// `3543 × 2362 px` (a print size, which the box has already turned into pixels).
    pub fn describe(&self) -> String {
        match (self.max_width, self.max_height) {
            (Some(width), Some(height)) if width == height => format!("{width} px"),
            (Some(width), Some(height)) => format!("{width} \u{00d7} {height} px"),
            (Some(width), None) => format!("{width} px wide"),
            (None, Some(height)) => format!("{height} px high"),
            (None, None) => String::new(),
        }
    }

    /// The size of a `width` x `height` photo in this box, and the way to it.
    pub fn plan(&self, width: u32, height: u32) -> Result<TargetPlan, String> {
        if width == 0 || height == 0 {
            return Err("the photo has no pixels".into());
        }
        let (w, h) = (u64::from(width), u64::from(height));
        let (mut box_w, mut box_h) = (
            self.max_width.map(u64::from),
            self.max_height.map(u64::from),
        );
        if self.match_orientation {
            if let (Some(bw), Some(bh)) = (box_w, box_h) {
                if width == height {
                    box_w = Some(bw.min(bh));
                    box_h = box_w;
                } else if (width > height) != (bw > bh) && bw != bh {
                    box_w = Some(bh);
                    box_h = Some(bw);
                }
            }
        }
        let (out_w, out_h) = match (box_w, box_h) {
            (Some(bw), bh) if bh.is_none_or(|bh| bw * h <= bh * w) => {
                (bw, ((2 * h * bw + w) / (2 * w)).max(1))
            }
            (_, Some(bh)) => (((2 * w * bh + h) / (2 * h)).max(1), bh),
            _ => return Err("the target size needs a width, a height or both".into()),
        };
        if out_w > u64::from(MAX_EDGE)
            || out_h > u64::from(MAX_EDGE)
            || out_w * out_h > MAX_OUTPUT_PIXELS
        {
            return Err(format!(
                "a photo of {width} \u{00d7} {height} px at {out_w} \u{00d7} {out_h} px is larger than LocalSR writes"
            ));
        }
        let factor = (out_w as f64 / w as f64).max(out_h as f64 / h as f64);
        if factor > MAX_FACTOR {
            return Err(format!(
                "{out_w} \u{00d7} {out_h} px is {factor:.0} times the photo's size; the most LocalSR enlarges is {MAX_FACTOR:.0} times"
            ));
        }
        // Under 5 % above the photo on both sides: resampling alone (whole numbers, so a factor
        // of exactly 1.05 runs the model, as in the engine and the window).
        let resample_only = out_w * 20 < w * 21 && out_h * 20 < h * 21;
        Ok(TargetPlan {
            width: out_w as u32,
            height: out_h as u32,
            factor,
            resample_only,
            model_scale: if resample_only {
                1
            } else if factor <= 2.0 {
                2
            } else {
                4
            },
        })
    }
}

#[cfg(test)]
mod tests {
    use serde_json::Value;

    use super::*;

    const CASES: &str = include_str!("../../../tests/fixtures/target-size-cases.json");

    #[test]
    fn boxes_resolve_to_the_shared_fixture_sizes() {
        let fixture: Value = serde_json::from_str(CASES).unwrap();
        let cases = fixture["resolve"].as_array().unwrap();
        assert!(cases.len() >= 20);
        for case in cases {
            let target: TargetBox = serde_json::from_value(case["box"].clone()).unwrap();
            let source = case["source"].as_array().unwrap();
            let plan = target.plan(
                source[0].as_u64().unwrap() as u32,
                source[1].as_u64().unwrap() as u32,
            );
            let id = case["id"].as_str().unwrap();
            if case["error"].as_bool() == Some(true) {
                assert!(plan.is_err(), "{id}");
                continue;
            }
            let plan = plan.unwrap_or_else(|error| panic!("{id}: {error}"));
            assert_eq!(
                [u64::from(plan.width), u64::from(plan.height)],
                [
                    case["size"][0].as_u64().unwrap(),
                    case["size"][1].as_u64().unwrap()
                ],
                "{id}"
            );
            let mode = if plan.resample_only {
                "resample"
            } else {
                "model"
            };
            assert_eq!(mode, case["mode"].as_str().unwrap(), "{id}");
            assert_eq!(
                u64::from(plan.model_scale),
                case["model_scale"].as_u64().unwrap(),
                "{id}"
            );
        }
    }

    fn setting(kind: &str, pixels: u32) -> TargetSizeSetting {
        TargetSizeSetting {
            kind: kind.into(),
            pixels,
            ..Default::default()
        }
    }

    fn print(width: f64, height: f64, unit: &str, ppi: u32) -> TargetSizeSetting {
        TargetSizeSetting {
            kind: "print".into(),
            width,
            height,
            unit: unit.into(),
            ppi: Some(ppi),
            ..Default::default()
        }
    }

    #[test]
    fn the_three_pixel_kinds_make_their_boxes() {
        let long = setting("long_edge", 3000).to_box().unwrap();
        assert_eq!((long.max_width, long.max_height), (Some(3000), Some(3000)));
        let width = setting("width", 3000).to_box().unwrap();
        assert_eq!((width.max_width, width.max_height), (Some(3000), None));
        let height = setting("height", 2000).to_box().unwrap();
        assert_eq!((height.max_width, height.max_height), (None, Some(2000)));
        assert!(!long.match_orientation && !width.match_orientation && !height.match_orientation);
    }

    #[test]
    fn a_size_the_output_format_cannot_store_is_refused_before_any_work() {
        let webp = setting("long_edge", 16_384);
        let error = webp.validate_for_format("webp").unwrap_err();
        assert!(error.contains("WebP") && error.contains("16383"), "{error}");
        assert!(setting("width", 16_383).validate_for_format("webp").is_ok());
        assert!(webp.validate_for_format("png").is_ok());
        assert!(webp.validate_for_format("jpg").is_ok());
        assert!(webp.validate_for_format("heic").is_ok());
        let jpeg = setting("height", 65_501)
            .validate_for_format("jpeg")
            .unwrap_err();
        assert!(jpeg.contains("JPEG") && jpeg.contains("65500"), "{jpeg}");
        assert!(setting("height", 65_500).validate_for_format("jpg").is_ok());
        // A print size depends on each photo's shape: the engine checks it per photo.
        assert!(print(100.0, 20.0, "cm", 600)
            .validate_for_format("webp")
            .is_ok());

        let native_webp = validate_scale_for_photo("webp", 4, 6000, 4000).unwrap_err();
        assert!(
            native_webp.contains("WebP")
                && native_webp.contains("16383")
                && native_webp.contains("24000"),
            "{native_webp}"
        );
        assert!(validate_scale_for_photo("webp", 2, 6000, 4000).is_ok());
        assert!(validate_scale_for_photo("png", 4, 6000, 4000).is_ok());
        // R1-08: 12000 x 8400 at 4x is 48000 x 33600, 1.6 gigapixels.
        assert_eq!(
            validate_scale_for_photo("png", 4, 12_000, 8400).unwrap_err(),
            "a photo of 12000 \u{00d7} 8400 px at 48000 \u{00d7} 33600 px is larger than LocalSR writes"
        );
        assert!(validate_scale_for_photo("png", 2, 12_000, 8400).is_ok());
        assert!(validate_scale_for_photo("webp", 1, 16_383, 1000).is_ok());
        let native_png = validate_scale_for_photo("png", 4, 20_000, 10_000).unwrap_err();
        assert!(native_png.contains("80000"), "{native_png}");
    }

    #[test]
    fn a_print_size_is_pixels_at_its_ppi_and_follows_the_photos_orientation() {
        let cm = print(30.0, 20.0, "cm", 300).to_box().unwrap();
        assert_eq!((cm.max_width, cm.max_height), (Some(3543), Some(2362)));
        assert!(cm.match_orientation);
        let inch = print(10.0, 8.0, "in", 300).to_box().unwrap();
        assert_eq!((inch.max_width, inch.max_height), (Some(3000), Some(2400)));
        // A 30 x 20 cm sheet fits a portrait photo as 20 wide by 30 high.
        let plan = cm.plan(4000, 6000).unwrap();
        assert_eq!((plan.width, plan.height), (2362, 3543));
    }

    #[test]
    fn a_bad_setting_is_refused_with_a_reason() {
        for bad in [
            setting("long_edge", 0),
            setting("long_edge", MAX_EDGE + 1),
            setting("diagonal", 100),
            print(30.0, 20.0, "cm", 0),
            print(30.0, 20.0, "cm", MAX_PPI + 1),
            print(30.0, 20.0, "mm", 300),
            print(0.0, 20.0, "cm", 300),
            print(f64::NAN, 20.0, "cm", 300),
            print(-3.0, 20.0, "cm", 300),
            print(1000.0, 20.0, "in", 300),
            TargetSizeSetting {
                kind: "print".into(),
                width: 3.0,
                height: 2.0,
                unit: "in".into(),
                ..Default::default()
            },
            TargetSizeSetting {
                ppi: Some(0),
                ..setting("long_edge", 3000)
            },
        ] {
            assert!(bad.validate().is_err(), "{bad:?}");
        }
        assert!(setting("long_edge", 3000).validate().is_ok());
        assert!(TargetSizeSetting {
            ppi: Some(300),
            ..setting("width", 3000)
        }
        .validate()
        .is_ok());
    }

    #[test]
    fn the_plan_row_and_the_file_name_say_the_target() {
        assert_eq!(setting("long_edge", 3000).describe(), "3000 px");
        assert_eq!(setting("width", 3000).describe(), "3000 px wide");
        assert_eq!(setting("height", 2000).describe(), "2000 px high");
        assert_eq!(
            print(20.0, 30.5, "cm", 300).describe(),
            "20 \u{00d7} 30.5 cm at 300 PPI"
        );
        assert_eq!(setting("long_edge", 3000).name_suffix(), "_3000px");
        assert_eq!(setting("width", 3000).name_suffix(), "_w3000px");
        assert_eq!(setting("height", 2000).name_suffix(), "_h2000px");
        assert_eq!(print(20.0, 30.0, "cm", 300).name_suffix(), "_20x30cm");
        assert_eq!(print(8.0, 10.0, "in", 300).name_suffix(), "_8x10in");
    }

    #[test]
    fn a_job_names_its_box() {
        let describe = |kind: &str, pixels| setting(kind, pixels).to_box().unwrap().describe();
        assert_eq!(describe("long_edge", 3000), "3000 px");
        assert_eq!(describe("width", 3000), "3000 px wide");
        assert_eq!(describe("height", 2000), "2000 px high");
        assert_eq!(
            print(30.0, 20.0, "cm", 300).to_box().unwrap().describe(),
            "3543 \u{00d7} 2362 px"
        );
    }

    #[test]
    fn the_engine_receives_the_box_in_its_own_field_names() {
        let value = serde_json::to_value(setting("width", 3000).to_box().unwrap()).unwrap();
        assert_eq!(
            value,
            serde_json::json!({"max_width": 3000, "max_height": null})
        );
        let value = serde_json::to_value(print(30.0, 20.0, "cm", 300).to_box().unwrap()).unwrap();
        assert_eq!(
            value,
            serde_json::json!({"max_width": 3543, "max_height": 2362, "match_orientation": true})
        );
    }

    #[test]
    fn validate_for_photo_checks_both_axes_against_webp_and_jpeg_limits() {
        let h = setting("height", 10_000);
        let err = h.validate_for_photo("webp", 3000, 1500).unwrap_err();
        assert!(
            err.contains("WebP")
                && err.contains("16383")
                && err.contains("20000 \u{00d7} 10000 px"),
            "{err}"
        );
        assert!(h.validate_for_photo("png", 3000, 1500).is_ok());

        let w = setting("width", 10_000);
        let err = w.validate_for_photo("jpg", 1000, 6552).unwrap_err();
        assert!(
            err.contains("JPEG")
                && err.contains("65500")
                && err.contains("10000 \u{00d7} 65520 px"),
            "{err}"
        );
        assert!(w.validate_for_photo("png", 1000, 6552).is_ok());
    }
}

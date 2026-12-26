//! File-name patterns for results (`UiSettings::output_name_pattern`).
//!
//! When the pattern is empty ("Automatic"), the host uses its existing naming
//! functions untouched. Non-empty patterns expand the six parts (`{name}`,
//! `{task}`, `{scale}`, `{model}`, `{date}`, `{seed}`), collapse one separator
//! next to any empty part, and enforce cross-platform filename rules.

use crate::commands::{
    fit_stem, fit_stem_units, model_slug, path_room, MAX_FILE_NAME_BYTES, MIN_STEM_UNITS,
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PatternPart {
    Name,
    Task,
    Scale,
    Model,
    Date,
    Seed,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Segment {
    Literal(String),
    Part(PatternPart),
}

pub struct PatternValues<'a> {
    pub task: &'a str,
    pub scale: &'a str,
    pub model: &'a str,
    pub date: &'a str,
    pub seed: &'a str,
}

fn is_separator(ch: char) -> bool {
    matches!(ch, '_' | '-' | ' ' | '.')
}

/// Today's local calendar date formatted as `YYYY-MM-DD`.
pub fn local_date_yyyy_mm_dd() -> String {
    #[cfg(unix)]
    {
        // SAFETY: `time` and `localtime_r` write only to valid stack storage.
        unsafe {
            let now = libc::time(std::ptr::null_mut());
            let mut tm: libc::tm = std::mem::zeroed();
            if !libc::localtime_r(&now, &mut tm).is_null() {
                return format!(
                    "{:04}-{:02}-{:02}",
                    tm.tm_year + 1900,
                    tm.tm_mon + 1,
                    tm.tm_mday
                );
            }
        }
    }
    #[cfg(windows)]
    {
        #[repr(C)]
        struct SystemTimeWin {
            w_year: u16,
            w_month: u16,
            w_day_of_week: u16,
            w_day: u16,
            w_hour: u16,
            w_minute: u16,
            w_second: u16,
            w_milliseconds: u16,
        }
        unsafe extern "system" {
            fn GetLocalTime(lp_system_time: *mut SystemTimeWin);
        }
        let mut st = SystemTimeWin {
            w_year: 0,
            w_month: 0,
            w_day_of_week: 0,
            w_day: 0,
            w_hour: 0,
            w_minute: 0,
            w_second: 0,
            w_milliseconds: 0,
        };
        // SAFETY: `st` is a valid out-pointer for Win32 `GetLocalTime`.
        unsafe {
            GetLocalTime(&mut st);
        }
        if st.w_year > 0 {
            return format!("{:04}-{:02}-{:02}", st.w_year, st.w_month, st.w_day);
        }
    }
    #[allow(unreachable_code)]
    utc_date_fallback(std::time::SystemTime::now())
}

fn utc_date_fallback(now: std::time::SystemTime) -> String {
    let seconds = now
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |since| since.as_secs());
    let days = (seconds / 86_400) as i64;
    let shifted = days + 719_468;
    let era = shifted.div_euclid(146_097);
    let day_of_era = shifted.rem_euclid(146_097);
    let year_of_era =
        (day_of_era - day_of_era / 1_460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_index = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * month_index + 2) / 5 + 1;
    let month = if month_index < 10 {
        month_index + 3
    } else {
        month_index - 9
    };
    let year = year_of_era + era * 400 + i64::from(month <= 2);
    format!("{year:04}-{month:02}-{day:02}")
}

/// Parse and validate syntax of a non-empty file-name pattern.
pub fn parse_pattern(pattern: &str) -> Result<Vec<Segment>, String> {
    for ch in pattern.chars() {
        if matches!(ch, '/' | '\\' | ':' | '*' | '?' | '"' | '<' | '>' | '|') {
            return Err(format!("A file name can't contain {ch}"));
        }
        if ch.is_control() {
            return Err("A file name can't contain control characters.".into());
        }
    }

    let mut segments = Vec::new();
    let mut literal_start = 0;
    let mut chars = pattern.char_indices().peekable();
    while let Some((index, ch)) = chars.next() {
        if ch == '}' {
            return Err("A part needs both braces, like {name}.".into());
        }
        if ch == '{' {
            if index > literal_start {
                segments.push(Segment::Literal(pattern[literal_start..index].to_owned()));
            }
            let token_start = index + 1;
            let mut token_end = None;
            for (inner_index, inner_ch) in chars.by_ref() {
                if inner_ch == '{' {
                    return Err("A part needs both braces, like {name}.".into());
                }
                if inner_ch == '}' {
                    token_end = Some(inner_index);
                    break;
                }
            }
            let Some(end) = token_end else {
                return Err("A part needs both braces, like {name}.".into());
            };
            let token = &pattern[token_start..end];
            if token.is_empty() {
                return Err("A part needs both braces, like {name}.".into());
            }
            let part = match token {
                "name" => PatternPart::Name,
                "task" => PatternPart::Task,
                "scale" => PatternPart::Scale,
                "model" => PatternPart::Model,
                "date" => PatternPart::Date,
                "seed" => PatternPart::Seed,
                other => return Err(format!("{{{other}}} is not a part.")),
            };
            segments.push(Segment::Part(part));
            literal_start = end + 1;
        }
    }
    if literal_start < pattern.len() {
        segments.push(Segment::Literal(pattern[literal_start..].to_owned()));
    }

    if pattern.ends_with(['.', ' ']) {
        return Err("A name can't end with a dot or a space.".into());
    }

    Ok(segments)
}

/// Render parsed segments into a base file name (before tags, counter and extension).
/// Collapses an adjacent separator run (`_`, `-`, space or `.`) from surrounding literals
/// when a part is empty, trims stray leading/trailing literal separators, and preserves
/// separators that belong to a non-empty part value (such as camera stems like `_DSC1234`).
pub fn render_base(segments: &[Segment], name_stem: &str, values: &PatternValues<'_>) -> String {
    let mut chunks: Vec<(bool, String)> = Vec::new();
    let mut drop_leading_sep = false;

    for segment in segments {
        match segment {
            Segment::Literal(text) => {
                let mut slice = text.as_str();
                if drop_leading_sep {
                    slice = slice.trim_start_matches(is_separator);
                    drop_leading_sep = false;
                }
                if !slice.is_empty() {
                    chunks.push((true, slice.to_owned()));
                }
            }
            Segment::Part(part) => {
                let value = match part {
                    PatternPart::Name => name_stem,
                    PatternPart::Task => values.task,
                    PatternPart::Scale => values.scale,
                    PatternPart::Model => values.model,
                    PatternPart::Date => values.date,
                    PatternPart::Seed => values.seed,
                };
                if value.is_empty() {
                    if let Some((true, prev)) = chunks
                        .last_mut()
                        .filter(|(is_literal, prev)| *is_literal && prev.ends_with(is_separator))
                    {
                        let trimmed_len = prev.trim_end_matches(is_separator).len();
                        prev.truncate(trimmed_len);
                        if prev.is_empty() {
                            chunks.pop();
                        }
                    } else {
                        drop_leading_sep = true;
                    }
                } else {
                    drop_leading_sep = false;
                    chunks.push((false, value.to_owned()));
                }
            }
        }
    }

    while let Some((true, first)) = chunks.first_mut() {
        let trimmed = first.trim_start_matches(is_separator);
        if trimmed.len() == first.len() {
            break;
        }
        if trimmed.is_empty() {
            chunks.remove(0);
        } else {
            *first = trimmed.to_owned();
            break;
        }
    }

    while let Some((true, last)) = chunks.last_mut() {
        let trimmed_len = last.trim_end_matches(is_separator).len();
        if trimmed_len == last.len() {
            break;
        }
        if trimmed_len == 0 {
            chunks.pop();
        } else {
            last.truncate(trimmed_len);
            break;
        }
    }

    let out: String = chunks.into_iter().map(|(_, text)| text).collect();
    if out.is_empty() {
        "output".to_owned()
    } else {
        out
    }
}

pub fn has_part(segments: &[Segment], target: PatternPart) -> bool {
    segments
        .iter()
        .any(|segment| matches!(segment, Segment::Part(part) if *part == target))
}

/// If `base` (up to its first `.`) is a reserved Windows device name, returns the
/// uppercase device stem (e.g. `"CON"`). Checked on every system so shared folders
/// never receive files Windows cannot open.
pub fn reserved_windows_name(base: &str) -> Option<String> {
    let stem = base
        .split('.')
        .next()
        .unwrap_or_default()
        .trim_end_matches(' ')
        .to_ascii_uppercase();
    let is_reserved = matches!(
        stem.as_str(),
        "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
    ) || ["COM", "LPT"].iter().any(|prefix| {
        stem.strip_prefix(prefix).is_some_and(|number| {
            matches!(
                number,
                "0" | "1"
                    | "2"
                    | "3"
                    | "4"
                    | "5"
                    | "6"
                    | "7"
                    | "8"
                    | "9"
                    | "\u{b9}"
                    | "\u{b2}"
                    | "\u{b3}"
            )
        })
    });
    is_reserved.then_some(stem)
}

/// Marks a reserved Windows device name right after its stem: `con.edit` becomes `con_.edit`.
/// A mark at the end (`con.edit_`) would leave `con` before the first dot, which Windows
/// still opens as the device instead of a file.
fn mark_reserved(base: &mut String) {
    if reserved_windows_name(base).is_some() {
        let at = base.find('.').unwrap_or(base.len());
        base.insert(at, '_');
    }
}

fn nfd_utf16_units(text: &str) -> usize {
    use unicode_normalization::UnicodeNormalization;
    text.nfd().map(char::len_utf16).sum()
}

fn fits_limits(candidate: &str, max_bytes: usize, room_units: Option<usize>) -> bool {
    candidate.len() <= max_bytes
        && nfd_utf16_units(candidate) <= max_bytes
        && room_units.is_none_or(|room| candidate.encode_utf16().count() <= room)
}

pub struct RenderOptions<'a> {
    pub model_id: &'a str,
    pub name_by_model: bool,
    pub task: &'a str,
    pub suffix_after_base: &'a str,
    pub room_units: Option<usize>,
    pub sanitize_reserved: bool,
}

/// Render a full file name (`{rendered}{extra_suffix}`) fitting within `MAX_FILE_NAME_BYTES`
/// and `room_units` (Windows path limit), shortening `{name}` first.
pub fn render_fitted(
    segments: &[Segment],
    stem: &str,
    values: &PatternValues<'_>,
    options: &RenderOptions<'_>,
) -> String {
    let mut model_tail = String::new();
    if options.name_by_model && options.task != "video" && !has_part(segments, PatternPart::Model) {
        model_tail.push('_');
        model_tail.push_str(&model_slug(options.model_id));
    }
    let full_tail = format!("{model_tail}{}", options.suffix_after_base);

    let make_candidate = |stem_slice: &str| {
        let mut base = render_base(segments, stem_slice, values);
        if options.sanitize_reserved {
            mark_reserved(&mut base);
        }
        format!("{base}{full_tail}")
    };

    let full = make_candidate(stem);
    if fits_limits(&full, MAX_FILE_NAME_BYTES, options.room_units) {
        return full;
    }

    if has_part(segments, PatternPart::Name) {
        let mut boundaries: Vec<usize> = stem.char_indices().map(|(idx, _)| idx).collect();
        boundaries.push(stem.len());
        let mut low = 0usize;
        let mut high = boundaries.len() - 1;
        let mut best: Option<String> = None;
        while low <= high {
            let mid = (low + high) / 2;
            let candidate = make_candidate(&stem[..boundaries[mid]]);
            if fits_limits(&candidate, MAX_FILE_NAME_BYTES, options.room_units) {
                best = Some(candidate);
                low = mid + 1;
            } else if mid == 0 {
                break;
            } else {
                high = mid - 1;
            }
        }
        if let Some(fitted) = best {
            return fitted;
        }
    }

    // Without `{name}` (or when fixed parts alone exceed the limit), truncate the base
    // rather than producing an OS-invalid filename at job-creation time.
    let mut base = render_base(segments, "", values);
    if options.sanitize_reserved {
        mark_reserved(&mut base);
    }
    let trimmed = fit_stem(&base, MAX_FILE_NAME_BYTES.saturating_sub(full_tail.len()));
    let trimmed = match options.room_units {
        Some(room) => fit_stem_units(
            trimmed,
            room.saturating_sub(full_tail.encode_utf16().count()),
        ),
        None => trimmed,
    };
    format!("{trimmed}{full_tail}")
}

/// Validate a pattern in `preview_output_name` against the exact target name constraints.
pub fn preview_render(
    pattern: &str,
    stem: &str,
    values: &PatternValues<'_>,
    tag_and_extension: &str,
    room_units: Option<usize>,
) -> Result<String, String> {
    let segments = parse_pattern(pattern)?;
    let base = render_base(&segments, stem, values);
    if let Some(reserved) = reserved_windows_name(&base) {
        return Err(format!("{reserved} is a reserved name on Windows."));
    }

    let has_name = has_part(&segments, PatternPart::Name);
    if has_name {
        let min_base = render_base(&segments, "x", values);
        let min_full = format!("{min_base}{tag_and_extension}");
        if !fits_limits(&min_full, MAX_FILE_NAME_BYTES, room_units) {
            return Err("This name is too long.".into());
        }
    } else {
        let full = format!("{base}{tag_and_extension}");
        if !fits_limits(&full, MAX_FILE_NAME_BYTES, room_units) {
            return Err("This name is too long.".into());
        }
    }

    Ok(render_fitted(
        &segments,
        stem,
        values,
        &RenderOptions {
            model_id: "",
            name_by_model: false,
            task: "",
            suffix_after_base: tag_and_extension,
            room_units,
            sanitize_reserved: false,
        },
    ))
}

/// Validate a saved pattern in `UiSettings` (without a specific photo).
pub fn validate_for_settings(pattern: &str) -> Result<(), String> {
    if pattern.is_empty() {
        return Ok(());
    }
    let segments = parse_pattern(pattern)?;
    let sample = PatternValues {
        task: "upscaled",
        scale: "4x",
        model: "localsr-quick-x4-v1",
        date: "2026-12-08",
        seed: "42",
    };
    let base = render_base(&segments, "Photo", &sample);
    if let Some(reserved) = reserved_windows_name(&base) {
        return Err(format!("{reserved} is a reserved name on Windows."));
    }
    let ext = ".png";
    if has_part(&segments, PatternPart::Name) {
        let min_full = format!("{}{ext}", render_base(&segments, "x", &sample));
        if !fits_limits(&min_full, MAX_FILE_NAME_BYTES, None) {
            return Err("This name is too long.".into());
        }
    } else {
        let full = format!("{base}{ext}");
        if !fits_limits(&full, MAX_FILE_NAME_BYTES, None) {
            return Err("This name is too long.".into());
        }
    }
    Ok(())
}

/// Bytes/units after `{name}` (or full rendered length when `{name}` is absent), for
/// `check_room_for_ending` on Windows.
pub fn room_check_ending_units(
    pattern: &str,
    values: &PatternValues<'_>,
    model_id: &str,
    name_by_model: bool,
    task: &str,
    tag_and_extension: &str,
) -> usize {
    let Ok(segments) = parse_pattern(pattern) else {
        return MIN_STEM_UNITS + tag_and_extension.len();
    };
    let mut model_tail = String::new();
    if name_by_model && task != "video" && !has_part(&segments, PatternPart::Model) {
        model_tail.push('_');
        model_tail.push_str(&model_slug(model_id));
    }
    let full_tail = format!("{model_tail}{tag_and_extension}");
    if has_part(&segments, PatternPart::Name) {
        let min_base = render_base(&segments, "x", values);
        min_base.encode_utf16().count().saturating_sub(1) + full_tail.encode_utf16().count()
    } else {
        let base = render_base(&segments, "", values);
        base.encode_utf16().count() + full_tail.encode_utf16().count()
    }
}

/// Helper for `path_room` when `output_directory` is non-empty and a Windows path limit applies.
pub fn preview_room(output_directory: &str, path_limit: Option<usize>) -> Option<usize> {
    let limit = path_limit?;
    let trimmed = output_directory.trim();
    if trimmed.is_empty() {
        return None;
    }
    Some(path_room(std::path::Path::new(trimmed), limit))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_values<'a>() -> PatternValues<'a> {
        PatternValues {
            task: "upscaled",
            scale: "4x",
            model: "localsr-quick-x4-v1",
            date: "2026-12-08",
            seed: "",
        }
    }

    #[test]
    fn parses_valid_parts_and_rejects_bad_syntax_and_chars() {
        let parsed = parse_pattern("{name}_{scale}_{model}_{date}").unwrap();
        assert_eq!(parsed.len(), 7);
        assert_eq!(
            parse_pattern("{name}_{feature}/{date}").unwrap_err(),
            "A file name can't contain /"
        );
        assert_eq!(
            parse_pattern("{name}_{feature}").unwrap_err(),
            "{feature} is not a part."
        );
        assert_eq!(
            parse_pattern("{name").unwrap_err(),
            "A part needs both braces, like {name}."
        );
        assert_eq!(
            parse_pattern("name}").unwrap_err(),
            "A part needs both braces, like {name}."
        );
        assert_eq!(
            parse_pattern("{name_{scale}}").unwrap_err(),
            "A part needs both braces, like {name}."
        );
        assert_eq!(
            parse_pattern("{name}.").unwrap_err(),
            "A name can't end with a dot or a space."
        );
        assert_eq!(
            parse_pattern("{name} ").unwrap_err(),
            "A name can't end with a dot or a space."
        );
    }

    #[test]
    fn empty_parts_drop_one_adjacent_separator_and_trim_edges() {
        let values = sample_values();
        let p = parse_pattern("{name}_{task}_{scale}_{seed}").unwrap();
        assert_eq!(render_base(&p, "Cliffs", &values), "Cliffs_upscaled_4x");

        let leading = parse_pattern("{seed}_{name}").unwrap();
        assert_eq!(render_base(&leading, "Cliffs", &values), "Cliffs");

        let edit_values = PatternValues {
            task: "edit",
            scale: "",
            model: "qwen-edit-2511-q4-k-m",
            date: "2026-12-08",
            seed: "42",
        };
        let p2 = parse_pattern("{name}_{task}_{scale}_{seed}").unwrap();
        assert_eq!(render_base(&p2, "Cliffs", &edit_values), "Cliffs_edit_42");

        let restore_values = PatternValues {
            task: "denoised",
            scale: "",
            model: "scunet",
            date: "2026-12-08",
            seed: "",
        };
        let dot_sep = parse_pattern("{name}.{scale}.{seed}").unwrap();
        assert_eq!(render_base(&dot_sep, "Cliffs", &restore_values), "Cliffs");

        let space_sep = parse_pattern("{name} - {scale}").unwrap();
        assert_eq!(render_base(&space_sep, "Cliffs", &restore_values), "Cliffs");
    }

    #[test]
    fn preserves_leading_underscore_camera_stems_and_collapses_spaced_dash_separators() {
        let values = sample_values();
        let camera = parse_pattern("{name}_{scale}").unwrap();
        assert_eq!(render_base(&camera, "_DSC1234", &values), "_DSC1234_4x");

        let leading_empty = parse_pattern("{seed}_{name}").unwrap();
        assert_eq!(render_base(&leading_empty, "_DSC1234", &values), "_DSC1234");

        let no_scale = PatternValues {
            scale: "",
            ..sample_values()
        };
        let spaced_dash = parse_pattern("{name} - {scale} - {date}").unwrap();
        assert_eq!(
            render_base(&spaced_dash, "Cliffs", &no_scale),
            "Cliffs - 2026-12-08"
        );

        let two_empty = parse_pattern("{name} - {scale} - {seed} - {date}").unwrap();
        assert_eq!(
            render_base(&two_empty, "Cliffs", &no_scale),
            "Cliffs - 2026-12-08"
        );

        let leading_spaced_dash = parse_pattern("{scale} - {name}").unwrap();
        assert_eq!(
            render_base(&leading_spaced_dash, "_DSC1234", &no_scale),
            "_DSC1234"
        );
    }

    #[test]
    fn refuses_reserved_windows_names_and_too_long_patterns() {
        let values = sample_values();
        assert_eq!(
            preview_render("CON", "Cliffs", &values, ".png", None).unwrap_err(),
            "CON is a reserved name on Windows."
        );
        assert_eq!(
            preview_render("nul.{task}", "Cliffs", &values, ".png", None).unwrap_err(),
            "NUL is a reserved name on Windows."
        );
        assert_eq!(
            preview_render(&"a".repeat(252), "Cliffs", &values, ".png", None).unwrap_err(),
            "This name is too long."
        );
        assert_eq!(
            preview_render(
                &format!("{{name}}_{}", "a".repeat(250)),
                "Cliffs",
                &values,
                ".png",
                None
            )
            .unwrap_err(),
            "This name is too long."
        );
    }

    #[test]
    fn reserved_device_names_are_marked_before_the_first_dot() {
        let render = |pattern: &str, stem: &str, scale: &str| {
            let values = PatternValues {
                scale,
                ..sample_values()
            };
            render_fitted(
                &parse_pattern(pattern).unwrap(),
                stem,
                &values,
                &RenderOptions {
                    model_id: "hat_s_x4",
                    name_by_model: false,
                    task: "upscale",
                    suffix_after_base: ".png",
                    room_units: None,
                    sanitize_reserved: true,
                },
            )
        };
        // `con.upscaled_.png` would still open the console on Windows.
        assert_eq!(render("{name}.{task}", "con", "4x"), "con_.upscaled.png");
        assert_eq!(render("{name}", "NUL", "4x"), "NUL_.png");
        assert_eq!(render("{name}", "com1.1", "4x"), "com1_.1.png");
        // An empty part can leave a reserved stem that the saved pattern did not show.
        assert_eq!(
            render("con {scale}.{date}", "Cliffs", ""),
            "con_.2026-12-08.png"
        );
        assert_eq!(
            render("con {scale}.{date}", "Cliffs", "4x"),
            "con 4x.2026-12-08.png"
        );
        for name in [
            "con_.upscaled.png",
            "NUL_.png",
            "com1_.1.png",
            "con_.2026-12-08.png",
        ] {
            assert!(reserved_windows_name(name).is_none(), "{name}");
        }
    }

    #[test]
    fn name_by_model_adds_model_only_when_pattern_lacks_it() {
        let values = sample_values();
        let without = parse_pattern("{name}_{task}").unwrap();
        assert_eq!(
            render_fitted(
                &without,
                "Cliffs",
                &values,
                &RenderOptions {
                    model_id: "hat_s_x4",
                    name_by_model: true,
                    task: "upscale",
                    suffix_after_base: ".png",
                    room_units: None,
                    sanitize_reserved: true,
                },
            ),
            "Cliffs_upscaled_hat-s-x4.png"
        );
        let with = parse_pattern("{name}_{model}").unwrap();
        assert_eq!(
            render_fitted(
                &with,
                "Cliffs",
                &values,
                &RenderOptions {
                    model_id: "hat_s_x4",
                    name_by_model: true,
                    task: "upscale",
                    suffix_after_base: ".png",
                    room_units: None,
                    sanitize_reserved: true,
                },
            ),
            "Cliffs_localsr-quick-x4-v1.png"
        );
    }

    #[test]
    fn long_source_stem_is_shortened_first_for_filesystem_and_windows_limit() {
        let values = sample_values();
        let segments = parse_pattern("{date}_{name}_{model}").unwrap();
        let long_stem = "a".repeat(250);
        let rendered = render_fitted(
            &segments,
            &long_stem,
            &values,
            &RenderOptions {
                model_id: "localsr_quick_x4_v1",
                name_by_model: false,
                task: "upscale",
                suffix_after_base: ".png",
                room_units: Some(90),
                sanitize_reserved: true,
            },
        );
        assert!(rendered.encode_utf16().count() <= 90, "{rendered}");
        assert!(rendered.starts_with("2026-12-08_aaa"));
        assert!(rendered.ends_with("_localsr-quick-x4-v1.png"));
    }
}

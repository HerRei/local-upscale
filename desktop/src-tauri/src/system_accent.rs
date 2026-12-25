use serde::Serialize;

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct SystemAccent {
    pub light: String,
    pub dark: String,
}

/// Maps `AppleAccentColor` numbers (measured from `NSColor.controlAccentColor` on macOS)
/// to their light and dark sRGB hex strings.
#[cfg(any(target_os = "macos", test))]
pub fn accent_pair(value: Option<i64>) -> Option<(&'static str, &'static str)> {
    match value {
        None => None,
        Some(-1) => Some(("#989898", "#8c8c8c")),
        Some(0) => Some(("#e0383e", "#ff5257")),
        Some(1) => Some(("#f7821b", "#f7821b")),
        Some(2) => Some(("#ffc726", "#ffc600")),
        Some(3) => Some(("#62ba46", "#62ba46")),
        Some(4) => Some(("#007aff", "#0a84ff")),
        Some(5) => Some(("#953d96", "#a550a7")),
        Some(6) => Some(("#f74f9e", "#f74f9e")),
        Some(_) => None,
    }
}

#[cfg(target_os = "macos")]
async fn read_macos_accent() -> Option<SystemAccent> {
    let output = tokio::task::spawn_blocking(|| {
        std::process::Command::new("/usr/bin/defaults")
            .args(["read", "-g", "AppleAccentColor"])
            .output()
    })
    .await
    .ok()?
    .ok()?;
    if !output.status.success() {
        // When `AppleAccentColor` is unset, macOS uses the standard Multicolor / Blue accent.
        return Some(SystemAccent {
            light: "#007aff".into(),
            dark: "#0a84ff".into(),
        });
    }
    let parsed = String::from_utf8_lossy(&output.stdout)
        .trim()
        .parse::<i64>()
        .ok()?;
    let (light, dark) = accent_pair(Some(parsed))?;
    Some(SystemAccent {
        light: light.into(),
        dark: dark.into(),
    })
}

#[cfg(any(target_os = "windows", test))]
fn parse_windows_dwm_dword(stdout: &str) -> Option<SystemAccent> {
    // `reg query "HKCU\Software\Microsoft\Windows\DWM" /v AccentColor` prints e.g.:
    //     AccentColor    REG_DWORD    0xffd47800
    // DWM stores ABGR (`0xAABBGGRR`), where low byte is red.
    for token in stdout.split_whitespace() {
        if let Some(hex_digits) = token
            .strip_prefix("0x")
            .or_else(|| token.strip_prefix("0X"))
        {
            if let Ok(raw) = u32::from_str_radix(hex_digits, 16) {
                let r = (raw & 0xff) as u8;
                let g = ((raw >> 8) & 0xff) as u8;
                let b = ((raw >> 16) & 0xff) as u8;
                if (r, g, b) == (0, 0, 0) || (r, g, b) == (255, 255, 255) {
                    return None;
                }
                let hex = format!("#{r:02x}{g:02x}{b:02x}");
                return Some(SystemAccent {
                    light: hex.clone(),
                    dark: hex,
                });
            }
        }
    }
    None
}

#[cfg(target_os = "windows")]
async fn read_windows_accent() -> Option<SystemAccent> {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    let output = tokio::task::spawn_blocking(|| {
        std::process::Command::new("reg")
            .args([
                "query",
                r"HKCU\Software\Microsoft\Windows\DWM",
                "/v",
                "AccentColor",
            ])
            .creation_flags(CREATE_NO_WINDOW)
            .output()
    })
    .await
    .ok()?
    .ok()?;
    if !output.status.success() {
        return None;
    }
    parse_windows_dwm_dword(&String::from_utf8_lossy(&output.stdout))
}

#[cfg(any(target_os = "linux", test))]
fn gnome_accent_pair(raw: &str) -> Option<(&'static str, &'static str)> {
    match raw.trim().trim_matches('\'').trim_matches('"') {
        "blue" => Some(("#1c71d8", "#3584e4")),
        "teal" => Some(("#16828d", "#2190a4")),
        "green" => Some(("#2ec27e", "#33d17a")),
        "yellow" => Some(("#c88800", "#e5a50a")),
        "orange" => Some(("#e66100", "#ff7800")),
        "red" => Some(("#c01c28", "#e01b24")),
        "pink" => Some(("#c061cb", "#d56199")),
        "purple" => Some(("#813d9c", "#9141ac")),
        "slate" => Some(("#5e5c64", "#6f8396")),
        _ => None,
    }
}

#[cfg(any(target_os = "linux", test))]
fn parse_kde_accent(contents: &str) -> Option<SystemAccent> {
    for line in contents.lines() {
        let trimmed = line.trim();
        if let Some(rest) = trimmed.strip_prefix("AccentColor=") {
            let parts: Vec<u8> = rest
                .split(',')
                .filter_map(|p| p.trim().parse::<u8>().ok())
                .collect();
            if parts.len() >= 3 {
                let (r, g, b) = (parts[0], parts[1], parts[2]);
                if (r, g, b) == (0, 0, 0) || (r, g, b) == (255, 255, 255) {
                    return None;
                }
                let hex = format!("#{r:02x}{g:02x}{b:02x}");
                return Some(SystemAccent {
                    light: hex.clone(),
                    dark: hex,
                });
            }
        }
    }
    None
}

#[cfg(target_os = "linux")]
async fn read_linux_accent() -> Option<SystemAccent> {
    tokio::task::spawn_blocking(|| {
        if let Ok(out) = crate::host_open::host_command("gsettings")
            .args(["get", "org.gnome.desktop.interface", "accent-color"])
            .output()
        {
            if out.status.success() {
                if let Some((light, dark)) =
                    gnome_accent_pair(&String::from_utf8_lossy(&out.stdout))
                {
                    return Some(SystemAccent {
                        light: light.into(),
                        dark: dark.into(),
                    });
                }
            }
        }
        if let Ok(home) = std::env::var("HOME") {
            let kdeglobals = std::path::Path::new(&home).join(".config/kdeglobals");
            if let Ok(contents) = std::fs::read_to_string(kdeglobals) {
                if let Some(accent) = parse_kde_accent(&contents) {
                    return Some(accent);
                }
            }
        }
        None
    })
    .await
    .ok()?
}

#[tauri::command]
pub async fn system_accent() -> Option<SystemAccent> {
    #[cfg(target_os = "macos")]
    {
        read_macos_accent().await
    }
    #[cfg(target_os = "windows")]
    {
        read_windows_accent().await
    }
    #[cfg(target_os = "linux")]
    {
        read_linux_accent().await
    }
    #[cfg(not(any(target_os = "macos", target_os = "windows", target_os = "linux")))]
    {
        None
    }
}

#[cfg(test)]
mod tests {
    use super::{accent_pair, gnome_accent_pair, parse_kde_accent, parse_windows_dwm_dword};

    #[test]
    fn maps_macos_accent_numbers() {
        assert_eq!(accent_pair(None), None);
        assert_eq!(accent_pair(Some(-1)), Some(("#989898", "#8c8c8c")));
        assert_eq!(accent_pair(Some(0)), Some(("#e0383e", "#ff5257")));
        assert_eq!(accent_pair(Some(1)), Some(("#f7821b", "#f7821b")));
        assert_eq!(accent_pair(Some(2)), Some(("#ffc726", "#ffc600")));
        assert_eq!(accent_pair(Some(3)), Some(("#62ba46", "#62ba46")));
        assert_eq!(accent_pair(Some(4)), Some(("#007aff", "#0a84ff")));
        assert_eq!(accent_pair(Some(5)), Some(("#953d96", "#a550a7")));
        assert_eq!(accent_pair(Some(6)), Some(("#f74f9e", "#f74f9e")));
        assert_eq!(accent_pair(Some(9)), None);
    }

    #[test]
    fn parses_windows_and_linux_accents() {
        let win =
            parse_windows_dwm_dword("    AccentColor    REG_DWORD    0xffd47800\r\n").unwrap();
        assert_eq!(win.dark, "#0078d4");
        assert_eq!(gnome_accent_pair("'teal'\n"), Some(("#16828d", "#2190a4")));
        let kde = parse_kde_accent("[General]\nAccentColor=233,84,32\n").unwrap();
        assert_eq!(kde.dark, "#e95420");
    }
}

use std::collections::{BTreeMap, HashMap};

const MAX_ENTRIES: usize = 256;
const MAX_KEY_LEN: usize = 128;
const MAX_VALUE_LEN: usize = 2048;

/// Localized UI labels sent by the frontend for native menus, tray, dialogs, and notifications.
/// Empty or missing keys fall back to their compile-time English defaults.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct NativeStrings {
    values: BTreeMap<String, String>,
    generation: u64,
}

fn valid_key(key: &str) -> bool {
    !key.is_empty()
        && key.len() <= MAX_KEY_LEN
        && key
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-'))
}

impl NativeStrings {
    #[cfg(test)]
    pub fn from_pairs(pairs: &[(&str, &str)]) -> Self {
        let mut store = Self::default();
        let map = pairs
            .iter()
            .map(|(k, v)| ((*k).to_owned(), (*v).to_owned()))
            .collect();
        store.update(map);
        store
    }

    /// Replace stored overrides from the frontend's active locale bundle.
    /// Returns `true` when the effective map changed.
    pub fn update(&mut self, incoming: HashMap<String, String>) -> bool {
        let mut next = BTreeMap::new();
        for (key, value) in incoming {
            if next.len() >= MAX_ENTRIES {
                break;
            }
            if !valid_key(&key) || value.is_empty() || value.len() > MAX_VALUE_LEN {
                continue;
            }
            next.insert(key, value);
        }
        if next == self.values {
            return false;
        }
        self.values = next;
        self.generation = self.generation.wrapping_add(1);
        true
    }

    pub fn generation(&self) -> u64 {
        self.generation
    }

    pub fn contains(&self, key: &str) -> bool {
        self.values.get(key).is_some_and(|value| !value.is_empty())
    }

    pub fn get<'a>(&'a self, key: &str, default: &'a str) -> &'a str {
        self.values
            .get(key)
            .filter(|value| !value.is_empty())
            .map(String::as_str)
            .unwrap_or(default)
    }

    /// Look up `key` (or `default`) and substitute `{{name}}` placeholders in a single pass.
    pub fn format(&self, key: &str, default: &str, vars: &[(&str, &str)]) -> String {
        let template = self.get(key, default);
        if vars.is_empty() || !template.contains("{{") {
            return template.to_owned();
        }
        let mut out = String::with_capacity(template.len());
        let mut rest = template;
        while let Some(start) = rest.find("{{") {
            out.push_str(&rest[..start]);
            let after_open = &rest[start + 2..];
            if let Some(end) = after_open.find("}}") {
                let name = &after_open[..end];
                if let Some((_, replacement)) = vars.iter().find(|(k, _)| *k == name) {
                    out.push_str(replacement);
                } else {
                    out.push_str(&rest[start..start + 2 + end + 2]);
                }
                rest = &after_open[end + 2..];
            } else {
                out.push_str(&rest[start..]);
                return out;
            }
        }
        out.push_str(rest);
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn falls_back_to_english_default_and_formats_in_single_pass() {
        let mut store = NativeStrings::default();
        assert_eq!(store.generation(), 0);
        assert_eq!(store.get("native.menu.file", "File"), "File");

        let changed = store.update(HashMap::from([
            ("native.menu.file".into(), "Ablage".into()),
            (
                "native.notification.fileReady".into(),
                "{{name}} ist fertig.".into(),
            ),
            ("invalid key!".into(), "ignored".into()),
            ("native.empty".into(), String::new()),
        ]));
        assert!(changed);
        assert_eq!(store.generation(), 1);
        assert_eq!(store.get("native.menu.file", "File"), "Ablage");
        assert_eq!(store.get("native.empty", "Fallback"), "Fallback");
        assert_eq!(
            store.format(
                "native.notification.fileReady",
                "{{name}} is ready.",
                &[("name", "{{other}}.png")]
            ),
            "{{other}}.png ist fertig."
        );

        // Identical update does not bump generation.
        let same = store.update(HashMap::from([
            ("native.menu.file".into(), "Ablage".into()),
            (
                "native.notification.fileReady".into(),
                "{{name}} ist fertig.".into(),
            ),
        ]));
        assert!(!same);
        assert_eq!(store.generation(), 1);
    }
}

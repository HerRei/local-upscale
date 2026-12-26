//! The window's state in revisions. The first answer holds the whole snapshot; later answers
//! hold only what changed since a revision the window already has: the top-level parts that
//! differ, and in the media and job lists only the items that differ (plus the new order when
//! items came, went or moved). A revision the host no longer remembers gets the whole snapshot
//! again, so a window that lost track (a reload, an answer it dropped) always recovers.
//!
//! Each part is compared by a hash of its JSON, so a change anywhere in the host's state shows
//! up without every place that changes state having to report it.

use std::collections::{HashMap, VecDeque};
use std::hash::Hasher;

use serde::Serialize;
use serde_json::{Map, Value};

use crate::error::AppResult;
use crate::types::AppSnapshot;

/// How many recent revisions the host can answer from; refreshes that overlap need a few.
const KEPT_REVISIONS: usize = 8;

/// The two lists that are sent item by item; every item has an `id`.
const LISTS: [&str; 2] = ["media", "jobs"];

#[derive(Default)]
pub struct SnapshotLedger {
    last: u64,
    recent: VecDeque<(u64, Prints)>,
}

#[derive(Clone, Debug, Default, PartialEq)]
struct Prints {
    sections: HashMap<String, u64>,
    lists: HashMap<&'static str, ListPrints>,
}

#[derive(Clone, Debug, Default, PartialEq)]
struct ListPrints {
    order: Vec<String>,
    items: HashMap<String, u64>,
}

/// What the window needs to bring its copy from `since` to `revision`.
#[derive(Debug, Serialize)]
pub struct SnapshotChanges {
    pub revision: u64,
    pub since: u64,
    /// Every part is included: the window replaces its copy instead of merging.
    pub full: bool,
    /// The top-level parts (other than the media and job lists) that changed, whole.
    pub sections: Map<String, Value>,
    /// Top-level parts the snapshot no longer has (an optional part that became empty).
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub removed: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub media: Option<ListChanges>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub jobs: Option<ListChanges>,
    /// The host's awake clock at this answer (`awake_clock.rs`): seconds that stop while the
    /// computer sleeps, so the window can time a queue run without the sleep even when its own
    /// timers stopped while hidden. Outside the snapshot, so it never moves the revision.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub awake_seconds: Option<f64>,
}

#[derive(Debug, Serialize)]
pub struct ListChanges {
    /// The ids in order, when items came, went or moved; otherwise the order is unchanged.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub order: Option<Vec<String>>,
    /// The items that are new or differ, whole.
    pub items: Vec<Value>,
}

/// Hashes JSON as it is written, without building the text.
struct HashWriter(std::collections::hash_map::DefaultHasher);

impl std::io::Write for HashWriter {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        self.0.write(bytes);
        Ok(bytes.len())
    }
    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

fn print(value: &Value) -> u64 {
    let mut writer = HashWriter(std::collections::hash_map::DefaultHasher::new());
    // Writing a `Value` into a sink that never fails cannot fail.
    let _ = serde_json::to_writer(&mut writer, value);
    writer.0.finish()
}

fn item_id(item: &Value) -> String {
    item.get("id")
        .and_then(Value::as_str)
        .unwrap_or_default()
        .to_owned()
}

fn list_prints(items: &[Value]) -> ListPrints {
    ListPrints {
        order: items.iter().map(item_id).collect(),
        items: items
            .iter()
            .map(|item| (item_id(item), print(item)))
            .collect(),
    }
}

impl SnapshotLedger {
    /// The changes from revision `since` (0 for none) to the state in `snapshot`.
    pub fn changes(&mut self, snapshot: &AppSnapshot, since: u64) -> AppResult<SnapshotChanges> {
        let Value::Object(mut fields) = serde_json::to_value(snapshot)? else {
            return Err(crate::error::AppError::Config(
                "the snapshot is not a JSON object".into(),
            ));
        };
        let mut lists: HashMap<&'static str, Vec<Value>> = HashMap::new();
        for name in LISTS {
            let items = match fields.remove(name) {
                Some(Value::Array(items)) => items,
                _ => Vec::new(),
            };
            lists.insert(name, items);
        }
        let prints = Prints {
            sections: fields
                .iter()
                .map(|(key, value)| (key.clone(), print(value)))
                .collect(),
            lists: lists
                .iter()
                .map(|(name, items)| (*name, list_prints(items)))
                .collect(),
        };
        // The revision moves only when something changed, so a refresh that finds nothing new
        // answers with the revision the window already has and nothing else.
        let revision = match self.recent.back() {
            Some((revision, last)) if *last == prints => *revision,
            _ => {
                self.last += 1;
                self.recent.push_back((self.last, prints.clone()));
                while self.recent.len() > KEPT_REVISIONS {
                    self.recent.pop_front();
                }
                self.last
            }
        };
        let base = (since != 0)
            .then(|| {
                self.recent
                    .iter()
                    .find(|(kept, _)| *kept == since)
                    .map(|(_, base)| base)
            })
            .flatten();
        let Some(base) = base else {
            let mut whole = |name: &'static str| {
                let items = lists.remove(name).unwrap_or_default();
                Some(ListChanges {
                    order: Some(items.iter().map(item_id).collect()),
                    items,
                })
            };
            let media = whole("media");
            let jobs = whole("jobs");
            return Ok(SnapshotChanges {
                revision,
                since: 0,
                full: true,
                sections: fields,
                removed: Vec::new(),
                media,
                jobs,
                awake_seconds: crate::awake_clock::awake_seconds(),
            });
        };
        let removed = base
            .sections
            .keys()
            .filter(|key| !prints.sections.contains_key(*key))
            .cloned()
            .collect();
        let sections = fields
            .into_iter()
            .filter(|(key, _)| base.sections.get(key) != prints.sections.get(key))
            .collect();
        let mut changed = |name: &'static str| {
            let items = lists.remove(name).unwrap_or_default();
            let now = &prints.lists[name];
            let before = base.lists.get(name).cloned().unwrap_or_default();
            let order = (before.order != now.order).then(|| now.order.clone());
            let items: Vec<Value> = items
                .into_iter()
                .filter(|item| {
                    let id = item_id(item);
                    before.items.get(&id) != now.items.get(&id)
                })
                .collect();
            (order.is_some() || !items.is_empty()).then_some(ListChanges { order, items })
        };
        let media = changed("media");
        let jobs = changed("jobs");
        Ok(SnapshotChanges {
            revision,
            since,
            full: false,
            sections,
            removed,
            media,
            jobs,
            awake_seconds: crate::awake_clock::awake_seconds(),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{paths::AppPaths, state::AppState};

    fn state_with_photos(count: usize) -> (tempfile::TempDir, AppState) {
        let directory = tempfile::tempdir().unwrap();
        let state = AppState::from_paths(AppPaths::under(directory.path())).unwrap();
        {
            let database = state.database.lock().unwrap();
            for index in 0..count {
                database
                    .insert_media(
                        &format!("m{index}"),
                        &format!("/in/photo-{index}.jpg"),
                        &format!("photo-{index}.jpg"),
                        "image",
                    )
                    .unwrap();
            }
        }
        (directory, state)
    }

    /// Applies an answer to a window copy the way the window does (`lib/snapshotChanges.ts`).
    fn apply(copy: &Value, changes: &SnapshotChanges) -> Value {
        let mut next = if changes.full {
            Map::new()
        } else {
            copy.as_object().unwrap().clone()
        };
        for (key, value) in &changes.sections {
            next.insert(key.clone(), value.clone());
        }
        for key in &changes.removed {
            next.remove(key);
        }
        for (name, list) in [("media", &changes.media), ("jobs", &changes.jobs)] {
            let Some(list) = list else { continue };
            let previous: Vec<Value> = if changes.full {
                Vec::new()
            } else {
                next[name].as_array().unwrap().clone()
            };
            let mut by_id: HashMap<String, Value> = previous
                .iter()
                .map(|item| (item_id(item), item.clone()))
                .collect();
            for item in &list.items {
                by_id.insert(item_id(item), item.clone());
            }
            let order = list
                .order
                .clone()
                .unwrap_or_else(|| previous.iter().map(item_id).collect());
            next.insert(
                name.into(),
                Value::Array(order.iter().map(|id| by_id[id].clone()).collect()),
            );
        }
        Value::Object(next)
    }

    #[test]
    fn every_answer_carries_the_awake_clock_without_moving_the_revision() {
        let (_directory, state) = state_with_photos(2);
        let mut ledger = SnapshotLedger::default();
        let first = ledger.changes(&state.snapshot().unwrap(), 0).unwrap();
        std::thread::sleep(std::time::Duration::from_millis(20));
        let same = ledger
            .changes(&state.snapshot().unwrap(), first.revision)
            .unwrap();

        assert_eq!(same.revision, first.revision);
        assert!(same.sections.is_empty() && same.media.is_none() && same.jobs.is_none());
        let (Some(before), Some(after)) = (first.awake_seconds, same.awake_seconds) else {
            panic!("no awake clock on this platform");
        };
        assert!(after > before, "{before} then {after}");
        let answer = serde_json::to_value(&same).unwrap();
        assert_eq!(answer["awake_seconds"].as_f64(), Some(after));
        assert!(
            serde_json::to_value(state.snapshot().unwrap()).unwrap()["runtime"]
                .get("awake_seconds")
                .is_none()
        );
    }

    #[test]
    fn the_first_answer_is_whole_and_later_ones_carry_only_what_changed() {
        let (_directory, state) = state_with_photos(30);
        let mut ledger = SnapshotLedger::default();
        let first = ledger.changes(&state.snapshot().unwrap(), 0).unwrap();
        assert!(first.full);
        assert_eq!(first.media.as_ref().unwrap().items.len(), 30);
        assert!(first.sections.contains_key("catalog"));
        let window = apply(&Value::Null, &first);
        assert_eq!(
            window,
            serde_json::to_value(state.snapshot().unwrap()).unwrap()
        );

        // Nothing changed: the same revision and nothing to send.
        let same = ledger
            .changes(&state.snapshot().unwrap(), first.revision)
            .unwrap();
        assert_eq!(same.revision, first.revision);
        assert!(!same.full);
        assert!(same.sections.is_empty() && same.media.is_none() && same.jobs.is_none());

        // Selecting a photo sends the two items whose selection changed, not the list or catalog.
        state.database.lock().unwrap().select_media("m7").unwrap();
        let selected = ledger
            .changes(&state.snapshot().unwrap(), first.revision)
            .unwrap();
        assert!(selected.revision > first.revision);
        assert!(!selected.sections.contains_key("catalog"));
        let media = selected.media.as_ref().unwrap();
        assert!(media.order.is_none());
        let ids: Vec<String> = media.items.iter().map(item_id).collect();
        assert!(ids.contains(&"m7".to_string()), "{ids:?}");
        assert!(ids.len() <= 2, "{ids:?}");
        let window = apply(&window, &selected);
        assert_eq!(
            window,
            serde_json::to_value(state.snapshot().unwrap()).unwrap()
        );
        let whole = serde_json::to_vec(&state.snapshot().unwrap())
            .unwrap()
            .len();
        let sent = serde_json::to_vec(&selected).unwrap().len();
        assert!(sent * 10 < whole, "{sent} of {whole} bytes");
    }

    #[test]
    fn removed_and_added_items_send_the_new_order() {
        let (_directory, state) = state_with_photos(5);
        let mut ledger = SnapshotLedger::default();
        let first = ledger.changes(&state.snapshot().unwrap(), 0).unwrap();
        let window = apply(&Value::Null, &first);
        {
            let database = state.database.lock().unwrap();
            database.remove_media_guarded("m2", &[]).unwrap();
            database
                .insert_media("m9", "/in/photo-9.jpg", "photo-9.jpg", "image")
                .unwrap();
        }
        let next = ledger
            .changes(&state.snapshot().unwrap(), first.revision)
            .unwrap();
        let media = next.media.as_ref().unwrap();
        assert!(media.order.is_some());
        assert_eq!(
            media.items.iter().map(item_id).collect::<Vec<_>>(),
            vec!["m9"]
        );
        assert_eq!(
            apply(&window, &next),
            serde_json::to_value(state.snapshot().unwrap()).unwrap()
        );
    }

    #[test]
    fn an_unknown_or_forgotten_revision_gets_the_whole_snapshot() {
        let (_directory, state) = state_with_photos(3);
        let mut ledger = SnapshotLedger::default();
        let first = ledger.changes(&state.snapshot().unwrap(), 0).unwrap();
        assert!(
            ledger
                .changes(&state.snapshot().unwrap(), 999)
                .unwrap()
                .full
        );
        for index in 0..(KEPT_REVISIONS + 2) {
            state
                .database
                .lock()
                .unwrap()
                .select_media(&format!("m{}", index % 3))
                .unwrap();
            ledger.changes(&state.snapshot().unwrap(), 0).unwrap();
        }
        let late = ledger
            .changes(&state.snapshot().unwrap(), first.revision)
            .unwrap();
        assert!(late.full);
        assert_eq!(
            apply(&Value::Null, &late),
            serde_json::to_value(state.snapshot().unwrap()).unwrap()
        );
    }

    #[test]
    fn a_part_that_disappears_is_named_as_removed() {
        let mut ledger = SnapshotLedger::default();
        let (_directory, state) = state_with_photos(1);
        let mut snapshot = state.snapshot().unwrap();
        snapshot.gpu_download_notice = Some("Download the GPU engine".into());
        let first = ledger.changes(&snapshot, 0).unwrap();
        snapshot.gpu_download_notice = None;
        let next = ledger.changes(&snapshot, first.revision).unwrap();
        assert_eq!(next.removed, vec!["gpu_download_notice".to_string()]);
        assert_eq!(
            apply(&apply(&Value::Null, &first), &next),
            serde_json::to_value(&snapshot).unwrap()
        );
    }
}

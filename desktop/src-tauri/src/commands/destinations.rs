use std::collections::{hash_map::Entry, BTreeMap, HashMap};

use super::*;
use crate::{
    types::{MediaItem, OutputFallbackKind, OutputFallbackNote, OutputLocation},
    verified_dir::{FileIdentity, VerifiedDirHandle},
};

#[derive(Clone)]
pub(super) struct JobDestination {
    pub path: PathBuf,
    pub identity: FileIdentity,
}

impl JobDestination {
    fn folder(path: PathBuf) -> AppResult<Self> {
        let directory = VerifiedDirHandle::open_existing(&path)
            .map_err(|error| crate::cancellation::output_dir_error(&path, error))?;
        Ok(Self {
            path,
            identity: directory.identity(),
        })
    }
}

/// The folders authorized for this press. Each job gets a final path built from
/// its entry before it is admitted. Beside folders never join the output registry.
pub(super) struct Destinations {
    pub by_media: HashMap<String, JobDestination>,
    active_ask: Option<PathBuf>,
    picked: Option<PathBuf>,
    fallbacks: Vec<OutputFallbackNote>,
}

impl Destinations {
    pub(super) fn resolve<'a>(
        state: &AppState,
        media: impl IntoIterator<Item = &'a MediaItem>,
        launch: &HashMap<String, VerifiedLaunchBinding>,
        from_launch: bool,
        section: bool,
        captured: &str,
        ask_pick: Option<&str>,
    ) -> AppResult<Self> {
        let (mode, stored) = {
            let settings = lock(&state.settings)?;
            (
                settings.output_location.unwrap_or_default(),
                settings.output_directory.clone(),
            )
        };
        let mut plan = Self {
            by_media: HashMap::new(),
            active_ask: None,
            picked: None,
            fallbacks: Vec::new(),
        };
        let section_folder = section
            .then(|| prepare_section_directory(state).and_then(JobDestination::folder))
            .transpose()?;
        let mut shared = None;
        let mut beside_folders = HashMap::<PathBuf, Option<JobDestination>>::new();
        let mut fallback_counts = BTreeMap::<OutputFallbackKind, u32>::new();

        for item in media {
            let launch_folder = launch
                .get(&item.id)
                .and_then(|binding| binding.folder.as_ref());
            let folder = if let Some(cache) = &section_folder {
                cache.clone()
            } else if let Some(verified) = launch_folder {
                JobDestination {
                    path: verified.path.clone(),
                    identity: verified.identity,
                }
            } else if !from_launch && mode == OutputLocation::Beside {
                let parent = state
                    .grants
                    .beside_output_parent(Path::new(&item.path), item.image_sequence)?;
                let destination = match beside_folders.entry(parent.clone()) {
                    Entry::Occupied(entry) => entry.into_mut(),
                    Entry::Vacant(entry) => {
                        let granted = match check_beside_folder(&parent) {
                            Ok(destination) => Some(destination),
                            Err(error) if cannot_write(&error) => None,
                            Err(error) => {
                                return Err(crate::cancellation::output_dir_error(&parent, error))
                            }
                        };
                        entry.insert(granted)
                    }
                };
                match destination {
                    Some(destination) => destination.clone(),
                    None => {
                        *fallback_counts
                            .entry(OutputFallbackKind::for_media(item))
                            .or_default() += 1;
                        shared_folder(state, &mut shared, &stored)?
                    }
                }
            } else if !from_launch && mode == OutputLocation::Ask {
                if shared.is_none() {
                    let (busy, active_ask) = lock(&state.database)?.active_run_destination()?;
                    let destination = if let Some(active) = active_ask {
                        // This session's native choice stays valid for this run after the
                        // stored folder changes. Use its exact path; a link cannot redirect it.
                        if fs::canonicalize(&active).ok().as_ref() != Some(&active)
                            || !active.is_dir()
                        {
                            return Err(AppError::Validation(format!(
                                "The output folder {} is no longer available.",
                                active.display()
                            )));
                        }
                        plan.active_ask = Some(active.clone());
                        JobDestination::folder(active)?
                    } else if busy {
                        prepare_job_output(state, &stored)?
                    } else {
                        let picked =
                            ask_pick
                                .filter(|path| !path.trim().is_empty())
                                .ok_or_else(|| {
                                    AppError::Validation(
                                        "Choose where to save before starting.".into(),
                                    )
                                })?;
                        let destination = prepare_job_output(state, picked)?;
                        plan.active_ask = Some(destination.path.clone());
                        plan.picked = Some(destination.path.clone());
                        destination
                    };
                    shared = Some(destination);
                }
                shared.as_ref().expect("Ask folder was resolved").clone()
            } else {
                let requested = if from_launch || captured.trim().is_empty() {
                    &stored
                } else {
                    captured
                };
                shared_folder(state, &mut shared, requested)?
            };
            plan.by_media.insert(item.id.clone(), folder);
        }

        if let Some(fallback) = shared {
            let folder = fallback.path.to_string_lossy();
            plan.fallbacks = fallback_counts
                .into_iter()
                .map(|(kind, count)| kind.note(count, folder.to_string()))
                .collect();
        }
        Ok(plan)
    }

    pub(super) fn remember_picker_choice(&self, state: &AppState) -> AppResult<()> {
        if let Some(picked) = &self.picked {
            let mut settings = lock(&state.settings)?.clone();
            let picked = picked.to_string_lossy();
            if settings.output_directory != picked {
                settings.output_directory = picked.into_owned();
                replace_settings(state, settings)?;
            }
        }
        Ok(())
    }

    pub(super) fn record(self, database: &crate::database::Database) {
        database.note_output_destinations(self.active_ask, self.fallbacks);
    }
}

fn shared_folder(
    state: &AppState,
    shared: &mut Option<JobDestination>,
    requested: &str,
) -> AppResult<JobDestination> {
    if let Some(destination) = shared {
        return Ok(destination.clone());
    }
    let destination = prepare_job_output(state, requested)?;
    *shared = Some(destination.clone());
    Ok(destination)
}

fn prepare_job_output(state: &AppState, requested: &str) -> AppResult<JobDestination> {
    let path = if requested.trim().is_empty() {
        &state.paths.default_output
    } else {
        Path::new(requested)
    };
    if !crate::grants::is_local_volume(path) {
        return Err(AppError::Validation(QUEUED_PATH_NOT_ALLOWED.into()));
    }
    JobDestination::folder(prepare_output_directory(state, requested)?)
}

pub(super) fn check_beside_folder(parent: &Path) -> std::io::Result<JobDestination> {
    // The worker makes a scratch directory in the destination before saving. Check
    // that operation here instead of relying on mode bits (which miss ACLs and mounts).
    let directory = VerifiedDirHandle::open_existing(parent)?;
    let name = format!(".localsr-write-check-{}", Uuid::new_v4());
    let probe = directory.create_subdir(&name, 0o700)?;
    let identity = probe.identity();
    drop(probe);
    directory.remove_child_dir_tree(&name, Some(identity))?;
    Ok(JobDestination {
        path: parent.to_path_buf(),
        identity: directory.identity(),
    })
}

fn cannot_write(error: &std::io::Error) -> bool {
    if matches!(
        error.kind(),
        std::io::ErrorKind::PermissionDenied | std::io::ErrorKind::ReadOnlyFilesystem
    ) {
        return true;
    }
    // Windows can report a write-protected drive as ERROR_WRITE_PROTECT.
    cfg!(windows) && error.raw_os_error() == Some(19)
}

#[derive(Default)]
pub(super) struct OutputSpace(BTreeMap<PathBuf, u64>);

impl OutputSpace {
    pub(super) fn include(&mut self, request: &Value, media: &MediaItem, native_scale: u64) {
        if let Some((folder, need)) =
            crate::disk_room::request_need(request, Some(media), native_scale)
        {
            let peak = self.0.entry(folder).or_default();
            *peak = (*peak).max(need);
        }
    }

    pub(super) fn check(self) -> AppResult<()> {
        for (folder, need) in self.0 {
            if let Some(reason) = crate::disk_room::check(&folder, need) {
                return Err(AppError::Validation(reason));
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::cannot_write;
    use std::io::{Error, ErrorKind};

    #[test]
    fn a_locked_card_or_a_read_only_folder_falls_back_and_other_errors_stop_the_start() {
        assert!(cannot_write(&Error::from(ErrorKind::PermissionDenied)));
        assert!(cannot_write(&Error::from(ErrorKind::ReadOnlyFilesystem)));
        // What macOS and Linux report for a card whose lock switch is on.
        #[cfg(any(target_os = "macos", target_os = "linux"))]
        assert!(cannot_write(&Error::from_raw_os_error(libc::EROFS)));
        // ERROR_WRITE_PROTECT: a write-protected removable drive on Windows.
        #[cfg(windows)]
        assert!(cannot_write(&Error::from_raw_os_error(19)));
        assert!(!cannot_write(&Error::from(ErrorKind::NotFound)));
        assert!(!cannot_write(&Error::from(ErrorKind::Other)));
    }
}

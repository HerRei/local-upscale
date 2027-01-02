//! Windows NSIS file-association registration, legacy 0.8.3 cleanup, and uninstall recovery.

use std::ffi::OsString;

pub(crate) fn run_arguments(args: &[OsString]) -> Option<i32> {
    if args.get(1).and_then(|arg| arg.to_str()) != Some("--windows-file-associations") {
        return None;
    }
    #[cfg(windows)]
    {
        Some(win32::run_cli(args))
    }
    #[cfg(not(windows))]
    {
        let _ = args;
        Some(1)
    }
}

#[cfg(any(windows, test))]
const APP_BINARY: &str = "localsr-next.exe";
#[cfg(any(windows, test))]
const PRODUCT_NAME: &str = "LocalSR";
#[cfg(any(windows, test))]
const DEFAULT_CLASSES_ROOT: &str = r"Software\Classes";
#[cfg(any(windows, test))]
const DEFAULT_PRODUCT_KEY: &str = r"Software\LocalSR\LocalSR";

#[cfg(any(windows, test))]
const RUN_EXT: &str = "localsr-run";
#[cfg(any(windows, test))]
const RUN_PROG_ID: &str = "LocalSR run request";
#[cfg(any(windows, test))]
const RUN_DESCRIPTION: &str = "A request for LocalSR to process files, written by a plugin";

#[cfg(any(windows, test))]
const IMAGE_CLASS: &str = "LocalSR image input";
#[cfg(any(windows, test))]
const IMAGE_EXTS: &[&str] = &[
    "png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff", "gif", "avif", "jp2", "j2k", "dng", "cr2",
    "cr3", "nef", "nrw", "arw", "raf", "orf", "rw2", "pef", "srw",
];

#[cfg(any(windows, test))]
const VIDEO_CLASS: &str = "LocalSR video input";
#[cfg(any(windows, test))]
const VIDEO_EXTS: &[&str] = &[
    "mp4", "mov", "m4v", "avi", "mkv", "webm", "mpg", "mpeg", "mpe", "vob", "ts", "mts", "m2ts",
    "wmv", "asf", "flv", "f4v", "3gp", "3g2", "ogv", "divx",
];

#[cfg(any(windows, test))]
const TRANSIENT_MARKERS: &[&str] = &[
    "__localsr_tx_committed",
    "__localsr_bak_in_flight",
    "__localsr_bak_complete",
    "__localsr_bak_empty",
    "__localsr_bak_deleting_live",
    "__localsr_bak_live_cleared",
    "__localsr_bak_target_cmd",
    "__localsr_preserved_owner_cmd",
    "__localsr_preserved_ready",
    "__localsr_preserved_ext",
    "__localsr_preserved_ext_type",
    "__localsr_restore_in_flight",
];

#[cfg(any(windows, test))]
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Operation {
    Install,
    UninstallPreflight,
    Uninstall,
}

#[cfg(any(windows, test))]
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Scope {
    User,
    Machine,
}

#[cfg(any(windows, test))]
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum RegStrKind {
    Sz,
    ExpandSz,
}

#[cfg(any(windows, test))]
#[derive(Clone, Debug, Eq, PartialEq)]
struct RegStr {
    text: String,
    kind: RegStrKind,
}

#[cfg(any(windows, test))]
impl RegStr {
    fn sz(text: impl Into<String>) -> Self {
        Self {
            text: text.into(),
            kind: RegStrKind::Sz,
        }
    }
}

#[cfg(any(windows, test))]
#[derive(Clone, Debug, Eq, PartialEq)]
struct RawRegValue {
    reg_type: u32,
    bytes: Vec<u8>,
}

#[cfg(any(windows, test))]
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum RegError {
    NotFound,
    AccessDenied,
    MalformedType,
    Other,
}

#[cfg(any(windows, test))]
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum TreeState {
    Absent,
    Owned,
    Partial,
    Foreign,
}

#[cfg(any(windows, test))]
trait AssocRegistry {
    fn key_exists(&self, path: &str) -> Result<bool, RegError>;
    fn value_exists(&self, path: &str, name: &str) -> Result<bool, RegError>;
    fn can_write_key(&self, path: &str) -> Result<bool, RegError>;
    fn can_delete_tree(&self, path: &str) -> Result<bool, RegError>;
    fn read_string(&self, path: &str, name: &str) -> Result<Option<RegStr>, RegError>;
    fn write_string(&mut self, path: &str, name: &str, value: &RegStr) -> Result<(), RegError>;
    fn delete_value(&mut self, path: &str, name: &str) -> Result<(), RegError>;
    fn list_subkeys(&self, path: &str) -> Result<Vec<String>, RegError>;
    fn list_raw_values(&self, path: &str) -> Result<Vec<(String, RawRegValue)>, RegError>;
    fn write_raw_value(
        &mut self,
        path: &str,
        name: &str,
        raw: &RawRegValue,
    ) -> Result<(), RegError>;
    fn ensure_key(&mut self, path: &str) -> Result<(), RegError>;
    fn delete_key_if_empty(&mut self, path: &str) -> Result<bool, RegError>;
    fn delete_tree(&mut self, path: &str) -> Result<(), RegError>;
}

#[cfg(any(windows, test))]
#[derive(Clone, Debug, Default)]
struct DirAlias {
    raw: String,
    long: String,
    short: String,
    short_exe: String,
}

#[cfg(any(windows, test))]
impl DirAlias {
    fn from_parts(raw: &str, long: &str, short: &str, short_exe: &str) -> Self {
        Self {
            raw: normalize_win_dir(raw),
            long: normalize_win_dir(if long.is_empty() { raw } else { long }),
            short: normalize_win_dir(short),
            short_exe: short_exe.trim().to_ascii_lowercase(),
        }
    }

    fn matches_dir(&self, candidate_norm: &str) -> bool {
        if candidate_norm.is_empty() {
            return false;
        }
        (!self.raw.is_empty() && self.raw == candidate_norm)
            || (!self.long.is_empty() && self.long == candidate_norm)
            || (!self.short.is_empty() && self.short == candidate_norm)
    }

    fn matches_exe(&self, dir_norm: &str, file_lower: &str) -> bool {
        if !self.matches_dir(dir_norm) {
            return false;
        }
        file_lower == APP_BINARY || (!self.short_exe.is_empty() && file_lower == self.short_exe)
    }
}

#[cfg(any(windows, test))]
#[derive(Clone, Debug)]
struct InstallIdentity {
    display_long_dir: String,
    current: DirAlias,
    previous: Vec<DirAlias>,
}

#[cfg(any(windows, test))]
impl InstallIdentity {
    fn open_command(&self) -> String {
        format!("\"{}\\{}\" \"%1\"", self.display_long_dir, APP_BINARY)
    }

    fn icon_value(&self) -> String {
        format!("\"{}\\{}\",0", self.display_long_dir, APP_BINARY)
    }

    fn matches_current_dir(&self, dir: &str) -> bool {
        self.current.matches_dir(&normalize_win_dir(dir))
    }

    fn is_command_owned(&self, command: &str) -> bool {
        let Some(exe) = extract_command_executable(command) else {
            return false;
        };
        let normalized = exe.trim().replace('/', "\\");
        let Some((dir_part, file_part)) = normalized.rsplit_once('\\') else {
            return false;
        };
        let dir_norm = normalize_win_dir(dir_part);
        let file_lower = file_part.trim().to_ascii_lowercase();
        if self.current.matches_exe(&dir_norm, &file_lower) {
            return true;
        }
        self.previous
            .iter()
            .any(|alias| alias.matches_exe(&dir_norm, &file_lower))
    }
}

#[cfg(any(windows, test))]
fn normalize_win_dir(input: &str) -> String {
    let mut s = input.trim().trim_matches('"').replace('/', "\\");
    while s.len() > 3 && s.ends_with('\\') {
        s.pop();
    }
    if s.len() == 2 && s.as_bytes()[1] == b':' {
        s.push('\\');
    }
    s.to_lowercase()
}

#[cfg(any(windows, test))]
fn trim_trailing_sep_preserve_case(input: &str) -> String {
    let mut s = input.trim().trim_matches('"').replace('/', "\\");
    while s.len() > 3 && s.ends_with('\\') {
        s.pop();
    }
    s
}

#[cfg(any(windows, test))]
fn extract_command_executable(command: &str) -> Option<String> {
    let trimmed = command.trim();
    if trimmed.is_empty() {
        return None;
    }
    if let Some(rest) = trimmed.strip_prefix('"') {
        let end = rest.find('"')?;
        let path = rest[..end].trim();
        return (!path.is_empty()).then(|| path.to_owned());
    }
    let lower = trimmed.to_ascii_lowercase();
    if let Some(idx) = lower.find(".exe") {
        let after = idx + 4;
        let next = trimmed[after..].chars().next();
        if matches!(next, None | Some(' ' | '\t' | ',' | '"')) {
            return Some(trimmed[..after].trim().to_owned());
        }
    }
    let token = trimmed
        .split([' ', '\t', ','])
        .next()
        .unwrap_or_default()
        .trim();
    (!token.is_empty()).then(|| token.to_owned())
}

#[cfg(any(windows, test))]
fn parse_cli_args(args: &[OsString]) -> Option<Result<(Operation, Scope), i32>> {
    if args.get(1).and_then(|a| a.to_str()) != Some("--windows-file-associations") {
        return None;
    }
    let Some(op_str) = args.get(2).and_then(|a| a.to_str()) else {
        return Some(Err(1));
    };
    let op = match op_str {
        "install" => Operation::Install,
        "uninstall-preflight" => Operation::UninstallPreflight,
        "uninstall" => Operation::Uninstall,
        _ => return Some(Err(1)),
    };
    let mut scope: Option<Scope> = None;
    let mut idx = 3;
    while idx < args.len() {
        match args[idx].to_str() {
            Some("--scope") => {
                let Some(val) = args.get(idx + 1).and_then(|v| v.to_str()) else {
                    return Some(Err(1));
                };
                scope = match val {
                    "user" => Some(Scope::User),
                    "machine" => Some(Scope::Machine),
                    _ => return Some(Err(1)),
                };
                idx += 2;
            }
            _ => return Some(Err(1)),
        }
    }
    match scope {
        Some(s) => Some(Ok((op, s))),
        None => Some(Err(1)),
    }
}

#[cfg(any(windows, test))]
struct AssocPaths {
    classes_root: String,
    product_key: String,
}

#[cfg(any(windows, test))]
impl Default for AssocPaths {
    fn default() -> Self {
        Self {
            classes_root: DEFAULT_CLASSES_ROOT.to_owned(),
            product_key: DEFAULT_PRODUCT_KEY.to_owned(),
        }
    }
}

#[cfg(any(windows, test))]
impl AssocPaths {
    fn class_key(&self, rel: &str) -> String {
        format!(r"{}\{}", self.classes_root, rel)
    }

    fn ext_key(&self, ext: &str) -> String {
        format!(r"{}\.{}", self.classes_root, ext)
    }

    fn app_rel() -> String {
        format!(r"Applications\{APP_BINARY}")
    }

    fn app_key(&self) -> String {
        self.class_key(&Self::app_rel())
    }

    fn bak_key(&self, rel: &str) -> String {
        format!(r"{}\{}.__localsr_bak", self.classes_root, rel)
    }

    fn preserved_root(&self) -> String {
        format!(r"{}\LocalSR.__preserved", self.classes_root)
    }

    fn preserved_key(&self, rel: &str) -> String {
        format!(r"{}\{}", self.preserved_root(), rel)
    }
}

#[cfg(any(windows, test))]
fn copy_tree<R: AssocRegistry>(reg: &mut R, src: &str, dst: &str) -> Result<(), RegError> {
    if !reg.key_exists(src)? {
        return Ok(());
    }
    reg.ensure_key(dst)?;
    for (name, raw) in reg.list_raw_values(src)? {
        reg.write_raw_value(dst, &name, &raw)?;
    }
    for child in reg.list_subkeys(src)? {
        let child_src = format!(r"{src}\{child}");
        let child_dst = format!(r"{dst}\{child}");
        copy_tree(reg, &child_src, &child_dst)?;
    }
    Ok(())
}

#[cfg(any(windows, test))]
fn strip_transient_markers<R: AssocRegistry>(reg: &mut R, key: &str) -> Result<(), RegError> {
    if !reg.key_exists(key)? {
        return Ok(());
    }
    for marker in TRANSIENT_MARKERS {
        reg.delete_value(key, marker)?;
    }
    Ok(())
}

#[cfg(any(windows, test))]
fn classify_tree<R: AssocRegistry>(
    reg: &R,
    subkey: &str,
    identity: &InstallIdentity,
) -> Result<TreeState, RegError> {
    if !reg.key_exists(subkey)? {
        return Ok(TreeState::Absent);
    }
    if reg.value_exists(subkey, "NoOpenWith")? {
        return Ok(TreeState::Foreign);
    }
    let open_cmd_key = format!(r"{subkey}\shell\open\command");
    let has_open_cmd_key = reg.key_exists(&open_cmd_key)?;
    let mut has_owned_cmd = false;
    if has_open_cmd_key {
        match reg.read_string(&open_cmd_key, "") {
            Ok(Some(val)) if !val.text.trim().is_empty() => {
                if !identity.is_command_owned(val.text.trim()) {
                    return Ok(TreeState::Foreign);
                }
                has_owned_cmd = true;
            }
            Ok(_) => {}
            Err(RegError::MalformedType) => return Ok(TreeState::Foreign),
            Err(err) => return Err(err),
        }
    }

    let shell_key = format!(r"{subkey}\shell");
    for verb in reg.list_subkeys(&shell_key)? {
        let verb_cmd_key = format!(r"{shell_key}\{verb}\command");
        if reg.key_exists(&verb_cmd_key)? {
            match reg.read_string(&verb_cmd_key, "") {
                Ok(Some(val)) if !val.text.trim().is_empty() => {
                    if !identity.is_command_owned(val.text.trim()) {
                        return Ok(TreeState::Foreign);
                    }
                    has_owned_cmd = true;
                }
                Ok(_) => {}
                Err(RegError::MalformedType) => return Ok(TreeState::Foreign),
                Err(err) => return Err(err),
            }
            match reg.read_string(&verb_cmd_key, "DelegateExecute") {
                Ok(Some(val)) if !val.text.trim().is_empty() => return Ok(TreeState::Foreign),
                Ok(_) => {}
                Err(RegError::MalformedType) => return Ok(TreeState::Foreign),
                Err(err) => return Err(err),
            }
        }
        let drop_key = format!(r"{shell_key}\{verb}\DropTarget");
        if reg.key_exists(&drop_key)? {
            match reg.read_string(&drop_key, "CLSID") {
                Ok(Some(val)) if !val.text.trim().is_empty() => return Ok(TreeState::Foreign),
                Ok(_) => {}
                Err(RegError::MalformedType) => return Ok(TreeState::Foreign),
                Err(err) => return Err(err),
            }
        }
    }

    if has_open_cmd_key || has_owned_cmd {
        Ok(TreeState::Owned)
    } else {
        Ok(TreeState::Partial)
    }
}

#[cfg(any(windows, test))]
fn bak_belongs_to_install<R: AssocRegistry>(
    reg: &R,
    bak_key: &str,
    live_key: &str,
    identity: &InstallIdentity,
) -> Result<bool, RegError> {
    if !reg.key_exists(bak_key)? {
        return Ok(false);
    }
    match reg.read_string(bak_key, "__localsr_bak_target_cmd")? {
        Some(cmd) if !cmd.text.trim().is_empty() => {
            return Ok(identity.is_command_owned(cmd.text.trim()));
        }
        _ => {}
    }
    Ok(matches!(
        classify_tree(reg, live_key, identity)?,
        TreeState::Owned | TreeState::Partial | TreeState::Absent
    ))
}

#[cfg(any(windows, test))]
fn transfer_existing_preserved_owner<R: AssocRegistry>(
    reg: &mut R,
    paths: &AssocPaths,
    rel: &str,
    owner_cmd: &str,
    identity: &InstallIdentity,
) -> Result<(), RegError> {
    let preserved = paths.preserved_key(rel);
    if !reg.key_exists(&preserved)? {
        return Ok(());
    }
    let existing_owner = match reg.read_string(&preserved, "__localsr_preserved_owner_cmd") {
        Ok(val) => val,
        Err(RegError::MalformedType) => None,
        Err(err) => return Err(err),
    };
    if existing_owner.is_some_and(|v| identity.is_command_owned(v.text.trim())) {
        reg.write_string(
            &preserved,
            "__localsr_preserved_owner_cmd",
            &RegStr::sz(owner_cmd),
        )?;
        reg.write_string(&preserved, "__localsr_preserved_ready", &RegStr::sz("1"))?;
    }
    Ok(())
}

#[cfg(any(windows, test))]
fn preserve_foreign_from_bak<R: AssocRegistry>(
    reg: &mut R,
    paths: &AssocPaths,
    rel: &str,
    owner_cmd: &str,
    identity: &InstallIdentity,
) -> Result<(), RegError> {
    let bak = paths.bak_key(rel);
    if !reg.key_exists(&bak)? {
        return transfer_existing_preserved_owner(reg, paths, rel, owner_cmd, identity);
    }
    let is_empty = reg
        .read_string(&bak, "__localsr_bak_empty")?
        .is_some_and(|v| v.text == "1");
    if is_empty {
        return transfer_existing_preserved_owner(reg, paths, rel, owner_cmd, identity);
    }
    let bak_complete = reg
        .read_string(&bak, "__localsr_bak_complete")?
        .is_some_and(|v| v.text == "1");
    if !bak_complete {
        return transfer_existing_preserved_owner(reg, paths, rel, owner_cmd, identity);
    }
    let wal = format!(r"{bak}\__ext_wal");
    reg.delete_tree(&wal)?;
    let bak_state = classify_tree(reg, &bak, identity)?;
    if bak_state == TreeState::Foreign {
        let preserved = paths.preserved_key(rel);
        reg.delete_tree(&preserved)?;
        copy_tree(reg, &bak, &preserved)?;
        strip_transient_markers(reg, &preserved)?;
        reg.write_string(
            &preserved,
            "__localsr_preserved_owner_cmd",
            &RegStr::sz(owner_cmd),
        )?;
        reg.write_string(&preserved, "__localsr_preserved_ready", &RegStr::sz("1"))?;
    } else {
        transfer_existing_preserved_owner(reg, paths, rel, owner_cmd, identity)?;
    }
    // Clear `__localsr_bak_complete` before recursive backup deletion so an interrupted
    // disposal retry never overwrites `LocalSR.__preserved` with a partially deleted backup.
    reg.delete_value(&bak, "__localsr_bak_complete")?;
    Ok(())
}

#[cfg(any(windows, test))]
fn read_string_if_valid<R: AssocRegistry>(
    reg: &R,
    path: &str,
    name: &str,
) -> Result<Option<RegStr>, RegError> {
    match reg.read_string(path, name) {
        Ok(val) => Ok(val),
        Err(RegError::MalformedType) => Ok(None),
        Err(err) => Err(err),
    }
}

#[cfg(any(windows, test))]
fn record_wal_slot<R: AssocRegistry>(
    reg: &mut R,
    ext_key: &str,
    value_name: &str,
    wal_key: &str,
    wal_value_name: &str,
) -> Result<(), RegError> {
    if let Some(val) = read_string_if_valid(reg, ext_key, value_name)? {
        reg.write_string(wal_key, wal_value_name, &val)?;
    }
    Ok(())
}

#[cfg(any(windows, test))]
fn restore_wal_slot<R: AssocRegistry>(
    reg: &mut R,
    wal_key: &str,
    wal_value_name: &str,
    ext_key: &str,
    value_name: &str,
) -> Result<(), RegError> {
    match read_string_if_valid(reg, wal_key, wal_value_name)? {
        Some(val) => reg.write_string(ext_key, value_name, &val)?,
        None => reg.delete_value(ext_key, value_name)?,
    }
    Ok(())
}

#[cfg(any(windows, test))]
fn restore_tree_if_live_mutated<R: AssocRegistry>(
    reg: &mut R,
    bak: &str,
    live: &str,
    identity: &InstallIdentity,
) -> Result<(), RegError> {
    let bak_complete_raw = read_string_if_valid(reg, bak, "__localsr_bak_complete")?;
    let bak_empty = read_string_if_valid(reg, bak, "__localsr_bak_empty")?
        .is_some_and(|v| v.text == "1")
        || bak_complete_raw.as_ref().is_some_and(|v| v.text == "0");
    let bak_complete = bak_empty || bak_complete_raw.is_some_and(|v| v.text == "1");
    let live_mutated = read_string_if_valid(reg, bak, "__localsr_bak_deleting_live")?
        .is_some_and(|v| v.text == "1")
        || read_string_if_valid(reg, bak, "__localsr_bak_live_cleared")?
            .is_some_and(|v| v.text == "1");

    // If backup staging stopped before completing the snapshot, or before live mutation began,
    // discard the incomplete backup without touching the intact live registration.
    if !bak_complete || !live_mutated {
        return reg.delete_tree(bak);
    }

    reg.delete_tree(live)?;
    if !bak_empty && classify_tree(reg, bak, identity)? == TreeState::Foreign {
        copy_tree(reg, bak, live)?;
        strip_transient_markers(reg, live)?;
    }
    reg.delete_tree(bak)
}

#[cfg(any(windows, test))]
fn rollback_default_from_bak<R: AssocRegistry>(
    reg: &mut R,
    paths: &AssocPaths,
    ext: &str,
    prog_id: &str,
    identity: &InstallIdentity,
) -> Result<(), RegError> {
    let bak = paths.bak_key(prog_id);
    if !reg.key_exists(&bak)? {
        return Ok(());
    }
    let ext_key = paths.ext_key(ext);
    let wal = format!(r"{bak}\__ext_wal");
    if reg.key_exists(&wal)? {
        let wal_ready = read_string_if_valid(reg, &wal, "ready")?.is_some_and(|v| v.text == "1");
        if wal_ready {
            let orig_existed =
                read_string_if_valid(reg, &wal, "key_existed")?.is_some_and(|v| v.text == "1");
            if !orig_existed {
                reg.delete_tree(&ext_key)?;
            } else {
                reg.ensure_key(&ext_key)?;
                restore_wal_slot(reg, &wal, "def_val", &ext_key, "")?;
                restore_wal_slot(reg, &wal, "bak_val", &ext_key, &format!("{prog_id}_backup"))?;
                restore_wal_slot(
                    reg,
                    &wal,
                    "ke_val",
                    &ext_key,
                    &format!("{prog_id}_keep_empty"),
                )?;
                restore_wal_slot(
                    reg,
                    &wal,
                    "kk_val",
                    &ext_key,
                    &format!("{prog_id}_keep_key"),
                )?;
                restore_wal_slot(
                    reg,
                    &wal,
                    "ce_val",
                    &ext_key,
                    &format!("{prog_id}_clear_empty"),
                )?;
            }
        }
        reg.delete_tree(&wal)?;
    }

    let live_prog = paths.class_key(prog_id);
    restore_tree_if_live_mutated(reg, &bak, &live_prog, identity)
}

#[cfg(any(windows, test))]
fn rollback_openwith_from_bak<R: AssocRegistry>(
    reg: &mut R,
    paths: &AssocPaths,
    identity: &InstallIdentity,
) -> Result<(), RegError> {
    let rel = AssocPaths::app_rel();
    let bak = paths.bak_key(&rel);
    if !reg.key_exists(&bak)? {
        return Ok(());
    }
    let live = paths.app_key();
    restore_tree_if_live_mutated(reg, &bak, &live, identity)
}

#[cfg(any(windows, test))]
fn recover_transactions<R: AssocRegistry>(
    reg: &mut R,
    paths: &AssocPaths,
    identity: &InstallIdentity,
    only_owned: bool,
) -> Result<(), RegError> {
    let app_rel = AssocPaths::app_rel();
    let app_bak = paths.bak_key(&app_rel);
    let app_live = paths.app_key();
    let run_bak = paths.bak_key(RUN_PROG_ID);
    let run_live = paths.class_key(RUN_PROG_ID);

    let app_has_bak = reg.key_exists(&app_bak)?;
    let run_has_bak = reg.key_exists(&run_bak)?;
    if !app_has_bak && !run_has_bak {
        return Ok(());
    }

    let committed = if app_has_bak {
        read_string_if_valid(reg, &app_bak, "__localsr_tx_committed")?
            .is_some_and(|v| v.text == "1")
    } else {
        false
    };

    if committed {
        if only_owned && !bak_belongs_to_install(reg, &app_bak, &app_live, identity)? {
            return Ok(());
        }
        let owner_cmd = read_string_if_valid(reg, &app_bak, "__localsr_bak_target_cmd")?
            .map(|v| v.text)
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(|| identity.open_command());
        preserve_foreign_from_bak(reg, paths, &app_rel, &owner_cmd, identity)?;
        preserve_foreign_from_bak(reg, paths, RUN_PROG_ID, &owner_cmd, identity)?;
        // Delete run_bak FIRST so app_bak retains `__localsr_tx_committed = "1"` until all
        // dependent backup cleanup has succeeded.
        reg.delete_tree(&run_bak)?;
        reg.delete_tree(&app_bak)?;
    } else {
        if !only_owned || bak_belongs_to_install(reg, &run_bak, &run_live, identity)? {
            rollback_default_from_bak(reg, paths, RUN_EXT, RUN_PROG_ID, identity)?;
        }
        if !only_owned || bak_belongs_to_install(reg, &app_bak, &app_live, identity)? {
            rollback_openwith_from_bak(reg, paths, identity)?;
        }
    }
    Ok(())
}

#[cfg(any(windows, test))]
fn preflight_install<R: AssocRegistry>(reg: &R, paths: &AssocPaths) -> Result<(), RegError> {
    let app_rel = AssocPaths::app_rel();
    for key in [
        paths.app_key(),
        paths.bak_key(&app_rel),
        paths.ext_key(RUN_EXT),
        paths.class_key(RUN_PROG_ID),
        paths.bak_key(RUN_PROG_ID),
    ] {
        if !reg.can_write_key(&key)? {
            return Err(RegError::AccessDenied);
        }
        if reg.key_exists(&key)? && !reg.can_delete_tree(&key)? {
            return Err(RegError::AccessDenied);
        }
    }
    let _ = read_string_if_valid(reg, &paths.ext_key(RUN_EXT), "")?;
    let _ = read_string_if_valid(
        reg,
        &paths.ext_key(RUN_EXT),
        &format!("{RUN_PROG_ID}_backup"),
    )?;
    Ok(())
}

#[cfg(any(windows, test))]
fn clean_single_ext<R: AssocRegistry>(
    reg: &mut R,
    paths: &AssocPaths,
    scope: Scope,
    ext: &str,
    class_name: &str,
    class_is_foreign: bool,
) -> Result<(), RegError> {
    if class_is_foreign {
        return Ok(());
    }
    let ext_key = paths.ext_key(ext);
    let ignore_read_denied = scope == Scope::Machine || ext != RUN_EXT;
    match reg.key_exists(&ext_key) {
        Ok(false) => return Ok(()),
        Ok(true) => {}
        Err(RegError::AccessDenied) if ignore_read_denied => return Ok(()),
        Err(err) => return Err(err),
    }

    let default_val = match reg.read_string(&ext_key, "") {
        Ok(val) => val,
        Err(RegError::MalformedType) => None,
        Err(RegError::AccessDenied) if ignore_read_denied => return Ok(()),
        Err(err) => return Err(err),
    };
    let backup_name = format!("{class_name}_backup");
    let keep_empty_name = format!("{class_name}_keep_empty");
    let keep_key_name = format!("{class_name}_keep_key");
    let clear_empty_name = format!("{class_name}_clear_empty");

    let backup_val = match reg.read_string(&ext_key, &backup_name) {
        Ok(val) => val,
        Err(RegError::MalformedType) => None,
        Err(RegError::AccessDenied) if ignore_read_denied => return Ok(()),
        Err(err) => return Err(err),
    };
    let keep_empty = reg
        .read_string(&ext_key, &keep_empty_name)
        .ok()
        .flatten()
        .map(|v| v.text)
        .unwrap_or_default();
    let keep_key = reg
        .read_string(&ext_key, &keep_key_name)
        .ok()
        .flatten()
        .is_some_and(|v| v.text == "1");
    let clear_empty = reg
        .read_string(&ext_key, &clear_empty_name)
        .ok()
        .flatten()
        .is_some_and(|v| v.text == "1");

    let default_points_to_class = default_val.as_ref().is_some_and(|v| v.text == class_name);
    let hkcu_empty_shadow =
        scope == Scope::User && default_val.as_ref().is_some_and(|v| v.text.is_empty());
    let has_markers = backup_val.is_some() || !keep_empty.is_empty() || keep_key || clear_empty;

    if !default_points_to_class && !hkcu_empty_shadow && !has_markers {
        return Ok(());
    }

    if !reg.can_write_key(&ext_key)? {
        if scope == Scope::Machine && !default_points_to_class {
            return Ok(());
        }
        return Err(RegError::AccessDenied);
    }

    if default_points_to_class {
        if let Some(bkp) = backup_val
            .as_ref()
            .filter(|b| !b.text.is_empty() && b.text != class_name)
        {
            reg.write_string(&ext_key, "", bkp)?;
        } else if scope == Scope::Machine && (keep_empty == "1" || keep_empty == "2") {
            let empty_kind = if keep_empty == "2" {
                RegStrKind::ExpandSz
            } else {
                RegStrKind::Sz
            };
            reg.write_string(
                &ext_key,
                "",
                &RegStr {
                    text: String::new(),
                    kind: empty_kind,
                },
            )?;
        } else {
            reg.delete_value(&ext_key, "")?;
        }
    } else if hkcu_empty_shadow {
        if let Some(bkp) = backup_val
            .as_ref()
            .filter(|b| !b.text.is_empty() && b.text != class_name)
        {
            reg.write_string(&ext_key, "", bkp)?;
        } else {
            reg.delete_value(&ext_key, "")?;
        }
    }

    reg.delete_value(&ext_key, &backup_name)?;
    reg.delete_value(&ext_key, &keep_empty_name)?;
    reg.delete_value(&ext_key, &keep_key_name)?;
    reg.delete_value(&ext_key, &clear_empty_name)?;

    if !keep_key {
        let _ = reg.delete_key_if_empty(&ext_key)?;
    }
    Ok(())
}

#[cfg(any(windows, test))]
fn clean_legacy_media_group<R: AssocRegistry>(
    reg: &mut R,
    paths: &AssocPaths,
    scope: Scope,
    identity: &InstallIdentity,
    class_name: &str,
    exts: &[&str],
) -> bool {
    let class_key = paths.class_key(class_name);
    let class_state = match classify_tree(reg, &class_key, identity) {
        Ok(state) => state,
        Err(_) => return true,
    };
    let is_foreign = class_state == TreeState::Foreign;
    let mut group_err = false;
    for ext in exts {
        if clean_single_ext(reg, paths, scope, ext, class_name, is_foreign).is_err() {
            group_err = true;
        }
    }
    if !is_foreign && !group_err {
        if class_state != TreeState::Absent && reg.delete_tree(&class_key).is_err() {
            group_err = true;
        }
        let bak_key = paths.bak_key(class_name);
        if let Ok(true) = reg.key_exists(&bak_key) {
            if classify_tree(reg, &bak_key, identity).ok() != Some(TreeState::Foreign)
                && reg.delete_tree(&bak_key).is_err()
            {
                group_err = true;
            }
        }
    }
    group_err
}

#[cfg(any(windows, test))]
fn stage_and_write_openwith<R: AssocRegistry>(
    reg: &mut R,
    paths: &AssocPaths,
    identity: &InstallIdentity,
) -> Result<(), RegError> {
    let app_rel = AssocPaths::app_rel();
    let app_key = paths.app_key();
    let app_bak = paths.bak_key(&app_rel);
    reg.delete_tree(&app_bak)?;
    reg.ensure_key(&app_bak)?;

    let open_cmd = identity.open_command();
    reg.write_string(&app_bak, "__localsr_bak_in_flight", &RegStr::sz("1"))?;
    reg.write_string(&app_bak, "__localsr_bak_target_cmd", &RegStr::sz(&open_cmd))?;

    let existing_state = classify_tree(reg, &app_key, identity)?;
    if existing_state == TreeState::Foreign {
        copy_tree(reg, &app_key, &app_bak)?;
    } else {
        reg.write_string(&app_bak, "__localsr_bak_empty", &RegStr::sz("1"))?;
    }
    reg.write_string(&app_bak, "__localsr_bak_complete", &RegStr::sz("1"))?;
    reg.write_string(&app_bak, "__localsr_bak_deleting_live", &RegStr::sz("1"))?;

    reg.delete_tree(&app_key)?;
    reg.write_string(&app_bak, "__localsr_bak_live_cleared", &RegStr::sz("1"))?;
    reg.ensure_key(&app_key)?;
    reg.write_string(&app_key, "FriendlyAppName", &RegStr::sz(PRODUCT_NAME))?;
    reg.write_string(
        &format!(r"{app_key}\DefaultIcon"),
        "",
        &RegStr::sz(identity.icon_value()),
    )?;
    reg.write_string(
        &format!(r"{app_key}\shell\open"),
        "",
        &RegStr::sz(format!("Open with {PRODUCT_NAME}")),
    )?;
    reg.write_string(
        &format!(r"{app_key}\shell\open\command"),
        "",
        &RegStr::sz(&open_cmd),
    )?;

    let supported_key = format!(r"{app_key}\SupportedTypes");
    reg.ensure_key(&supported_key)?;
    for ext in IMAGE_EXTS.iter().chain(VIDEO_EXTS.iter()) {
        reg.write_string(&supported_key, &format!(".{ext}"), &RegStr::sz(""))?;
    }
    Ok(())
}

#[cfg(any(windows, test))]
fn stage_and_write_default_run<R: AssocRegistry>(
    reg: &mut R,
    paths: &AssocPaths,
    scope: Scope,
    identity: &InstallIdentity,
) -> Result<(), RegError> {
    let ext_key = paths.ext_key(RUN_EXT);
    let prog_key = paths.class_key(RUN_PROG_ID);
    let prog_bak = paths.bak_key(RUN_PROG_ID);
    reg.delete_tree(&prog_bak)?;
    reg.ensure_key(&prog_bak)?;

    let open_cmd = identity.open_command();
    reg.write_string(&prog_bak, "__localsr_bak_in_flight", &RegStr::sz("1"))?;
    reg.write_string(
        &prog_bak,
        "__localsr_bak_target_cmd",
        &RegStr::sz(&open_cmd),
    )?;

    let existing_prog_state = classify_tree(reg, &prog_key, identity)?;
    if existing_prog_state == TreeState::Foreign {
        copy_tree(reg, &prog_key, &prog_bak)?;
    } else {
        reg.write_string(&prog_bak, "__localsr_bak_empty", &RegStr::sz("1"))?;
    }
    reg.write_string(&prog_bak, "__localsr_bak_complete", &RegStr::sz("1"))?;

    let wal = format!(r"{prog_bak}\__ext_wal");
    reg.ensure_key(&wal)?;
    let ext_existed = reg.key_exists(&ext_key)?;
    reg.write_string(
        &wal,
        "key_existed",
        &RegStr::sz(if ext_existed { "1" } else { "0" }),
    )?;
    if ext_existed {
        record_wal_slot(reg, &ext_key, "", &wal, "def_val")?;
        record_wal_slot(
            reg,
            &ext_key,
            &format!("{RUN_PROG_ID}_backup"),
            &wal,
            "bak_val",
        )?;
        record_wal_slot(
            reg,
            &ext_key,
            &format!("{RUN_PROG_ID}_keep_empty"),
            &wal,
            "ke_val",
        )?;
        record_wal_slot(
            reg,
            &ext_key,
            &format!("{RUN_PROG_ID}_keep_key"),
            &wal,
            "kk_val",
        )?;
        record_wal_slot(
            reg,
            &ext_key,
            &format!("{RUN_PROG_ID}_clear_empty"),
            &wal,
            "ce_val",
        )?;
    }
    reg.write_string(&wal, "ready", &RegStr::sz("1"))?;

    let cur_def = read_string_if_valid(reg, &ext_key, "")?;
    let cur_bak = read_string_if_valid(reg, &ext_key, &format!("{RUN_PROG_ID}_backup"))?;
    reg.write_string(&prog_bak, "__localsr_bak_deleting_live", &RegStr::sz("1"))?;
    reg.ensure_key(&ext_key)?;

    if let Some(def) = &cur_def {
        if !def.text.is_empty() && def.text != RUN_PROG_ID {
            reg.write_string(&ext_key, &format!("{RUN_PROG_ID}_backup"), def)?;
        } else if def.text.is_empty() && cur_bak.is_none() && scope == Scope::Machine {
            let marker = if def.kind == RegStrKind::ExpandSz {
                "2"
            } else {
                "1"
            };
            reg.write_string(
                &ext_key,
                &format!("{RUN_PROG_ID}_keep_empty"),
                &RegStr::sz(marker),
            )?;
        }
    } else if ext_existed && cur_bak.is_none() {
        let had_other_entries =
            !reg.list_subkeys(&ext_key)?.is_empty() || !reg.list_raw_values(&ext_key)?.is_empty();
        if !had_other_entries {
            reg.write_string(
                &ext_key,
                &format!("{RUN_PROG_ID}_keep_key"),
                &RegStr::sz("1"),
            )?;
        }
    }

    reg.write_string(&ext_key, "", &RegStr::sz(RUN_PROG_ID))?;

    reg.delete_tree(&prog_key)?;
    reg.write_string(&prog_bak, "__localsr_bak_live_cleared", &RegStr::sz("1"))?;
    reg.ensure_key(&prog_key)?;
    reg.write_string(&prog_key, "", &RegStr::sz(RUN_DESCRIPTION))?;
    reg.write_string(
        &format!(r"{prog_key}\DefaultIcon"),
        "",
        &RegStr::sz(identity.icon_value()),
    )?;
    reg.write_string(
        &format!(r"{prog_key}\shell\open"),
        "",
        &RegStr::sz(format!("Open with {PRODUCT_NAME}")),
    )?;
    reg.write_string(
        &format!(r"{prog_key}\shell\open\command"),
        "",
        &RegStr::sz(&open_cmd),
    )?;
    Ok(())
}

#[cfg(any(windows, test))]
fn run_install<R: AssocRegistry>(
    reg: &mut R,
    paths: &AssocPaths,
    scope: Scope,
    identity: &InstallIdentity,
) -> i32 {
    if let Ok(Some(registered)) = read_string_if_valid(reg, &paths.product_key, "") {
        let dir = registered.text.trim();
        if !dir.is_empty() && !identity.matches_current_dir(dir) {
            return 0;
        }
    }

    if preflight_install(reg, paths).is_err() {
        return 2;
    }
    if recover_transactions(reg, paths, identity, false).is_err() {
        return 2;
    }

    let write_res = (|| -> Result<(), RegError> {
        stage_and_write_openwith(reg, paths, identity)?;
        stage_and_write_default_run(reg, paths, scope, identity)?;
        let app_bak = paths.bak_key(&AssocPaths::app_rel());
        reg.write_string(&app_bak, "__localsr_tx_committed", &RegStr::sz("1"))?;
        Ok(())
    })();

    if write_res.is_err() {
        let _ = rollback_default_from_bak(reg, paths, RUN_EXT, RUN_PROG_ID, identity);
        let _ = rollback_openwith_from_bak(reg, paths, identity);
        return 2;
    }

    let open_cmd = identity.open_command();
    let mut any_cleanup_err = false;
    if preserve_foreign_from_bak(reg, paths, &AssocPaths::app_rel(), &open_cmd, identity).is_err()
        || preserve_foreign_from_bak(reg, paths, RUN_PROG_ID, &open_cmd, identity).is_err()
    {
        any_cleanup_err = true;
    } else if reg.delete_tree(&paths.bak_key(RUN_PROG_ID)).is_err() {
        // Retain app_bak (`__localsr_tx_committed = "1"`) whenever run_bak cannot be disposed.
        any_cleanup_err = true;
    } else if reg
        .delete_tree(&paths.bak_key(&AssocPaths::app_rel()))
        .is_err()
    {
        any_cleanup_err = true;
    }

    if clean_legacy_media_group(reg, paths, scope, identity, IMAGE_CLASS, IMAGE_EXTS) {
        any_cleanup_err = true;
    }
    if clean_legacy_media_group(reg, paths, scope, identity, VIDEO_CLASS, VIDEO_EXTS) {
        any_cleanup_err = true;
    }

    if !any_cleanup_err {
        let _ = reg.delete_value(&paths.product_key, "PrevAssocInstDir");
        let _ = reg.delete_value(&paths.product_key, "LegacyAssocInstDir");
    }

    if any_cleanup_err {
        3
    } else {
        0
    }
}

#[cfg(any(windows, test))]
fn run_uninstall_preflight<R: AssocRegistry>(
    reg: &R,
    paths: &AssocPaths,
    scope: Scope,
    identity: &InstallIdentity,
) -> i32 {
    let check = (|| -> Result<(), RegError> {
        let app_key = paths.app_key();
        if matches!(
            classify_tree(reg, &app_key, identity)?,
            TreeState::Owned | TreeState::Partial
        ) && (!reg.can_write_key(&app_key)? || !reg.can_delete_tree(&app_key)?)
        {
            return Err(RegError::AccessDenied);
        }

        let run_prog = paths.class_key(RUN_PROG_ID);
        let run_state = classify_tree(reg, &run_prog, identity)?;
        if matches!(run_state, TreeState::Owned | TreeState::Partial)
            && (!reg.can_write_key(&run_prog)? || !reg.can_delete_tree(&run_prog)?)
        {
            return Err(RegError::AccessDenied);
        }
        if run_state != TreeState::Foreign {
            let run_ext_key = paths.ext_key(RUN_EXT);
            if reg.key_exists(&run_ext_key)? {
                let def = read_string_if_valid(reg, &run_ext_key, "")?;
                let bkp =
                    read_string_if_valid(reg, &run_ext_key, &format!("{RUN_PROG_ID}_backup"))?;
                if (def.as_ref().is_some_and(|v| v.text == RUN_PROG_ID) || bkp.is_some())
                    && !reg.can_write_key(&run_ext_key)?
                {
                    return Err(RegError::AccessDenied);
                }
            }
        }

        for (class_name, exts) in [(IMAGE_CLASS, IMAGE_EXTS), (VIDEO_CLASS, VIDEO_EXTS)] {
            let class_key = paths.class_key(class_name);
            let state = classify_tree(reg, &class_key, identity)?;
            if state == TreeState::Foreign {
                continue;
            }
            if matches!(state, TreeState::Owned | TreeState::Partial)
                && (!reg.can_write_key(&class_key)? || !reg.can_delete_tree(&class_key)?)
            {
                return Err(RegError::AccessDenied);
            }
            for ext in exts {
                let ext_key = paths.ext_key(ext);
                let exists = match reg.key_exists(&ext_key) {
                    Ok(v) => v,
                    Err(RegError::AccessDenied) => continue,
                    Err(err) => return Err(err),
                };
                if !exists {
                    continue;
                }
                let def = match reg.read_string(&ext_key, "") {
                    Ok(v) => v,
                    Err(RegError::MalformedType) => None,
                    Err(RegError::AccessDenied) => continue,
                    Err(err) => return Err(err),
                };
                let bkp = match reg.read_string(&ext_key, &format!("{class_name}_backup")) {
                    Ok(v) => v,
                    Err(RegError::MalformedType) => None,
                    Err(RegError::AccessDenied) => continue,
                    Err(err) => return Err(err),
                };
                if def.as_ref().is_some_and(|v| v.text == class_name) {
                    if !reg.can_write_key(&ext_key)? {
                        return Err(RegError::AccessDenied);
                    }
                } else if bkp.is_some() && !reg.can_write_key(&ext_key)? && scope == Scope::User {
                    return Err(RegError::AccessDenied);
                }
            }
        }
        Ok(())
    })();

    if check.is_ok() {
        0
    } else {
        2
    }
}

#[cfg(any(windows, test))]
fn restore_preserved_or_delete<R: AssocRegistry>(
    reg: &mut R,
    paths: &AssocPaths,
    rel: &str,
    identity: &InstallIdentity,
) -> Result<(), RegError> {
    let live = paths.class_key(rel);
    let preserved = paths.preserved_key(rel);
    let preserved_owned = if reg.key_exists(&preserved)? {
        reg.read_string(&preserved, "__localsr_preserved_owner_cmd")?
            .is_some_and(|v| identity.is_command_owned(v.text.trim()))
    } else {
        false
    };

    let state = classify_tree(reg, &live, identity)?;
    if matches!(state, TreeState::Owned | TreeState::Partial) {
        reg.delete_tree(&live)?;
        if preserved_owned {
            copy_tree(reg, &preserved, &live)?;
            strip_transient_markers(reg, &live)?;
            reg.delete_tree(&preserved)?;
        }
    } else if state == TreeState::Absent && preserved_owned {
        copy_tree(reg, &preserved, &live)?;
        strip_transient_markers(reg, &live)?;
        reg.delete_tree(&preserved)?;
    } else if preserved_owned {
        reg.delete_tree(&preserved)?;
    }
    Ok(())
}

#[cfg(any(windows, test))]
fn run_uninstall<R: AssocRegistry>(
    reg: &mut R,
    paths: &AssocPaths,
    scope: Scope,
    identity: &InstallIdentity,
) -> i32 {
    let mut core_err = recover_transactions(reg, paths, identity, true).is_err();
    let mut legacy_err = false;

    if !core_err {
        let app_rel = AssocPaths::app_rel();
        if restore_preserved_or_delete(reg, paths, &app_rel, identity).is_err() {
            core_err = true;
        }

        let run_prog_key = paths.class_key(RUN_PROG_ID);
        let run_is_foreign = match classify_tree(reg, &run_prog_key, identity) {
            Ok(TreeState::Foreign) => true,
            Ok(_) => false,
            Err(_) => {
                core_err = true;
                true
            }
        };
        if !run_is_foreign {
            if clean_single_ext(reg, paths, scope, RUN_EXT, RUN_PROG_ID, false).is_err() {
                core_err = true;
            }
            if restore_preserved_or_delete(reg, paths, RUN_PROG_ID, identity).is_err() {
                core_err = true;
            }
        }

        let _ = reg.delete_key_if_empty(&format!(r"{}\Applications", paths.preserved_root()));
        let _ = reg.delete_key_if_empty(&paths.preserved_root());
    }

    if clean_legacy_media_group(reg, paths, scope, identity, IMAGE_CLASS, IMAGE_EXTS) {
        legacy_err = true;
    }
    if clean_legacy_media_group(reg, paths, scope, identity, VIDEO_CLASS, VIDEO_EXTS) {
        legacy_err = true;
    }

    let any_err = core_err || legacy_err;
    if !any_err {
        let owns_product_key = match reg.read_string(&paths.product_key, "") {
            Ok(Some(v)) if !v.text.trim().is_empty() => identity.matches_current_dir(v.text.trim()),
            Ok(_) => true,
            Err(_) => false,
        };
        if owns_product_key {
            let _ = reg.delete_value(&paths.product_key, "PrevAssocInstDir");
            let _ = reg.delete_value(&paths.product_key, "LegacyAssocInstDir");
        }
    } else if !identity.display_long_dir.is_empty() {
        let _ = reg.write_string(
            &paths.product_key,
            "PrevAssocInstDir",
            &RegStr::sz(&identity.display_long_dir),
        );
        if reg
            .read_string(&paths.product_key, "LegacyAssocInstDir")
            .ok()
            .flatten()
            .is_none_or(|v| v.text.trim().is_empty())
        {
            let _ = reg.write_string(
                &paths.product_key,
                "LegacyAssocInstDir",
                &RegStr::sz(&identity.display_long_dir),
            );
        }
    }

    if core_err {
        2
    } else if legacy_err {
        3
    } else {
        0
    }
}

#[cfg(any(windows, test))]
fn execute_operation<R: AssocRegistry>(
    reg: &mut R,
    paths: &AssocPaths,
    op: Operation,
    scope: Scope,
    identity: &InstallIdentity,
) -> i32 {
    match op {
        Operation::Install => run_install(reg, paths, scope, identity),
        Operation::UninstallPreflight => run_uninstall_preflight(reg, paths, scope, identity),
        Operation::Uninstall => run_uninstall(reg, paths, scope, identity),
    }
}

#[cfg(windows)]
mod win32 {
    use std::{
        ffi::{c_void, OsStr, OsString},
        os::windows::ffi::{OsStrExt, OsStringExt},
        path::Path,
    };

    use windows_sys::Win32::System::Registry::{
        HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, KEY_CREATE_SUB_KEY, KEY_ENUMERATE_SUB_KEYS,
        KEY_QUERY_VALUE, KEY_READ, KEY_SET_VALUE, REG_EXPAND_SZ, REG_SZ,
    };

    use super::{
        execute_operation, parse_cli_args, trim_trailing_sep_preserve_case, AssocPaths,
        AssocRegistry, DirAlias, InstallIdentity, Operation, RawRegValue, RegError, RegStr,
        RegStrKind, Scope, APP_BINARY,
    };

    type Handle = *mut c_void;

    const DELETE_ACCESS: u32 = 0x0001_0000;
    const ERROR_SUCCESS: u32 = 0;
    const ERROR_FILE_NOT_FOUND: u32 = 2;
    const ERROR_PATH_NOT_FOUND: u32 = 3;
    const ERROR_ACCESS_DENIED: u32 = 5;
    const ERROR_NO_MORE_ITEMS: u32 = 259;

    const TOKEN_QUERY: u32 = 0x0008;
    const TOKEN_USER_CLASS: u32 = 1;
    const TOKEN_ELEVATION_CLASS: u32 = 20;

    const WAIT_OBJECT_0: u32 = 0x0000_0000;
    const WAIT_ABANDONED: u32 = 0x0000_0080;

    const SHCNE_ASSOCCHANGED: i32 = 0x0800_0000;
    const SHCNF_FLUSHNOWAIT: u32 = 0x3000;

    #[repr(C)]
    struct TokenElevation {
        token_is_elevated: u32,
    }

    #[repr(C)]
    struct SidAndAttributes {
        sid: *mut c_void,
        _attributes: u32,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentProcess() -> Handle;
        fn CloseHandle(handle: Handle) -> i32;
        fn LocalFree(mem: *mut c_void) -> *mut c_void;
        fn CreateMutexW(attrs: *const c_void, initial_owner: i32, name: *const u16) -> Handle;
        fn WaitForSingleObject(handle: Handle, milliseconds: u32) -> u32;
        fn ReleaseMutex(handle: Handle) -> i32;
        fn GetLastError() -> u32;
        fn GetLongPathNameW(short: *const u16, long: *mut u16, cch: u32) -> u32;
        fn GetShortPathNameW(long: *const u16, short: *mut u16, cch: u32) -> u32;
    }

    #[link(name = "advapi32")]
    extern "system" {
        fn OpenProcessToken(
            process_handle: Handle,
            desired_access: u32,
            token_handle: *mut Handle,
        ) -> i32;
        fn GetTokenInformation(
            token_handle: Handle,
            token_information_class: u32,
            token_information: *mut c_void,
            token_information_length: u32,
            return_length: *mut u32,
        ) -> i32;
        fn ConvertSidToStringSidW(sid: *mut c_void, string_sid: *mut *mut u16) -> i32;
        fn CreateWellKnownSid(
            well_known_sid_type: u32,
            domain_sid: *const c_void,
            sid: *mut c_void,
            cb_sid: *mut u32,
        ) -> i32;
        fn CheckTokenMembership(
            token_handle: Handle,
            sid_to_check: *const c_void,
            is_member: *mut i32,
        ) -> i32;
        fn RegOpenKeyExW(
            hkey: HKEY,
            subkey: *const u16,
            options: u32,
            sam: u32,
            result: *mut HKEY,
        ) -> u32;
        fn RegCreateKeyExW(
            hkey: HKEY,
            subkey: *const u16,
            reserved: u32,
            class: *const u16,
            options: u32,
            sam: u32,
            security_attrs: *const c_void,
            result: *mut HKEY,
            disposition: *mut u32,
        ) -> u32;
        fn RegCloseKey(hkey: HKEY) -> u32;
        fn RegQueryValueExW(
            hkey: HKEY,
            value_name: *const u16,
            reserved: *const u32,
            reg_type: *mut u32,
            data: *mut u8,
            cb_data: *mut u32,
        ) -> u32;
        fn RegSetValueExW(
            hkey: HKEY,
            value_name: *const u16,
            reserved: u32,
            reg_type: u32,
            data: *const u8,
            cb_data: u32,
        ) -> u32;
        fn RegDeleteValueW(hkey: HKEY, value_name: *const u16) -> u32;
        fn RegDeleteKeyW(hkey: HKEY, subkey: *const u16) -> u32;
        fn RegEnumKeyExW(
            hkey: HKEY,
            index: u32,
            name: *mut u16,
            cch_name: *mut u32,
            reserved: *const u32,
            class: *mut u16,
            cch_class: *mut u32,
            last_write: *mut c_void,
        ) -> u32;
        fn RegEnumValueW(
            hkey: HKEY,
            index: u32,
            value_name: *mut u16,
            cch_value_name: *mut u32,
            reserved: *const u32,
            reg_type: *mut u32,
            data: *mut u8,
            cb_data: *mut u32,
        ) -> u32;
        fn RegQueryInfoKeyW(
            hkey: HKEY,
            class: *mut u16,
            cch_class: *mut u32,
            reserved: *const u32,
            subkeys: *mut u32,
            max_subkey_len: *mut u32,
            max_class_len: *mut u32,
            values: *mut u32,
            max_value_name_len: *mut u32,
            max_value_len: *mut u32,
            security_desc: *mut u32,
            last_write: *mut c_void,
        ) -> u32;
    }

    #[link(name = "shell32")]
    extern "system" {
        fn SHChangeNotify(event_id: i32, flags: u32, item1: *const c_void, item2: *const c_void);
    }

    struct OwnedRegKey(HKEY);
    impl Drop for OwnedRegKey {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    RegCloseKey(self.0);
                }
            }
        }
    }

    struct MutexGuard(Handle);
    impl Drop for MutexGuard {
        fn drop(&mut self) {
            if !self.0.is_null() {
                unsafe {
                    ReleaseMutex(self.0);
                    CloseHandle(self.0);
                }
            }
        }
    }

    fn to_wide(s: &str) -> Vec<u16> {
        OsStr::new(s)
            .encode_wide()
            .chain(std::iter::once(0))
            .collect()
    }

    fn map_reg_err(code: u32) -> RegError {
        match code {
            ERROR_FILE_NOT_FOUND | ERROR_PATH_NOT_FOUND => RegError::NotFound,
            ERROR_ACCESS_DENIED => RegError::AccessDenied,
            _ => RegError::Other,
        }
    }

    fn token_has_well_known_sid(well_known_sid_type: u32) -> bool {
        let mut sid_buf = [0u8; 68];
        let mut sid_len = sid_buf.len() as u32;
        let created = unsafe {
            CreateWellKnownSid(
                well_known_sid_type,
                std::ptr::null(),
                sid_buf.as_mut_ptr().cast::<c_void>(),
                &mut sid_len,
            )
        };
        if created == 0 {
            return false;
        }
        let mut is_member = 0i32;
        let checked = unsafe {
            CheckTokenMembership(
                std::ptr::null_mut(),
                sid_buf.as_ptr().cast::<c_void>(),
                &mut is_member,
            )
        };
        checked != 0 && is_member != 0
    }

    fn is_process_elevated() -> Result<bool, ()> {
        const WIN_LOCAL_SYSTEM_SID: u32 = 22;
        const WIN_BUILTIN_ADMINISTRATORS_SID: u32 = 26;

        let mut token: Handle = std::ptr::null_mut();
        if unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) } == 0 {
            return Err(());
        }
        let mut elevation = TokenElevation {
            token_is_elevated: 0,
        };
        let mut returned = 0u32;
        let ok = unsafe {
            GetTokenInformation(
                token,
                TOKEN_ELEVATION_CLASS,
                (&mut elevation as *mut TokenElevation).cast::<c_void>(),
                std::mem::size_of::<TokenElevation>() as u32,
                &mut returned,
            )
        };
        unsafe {
            CloseHandle(token);
        }
        if ok == 0 {
            return Err(());
        }
        if elevation.token_is_elevated == 0 {
            return Ok(false);
        }
        // Match installer.nsi QueryTokenElevation: require enabled Administrators (26) or
        // LocalSystem (22) membership so a non-admin token under EnableLUA=0 is treated as user scope.
        Ok(token_has_well_known_sid(WIN_BUILTIN_ADMINISTRATORS_SID)
            || token_has_well_known_sid(WIN_LOCAL_SYSTEM_SID))
    }

    fn current_user_sid() -> Option<String> {
        let mut token: Handle = std::ptr::null_mut();
        if unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) } == 0 {
            return None;
        }
        let mut needed = 0u32;
        unsafe {
            GetTokenInformation(
                token,
                TOKEN_USER_CLASS,
                std::ptr::null_mut(),
                0,
                &mut needed,
            );
        }
        if needed == 0 {
            unsafe {
                CloseHandle(token);
            }
            return None;
        }
        let mut buf = vec![0u8; needed as usize];
        let ok = unsafe {
            GetTokenInformation(
                token,
                TOKEN_USER_CLASS,
                buf.as_mut_ptr().cast::<c_void>(),
                needed,
                &mut needed,
            )
        };
        unsafe {
            CloseHandle(token);
        }
        if ok == 0 {
            return None;
        }
        let user = unsafe { &*(buf.as_ptr().cast::<SidAndAttributes>()) };
        let mut sid_ptr: *mut u16 = std::ptr::null_mut();
        if unsafe { ConvertSidToStringSidW(user.sid, &mut sid_ptr) } == 0 || sid_ptr.is_null() {
            return None;
        }
        let mut len = 0usize;
        while unsafe { *sid_ptr.add(len) } != 0 {
            len += 1;
        }
        let slice = unsafe { std::slice::from_raw_parts(sid_ptr, len) };
        let sid = OsString::from_wide(slice).to_string_lossy().into_owned();
        unsafe {
            LocalFree(sid_ptr.cast::<c_void>());
        }
        Some(sid)
    }

    fn acquire_hive_mutex(scope: Scope) -> Option<MutexGuard> {
        let name = match scope {
            Scope::Machine => "Global\\LocalSR_FileAssoc_HKLM".to_owned(),
            Scope::User => {
                let sid = current_user_sid().unwrap_or_else(|| "Default".into());
                format!("Local\\LocalSR_FileAssoc_HKCU_{sid}")
            }
        };
        let wide = to_wide(&name);
        let handle = unsafe { CreateMutexW(std::ptr::null(), 0, wide.as_ptr()) };
        if handle.is_null() {
            let _ = unsafe { GetLastError() };
            return None;
        }
        let wait = unsafe { WaitForSingleObject(handle, 30_000) };
        if wait == WAIT_OBJECT_0 || wait == WAIT_ABANDONED {
            Some(MutexGuard(handle))
        } else {
            unsafe {
                CloseHandle(handle);
            }
            None
        }
    }

    fn resolve_long_path(path: &str) -> Option<String> {
        let wide = to_wide(path);
        let needed = unsafe { GetLongPathNameW(wide.as_ptr(), std::ptr::null_mut(), 0) };
        if needed == 0 {
            return None;
        }
        let mut buf = vec![0u16; needed as usize + 1];
        let written =
            unsafe { GetLongPathNameW(wide.as_ptr(), buf.as_mut_ptr(), buf.len() as u32) };
        if written == 0 || written as usize >= buf.len() {
            return None;
        }
        Some(
            OsString::from_wide(&buf[..written as usize])
                .to_string_lossy()
                .into_owned(),
        )
    }

    fn resolve_short_path(path: &str) -> Option<String> {
        let wide = to_wide(path);
        let needed = unsafe { GetShortPathNameW(wide.as_ptr(), std::ptr::null_mut(), 0) };
        if needed == 0 {
            return None;
        }
        let mut buf = vec![0u16; needed as usize + 1];
        let written =
            unsafe { GetShortPathNameW(wide.as_ptr(), buf.as_mut_ptr(), buf.len() as u32) };
        if written == 0 || written as usize >= buf.len() {
            return None;
        }
        Some(
            OsString::from_wide(&buf[..written as usize])
                .to_string_lossy()
                .into_owned(),
        )
    }

    fn resolve_dir_alias(raw_dir: &str) -> (String, DirAlias) {
        let clean = trim_trailing_sep_preserve_case(raw_dir);
        let long = resolve_long_path(&clean)
            .map(|p| trim_trailing_sep_preserve_case(&p))
            .unwrap_or_else(|| clean.clone());
        let short = resolve_short_path(&clean)
            .map(|p| trim_trailing_sep_preserve_case(&p))
            .unwrap_or_default();
        let exe_candidate = format!(r"{clean}\{APP_BINARY}");
        let short_exe = resolve_short_path(&exe_candidate)
            .and_then(|p| {
                Path::new(&p)
                    .file_name()
                    .map(|n| n.to_string_lossy().into_owned())
            })
            .unwrap_or_default();
        let alias = DirAlias::from_parts(&clean, &long, &short, &short_exe);
        (long, alias)
    }

    pub(super) struct Win32Registry {
        pub(super) root: HKEY,
    }

    impl Win32Registry {
        fn open(&self, path: &str, sam: u32) -> Result<OwnedRegKey, RegError> {
            let wide = to_wide(path);
            let mut key: HKEY = std::ptr::null_mut();
            let code = unsafe { RegOpenKeyExW(self.root, wide.as_ptr(), 0, sam, &mut key) };
            if code == ERROR_SUCCESS {
                Ok(OwnedRegKey(key))
            } else {
                Err(map_reg_err(code))
            }
        }

        fn create(&self, path: &str, sam: u32) -> Result<OwnedRegKey, RegError> {
            let wide = to_wide(path);
            let mut key: HKEY = std::ptr::null_mut();
            let mut disp = 0u32;
            let code = unsafe {
                RegCreateKeyExW(
                    self.root,
                    wide.as_ptr(),
                    0,
                    std::ptr::null(),
                    0,
                    sam,
                    std::ptr::null(),
                    &mut key,
                    &mut disp,
                )
            };
            if code == ERROR_SUCCESS {
                Ok(OwnedRegKey(key))
            } else {
                Err(map_reg_err(code))
            }
        }
    }

    impl AssocRegistry for Win32Registry {
        fn key_exists(&self, path: &str) -> Result<bool, RegError> {
            match self.open(path, KEY_QUERY_VALUE) {
                Ok(_) => Ok(true),
                Err(RegError::NotFound) => Ok(false),
                Err(err) => Err(err),
            }
        }

        fn value_exists(&self, path: &str, name: &str) -> Result<bool, RegError> {
            let key = match self.open(path, KEY_QUERY_VALUE) {
                Ok(k) => k,
                Err(RegError::NotFound) => return Ok(false),
                Err(err) => return Err(err),
            };
            let wide_name = to_wide(name);
            let mut reg_type = 0u32;
            let code = unsafe {
                RegQueryValueExW(
                    key.0,
                    wide_name.as_ptr(),
                    std::ptr::null(),
                    &mut reg_type,
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                )
            };
            match code {
                ERROR_SUCCESS => Ok(true),
                ERROR_FILE_NOT_FOUND | ERROR_PATH_NOT_FOUND => Ok(false),
                other => Err(map_reg_err(other)),
            }
        }

        fn can_write_key(&self, path: &str) -> Result<bool, RegError> {
            let mut probe = path.to_owned();
            loop {
                match self.open(&probe, KEY_SET_VALUE | KEY_CREATE_SUB_KEY) {
                    Ok(_) => return Ok(true),
                    Err(RegError::AccessDenied) => return Ok(false),
                    Err(RegError::NotFound) => {
                        if let Some((parent, _)) = probe.rsplit_once('\\') {
                            probe = parent.to_owned();
                        } else {
                            return Ok(false);
                        }
                    }
                    Err(err) => return Err(err),
                }
            }
        }

        fn can_delete_tree(&self, path: &str) -> Result<bool, RegError> {
            match self.open(
                path,
                DELETE_ACCESS | KEY_ENUMERATE_SUB_KEYS | KEY_QUERY_VALUE,
            ) {
                Ok(_) => {}
                Err(RegError::NotFound) => return Ok(true),
                Err(RegError::AccessDenied) => return Ok(false),
                Err(err) => return Err(err),
            }
            for child in self.list_subkeys(path)? {
                if !self.can_delete_tree(&format!(r"{path}\{child}"))? {
                    return Ok(false);
                }
            }
            Ok(true)
        }

        fn read_string(&self, path: &str, name: &str) -> Result<Option<RegStr>, RegError> {
            let key = match self.open(path, KEY_QUERY_VALUE) {
                Ok(k) => k,
                Err(RegError::NotFound) => return Ok(None),
                Err(err) => return Err(err),
            };
            let wide_name = to_wide(name);
            let mut reg_type = 0u32;
            let mut byte_len = 0u32;
            let code = unsafe {
                RegQueryValueExW(
                    key.0,
                    wide_name.as_ptr(),
                    std::ptr::null(),
                    &mut reg_type,
                    std::ptr::null_mut(),
                    &mut byte_len,
                )
            };
            match code {
                ERROR_SUCCESS => {}
                ERROR_FILE_NOT_FOUND | ERROR_PATH_NOT_FOUND => return Ok(None),
                other => return Err(map_reg_err(other)),
            }
            let kind = match reg_type {
                REG_SZ => RegStrKind::Sz,
                REG_EXPAND_SZ => RegStrKind::ExpandSz,
                _ => return Err(RegError::MalformedType),
            };
            if byte_len == 0 {
                return Ok(Some(RegStr {
                    text: String::new(),
                    kind,
                }));
            }
            if byte_len % 2 != 0 {
                return Err(RegError::MalformedType);
            }
            let mut buf = vec![0u8; byte_len as usize];
            let mut actual = byte_len;
            let code2 = unsafe {
                RegQueryValueExW(
                    key.0,
                    wide_name.as_ptr(),
                    std::ptr::null(),
                    &mut reg_type,
                    buf.as_mut_ptr(),
                    &mut actual,
                )
            };
            if code2 != ERROR_SUCCESS {
                return Err(map_reg_err(code2));
            }
            if actual % 2 != 0 {
                return Err(RegError::MalformedType);
            }
            let u16_len = (actual as usize) / 2;
            let mut words = Vec::with_capacity(u16_len);
            for chunk in buf[..actual as usize].chunks_exact(2) {
                words.push(u16::from_le_bytes([chunk[0], chunk[1]]));
            }
            if let Some(nul_pos) = words.iter().position(|&c| c == 0) {
                words.truncate(nul_pos);
            }
            let text = String::from_utf16(&words).map_err(|_| RegError::MalformedType)?;
            Ok(Some(RegStr { text, kind }))
        }

        fn write_string(&mut self, path: &str, name: &str, value: &RegStr) -> Result<(), RegError> {
            let key = self.create(path, KEY_SET_VALUE)?;
            let wide_name = to_wide(name);
            let wide_val = to_wide(&value.text);
            let reg_type = match value.kind {
                RegStrKind::Sz => REG_SZ,
                RegStrKind::ExpandSz => REG_EXPAND_SZ,
            };
            let code = unsafe {
                RegSetValueExW(
                    key.0,
                    wide_name.as_ptr(),
                    0,
                    reg_type,
                    wide_val.as_ptr().cast::<u8>(),
                    (wide_val.len() * 2) as u32,
                )
            };
            if code == ERROR_SUCCESS {
                Ok(())
            } else {
                Err(map_reg_err(code))
            }
        }

        fn delete_value(&mut self, path: &str, name: &str) -> Result<(), RegError> {
            let key = match self.open(path, KEY_SET_VALUE) {
                Ok(k) => k,
                Err(RegError::NotFound) => return Ok(()),
                Err(err) => return Err(err),
            };
            let wide_name = to_wide(name);
            let code = unsafe { RegDeleteValueW(key.0, wide_name.as_ptr()) };
            match code {
                ERROR_SUCCESS | ERROR_FILE_NOT_FOUND | ERROR_PATH_NOT_FOUND => Ok(()),
                other => Err(map_reg_err(other)),
            }
        }

        fn list_subkeys(&self, path: &str) -> Result<Vec<String>, RegError> {
            let key = match self.open(path, KEY_ENUMERATE_SUB_KEYS | KEY_QUERY_VALUE) {
                Ok(k) => k,
                Err(RegError::NotFound) => return Ok(Vec::new()),
                Err(err) => return Err(err),
            };
            let mut max_len = 0u32;
            let info_code = unsafe {
                RegQueryInfoKeyW(
                    key.0,
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    std::ptr::null(),
                    std::ptr::null_mut(),
                    &mut max_len,
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                )
            };
            if info_code != ERROR_SUCCESS {
                return Err(map_reg_err(info_code));
            }
            let buf_cap = (max_len as usize).max(256) + 2;
            let mut out = Vec::new();
            let mut idx = 0u32;
            loop {
                let mut buf = vec![0u16; buf_cap];
                let mut len = buf_cap as u32;
                let code = unsafe {
                    RegEnumKeyExW(
                        key.0,
                        idx,
                        buf.as_mut_ptr(),
                        &mut len,
                        std::ptr::null(),
                        std::ptr::null_mut(),
                        std::ptr::null_mut(),
                        std::ptr::null_mut(),
                    )
                };
                if code == ERROR_NO_MORE_ITEMS {
                    break;
                }
                if code != ERROR_SUCCESS {
                    return Err(map_reg_err(code));
                }
                out.push(
                    OsString::from_wide(&buf[..len as usize])
                        .to_string_lossy()
                        .into_owned(),
                );
                idx += 1;
            }
            Ok(out)
        }

        fn list_raw_values(&self, path: &str) -> Result<Vec<(String, RawRegValue)>, RegError> {
            let key = match self.open(path, KEY_READ) {
                Ok(k) => k,
                Err(RegError::NotFound) => return Ok(Vec::new()),
                Err(err) => return Err(err),
            };
            let mut max_name = 0u32;
            let mut max_data = 0u32;
            let info_code = unsafe {
                RegQueryInfoKeyW(
                    key.0,
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    std::ptr::null(),
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                    &mut max_name,
                    &mut max_data,
                    std::ptr::null_mut(),
                    std::ptr::null_mut(),
                )
            };
            if info_code != ERROR_SUCCESS {
                return Err(map_reg_err(info_code));
            }
            let name_cap = (max_name as usize).max(256) + 2;
            let data_cap = (max_data as usize).max(64) + 2;
            let mut out = Vec::new();
            let mut idx = 0u32;
            loop {
                let mut name_buf = vec![0u16; name_cap];
                let mut name_len = name_cap as u32;
                let mut data_buf = vec![0u8; data_cap];
                let mut data_len = data_cap as u32;
                let mut reg_type = 0u32;
                let code = unsafe {
                    RegEnumValueW(
                        key.0,
                        idx,
                        name_buf.as_mut_ptr(),
                        &mut name_len,
                        std::ptr::null(),
                        &mut reg_type,
                        data_buf.as_mut_ptr(),
                        &mut data_len,
                    )
                };
                if code == ERROR_NO_MORE_ITEMS {
                    break;
                }
                if code != ERROR_SUCCESS {
                    return Err(map_reg_err(code));
                }
                data_buf.truncate(data_len as usize);
                let name = OsString::from_wide(&name_buf[..name_len as usize])
                    .to_string_lossy()
                    .into_owned();
                out.push((
                    name,
                    RawRegValue {
                        reg_type,
                        bytes: data_buf,
                    },
                ));
                idx += 1;
            }
            Ok(out)
        }

        fn write_raw_value(
            &mut self,
            path: &str,
            name: &str,
            raw: &RawRegValue,
        ) -> Result<(), RegError> {
            let key = self.create(path, KEY_SET_VALUE)?;
            let wide_name = to_wide(name);
            let ptr = if raw.bytes.is_empty() {
                std::ptr::null()
            } else {
                raw.bytes.as_ptr()
            };
            let code = unsafe {
                RegSetValueExW(
                    key.0,
                    wide_name.as_ptr(),
                    0,
                    raw.reg_type,
                    ptr,
                    raw.bytes.len() as u32,
                )
            };
            if code == ERROR_SUCCESS {
                Ok(())
            } else {
                Err(map_reg_err(code))
            }
        }

        fn ensure_key(&mut self, path: &str) -> Result<(), RegError> {
            let _ = self.create(path, KEY_SET_VALUE)?;
            Ok(())
        }

        fn delete_key_if_empty(&mut self, path: &str) -> Result<bool, RegError> {
            let (subkeys, values) = {
                let key = match self.open(path, KEY_QUERY_VALUE | KEY_ENUMERATE_SUB_KEYS) {
                    Ok(k) => k,
                    Err(RegError::NotFound) => return Ok(true),
                    Err(err) => return Err(err),
                };
                let mut subkeys = 0u32;
                let mut values = 0u32;
                let code = unsafe {
                    RegQueryInfoKeyW(
                        key.0,
                        std::ptr::null_mut(),
                        std::ptr::null_mut(),
                        std::ptr::null(),
                        &mut subkeys,
                        std::ptr::null_mut(),
                        std::ptr::null_mut(),
                        &mut values,
                        std::ptr::null_mut(),
                        std::ptr::null_mut(),
                        std::ptr::null_mut(),
                        std::ptr::null_mut(),
                    )
                };
                if code != ERROR_SUCCESS {
                    return Err(map_reg_err(code));
                }
                (subkeys, values)
            };
            if subkeys > 0 || values > 0 {
                return Ok(false);
            }
            let wide = to_wide(path);
            let code = unsafe { RegDeleteKeyW(self.root, wide.as_ptr()) };
            match code {
                ERROR_SUCCESS | ERROR_FILE_NOT_FOUND | ERROR_PATH_NOT_FOUND => Ok(true),
                other => Err(map_reg_err(other)),
            }
        }

        fn delete_tree(&mut self, path: &str) -> Result<(), RegError> {
            if !self.key_exists(path)? {
                return Ok(());
            }
            for child in self.list_subkeys(path)? {
                self.delete_tree(&format!(r"{path}\{child}"))?;
            }
            let wide = to_wide(path);
            let code = unsafe { RegDeleteKeyW(self.root, wide.as_ptr()) };
            match code {
                ERROR_SUCCESS | ERROR_FILE_NOT_FOUND | ERROR_PATH_NOT_FOUND => Ok(()),
                other => Err(map_reg_err(other)),
            }
        }
    }

    pub(super) fn run_cli(args: &[OsString]) -> i32 {
        let Some(parsed) = parse_cli_args(args) else {
            return 1;
        };
        let Ok((op, scope)) = parsed else {
            return 1;
        };
        if crate::portable_copy::current().is_some() {
            return 1;
        }
        let Ok(elevated) = is_process_elevated() else {
            return 1;
        };
        match (scope, elevated) {
            (Scope::Machine, true) | (Scope::User, false) => {}
            _ => return 1,
        }

        let Ok(exe_path) = std::env::current_exe() else {
            return 1;
        };
        let Some(inst_dir) = exe_path.parent().and_then(|p| p.to_str()) else {
            return 1;
        };
        if inst_dir.trim().is_empty() {
            return 1;
        }

        let Some(_mutex) = acquire_hive_mutex(scope) else {
            return 2;
        };

        let root = match scope {
            Scope::User => HKEY_CURRENT_USER,
            Scope::Machine => HKEY_LOCAL_MACHINE,
        };
        let mut reg = Win32Registry { root };
        let paths = AssocPaths::default();
        let (display_long_dir, current) = resolve_dir_alias(inst_dir);
        let mut previous = Vec::new();
        for value_name in ["PrevAssocInstDir", "LegacyAssocInstDir"] {
            if let Ok(Some(prev)) = reg.read_string(&paths.product_key, value_name) {
                let dir = prev.text.trim();
                if !dir.is_empty() {
                    let (_, alias) = resolve_dir_alias(dir);
                    previous.push(alias);
                }
            }
        }
        let identity = InstallIdentity {
            display_long_dir,
            current,
            previous,
        };

        let code = execute_operation(&mut reg, &paths, op, scope, &identity);
        if matches!(op, Operation::Install | Operation::Uninstall) {
            unsafe {
                SHChangeNotify(
                    SHCNE_ASSOCCHANGED,
                    SHCNF_FLUSHNOWAIT,
                    std::ptr::null(),
                    std::ptr::null(),
                );
            }
        }
        code
    }
}

#[cfg(test)]
mod tests {
    use std::collections::{BTreeMap, BTreeSet};

    use super::*;

    const REG_SZ_TYPE: u32 = 1;
    const REG_EXPAND_SZ_TYPE: u32 = 2;
    const REG_DWORD_TYPE: u32 = 4;

    #[derive(Default)]
    struct MockRegistry {
        keys: BTreeMap<String, BTreeMap<String, RawRegValue>>,
        key_casing: BTreeMap<String, String>,
        read_denied: BTreeSet<String>,
        write_denied: BTreeSet<String>,
    }

    impl MockRegistry {
        fn norm(path: &str) -> String {
            path.trim_matches('\\').to_ascii_lowercase()
        }

        fn encode_str(value: &RegStr) -> RawRegValue {
            let mut bytes = Vec::with_capacity((value.text.len() + 1) * 2);
            for unit in value.text.encode_utf16().chain(std::iter::once(0)) {
                bytes.extend_from_slice(&unit.to_le_bytes());
            }
            RawRegValue {
                reg_type: match value.kind {
                    RegStrKind::Sz => REG_SZ_TYPE,
                    RegStrKind::ExpandSz => REG_EXPAND_SZ_TYPE,
                },
                bytes,
            }
        }

        fn ensure_ancestors(&mut self, path: &str) {
            let trimmed = path.trim_matches('\\');
            let mut acc = String::new();
            for part in trimmed.split('\\') {
                if !acc.is_empty() {
                    acc.push('\\');
                }
                acc.push_str(part);
                let norm = Self::norm(&acc);
                self.keys.entry(norm.clone()).or_default();
                self.key_casing
                    .entry(norm)
                    .or_insert_with(|| part.to_owned());
            }
        }

        fn deny_write(&mut self, path: &str) {
            self.write_denied.insert(Self::norm(path));
        }

        fn deny_read(&mut self, path: &str) {
            self.read_denied.insert(Self::norm(path));
        }

        fn check_read(&self, path: &str) -> Result<(), RegError> {
            let norm = Self::norm(path);
            for denied in &self.read_denied {
                if &norm == denied || norm.starts_with(&format!(r"{denied}\")) {
                    return Err(RegError::AccessDenied);
                }
            }
            Ok(())
        }

        fn check_write(&self, path: &str) -> Result<(), RegError> {
            let norm = Self::norm(path);
            for denied in &self.write_denied {
                if &norm == denied || norm.starts_with(&format!(r"{denied}\")) {
                    return Err(RegError::AccessDenied);
                }
            }
            Ok(())
        }
    }

    impl AssocRegistry for MockRegistry {
        fn key_exists(&self, path: &str) -> Result<bool, RegError> {
            self.check_read(path)?;
            Ok(self.keys.contains_key(&Self::norm(path)))
        }

        fn value_exists(&self, path: &str, name: &str) -> Result<bool, RegError> {
            self.check_read(path)?;
            let Some(values) = self.keys.get(&Self::norm(path)) else {
                return Ok(false);
            };
            let target = name.to_ascii_lowercase();
            Ok(values.keys().any(|k| k.to_ascii_lowercase() == target))
        }

        fn can_write_key(&self, path: &str) -> Result<bool, RegError> {
            Ok(self.check_write(path).is_ok())
        }

        fn can_delete_tree(&self, path: &str) -> Result<bool, RegError> {
            let norm = Self::norm(path);
            for denied in &self.write_denied {
                if &norm == denied
                    || norm.starts_with(&format!(r"{denied}\"))
                    || denied.starts_with(&format!(r"{norm}\"))
                {
                    return Ok(false);
                }
            }
            Ok(true)
        }

        fn read_string(&self, path: &str, name: &str) -> Result<Option<RegStr>, RegError> {
            self.check_read(path)?;
            let Some(values) = self.keys.get(&Self::norm(path)) else {
                return Ok(None);
            };
            let target = name.to_ascii_lowercase();
            let Some((_, raw)) = values
                .iter()
                .find(|(k, _)| k.to_ascii_lowercase() == target)
            else {
                return Ok(None);
            };
            let kind = match raw.reg_type {
                REG_SZ_TYPE => RegStrKind::Sz,
                REG_EXPAND_SZ_TYPE => RegStrKind::ExpandSz,
                _ => return Err(RegError::MalformedType),
            };
            if raw.bytes.len() % 2 != 0 {
                return Err(RegError::MalformedType);
            }
            let mut words = Vec::with_capacity(raw.bytes.len() / 2);
            for chunk in raw.bytes.chunks_exact(2) {
                words.push(u16::from_le_bytes([chunk[0], chunk[1]]));
            }
            if let Some(pos) = words.iter().position(|&w| w == 0) {
                words.truncate(pos);
            }
            let text = String::from_utf16(&words).map_err(|_| RegError::MalformedType)?;
            Ok(Some(RegStr { text, kind }))
        }

        fn write_string(&mut self, path: &str, name: &str, value: &RegStr) -> Result<(), RegError> {
            self.write_raw_value(path, name, &Self::encode_str(value))
        }

        fn delete_value(&mut self, path: &str, name: &str) -> Result<(), RegError> {
            self.check_write(path)?;
            if let Some(values) = self.keys.get_mut(&Self::norm(path)) {
                let target = name.to_ascii_lowercase();
                let existing = values
                    .keys()
                    .find(|k| k.to_ascii_lowercase() == target)
                    .cloned();
                if let Some(k) = existing {
                    values.remove(&k);
                }
            }
            Ok(())
        }

        fn list_subkeys(&self, path: &str) -> Result<Vec<String>, RegError> {
            self.check_read(path)?;
            let norm = Self::norm(path);
            if !self.keys.contains_key(&norm) {
                return Ok(Vec::new());
            }
            let prefix = format!(r"{norm}\");
            let mut children = Vec::new();
            for key in self.keys.keys() {
                if let Some(rest) = key.strip_prefix(&prefix) {
                    if !rest.is_empty() && !rest.contains('\\') {
                        let cased = self
                            .key_casing
                            .get(key)
                            .cloned()
                            .unwrap_or_else(|| rest.to_owned());
                        children.push(cased);
                    }
                }
            }
            Ok(children)
        }

        fn list_raw_values(&self, path: &str) -> Result<Vec<(String, RawRegValue)>, RegError> {
            self.check_read(path)?;
            let Some(values) = self.keys.get(&Self::norm(path)) else {
                return Ok(Vec::new());
            };
            Ok(values.iter().map(|(k, v)| (k.clone(), v.clone())).collect())
        }

        fn write_raw_value(
            &mut self,
            path: &str,
            name: &str,
            raw: &RawRegValue,
        ) -> Result<(), RegError> {
            self.check_write(path)?;
            self.ensure_ancestors(path);
            let values = self.keys.get_mut(&Self::norm(path)).unwrap();
            let target = name.to_ascii_lowercase();
            if let Some(existing) = values
                .keys()
                .find(|k| k.to_ascii_lowercase() == target)
                .cloned()
            {
                values.remove(&existing);
            }
            values.insert(name.to_owned(), raw.clone());
            Ok(())
        }

        fn ensure_key(&mut self, path: &str) -> Result<(), RegError> {
            self.check_write(path)?;
            self.ensure_ancestors(path);
            Ok(())
        }

        fn delete_key_if_empty(&mut self, path: &str) -> Result<bool, RegError> {
            self.check_write(path)?;
            let norm = Self::norm(path);
            let Some(values) = self.keys.get(&norm) else {
                return Ok(true);
            };
            if !values.is_empty() || !self.list_subkeys(path)?.is_empty() {
                return Ok(false);
            }
            self.keys.remove(&norm);
            self.key_casing.remove(&norm);
            Ok(true)
        }

        fn delete_tree(&mut self, path: &str) -> Result<(), RegError> {
            if !self.can_delete_tree(path)? {
                return Err(RegError::AccessDenied);
            }
            let norm = Self::norm(path);
            let prefix = format!(r"{norm}\");
            let to_remove: Vec<String> = self
                .keys
                .keys()
                .filter(|k| *k == &norm || k.starts_with(&prefix))
                .cloned()
                .collect();
            for k in to_remove {
                self.keys.remove(&k);
                self.key_casing.remove(&k);
            }
            Ok(())
        }
    }

    fn sample_identity(dir: &str) -> InstallIdentity {
        let clean = trim_trailing_sep_preserve_case(dir);
        InstallIdentity {
            display_long_dir: clean.clone(),
            current: DirAlias::from_parts(&clean, &clean, r"C:\PROGRA~1\LocalSR", "LOCALS~1.EXE"),
            previous: Vec::new(),
        }
    }

    #[test]
    fn fault_during_default_run_write_rolls_back_openwith_and_run_cleanly() {
        let mut reg = MockRegistry::default();
        let paths = AssocPaths::default();
        let id = sample_identity(r"C:\Users\Alice\AppData\Local\LocalSR\");
        assert_eq!(RegError::NotFound, RegError::NotFound);
        assert_eq!(RegError::Other, RegError::Other);
        reg.ensure_key(&paths.classes_root).unwrap();

        // Seed existing foreign .localsr-run ProgID, then lock `LocalSR run request\shell\open\command`
        // (while parent `LocalSR run request` is writable) so Phase 2b fails mid-transaction after Phase 2a wrote Open-With!
        reg.write_string(&paths.ext_key(RUN_EXT), "", &RegStr::sz("PriorPlugin.Run"))
            .unwrap();
        reg.ensure_key(&paths.class_key(RUN_PROG_ID)).unwrap();
        reg.deny_write(&format!(
            r"{}\shell\open\command",
            paths.class_key(RUN_PROG_ID)
        ));

        assert_eq!(
            execute_operation(&mut reg, &paths, Operation::Install, Scope::User, &id),
            2
        );
        assert!(!reg.key_exists(&paths.app_key()).unwrap());
        assert!(!reg
            .key_exists(&paths.bak_key(&AssocPaths::app_rel()))
            .unwrap());
        assert_eq!(
            reg.read_string(&paths.ext_key(RUN_EXT), "").unwrap(),
            Some(RegStr::sz("PriorPlugin.Run"))
        );
    }

    #[test]
    fn constants_match_tauri_conf_file_associations() {
        let conf_text = include_str!("../tauri.conf.json");
        let conf: serde_json::Value = serde_json::from_str(conf_text).unwrap();
        let assocs = conf["bundle"]["fileAssociations"].as_array().unwrap();

        let mut image_exts = Vec::new();
        let mut video_exts = Vec::new();
        let mut default_exts = Vec::new();
        for entry in assocs {
            let rank = entry["rank"].as_str().unwrap_or("Default");
            let name = entry["name"].as_str().unwrap_or("");
            let exts: Vec<&str> = entry["ext"]
                .as_array()
                .unwrap()
                .iter()
                .map(|v| v.as_str().unwrap())
                .collect();
            match (rank, name) {
                ("Alternate", IMAGE_CLASS) => image_exts = exts,
                ("Alternate", VIDEO_CLASS) => video_exts = exts,
                ("Default" | "Owner", RUN_PROG_ID) => {
                    assert_eq!(entry["description"].as_str(), Some(RUN_DESCRIPTION));
                    default_exts = exts;
                }
                other => panic!("unexpected association in tauri.conf.json: {other:?}"),
            }
        }
        assert_eq!(image_exts.as_slice(), IMAGE_EXTS);
        assert_eq!(video_exts.as_slice(), VIDEO_EXTS);
        assert_eq!(default_exts.as_slice(), &[RUN_EXT]);
    }

    #[test]
    fn cli_parser_accepts_only_valid_operations_and_scopes() {
        let args = |items: &[&str]| -> Vec<OsString> { items.iter().map(OsString::from).collect() };
        assert!(parse_cli_args(&args(&["localsr-next.exe", "--other"])).is_none());
        assert_eq!(
            parse_cli_args(&args(&[
                "localsr-next.exe",
                "--windows-file-associations",
                "install",
                "--scope",
                "user"
            ])),
            Some(Ok((Operation::Install, Scope::User)))
        );
        assert_eq!(
            parse_cli_args(&args(&[
                "localsr-next.exe",
                "--windows-file-associations",
                "uninstall-preflight",
                "--scope",
                "machine"
            ])),
            Some(Ok((Operation::UninstallPreflight, Scope::Machine)))
        );
        assert_eq!(
            parse_cli_args(&args(&[
                "localsr-next.exe",
                "--windows-file-associations",
                "uninstall",
                "--scope",
                "user",
                "--unexpected"
            ])),
            Some(Err(1))
        );
    }

    #[test]
    fn install_registers_openwith_and_run_request_and_cleans_legacy_083_hijacks() {
        let mut reg = MockRegistry::default();
        let paths = AssocPaths::default();
        let id = sample_identity(r"C:\Users\Alice\AppData\Local\LocalSR");
        reg.ensure_key(&paths.classes_root).unwrap();

        // Seed 0.8.3 hijacked media entries: .png had Photos.Png backup, .mp4 had no backup,
        // and .jpg had an empty '' default left behind in HKCU.
        reg.write_string(
            &paths.ext_key("png"),
            "",
            &RegStr::sz("LocalSR image input"),
        )
        .unwrap();
        reg.write_string(
            &paths.ext_key("png"),
            "LocalSR image input_backup",
            &RegStr {
                text: "PhotoViewer.FileAssoc.Png".into(),
                kind: RegStrKind::ExpandSz,
            },
        )
        .unwrap();
        reg.write_string(
            &paths.ext_key("mp4"),
            "",
            &RegStr::sz("LocalSR video input"),
        )
        .unwrap();
        reg.write_string(&paths.ext_key("jpg"), "", &RegStr::sz(""))
            .unwrap();
        reg.write_string(
            &format!(r"{}\shell\open\command", paths.class_key(IMAGE_CLASS)),
            "",
            &RegStr::sz(r#""C:\PROGRA~1\LocalSR\LOCALS~1.EXE" "%1""#),
        )
        .unwrap();
        reg.write_string(
            &format!(r"{}\shell\open\command", paths.class_key(VIDEO_CLASS)),
            "",
            &RegStr::sz(r#""C:\Users\Alice\AppData\Local\LocalSR\localsr-next.exe" "%1""#),
        )
        .unwrap();

        assert_eq!(
            execute_operation(&mut reg, &paths, Operation::Install, Scope::User, &id),
            0
        );

        // 1. SupportedTypes registered for all 43 media extensions without setting .png/.mp4 defaults.
        for sample in [".png", ".dng", ".mp4", ".mkv", ".divx"] {
            assert_eq!(
                reg.read_string(&format!(r"{}\SupportedTypes", paths.app_key()), sample)
                    .unwrap(),
                Some(RegStr::sz(""))
            );
        }
        assert_eq!(
            reg.read_string(&format!(r"{}\shell\open\command", paths.app_key()), "")
                .unwrap(),
            Some(RegStr::sz(id.open_command()))
        );

        // 2. .localsr-run registered as Default.
        assert_eq!(
            reg.read_string(&paths.ext_key(RUN_EXT), "").unwrap(),
            Some(RegStr::sz(RUN_PROG_ID))
        );
        assert_eq!(
            reg.read_string(
                &format!(r"{}\shell\open\command", paths.class_key(RUN_PROG_ID)),
                ""
            )
            .unwrap(),
            Some(RegStr::sz(id.open_command()))
        );

        // 3. Legacy 0.8.3 hijacks restored/removed, preserving REG_EXPAND_SZ backup and clearing HKCU '' shadow.
        assert_eq!(
            reg.read_string(&paths.ext_key("png"), "").unwrap(),
            Some(RegStr {
                text: "PhotoViewer.FileAssoc.Png".into(),
                kind: RegStrKind::ExpandSz,
            })
        );
        assert!(!reg.key_exists(&paths.ext_key("mp4")).unwrap());
        assert!(!reg.key_exists(&paths.ext_key("jpg")).unwrap());
        assert!(!reg.key_exists(&paths.class_key(IMAGE_CLASS)).unwrap());
        assert!(!reg.key_exists(&paths.class_key(VIDEO_CLASS)).unwrap());
        assert!(!reg
            .key_exists(&paths.bak_key(&AssocPaths::app_rel()))
            .unwrap());
        assert!(!reg.key_exists(&paths.bak_key(RUN_PROG_ID)).unwrap());

        // 4. Uninstall cleans everything cleanly.
        assert_eq!(
            execute_operation(
                &mut reg,
                &paths,
                Operation::UninstallPreflight,
                Scope::User,
                &id
            ),
            0
        );
        assert_eq!(
            execute_operation(&mut reg, &paths, Operation::Uninstall, Scope::User, &id),
            0
        );
        assert!(!reg.key_exists(&paths.app_key()).unwrap());
        assert!(!reg.key_exists(&paths.class_key(RUN_PROG_ID)).unwrap());
        assert!(!reg.key_exists(&paths.ext_key(RUN_EXT)).unwrap());
    }

    #[test]
    fn preserves_and_restores_foreign_openwith_and_tolerates_wrp_readonly_hklm_keys() {
        let mut reg = MockRegistry::default();
        let paths = AssocPaths::default();
        let id = sample_identity(r"C:\Program Files\LocalSR");
        reg.ensure_key(&paths.classes_root).unwrap();

        // Another vendor's localsr-next.exe entry with a binary value and custom command.
        reg.write_string(
            &format!(r"{}\shell\open\command", paths.app_key()),
            "",
            &RegStr::sz(r#""D:\OtherVendor\localsr-next.exe" "%1""#),
        )
        .unwrap();
        reg.write_raw_value(
            &paths.app_key(),
            "VendorFlags",
            &RawRegValue {
                reg_type: REG_DWORD_TYPE,
                bytes: 42u32.to_le_bytes().to_vec(),
            },
        )
        .unwrap();

        // Simulate a WRP-protected foreign HKLM\.png key (readable or unreadable, unwritable).
        reg.write_string(&paths.ext_key("png"), "", &RegStr::sz("pngfile"))
            .unwrap();
        reg.deny_write(&paths.ext_key("png"));
        reg.deny_read(&paths.ext_key("tif"));
        reg.deny_write(&paths.ext_key("tif"));

        assert_eq!(
            execute_operation(&mut reg, &paths, Operation::Install, Scope::Machine, &id),
            0
        );
        assert!(reg
            .key_exists(&paths.preserved_key(&AssocPaths::app_rel()))
            .unwrap());

        // WRP read-only unowned keys must not fail uninstall preflight either.
        assert_eq!(
            execute_operation(
                &mut reg,
                &paths,
                Operation::UninstallPreflight,
                Scope::Machine,
                &id
            ),
            0
        );
        assert_eq!(
            execute_operation(&mut reg, &paths, Operation::Uninstall, Scope::Machine, &id),
            0
        );

        // Foreign Open-With entry and its DWORD value are restored, and LocalSR.__preserved is gone.
        assert_eq!(
            reg.read_string(&format!(r"{}\shell\open\command", paths.app_key()), "")
                .unwrap(),
            Some(RegStr::sz(r#""D:\OtherVendor\localsr-next.exe" "%1""#))
        );
        assert_eq!(
            reg.list_raw_values(&paths.app_key()).unwrap(),
            vec![(
                "VendorFlags".into(),
                RawRegValue {
                    reg_type: REG_DWORD_TYPE,
                    bytes: 42u32.to_le_bytes().to_vec(),
                }
            )]
        );
        assert!(!reg.key_exists(&paths.preserved_root()).unwrap());
    }

    #[test]
    fn uncommitted_2pc_backup_rolls_back_and_locked_owned_key_fails_uninstall_preflight() {
        let mut reg = MockRegistry::default();
        let paths = AssocPaths::default();
        let id = sample_identity(r"C:\Users\Alice\AppData\Local\LocalSR");
        reg.ensure_key(&paths.classes_root).unwrap();

        // Simulate an interrupted v0.8.4-beta transaction using the exact v0.8.4 __ext_wal schema.
        let run_bak = paths.bak_key(RUN_PROG_ID);
        reg.write_string(&run_bak, "__localsr_bak_in_flight", &RegStr::sz("1"))
            .unwrap();
        reg.write_string(&run_bak, "__localsr_bak_empty", &RegStr::sz("1"))
            .unwrap();
        reg.write_string(&run_bak, "__localsr_bak_complete", &RegStr::sz("1"))
            .unwrap();
        reg.write_string(&run_bak, "__localsr_bak_deleting_live", &RegStr::sz("1"))
            .unwrap();
        reg.write_string(
            &run_bak,
            "__localsr_bak_target_cmd",
            &RegStr::sz(id.open_command()),
        )
        .unwrap();
        let wal = format!(r"{run_bak}\__ext_wal");
        reg.write_string(&wal, "key_existed", &RegStr::sz("1"))
            .unwrap();
        reg.write_string(
            &wal,
            "def_val",
            &RegStr {
                text: "PriorPlugin.Run".into(),
                kind: RegStrKind::ExpandSz,
            },
        )
        .unwrap();
        reg.write_string(&wal, "ready", &RegStr::sz("1")).unwrap();
        reg.write_string(&paths.ext_key(RUN_EXT), "", &RegStr::sz(RUN_PROG_ID))
            .unwrap();
        reg.write_string(
            &paths.ext_key(RUN_EXT),
            "UnrelatedVendorHint",
            &RegStr::sz("keep-me"),
        )
        .unwrap();
        reg.write_string(
            &format!(r"{}\shell\open\command", paths.class_key(RUN_PROG_ID)),
            "",
            &RegStr::sz(id.open_command()),
        )
        .unwrap();

        // Uninstall rolls back the uncommitted v0.8.4 transaction, preserving type & unrelated values!
        assert_eq!(
            execute_operation(&mut reg, &paths, Operation::Uninstall, Scope::User, &id),
            0
        );
        assert_eq!(
            reg.read_string(&paths.ext_key(RUN_EXT), "").unwrap(),
            Some(RegStr {
                text: "PriorPlugin.Run".into(),
                kind: RegStrKind::ExpandSz,
            })
        );
        assert_eq!(
            reg.read_string(&paths.ext_key(RUN_EXT), "UnrelatedVendorHint")
                .unwrap(),
            Some(RegStr::sz("keep-me"))
        );
        assert!(!reg.key_exists(&paths.class_key(RUN_PROG_ID)).unwrap());

        // Now install cleanly, lock the owned ProgID key, and verify uninstall-preflight exits 2.
        assert_eq!(
            execute_operation(&mut reg, &paths, Operation::Install, Scope::User, &id),
            0
        );
        reg.deny_write(&paths.class_key(RUN_PROG_ID));
        assert_eq!(
            execute_operation(
                &mut reg,
                &paths,
                Operation::UninstallPreflight,
                Scope::User,
                &id
            ),
            2
        );
    }

    #[test]
    fn incomplete_backup_and_interrupted_post_commit_cleanup_preserve_live_and_committed_state() {
        let mut reg = MockRegistry::default();
        let paths = AssocPaths::default();
        let id = sample_identity(r"C:\Users\Alice\AppData\Local\LocalSR");
        reg.ensure_key(&paths.classes_root).unwrap();

        // 1. Seed a complete third-party Open-With registration with multiple verbs, plus an
        // incomplete backup snapshot (crashed mid-copy before `__localsr_bak_complete` / live delete).
        reg.write_string(
            &format!(r"{}\shell\open\command", paths.app_key()),
            "",
            &RegStr::sz(r#""D:\Vendor\localsr-next.exe" "%1""#),
        )
        .unwrap();
        reg.write_string(
            &format!(r"{}\shell\edit\command", paths.app_key()),
            "",
            &RegStr::sz(r#""D:\Vendor\localsr-next.exe" --edit "%1""#),
        )
        .unwrap();
        let app_bak = paths.bak_key(&AssocPaths::app_rel());
        reg.write_string(&app_bak, "__localsr_bak_in_flight", &RegStr::sz("1"))
            .unwrap();
        reg.write_string(
            &app_bak,
            "__localsr_bak_target_cmd",
            &RegStr::sz(id.open_command()),
        )
        .unwrap();
        // Partial snapshot missing `shell\edit\command` and missing `__localsr_bak_complete`:
        reg.write_string(
            &format!(r"{app_bak}\shell\open\command"),
            "",
            &RegStr::sz(r#""D:\Vendor\localsr-next.exe" "%1""#),
        )
        .unwrap();

        // Uninstall recovery must discard the incomplete backup WITHOUT deleting `shell\edit\command`!
        assert_eq!(
            execute_operation(&mut reg, &paths, Operation::Uninstall, Scope::User, &id),
            0
        );
        assert!(!reg.key_exists(&app_bak).unwrap());
        assert_eq!(
            reg.read_string(&format!(r"{}\shell\edit\command", paths.app_key()), "")
                .unwrap(),
            Some(RegStr::sz(r#""D:\Vendor\localsr-next.exe" --edit "%1""#))
        );

        // 2. Simulate an interrupted post-commit cleanup where deleting `run_bak` failed:
        // `app_bak` MUST retain `__localsr_tx_committed = "1"` so the next run finishes commit
        // rather than rolling back `run_bak`.
        assert_eq!(
            execute_operation(&mut reg, &paths, Operation::Install, Scope::User, &id),
            0
        );
        let run_bak = paths.bak_key(RUN_PROG_ID);
        reg.write_string(&app_bak, "__localsr_bak_complete", &RegStr::sz("1"))
            .unwrap();
        reg.write_string(&app_bak, "__localsr_bak_empty", &RegStr::sz("1"))
            .unwrap();
        reg.write_string(&app_bak, "__localsr_tx_committed", &RegStr::sz("1"))
            .unwrap();
        reg.write_string(&run_bak, "__localsr_bak_complete", &RegStr::sz("1"))
            .unwrap();
        reg.write_string(&run_bak, "__localsr_bak_empty", &RegStr::sz("1"))
            .unwrap();
        reg.write_string(&run_bak, "__localsr_bak_deleting_live", &RegStr::sz("1"))
            .unwrap();
        reg.deny_write(&format!(r"{run_bak}\locked_child"));
        reg.keys
            .entry(MockRegistry::norm(&format!(r"{run_bak}\locked_child")))
            .or_default();

        // Recovery sees `committed == true`, fails on `delete_tree(run_bak)`, and retains `app_bak`!
        assert!(recover_transactions(&mut reg, &paths, &id, false).is_err());
        assert_eq!(
            reg.read_string(&app_bak, "__localsr_tx_committed").unwrap(),
            Some(RegStr::sz("1"))
        );

        // Once the lock clears, reinstall disposes both backups without rolling back `.localsr-run`.
        reg.write_denied.clear();
        assert_eq!(
            execute_operation(&mut reg, &paths, Operation::Install, Scope::User, &id),
            0
        );
        assert!(!reg.key_exists(&run_bak).unwrap());
        assert!(!reg.key_exists(&app_bak).unwrap());
        assert_eq!(
            reg.read_string(&paths.ext_key(RUN_EXT), "").unwrap(),
            Some(RegStr::sz(RUN_PROG_ID))
        );
    }

    #[test]
    fn relocation_transfers_preserved_foreign_ownership_and_ignores_malformed_media_defaults() {
        let mut reg = MockRegistry::default();
        let paths = AssocPaths::default();
        let dir_a = r"C:\Users\Alice\AppData\Local\LocalSR_A";
        let dir_b = r"C:\Users\Alice\AppData\Local\LocalSR_B";
        let id_a = sample_identity(dir_a);
        reg.ensure_key(&paths.classes_root).unwrap();

        // Third-party Open-With and LocalSR run request ProgID exist before install A.
        reg.write_string(
            &format!(r"{}\shell\open\command", paths.app_key()),
            "",
            &RegStr::sz(r#""D:\Other\localsr-next.exe" "%1""#),
        )
        .unwrap();
        reg.write_string(
            &format!(r"{}\shell\open\command", paths.class_key(RUN_PROG_ID)),
            "",
            &RegStr::sz(r#""D:\Other\runner.exe" "%1""#),
        )
        .unwrap();
        reg.write_string(&paths.ext_key(RUN_EXT), "", &RegStr::sz("Other.Runner"))
            .unwrap();

        // Malformed REG_DWORD default on an unrelated media key (.png) must never fail preflight/uninstall.
        reg.write_raw_value(
            &paths.ext_key("png"),
            "",
            &RawRegValue {
                reg_type: REG_DWORD_TYPE,
                bytes: 7u32.to_le_bytes().to_vec(),
            },
        )
        .unwrap();

        // Install at A -> preserves foreign registrations owned by A.
        reg.write_string(&paths.product_key, "", &RegStr::sz(dir_a))
            .unwrap();
        assert_eq!(
            execute_operation(&mut reg, &paths, Operation::Install, Scope::User, &id_a),
            0
        );

        // Relocate A -> B (NSIS records PrevAssocInstDir = dir_a and updates product_key = dir_b).
        reg.write_string(&paths.product_key, "PrevAssocInstDir", &RegStr::sz(dir_a))
            .unwrap();
        reg.write_string(&paths.product_key, "", &RegStr::sz(dir_b))
            .unwrap();
        let mut id_b = sample_identity(dir_b);
        id_b.previous
            .push(DirAlias::from_parts(dir_a, dir_a, "", ""));
        assert_eq!(
            execute_operation(&mut reg, &paths, Operation::Install, Scope::User, &id_b),
            0
        );
        // PrevAssocInstDir was cleaned up after successful relocation commit!
        assert_eq!(
            reg.read_string(&paths.product_key, "PrevAssocInstDir")
                .unwrap(),
            None
        );

        // Uninstalling B (with NO previous dir history left!) must still restore both foreign trees!
        let id_b_fresh = sample_identity(dir_b);
        assert_eq!(
            execute_operation(
                &mut reg,
                &paths,
                Operation::UninstallPreflight,
                Scope::User,
                &id_b_fresh
            ),
            0
        );
        assert_eq!(
            execute_operation(
                &mut reg,
                &paths,
                Operation::Uninstall,
                Scope::User,
                &id_b_fresh
            ),
            0
        );
        assert_eq!(
            reg.read_string(&format!(r"{}\shell\open\command", paths.app_key()), "")
                .unwrap(),
            Some(RegStr::sz(r#""D:\Other\localsr-next.exe" "%1""#))
        );
        assert_eq!(
            reg.read_string(
                &format!(r"{}\shell\open\command", paths.class_key(RUN_PROG_ID)),
                ""
            )
            .unwrap(),
            Some(RegStr::sz(r#""D:\Other\runner.exe" "%1""#))
        );
        assert_eq!(
            reg.read_string(&paths.ext_key(RUN_EXT), "").unwrap(),
            Some(RegStr::sz("Other.Runner"))
        );
        assert!(!reg.key_exists(&paths.preserved_root()).unwrap());
    }

    #[cfg(windows)]
    #[test]
    fn win32_registry_roundtrip_inside_sandboxed_hkcu_key() {
        use windows_sys::Win32::System::Registry::HKEY_CURRENT_USER;

        let sandbox = format!(r"Software\LocalSR_AssocUnitTest_{}", uuid::Uuid::new_v4());
        let paths = AssocPaths {
            classes_root: format!(r"{sandbox}\Classes"),
            product_key: format!(r"{sandbox}\LocalSR"),
        };
        let mut reg = win32::Win32Registry {
            root: HKEY_CURRENT_USER,
        };
        let id = sample_identity(r"C:\Users\TestUser\AppData\Local\LocalSR");
        let res_install = execute_operation(&mut reg, &paths, Operation::Install, Scope::User, &id);
        let res_preflight = execute_operation(
            &mut reg,
            &paths,
            Operation::UninstallPreflight,
            Scope::User,
            &id,
        );
        let res_uninstall =
            execute_operation(&mut reg, &paths, Operation::Uninstall, Scope::User, &id);
        let _ = reg.delete_tree(&sandbox);
        assert_eq!(res_install, 0);
        assert_eq!(res_preflight, 0);
        assert_eq!(res_uninstall, 0);
    }
}

use std::sync::LazyLock;

use serde::Deserialize;
use tauri::{
    menu::{Menu, MenuBuilder, MenuItemBuilder, SubmenuBuilder},
    App, AppHandle, Emitter, Manager, Runtime,
};

use crate::types::Recipe;

/// Pins with a shortcut: Cmd+3 to Cmd+9.
pub const SHORTCUT_PINS: usize = 7;
const RECIPE_ID_PREFIX: &str = "preset.recipe.";
const BROWSE_RECIPES_ID: &str = "preset.browse";
const BROWSE_RECIPES_ACCELERATOR: &str = "CmdOrCtrl+Shift+R";

#[derive(Deserialize)]
struct WorkflowFile {
    workflows: Vec<WorkflowName>,
}

/// The part of a built-in workflow the menu shows: its id and name.
#[derive(Deserialize)]
struct WorkflowName {
    id: String,
    name: String,
}

static WORKFLOWS: LazyLock<Vec<WorkflowName>> = LazyLock::new(|| {
    serde_json::from_str::<WorkflowFile>(include_str!("../resources/workflows.json"))
        .expect("bundled workflows.json must be valid")
        .workflows
});

fn workflow_name(id: &str) -> Option<&'static str> {
    WORKFLOWS
        .iter()
        .find(|workflow| workflow.id == id)
        .map(|workflow| workflow.name.as_str())
}

pub const EVENT_NAME: &str = "native-menu-action";
const REPORT_PROBLEM_ID: &str = "help.report-problem";
pub const ABOUT_ID: &str = "open_about";
pub const SETTINGS_ID: &str = "app.settings";
pub const SETTINGS_ACCELERATOR: &str = "CmdOrCtrl+,";

/// The licence and FFmpeg notice shared by macOS's About panel and the Windows/Linux About dialog (C21).
pub(crate) const ABOUT_LICENCE_LINE: &str =
    "This software uses libraries from the FFmpeg project under the LGPLv2.1. \
     LocalSR does not own FFmpeg. LocalSR is free software under the GNU AGPL v3 \
     with the additional terms in LICENSE-EXCEPTIONS, and comes with no warranty. \
     Corresponding source and third-party notices are published with each \
     download.";

/// The update entry in menu order: macOS shows it in the LocalSR menu, Windows and
/// Linux at the end of Help.
fn update_items() -> &'static [&'static str] {
    &["app.updates"]
}

const PREVIOUS_RESULT_ACCELERATOR: &str = "CmdOrCtrl+Alt+Left";
const NEXT_RESULT_ACCELERATOR: &str = "CmdOrCtrl+Alt+Right";

/// The View menu names the two single-side views after what they show: the
/// Original and the result, or the reference and Showing when both are results.
fn comparison_labels(reference_is_result: bool) -> (&'static str, &'static str) {
    if reference_is_result {
        ("Show Reference", "Show Showing Result")
    } else {
        ("Show Original", "Show Enhanced")
    }
}

/// Rename the two comparison items in place. Menu lookups by id only search
/// one level, so each submenu is asked; a rebuilt menu starts with the
/// Original names until the next comparison request.
pub fn set_comparison_labels(app: &AppHandle, reference_is_result: bool) {
    let Some(menu) = app.menu() else { return };
    let Ok(items) = menu.items() else { return };
    let (reference, showing) = comparison_labels(reference_is_result);
    for (id, label) in [
        ("view.compare-original", reference),
        ("view.compare-enhanced", showing),
    ] {
        for submenu in items.iter().filter_map(|item| item.as_submenu()) {
            if let Some(item) = submenu.get(id).and_then(|item| item.as_menuitem().cloned()) {
                let _ = item.set_text(label);
            }
        }
    }
}

/// The File menu's start item adds to the queue while a job runs, and starts one otherwise
/// (the window's button and Ctrl+R / Cmd+R follow the same rule).
fn start_label(job_running: bool) -> &'static str {
    if job_running {
        "Add to Queue"
    } else {
        "Start Processing"
    }
}

/// Rename the start item in place. Like the comparison items, a rebuilt menu starts with the
/// idle name until the next queue change.
pub fn set_start_label<R: Runtime>(app: &AppHandle<R>, job_running: bool) {
    let Some(menu) = app.menu() else { return };
    let Ok(items) = menu.items() else { return };
    for submenu in items.iter().filter_map(|item| item.as_submenu()) {
        if let Some(item) = submenu
            .get("file.start")
            .and_then(|item| item.as_menuitem().cloned())
        {
            let _ = item.set_text(start_label(job_running));
        }
    }
}

pub fn install<R: Runtime>(app: &App<R>, recipes: &[Recipe], pins: &[String]) -> tauri::Result<()> {
    install_for_manager(app, recipes, pins)
}

pub fn rebuild<R: Runtime>(
    app: &AppHandle<R>,
    recipes: &[Recipe],
    pins: &[String],
) -> tauri::Result<()> {
    install_for_manager(app, recipes, pins)
}

fn install_for_manager<R: Runtime, M: Manager<R>>(
    manager: &M,
    recipes: &[Recipe],
    pins: &[String],
) -> tauri::Result<()> {
    let menu = build_menu(manager, recipes, pins)?;
    manager.app_handle().set_menu(menu)?;
    Ok(())
}

#[derive(Clone, Debug, PartialEq, Eq)]
enum LayoutEntry {
    Item {
        id: String,
        label: String,
        accelerator: Option<String>,
    },
    Separator,
    // The app menu exists on macOS only; elsewhere the window's own controls do this.
    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    About,
    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    Services,
    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    Hide,
    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    HideOthers,
    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    ShowAll,
    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    Quit,
    Minimize,
    Maximize,
    CloseWindow,
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct SubmenuLayout {
    title: &'static str,
    items: Vec<LayoutEntry>,
}

fn entry(id: &str, label: &str, accelerator: Option<&str>) -> LayoutEntry {
    LayoutEntry::Item {
        id: id.to_owned(),
        label: label.to_owned(),
        accelerator: accelerator.map(str::to_owned),
    }
}

/// Quick and Best, the first pins with Cmd+3 to Cmd+9 in pin order, and Browse Recipes.
/// A recipe that is not pinned has no item; a pin that names no recipe or workflow is
/// skipped and gives its shortcut to the next.
fn presets_items(recipes: &[Recipe], pins: &[String]) -> Vec<LayoutEntry> {
    let mut items = vec![
        entry("preset.quick", "Quick Preset (Fast)", Some("CmdOrCtrl+1")),
        entry("preset.best", "Best Quality Preset", Some("CmdOrCtrl+2")),
        LayoutEntry::Separator,
    ];
    let pinned: Vec<LayoutEntry> = pins
        .iter()
        .filter_map(|id| {
            let name = recipes
                .iter()
                .find(|recipe| &recipe.id == id)
                .map(|recipe| recipe.name.as_str())
                .or_else(|| workflow_name(id))?;
            Some((id, name))
        })
        .take(SHORTCUT_PINS)
        .enumerate()
        .map(|(index, (id, name))| LayoutEntry::Item {
            id: format!("{RECIPE_ID_PREFIX}{id}"),
            label: name.to_owned(),
            accelerator: Some(format!("CmdOrCtrl+{}", index + 3)),
        })
        .collect();
    if !pinned.is_empty() {
        items.extend(pinned);
        items.push(LayoutEntry::Separator);
    }
    items.push(entry(
        BROWSE_RECIPES_ID,
        "Browse Recipes…",
        Some(BROWSE_RECIPES_ACCELERATOR),
    ));
    items
}

fn menu_layout(recipes: &[Recipe], pins: &[String]) -> Vec<SubmenuLayout> {
    menu_layout_for_platform(recipes, pins, cfg!(target_os = "macos"))
}

fn menu_layout_for_platform(
    recipes: &[Recipe],
    pins: &[String],
    macos: bool,
) -> Vec<SubmenuLayout> {
    let mut file_items = vec![
        entry("file.add-media", "Add Media…", Some("CmdOrCtrl+O")),
        entry("file.add-folder", "Add Folder…", Some("CmdOrCtrl+Shift+O")),
        // A numbered PNG or TIFF sequence is one video: both open the host's own dialog.
        entry(
            "file.open-sequence-folder",
            "Open Image Sequence Folder…",
            None,
        ),
        entry(
            "file.open-sequence-frame",
            "Open Image Sequence from First Frame…",
            None,
        ),
        entry(
            "file.open-output",
            "Open Output Folder",
            Some("CmdOrCtrl+E"),
        ),
        entry(
            "file.save-result-as",
            "Save Result As…",
            Some("CmdOrCtrl+Shift+S"),
        ),
        LayoutEntry::Separator,
        entry("file.clear", "Clear Media Queue", None),
        LayoutEntry::Separator,
        entry("file.start", start_label(false), Some("CmdOrCtrl+R")),
        // Queue-wide, as the footer's Cancel queue; "Cancel runs for this image"
        // is the per-image action in the window.
        entry("file.cancel", "Cancel Queue", Some("CmdOrCtrl+.")),
    ];
    if !macos {
        file_items.push(LayoutEntry::Separator);
        file_items.push(entry(SETTINGS_ID, "Settings…", Some(SETTINGS_ACCELERATOR)));
    }

    let view_items = vec![
        entry("view.fit", "Fit to Window", Some("CmdOrCtrl+0")),
        entry(
            "view.actual",
            "Actual Pixels (1:1)",
            Some("CmdOrCtrl+Alt+0"),
        ),
        LayoutEntry::Separator,
        // Same choices as the preview header's Original | Split | Enhanced switch.
        entry("view.compare-original", "Show Original", None),
        entry("view.compare-split", "Show Split Comparison", None),
        entry("view.compare-enhanced", "Show Enhanced", None),
        // Older and newer saved result on the Showing side. Arrows, not brackets:
        // on Swiss German and German Mac keyboards brackets need Option already.
        entry(
            "view.previous-result",
            "Previous Result",
            Some(PREVIOUS_RESULT_ACCELERATOR),
        ),
        entry(
            "view.next-result",
            "Next Result",
            Some(NEXT_RESULT_ACCELERATOR),
        ),
        LayoutEntry::Separator,
        entry("view.models", "Models…", Some("CmdOrCtrl+Shift+M")),
        LayoutEntry::Separator,
        entry("view.refresh-hardware", "Refresh Hardware Status", None),
        // A single ampersand is interpreted as a Windows mnemonic by the native
        // menu library and disappears on macOS, leaving an awkward double space.
        entry(
            "view.performance",
            "Performance and Diagnostics…",
            Some("CmdOrCtrl+Shift+D"),
        ),
    ];

    let mut window_items = vec![
        LayoutEntry::Minimize,
        LayoutEntry::Maximize,
        LayoutEntry::Separator,
        LayoutEntry::CloseWindow,
    ];
    // Closing the window only hides it on macOS, so the menu needs a way back to it.
    if macos {
        window_items.push(LayoutEntry::Separator);
        window_items.push(entry("window.main", "LocalSR", None));
    }

    let mut help_items = vec![
        entry("help.guide", "LocalSR User Guide", None),
        entry(REPORT_PROBLEM_ID, "Report a problem…", None),
        entry("help.github", "LocalSR on GitHub", None),
    ];
    if !macos {
        help_items.push(LayoutEntry::Separator);
        help_items.push(entry(update_items()[0], "Check for Updates…", None));
        help_items.push(LayoutEntry::Separator);
        help_items.push(entry(ABOUT_ID, "About LocalSR", None));
    }

    let mut submenus = Vec::with_capacity(6);
    if macos {
        submenus.push(SubmenuLayout {
            title: "LocalSR",
            items: vec![
                LayoutEntry::About,
                LayoutEntry::Separator,
                entry(SETTINGS_ID, "Settings…", Some(SETTINGS_ACCELERATOR)),
                LayoutEntry::Separator,
                entry(update_items()[0], "Check for Updates…", None),
                LayoutEntry::Separator,
                LayoutEntry::Services,
                LayoutEntry::Separator,
                LayoutEntry::Hide,
                LayoutEntry::HideOthers,
                LayoutEntry::ShowAll,
                LayoutEntry::Separator,
                LayoutEntry::Quit,
            ],
        });
    }
    submenus.extend([
        SubmenuLayout {
            title: "File",
            items: file_items,
        },
        SubmenuLayout {
            title: "Presets",
            items: presets_items(recipes, pins),
        },
        SubmenuLayout {
            title: "View",
            items: view_items,
        },
        SubmenuLayout {
            title: "Window",
            items: window_items,
        },
        SubmenuLayout {
            title: "Help",
            items: help_items,
        },
    ]);
    submenus
}

/// The About panel's credits (macOS), with the portable copy's line first in one.
fn about_credits(portable_copy: bool) -> String {
    if portable_copy {
        format!(
            "{}\n\n{ABOUT_LICENCE_LINE}",
            crate::portable_copy::about_line()
        )
    } else {
        ABOUT_LICENCE_LINE.into()
    }
}

fn build_menu<R: Runtime, M: Manager<R>>(
    manager: &M,
    recipes: &[Recipe],
    pins: &[String],
) -> tauri::Result<Menu<R>> {
    let mut menu_builder = MenuBuilder::new(manager);
    for submenu in menu_layout(recipes, pins) {
        let mut builder = SubmenuBuilder::new(manager, submenu.title);
        for item in submenu.items {
            builder = match item {
                LayoutEntry::Item {
                    id,
                    label,
                    accelerator,
                } => {
                    let mut item_builder = MenuItemBuilder::with_id(id, label);
                    if let Some(accel) = accelerator {
                        item_builder = item_builder.accelerator(accel);
                    }
                    let built = item_builder.build(manager)?;
                    builder.item(&built)
                }
                LayoutEntry::Separator => builder.separator(),
                LayoutEntry::About => builder.about(Some(tauri::menu::AboutMetadata {
                    credits: Some(about_credits(crate::portable_copy::current().is_some())),
                    ..Default::default()
                })),
                LayoutEntry::Services => builder.services(),
                LayoutEntry::Hide => builder.hide(),
                LayoutEntry::HideOthers => builder.hide_others(),
                LayoutEntry::ShowAll => builder.show_all(),
                LayoutEntry::Quit => {
                    let quit = MenuItemBuilder::with_id("app.quit", "Quit LocalSR")
                        .accelerator("CmdOrCtrl+Q")
                        .build(manager)?;
                    builder.item(&quit)
                }
                LayoutEntry::Minimize => builder.minimize(),
                LayoutEntry::Maximize => builder.maximize(),
                LayoutEntry::CloseWindow => builder.close_window(),
            };
        }
        let built = builder.build()?;
        menu_builder = menu_builder.item(&built);
    }
    menu_builder.build()
}

/// Rebuild the native menu so the saved recipes and pins stay current. The rebuild runs on
/// the UI thread, so when several overlap, the last one shows the newest state.
pub fn reconcile(app: &AppHandle) {
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        let Some(state) = handle.try_state::<std::sync::Arc<crate::state::AppState>>() else {
            return;
        };
        let Ok(pins) = crate::state::lock(&state.settings).map(|ui| ui.recipe_pins.clone()) else {
            return;
        };
        let Ok(recipes) = crate::state::lock(&state.recipes).map(|recipes| recipes.clone()) else {
            return;
        };
        if let Err(error) = rebuild(&handle, &recipes, &pins) {
            eprintln!("LocalSR: could not refresh the menu: {error}");
        }
    });
}

pub fn dispatch(app: &AppHandle, id: &str) {
    if id == "app.quit" {
        app.exit(0);
        return;
    }
    if crate::tray::handle_menu_event(app, id) {
        return;
    }
    if id == "window.main" {
        crate::focus_main_window(app);
        return;
    }
    if id == "help.guide" {
        let _ = open::that_detached(crate::commands::USER_GUIDE_URL);
        return;
    }
    if id == "help.github" {
        let _ = open::that_detached("https://github.com/HerRei/local-upscale");
        return;
    }
    let _ = app.emit(EVENT_NAME, id.to_owned());
}

#[cfg(test)]
mod tests {
    #[test]
    fn a_portable_copy_says_where_its_data_is_first_in_the_about_panel() {
        let installed = super::about_credits(false);
        assert!(installed.starts_with("This software uses libraries from the FFmpeg project"));
        assert_eq!(
            super::about_credits(true),
            format!(
                "Portable copy. Its data is in the folder LocalSR-Data beside the app.\n\n{installed}"
            )
        );
    }

    #[test]
    fn the_about_panel_names_the_app_licence_and_says_it_has_no_warranty() {
        let credits = super::about_credits(false);
        assert!(credits.contains(
            "LocalSR is free software under the GNU AGPL v3 with the additional terms in \
             LICENSE-EXCEPTIONS, and comes with no warranty."
        ));
    }

    use super::*;

    fn collect_menu_ids(submenus: &[SubmenuLayout]) -> Vec<String> {
        submenus
            .iter()
            .flat_map(|sub| sub.items.iter())
            .filter_map(|entry| match entry {
                LayoutEntry::Item { id, .. } => Some(id.clone()),
                _ => None,
            })
            .collect()
    }

    #[test]
    fn report_problem_has_a_stable_menu_id() {
        assert_eq!(REPORT_PROBLEM_ID, "help.report-problem");
    }

    #[test]
    fn update_items_keeps_only_the_update_check() {
        assert_eq!(update_items(), ["app.updates"]);
    }

    #[test]
    fn settings_item_exists_with_shortcut_and_removed_ids_are_absent() {
        let submenus = menu_layout(&[], &[]);
        let ids = collect_menu_ids(&submenus);
        assert!(ids.contains(&SETTINGS_ID.to_owned()));
        assert_eq!(SETTINGS_ID, "app.settings");
        assert_eq!(SETTINGS_ACCELERATOR, "CmdOrCtrl+,");
        for removed in [
            "file.integrations",
            "view.appearance.dark",
            "view.appearance.light",
            "view.appearance.system",
            "view.colour-blind",
            "help.crash-reports",
            "app.check-updates-at-launch",
            "app.update-count",
            "help.add-desktop-menu",
            "help.remove-desktop-menu",
        ] {
            assert!(
                !ids.contains(&removed.to_owned()),
                "unexpected id: {removed}"
            );
        }

        #[cfg(target_os = "macos")]
        {
            let app_menu = submenus.iter().find(|s| s.title == "LocalSR").unwrap();
            assert_eq!(
                &app_menu.items[..5],
                &[
                    LayoutEntry::About,
                    LayoutEntry::Separator,
                    entry(SETTINGS_ID, "Settings…", Some(SETTINGS_ACCELERATOR)),
                    LayoutEntry::Separator,
                    entry("app.updates", "Check for Updates…", None),
                ]
            );
        }
        #[cfg(not(target_os = "macos"))]
        {
            let file_menu = submenus.iter().find(|s| s.title == "File").unwrap();
            let tail = &file_menu.items[file_menu.items.len() - 2..];
            assert_eq!(
                tail,
                &[
                    LayoutEntry::Separator,
                    entry(SETTINGS_ID, "Settings…", Some(SETTINGS_ACCELERATOR)),
                ]
            );
        }
    }

    #[test]
    fn the_file_menu_opens_an_image_sequence_from_a_folder_or_its_first_frame() {
        let submenus = menu_layout(&[], &[]);
        let file_menu = submenus.iter().find(|s| s.title == "File").unwrap();
        let at = |id: &str| {
            file_menu
                .items
                .iter()
                .position(|item| matches!(item, LayoutEntry::Item { id: found, .. } if found == id))
                .unwrap_or_else(|| panic!("the File menu has no {id}"))
        };
        let folder = at("file.open-sequence-folder");
        let frame = at("file.open-sequence-frame");
        // Straight after Add Folder…, in that order, without shortcuts of their own.
        assert_eq!(folder, at("file.add-folder") + 1);
        assert_eq!(frame, folder + 1);
        assert_eq!(
            file_menu.items[folder],
            entry(
                "file.open-sequence-folder",
                "Open Image Sequence Folder…",
                None
            )
        );
        assert_eq!(
            file_menu.items[frame],
            entry(
                "file.open-sequence-frame",
                "Open Image Sequence from First Frame…",
                None
            )
        );
        // The ids are the window's: it calls import_image_sequence with false and true.
        let ids = collect_menu_ids(&submenus);
        let unique: std::collections::BTreeSet<&String> = ids.iter().collect();
        assert_eq!(unique.len(), ids.len(), "a menu id is used twice");
    }

    #[test]
    fn the_file_menu_includes_save_result_as_after_open_output() {
        let submenus = menu_layout(&[], &[]);
        let file_menu = submenus.iter().find(|s| s.title == "File").unwrap();
        let at = |id: &str| {
            file_menu
                .items
                .iter()
                .position(|item| matches!(item, LayoutEntry::Item { id: found, .. } if found == id))
                .unwrap_or_else(|| panic!("the File menu has no {id}"))
        };
        let open_output = at("file.open-output");
        let save_as = at("file.save-result-as");
        assert_eq!(save_as, open_output + 1);
        assert_eq!(
            file_menu.items[save_as],
            entry(
                "file.save-result-as",
                "Save Result As…",
                Some("CmdOrCtrl+Shift+S")
            )
        );
    }

    #[test]
    fn the_start_item_says_add_to_queue_while_a_job_runs() {
        assert_eq!(super::start_label(false), "Start Processing");
        assert_eq!(super::start_label(true), "Add to Queue");
        // The idle layout carries the idle word and the same shortcut.
        let layout = super::menu_layout(&[], &[]);
        let start = layout
            .iter()
            .flat_map(|submenu| submenu.items.iter())
            .find_map(|item| match item {
                super::LayoutEntry::Item {
                    id,
                    label,
                    accelerator,
                } if id == "file.start" => Some((label.clone(), accelerator.clone())),
                _ => None,
            })
            .expect("the File menu has a start item");
        assert_eq!(
            start,
            (
                super::start_label(false).to_owned(),
                Some("CmdOrCtrl+R".to_owned())
            )
        );
    }

    #[test]
    fn comparison_menu_names_the_selected_reference_truthfully() {
        assert_eq!(
            super::comparison_labels(false),
            ("Show Original", "Show Enhanced")
        );
        assert_eq!(
            super::comparison_labels(true),
            ("Show Reference", "Show Showing Result")
        );
    }

    fn recipe(id: &str, name: &str) -> Recipe {
        serde_json::from_value(serde_json::json!({
            "id": id, "name": name, "task": "upscale", "model_id": "m", "output_scale": 2,
            "tile_size": 256, "halo": 16, "precision": "fp32", "safe_memory": false
        }))
        .unwrap()
    }

    fn presets(recipes: &[Recipe], pins: &[&str]) -> Vec<LayoutEntry> {
        let pins: Vec<String> = pins.iter().map(|pin| (*pin).to_owned()).collect();
        menu_layout(recipes, &pins)
            .into_iter()
            .find(|submenu| submenu.title == "Presets")
            .unwrap()
            .items
    }

    const QUICK_AND_BEST: [(&str, &str, &str); 2] = [
        ("preset.quick", "Quick Preset (Fast)", "CmdOrCtrl+1"),
        ("preset.best", "Best Quality Preset", "CmdOrCtrl+2"),
    ];

    fn quick_and_best() -> Vec<LayoutEntry> {
        QUICK_AND_BEST
            .iter()
            .map(|(id, label, accelerator)| entry(id, label, Some(accelerator)))
            .collect()
    }

    fn browse_recipes() -> LayoutEntry {
        entry(
            "preset.browse",
            "Browse Recipes…",
            Some("CmdOrCtrl+Shift+R"),
        )
    }

    #[test]
    fn presets_give_cmd_3_onwards_to_the_pins_in_pin_order_and_end_with_browse_recipes() {
        let recipes = [
            recipe("a", "Phone photos"),
            recipe("b", "Old slides"),
            recipe("c", "Web banners"),
        ];
        let mut expected = quick_and_best();
        expected.extend([
            LayoutEntry::Separator,
            entry("preset.recipe.b", "Old slides", Some("CmdOrCtrl+3")),
            entry(
                "preset.recipe.workflow.old-scan",
                "Old scan",
                Some("CmdOrCtrl+4"),
            ),
            entry("preset.recipe.a", "Phone photos", Some("CmdOrCtrl+5")),
            LayoutEntry::Separator,
            browse_recipes(),
        ]);
        // `c` is not pinned and has no item.
        assert_eq!(
            presets(&recipes, &["b", "workflow.old-scan", "a"]),
            expected
        );

        let mut unpinned = quick_and_best();
        unpinned.extend([LayoutEntry::Separator, browse_recipes()]);
        assert_eq!(presets(&recipes, &[]), unpinned);
        assert_eq!(presets(&[], &[]), unpinned);
    }

    #[test]
    fn a_pinned_edit_recipe_is_listed_by_its_name() {
        let edit: Recipe = serde_json::from_value(serde_json::json!({
            "id": "e", "name": "Colourise prints", "task": "edit", "model_id": "",
            "output_scale": 1, "tile_size": 0, "halo": 0, "precision": "", "safe_memory": false,
            "edit_prompt": "Add natural colour", "edit_model_id": "qwen_edit_2511_q2_k",
            "edit_steps": 0, "edit_max_dimension": 512, "edit_seed": 42
        }))
        .unwrap();
        let recipes = [recipe("a", "Phone photos"), edit];
        let mut expected = quick_and_best();
        expected.extend([
            LayoutEntry::Separator,
            entry("preset.recipe.e", "Colourise prints", Some("CmdOrCtrl+3")),
            entry("preset.recipe.a", "Phone photos", Some("CmdOrCtrl+4")),
            LayoutEntry::Separator,
            browse_recipes(),
        ]);
        assert_eq!(presets(&recipes, &["e", "a"]), expected);
    }

    #[test]
    fn only_seven_pins_that_name_a_recipe_or_workflow_get_a_shortcut() {
        let recipes: Vec<Recipe> = (0..9)
            .map(|index| recipe(&format!("r{index}"), &format!("Recipe {index}")))
            .collect();
        // A deleted recipe's id may still come in with a window's older copy of the pins.
        let items = presets(
            &recipes,
            &[
                "deleted",
                "r8",
                "r0",
                "r1",
                "r2",
                "r3",
                "workflow.gone",
                "r4",
                "r5",
                "r6",
                "r7",
            ],
        );
        let shortcuts: Vec<(String, String)> = items
            .iter()
            .filter_map(|item| match item {
                LayoutEntry::Item {
                    id,
                    accelerator: Some(accelerator),
                    ..
                } if id.starts_with(RECIPE_ID_PREFIX) => {
                    Some((id[RECIPE_ID_PREFIX.len()..].to_owned(), accelerator.clone()))
                }
                _ => None,
            })
            .collect();
        let expected: Vec<(String, String)> = ["r8", "r0", "r1", "r2", "r3", "r4", "r5"]
            .iter()
            .zip(3..)
            .map(|(id, key)| ((*id).to_owned(), format!("CmdOrCtrl+{key}")))
            .collect();
        assert_eq!(shortcuts, expected);
        assert_eq!(items.last(), Some(&browse_recipes()));

        let pins: Vec<String> = recipes.iter().map(|recipe| recipe.id.clone()).collect();
        let mut accelerators: Vec<String> = menu_layout(&recipes, &pins)
            .iter()
            .flat_map(|submenu| submenu.items.iter())
            .filter_map(|item| match item {
                LayoutEntry::Item {
                    accelerator: Some(accelerator),
                    ..
                } => Some(accelerator.clone()),
                _ => None,
            })
            .collect();
        let count = accelerators.len();
        accelerators.sort();
        accelerators.dedup();
        assert_eq!(accelerators.len(), count, "a shortcut is used twice");
    }

    #[test]
    fn the_menu_names_the_four_workflows_from_the_file_the_window_reads() {
        for (id, name) in [
            ("workflow.old-scan", "Old scan"),
            ("workflow.low-light", "Low-light phone photo"),
            ("workflow.drawing", "Drawing or anime"),
            ("workflow.web-jpeg", "Web image (JPEG)"),
        ] {
            assert_eq!(workflow_name(id), Some(name));
            assert!(crate::types::is_valid_recipe_list_id(id));
        }
        assert_eq!(WORKFLOWS.len(), 4);
        assert_eq!(workflow_name("workflow.unknown"), None);
    }

    #[test]
    fn result_navigation_uses_arrows_that_every_keyboard_layout_can_type() {
        // muda 0.20 reads "Left"/"Right" as the arrow keys (accelerator/mod.rs).
        assert_eq!(super::PREVIOUS_RESULT_ACCELERATOR, "CmdOrCtrl+Alt+Left");
        assert_eq!(super::NEXT_RESULT_ACCELERATOR, "CmdOrCtrl+Alt+Right");
    }

    #[test]
    fn help_ends_with_about_localsr_on_windows_and_linux() {
        let win_linux = menu_layout_for_platform(&[], &[], false);
        let help = win_linux.iter().find(|s| s.title == "Help").unwrap();
        let tail = &help.items[help.items.len() - 4..];
        assert_eq!(
            tail,
            &[
                LayoutEntry::Separator,
                entry("app.updates", "Check for Updates…", None),
                LayoutEntry::Separator,
                entry(ABOUT_ID, "About LocalSR", None),
            ]
        );
        assert_eq!(ABOUT_ID, "open_about");

        let mac = menu_layout_for_platform(&[], &[], true);
        let mac_help = mac.iter().find(|s| s.title == "Help").unwrap();
        assert!(
            !mac_help
                .items
                .iter()
                .any(|item| matches!(item, LayoutEntry::Item { id, .. } if id == ABOUT_ID)),
            "macOS keeps its native About panel in the LocalSR app menu"
        );
    }
}

//! The Mac menu bar. The system's own items do the system's own things (About, Hide,
//! Quit, Close Window, the text commands in Edit, Full Screen, Minimize, Zoom, the window
//! list); the app's own (New Task, Home, Projects, Files, Settings) tell the workspace's
//! page which was chosen, as one word in a small event (`EVENT`) it listens for. Nothing
//! runs in the page from here. They are on only while the window shows the workspace.

use std::sync::Mutex;

use tauri::menu::{
    AboutMetadata, IsMenuItem, Menu, MenuItem, PredefinedMenuItem, Submenu, HELP_SUBMENU_ID, WINDOW_SUBMENU_ID,
};
use tauri::{AppHandle, Emitter, EventTarget, Manager, Wry};

/// The event the page hears: the chosen item's word ("new-task", "home", "files",
/// "settings", or "project:<id>" for one of the projects the page listed).
pub const EVENT: &str = "app-menu";
const WORDS: [&str; 4] = ["new-task", "home", "files", "settings"];

/// The app's own items, kept to turn them on and off and to fill Projects.
pub struct Mine {
    items: Vec<MenuItem<Wry>>,
    projects: Submenu<Wry>,
    /// The ids Projects lists now (a choice outside them is not passed on).
    listed: Mutex<Vec<String>>,
    on: Mutex<bool>,
    /// Enter or Exit Full Screen, as the window is.
    full: PredefinedMenuItem<Wry>,
}

#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub fn build(app: &AppHandle, title: &str) -> tauri::Result<(Menu<Wry>, Mine)> {
    let sep = || PredefinedMenuItem::separator(app);
    let about = AboutMetadata {
        name: Some(title.to_string()),
        version: Some(app.package_info().version.to_string()),
        ..Default::default()
    };
    let app_menu = Submenu::with_items(
        app,
        title,
        true,
        &[
            &PredefinedMenuItem::about(app, Some(&format!("About {title}")), Some(about))?,
            &sep()?,
            &PredefinedMenuItem::hide(app, Some(&format!("Hide {title}")))?,
            &PredefinedMenuItem::hide_others(app, Some("Hide Others"))?,
            &PredefinedMenuItem::show_all(app, Some("Show All"))?,
            &sep()?,
            &PredefinedMenuItem::quit(app, Some(&format!("Quit {title}")))?,
        ],
    )?;
    let item = |id: &str, label: &str, keys: Option<&str>| MenuItem::with_id(app, id, label, false, keys);
    let new_task = item("new-task", "New Task", Some("CmdOrCtrl+N"))?;
    let home = item("home", "Home", Some("CmdOrCtrl+1"))?;
    let files = item("files", "Files", Some("CmdOrCtrl+2"))?;
    let settings = item("settings", "Settings", Some("CmdOrCtrl+,"))?;
    let projects = Submenu::with_id(app, "projects", "Projects", false)?;
    let file = Submenu::with_items(
        app,
        "File",
        true,
        &[&new_task, &sep()?, &PredefinedMenuItem::close_window(app, Some("Close Window"))?],
    )?;
    let edit = Submenu::with_items(
        app,
        "Edit",
        true,
        &[
            &PredefinedMenuItem::undo(app, Some("Undo"))?,
            &PredefinedMenuItem::redo(app, Some("Redo"))?,
            &sep()?,
            &PredefinedMenuItem::cut(app, Some("Cut"))?,
            &PredefinedMenuItem::copy(app, Some("Copy"))?,
            &PredefinedMenuItem::paste(app, Some("Paste"))?,
            &PredefinedMenuItem::select_all(app, Some("Select All"))?,
        ],
    )?;
    let full = PredefinedMenuItem::fullscreen(app, Some("Enter Full Screen"))?;
    let view = Submenu::with_items(app, "View", true, &[&home, &projects, &files, &settings, &sep()?, &full])?;
    let window = Submenu::with_id_and_items(
        app,
        WINDOW_SUBMENU_ID,
        "Window",
        true,
        &[
            &PredefinedMenuItem::minimize(app, Some("Minimize"))?,
            &PredefinedMenuItem::maximize(app, Some("Zoom"))?,
            &sep()?,
            &PredefinedMenuItem::bring_all_to_front(app, Some("Bring All to Front"))?,
        ],
    )?;
    // no items of its own: the system puts its search of these menus in it
    let help = Submenu::with_id(app, HELP_SUBMENU_ID, "Help", true)?;
    let menu = Menu::with_items(app, &[&app_menu, &file, &edit, &view, &window, &help])?;
    let mine = Mine {
        items: vec![new_task, home, files, settings],
        projects,
        listed: Mutex::new(Vec::new()),
        on: Mutex::new(false),
        full,
    };
    Ok((menu, mine))
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

/// The window shows the workspace (`on`) or the app's own screen: the app's items follow.
pub fn workspace_shown(app: &AppHandle, on: bool) {
    let Some(mine) = app.try_state::<Mine>() else { return };
    let mut was = lock(&mine.on);
    if *was == on {
        return;
    }
    *was = on;
    for i in &mine.items {
        let _ = i.set_enabled(on);
    }
    let has = !lock(&mine.listed).is_empty();
    let _ = mine.projects.set_enabled(on && has);
}

/// The window went into or out of full screen: the item says what it does now.
pub fn full_screen(app: &AppHandle, on: bool) {
    if let Some(mine) = app.try_state::<Mine>() {
        let _ = mine.full.set_text(if on { "Exit Full Screen" } else { "Enter Full Screen" });
    }
}

/// One project the page lists under View > Projects.
#[derive(serde::Deserialize)]
pub struct Listed {
    pub id: String,
    pub name: String,
}

/// An id as the workspace makes them (letters, digits, dashes).
pub fn plain_id(id: &str) -> bool {
    !id.is_empty() && id.len() <= 64 && id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
}

/// What Projects shows: at most 30, ids plain, names one short line.
pub fn tidy(list: Vec<Listed>) -> Vec<(String, String)> {
    list.into_iter()
        .filter(|p| plain_id(&p.id))
        .map(|p| {
            let name = crate::computer::clean(&p.name);
            (p.id, if name.is_empty() { "Untitled".into() } else { name })
        })
        .take(30)
        .collect()
}

/// The page lists its projects: Projects shows them (the same list again changes nothing).
pub fn set_projects(app: &AppHandle, list: Vec<(String, String)>) -> tauri::Result<()> {
    let Some(mine) = app.try_state::<Mine>() else { return Ok(()) };
    let ids: Vec<String> = list.iter().map(|(id, _)| id.clone()).collect();
    let names: Vec<String> = list.iter().map(|(_, n)| n.clone()).collect();
    let now: Vec<String> = mine.projects.items()?.iter().filter_map(|i| i.as_menuitem().and_then(|m| m.text().ok())).collect();
    if *lock(&mine.listed) == ids && now == names {
        return Ok(());
    }
    for old in mine.projects.items()? {
        mine.projects.remove(&old)?;
    }
    for (id, name) in &list {
        let it = MenuItem::with_id(app, format!("project:{id}"), name, true, None::<&str>)?;
        mine.projects.append(&it as &dyn IsMenuItem<Wry>)?;
    }
    *lock(&mine.listed) = ids;
    let on = *lock(&mine.on);
    mine.projects.set_enabled(on && !list.is_empty())?;
    Ok(())
}

/// An item was chosen: the app's own go to the page as their word.
pub fn chosen(app: &AppHandle, id: &str, main: &str) {
    let Some(mine) = app.try_state::<Mine>() else { return };
    let word = if WORDS.contains(&id) {
        Some(id.to_string())
    } else {
        id.strip_prefix("project:")
            .filter(|p| lock(&mine.listed).iter().any(|l| l == p))
            .map(|p| format!("project:{p}"))
    };
    if let Some(word) = word {
        let _ = app.emit_to(EventTarget::webview_window(main), EVENT, word);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn projects_are_listed_plainly() {
        let l = |id: &str, name: &str| Listed { id: id.into(), name: name.into() };
        let got = tidy(vec![
            l("0b6e3c1a-9f2d-4c55-8a1e-2f0d3b7c9e11", "Van  service\nand more"),
            l("../settings", "Sneaky"),
            l("", "Nothing"),
            l("a1", "   "),
        ]);
        assert_eq!(
            got,
            vec![
                ("0b6e3c1a-9f2d-4c55-8a1e-2f0d3b7c9e11".to_string(), "Van service and more".to_string()),
                ("a1".to_string(), "Untitled".to_string()),
            ]
        );
        let many: Vec<Listed> = (0..50).map(|i| l(&format!("p{i}"), "x")).collect();
        assert_eq!(tidy(many).len(), 30);
        assert!(!plain_id(&"a".repeat(65)) && plain_id("A-1"));
    }
}

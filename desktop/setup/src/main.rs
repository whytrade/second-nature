//! The Windows installer for second-self: one program that carries the app.
//!
//! Opened (a double-click on the downloaded file) it puts the app in the person's own
//! programs folder (`%LOCALAPPDATA%\Programs\second-self`, no administrator, no prompt),
//! adds a Start menu entry and an "Apps & features" entry to remove it, leaves its own
//! file name where the app reads it once (the workspace's tie rides in that name:
//! `... [<tie>].exe`; the file itself is the same for everyone), and opens the app.
//! Opened again it updates the app in place. `--uninstall` takes it all away again
//! (the app's own data stays, as most apps leave it).
//!
//! Everything Windows-specific is in `win`; the paths are plain functions with tests that
//! run on any computer.
#![cfg_attr(windows, windows_subsystem = "windows")]

/// Where the app lives: the person's own programs folder.
pub fn install_dir(local_app_data: &str) -> String {
    format!("{}\\Programs\\second-self", local_app_data.trim_end_matches(['\\', '/']))
}

/// Where the app reads its installer's name once at first launch (its local data folder,
/// named by its identifier: desktop/src-tauri/tauri.conf.json).
pub fn tie_note(local_app_data: &str) -> String {
    format!("{}\\app.second-self.desktop\\installer-name.txt", local_app_data.trim_end_matches(['\\', '/']))
}

/// The Start menu entry.
pub fn shortcut(roaming_app_data: &str) -> String {
    format!(
        "{}\\Microsoft\\Windows\\Start Menu\\Programs\\second-self.lnk",
        roaming_app_data.trim_end_matches(['\\', '/'])
    )
}

/// The "Apps & features" entry (per person).
pub const UNINSTALL_KEY: &str = "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\second-self";

/// What this run is for. Opened by a person: install (or replace in place). Run by the
/// app's own updater (signed, from the workspace's server): `/UPDATE` among its
/// arguments, quietly, the app having just closed itself. `--uninstall`: remove.
#[derive(Debug, PartialEq, Eq)]
pub enum Mode {
    Install,
    Update,
    Uninstall,
}

pub fn mode(args: &[String]) -> Mode {
    let has = |w: &str| args.iter().skip(1).any(|a| a.eq_ignore_ascii_case(w));
    if has("--uninstall") {
        Mode::Uninstall
    } else if has("/UPDATE") {
        Mode::Update
    } else {
        Mode::Install
    }
}

/// The version this installer carries (set by the build; else the crate's own).
pub const VERSION: &str = match option_env!("SECOND_SELF_VERSION") {
    Some(v) => v,
    None => env!("CARGO_PKG_VERSION"),
};

/// This program's own file name, from its full path (either kind of separator).
pub fn own_name(path: &str) -> &str {
    path.rsplit(['\\', '/']).next().unwrap_or(path)
}

#[cfg(windows)]
mod win;

fn main() {
    #[cfg(windows)]
    win::main();
    #[cfg(not(windows))]
    eprintln!("This is the Windows installer for second-self.");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_places_on_a_windows_pc() {
        let local = "C:\\Users\\Zoë Ångström\\AppData\\Local";
        assert_eq!(install_dir(local), "C:\\Users\\Zoë Ångström\\AppData\\Local\\Programs\\second-self");
        assert_eq!(install_dir(&format!("{local}\\")), install_dir(local));
        assert_eq!(tie_note(local), "C:\\Users\\Zoë Ångström\\AppData\\Local\\app.second-self.desktop\\installer-name.txt");
        assert_eq!(
            shortcut("C:\\Users\\mara\\AppData\\Roaming"),
            "C:\\Users\\mara\\AppData\\Roaming\\Microsoft\\Windows\\Start Menu\\Programs\\second-self.lnk"
        );
        // a very long profile folder still makes one path (the OS takes long paths when asked)
        let long = format!("C:\\Users\\{}\\AppData\\Local", "x".repeat(250));
        assert!(install_dir(&long).ends_with("\\Programs\\second-self") && install_dir(&long).len() > 260);
    }

    #[test]
    fn what_a_run_is_for() {
        let a = |v: &[&str]| v.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        let me = "C:\\Users\\Zoë\\Downloads\\second-self-setup [abc].exe";
        assert_eq!(mode(&a(&[me])), Mode::Install);
        // what the app's updater passes (quiet install, update, restart, then the app's own arguments)
        assert_eq!(mode(&a(&[me, "/S", "/UPDATE", "/R", "/ARGS"])), Mode::Update);
        assert_eq!(mode(&a(&[me, "/update"])), Mode::Update);
        assert_eq!(mode(&a(&["C:\\Users\\Zoë\\AppData\\Local\\Programs\\second-self\\uninstall.exe", "--uninstall"])), Mode::Uninstall);
        // its own name is never read as an argument
        assert_eq!(mode(&a(&["C:\\x\\--uninstall"])), Mode::Install);
    }

    #[test]
    fn its_own_name_carries_the_tie_untouched() {
        let p = "C:\\Users\\Zoë\\Downloads\\second-self-setup [aebagbafaydqqcikbmga2dqpb4ghbegsbs].exe";
        assert_eq!(own_name(p), "second-self-setup [aebagbafaydqqcikbmga2dqpb4ghbegsbs].exe");
        assert_eq!(own_name("\\\\?\\C:\\long\\second-self-setup (1).exe"), "second-self-setup (1).exe");
        assert_eq!(own_name("second-self-setup.exe"), "second-self-setup.exe");
    }
}

//! The Windows half of the installer. No shell, no administrator: files in the person's
//! own folders, two registry values under their own key, one Start menu shortcut.

use std::ffi::OsStr;
use std::os::windows::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use std::process::Command;

use windows::core::{Interface, HSTRING, PCWSTR};
use windows::Win32::System::Com::{CoCreateInstance, CoInitializeEx, IPersistFile, CLSCTX_INPROC_SERVER, COINIT_APARTMENTTHREADED};
use windows::Win32::System::Registry::{
    RegCloseKey, RegCreateKeyExW, RegDeleteTreeW, RegSetValueExW, HKEY, HKEY_CURRENT_USER, KEY_WRITE,
    REG_DWORD, REG_OPTION_NON_VOLATILE, REG_SZ,
};
use windows::Win32::UI::Shell::{IShellLinkW, ShellLink};
use windows::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONINFORMATION, MB_ICONWARNING, MB_OK};

const APP: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/second-self.exe"));
const LOADER: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/WebView2Loader.dll"));

fn say(text: &str, warn: bool) {
    let flags = MB_OK | if warn { MB_ICONWARNING } else { MB_ICONINFORMATION };
    unsafe {
        MessageBoxW(None, &HSTRING::from(text), &HSTRING::from("second-self"), flags);
    }
}

fn folder(var: &str, fallback: &str) -> String {
    std::env::var(var).ok().filter(|v| !v.is_empty()).unwrap_or_else(|| {
        format!("{}\\{fallback}", std::env::var("USERPROFILE").unwrap_or_else(|_| "C:\\Users\\Default".into()))
    })
}

pub fn main() {
    let local = folder("LOCALAPPDATA", "AppData\\Local");
    let roaming = folder("APPDATA", "AppData\\Roaming");
    let me = std::env::current_exe().unwrap_or_default();
    let args: Vec<String> = std::env::args().collect();
    let result = match crate::mode(&args) {
        crate::Mode::Uninstall => {
            uninstall(&local, &roaming, &me);
            return;
        }
        crate::Mode::Update => install(&local, &roaming, &me, true),
        crate::Mode::Install => install(&local, &roaming, &me, false),
    };
    if let Err(e) = result {
        say(&e, true);
    }
}

/// Write a file the running app may still hold for a moment (it is closing): try for a while.
fn write_when_free(path: &Path, bytes: &[u8]) -> Result<(), String> {
    for _ in 0..60 {
        match std::fs::write(path, bytes) {
            Ok(()) => return Ok(()),
            Err(_) => std::thread::sleep(std::time::Duration::from_millis(250)),
        }
    }
    Err("Close second-self, then open this installer again.".into())
}

fn install(local: &str, roaming: &str, me: &Path, update: bool) -> Result<(), String> {
    if APP.is_empty() {
        return Err("This installer was built without the app in it.".into());
    }
    let dir = PathBuf::from(crate::install_dir(local));
    std::fs::create_dir_all(&dir).map_err(|_| "second-self couldn't be put on this PC. Restart the PC, then open this file again.".to_string())?;
    let exe = dir.join("second-self.exe");
    // opened by hand over a running copy: ask it to close (it keeps its sign-in and
    // settings). Only when it is running: a copy that is not is never started.
    let running = exe.exists() && std::fs::OpenOptions::new().write(true).open(&exe).is_err();
    if !update && running {
        let _ = Command::new(&exe).arg("--quit").spawn();
    }
    for (name, bytes) in [("second-self.exe", APP), ("WebView2Loader.dll", LOADER)] {
        let path = dir.join(name);
        if std::fs::read(&path).map(|b| b == bytes).unwrap_or(false) {
            continue; // already this version
        }
        write_when_free(&path, bytes)?;
    }
    // a copy of this program removes it all again later ("Apps & features")
    let remover = dir.join("uninstall.exe");
    let _ = std::fs::copy(me, &remover);
    // the name this file was downloaded with: the app reads it once, at first launch
    // (an update comes from the app itself: no name, no tie)
    if !update {
        let note = PathBuf::from(crate::tie_note(local));
        if let Some(parent) = note.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let name = crate::own_name(&me.to_string_lossy()).to_string();
        let _ = std::fs::write(&note, name.as_bytes());
    }
    let _ = shortcut(&exe, &dir, &PathBuf::from(crate::shortcut(roaming)));
    let _ = register(&dir, &exe, &remover);
    Command::new(&exe).current_dir(&dir).spawn().map_err(|_| "second-self is installed. Open it from the Start menu.".to_string())?;
    Ok(())
}

fn shortcut(exe: &Path, dir: &Path, lnk: &Path) -> windows::core::Result<()> {
    if let Some(parent) = lnk.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    unsafe {
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
        let link: IShellLinkW = CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER)?;
        link.SetPath(&HSTRING::from(exe.as_os_str()))?;
        link.SetWorkingDirectory(&HSTRING::from(dir.as_os_str()))?;
        link.SetDescription(&HSTRING::from("second-self"))?;
        link.SetIconLocation(&HSTRING::from(exe.as_os_str()), 0)?;
        let file: IPersistFile = link.cast()?;
        file.Save(&HSTRING::from(lnk.as_os_str()), true)
    }
}

fn wide(s: &OsStr) -> Vec<u16> {
    s.encode_wide().chain(Some(0)).collect()
}

fn register(dir: &Path, exe: &Path, remover: &Path) -> windows::core::Result<()> {
    unsafe {
        let mut key = HKEY::default();
        RegCreateKeyExW(
            HKEY_CURRENT_USER,
            &HSTRING::from(crate::UNINSTALL_KEY),
            None,
            PCWSTR::null(),
            REG_OPTION_NON_VOLATILE,
            KEY_WRITE,
            None,
            &mut key,
            None,
        )
        .ok()?;
        let uninstall = format!("\"{}\" --uninstall", remover.display());
        let strings = [
            ("DisplayName", "second-self".to_string()),
            ("DisplayVersion", crate::VERSION.to_string()),
            ("Publisher", "second-self".to_string()),
            ("DisplayIcon", exe.display().to_string()),
            ("InstallLocation", dir.display().to_string()),
            ("UninstallString", uninstall),
        ];
        for (name, value) in strings {
            let w = wide(OsStr::new(&value));
            let bytes = std::slice::from_raw_parts(w.as_ptr() as *const u8, w.len() * 2);
            let _ = RegSetValueExW(key, &HSTRING::from(name), None, REG_SZ, Some(bytes));
        }
        for name in ["NoModify", "NoRepair"] {
            let _ = RegSetValueExW(key, &HSTRING::from(name), None, REG_DWORD, Some(&1u32.to_le_bytes()));
        }
        let _ = RegCloseKey(key);
    }
    Ok(())
}

fn uninstall(local: &str, roaming: &str, me: &Path) {
    let dir = PathBuf::from(crate::install_dir(local));
    // a program can't remove the folder it runs from: run a copy from the temp folder
    if me.starts_with(&dir) {
        let copy = std::env::temp_dir().join("second-self-uninstall.exe");
        if std::fs::copy(me, &copy).is_ok() && Command::new(&copy).arg("--uninstall").spawn().is_ok() {
            return;
        }
    }
    std::thread::sleep(std::time::Duration::from_millis(800)); // the first copy is closing
    let _ = std::fs::remove_file(crate::shortcut(roaming));
    unsafe {
        let _ = RegDeleteTreeW(HKEY_CURRENT_USER, &HSTRING::from(crate::UNINSTALL_KEY));
    }
    match std::fs::remove_dir_all(&dir) {
        Ok(()) => say("second-self is removed from this PC.", false),
        Err(_) if !dir.exists() => say("second-self is removed from this PC.", false),
        Err(_) => say("Close second-self, then remove it again.", true),
    }
}

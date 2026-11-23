//! The desktop app: one window on a person's own workspace, served by the server on their
//! own computer. It does not carry the server or the database; it opens the workspace's
//! address and adds the little a browser cannot do:
//!
//! * find the workspace with nothing typed (this computer, then the local network), and
//!   use the tie its download carried (`tie`);
//! * tell the workspace this computer's real name (`computer`);
//! * find agent sessions where agents keep them and hand their opening parts to the
//!   workspace's own page to send, after the person said yes once (`sessions`).
//!
//! The native side is small on purpose: every command is listed in build.rs and granted
//! explicitly; the workspace's commands are granted to its one origin only, at run time,
//! and each checks the calling page again; no command takes a path; nothing runs a shell
//! or reads a file it was not built to read. The window shows the workspace's pages and
//! the app's own screens only; any other address opens in the system browser.

mod computer;
mod config;
mod discover;
mod frame;
mod menu;
pub mod origin;
mod voice;
mod sessions;
#[cfg(debug_assertions)]
mod testhook;
pub mod tie;

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;
use std::time::Duration;

use serde::Serialize;
use tauri::ipc::{CapabilityBuilder, Response};
use tauri::webview::{DownloadEvent, NewWindowResponse};
use tauri::{AppHandle, Manager, Url, Webview, WebviewUrl, WebviewWindow, WebviewWindowBuilder};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tauri_plugin_opener::OpenerExt;

use config::Config;
use discover::Found;
use frame::Tone;

const MAIN: &str = "main";
static LOOKED_FOR_UPDATE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
const TITLE: &str = "second-self";
/// Where the Windows installer leaves its own file name (windows/hooks.nsh).
const INSTALLER_NAME: &str = "installer-name.txt";

/// What the workspace's page may call. Granted to its origin alone.
const WORKSPACE_COMMANDS: [&str; 10] = [
    "allow-clipboard-text",
    "allow-app-info",
    "allow-sessions-look",
    "allow-sessions-read",
    "allow-sessions-sent",
    "allow-voice-listen",
    "allow-voice-stop",
    "allow-update",
    "allow-window-tone",
    "allow-menu-projects",
];
/// On a Mac, also to that origin alone: the band along the top moves and zooms the window
/// (its title bar lies over the page: frame.rs), and the page hears the menu bar's own
/// items (menu.rs). The app's own screens have the same two window grants
/// (capabilities/local-mac.json).
#[cfg(target_os = "macos")]
const WORKSPACE_MAC: [&str; 3] = [
    "core:window:allow-start-dragging",
    "core:window:allow-internal-toggle-maximize",
    "core:event:allow-listen",
];
#[cfg(not(target_os = "macos"))]
const WORKSPACE_MAC: [&str; 0] = [];
/// The key every update must be signed with (made on the machine that builds; the
/// private half never leaves it). Empty: this build never updates itself.
const PUBKEY: &str = match option_env!("SECOND_SELF_UPDATE_PUBKEY") {
    Some(k) => k,
    None => "",
};

/// The page gets one small, named bridge (and nothing else) to the commands above:
/// `frame` says how the window draws its title bar ("overlay": over the page, the Mac's
/// window buttons at its top left; "system": the system's own frame above it), `tone`
/// the colour the window opened in (the app's own screens take it), and on a Mac
/// `onMenu` hears the menu bar's own items (menu.rs).
const BRIDGE: &str = r#"(function () {
  if (window.desktopApp) return;
  var t = function () { return window.__TAURI_INTERNALS__; };
  var call = function (cmd, args) { return t().invoke(cmd, args || {}); };
  var app = { version: '__VERSION__', frame: '__FRAME__', tone: __TONE__, call: call };
  if (__MENU__) {
    app.onMenu = function (fn) {
      var id = t().transformCallback(function (e) { fn(String((e && e.payload) || '')); });
      return t().invoke('plugin:event|listen', { event: '__EVENT__', target: { kind: 'Any' }, handler: id });
    };
  }
  Object.defineProperty(window, 'desktopApp', { value: Object.freeze(app) });
})();"#;

/// The bridge for the main window, opening in `tone` (none: the system's light or dark).
fn bridge(app: &AppHandle, tone: Option<Tone>) -> String {
    BRIDGE
        .replace("__VERSION__", &app.package_info().version.to_string())
        .replace("__FRAME__", if cfg!(target_os = "macos") { "overlay" } else { "system" })
        .replace("__TONE__", &tone.map(|t| t.json()).unwrap_or_else(|| "null".into()))
        .replace("__MENU__", if cfg!(target_os = "macos") { "true" } else { "false" })
        .replace("__EVENT__", menu::EVENT)
}

/// In every window the app makes: the web view's own right-click menu never shows (the
/// workspace's page draws its own where it has one; it calls preventDefault itself too).
const NO_DEFAULT_MENU: &str = "window.addEventListener('contextmenu', function (e) { e.preventDefault(); });";

struct AppState {
    dir: PathBuf,
    config: Mutex<Config>,
    /// The workspace in force ("" until one is found).
    origin: Mutex<String>,
    granted: Mutex<Vec<String>>,
    tie: Mutex<Option<tie::Tie>>,
    home: Option<PathBuf>,
    /// (origin, fingerprint) of the sessions read last, until the page says they went in.
    last_read: Mutex<Option<(String, String)>>,
    downloads: Mutex<HashMap<String, PathBuf>>,
    views: AtomicUsize,
    /// The colour the windows' frames have now.
    tone: Mutex<Option<Tone>>,
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

impl AppState {
    fn origin(&self) -> String {
        lock(&self.origin).clone()
    }

    fn save(&self) {
        let c = lock(&self.config).clone();
        let _ = c.save(&self.dir);
    }
}

// --- the app's own screens -------------------------------------------------------------

#[derive(Serialize)]
#[serde(tag = "state", rename_all = "snake_case")]
enum Opened {
    /// The window is going to the workspace.
    Open { url: String },
    /// The workspace is known but does not answer.
    Away { host: String },
    /// None found on this computer or the local network.
    None,
    /// Several answer: the person picks one.
    Choose { found: Vec<Found> },
}

fn app_page(hash: &str) -> Url {
    let base = if cfg!(windows) { "http://tauri.localhost" } else { "tauri://localhost" };
    Url::parse(&format!("{base}/index.html#{hash}")).expect("a fixed address")
}

/// The app's own "can't reach" screen, in the colour the window has now.
fn away_page(app: &AppHandle) -> Url {
    match *lock(&app.state::<AppState>().tone) {
        Some(t) => app_page(&format!("away&bar={}", &t.hex()[1..])),
        None => app_page("away"),
    }
}

/// Open a workspace: it alone may call the workspace commands from now on. Once per
/// launch, first: a newer signed build on that server is taken (the app's own
/// "Opening" screen is showing; the app comes back as the new version).
fn open(app: &AppHandle, origin: &str, path: &str) -> Result<Opened, String> {
    if !LOOKED_FOR_UPDATE.swap(true, Ordering::SeqCst) {
        if let Err(e) = tauri::async_runtime::block_on(updater_step(app, origin, true)) {
            eprintln!("update refused: {e}"); // this version carries on
        }
    }
    let st = app.state::<AppState>();
    *lock(&st.origin) = origin.to_string();
    {
        let mut granted = lock(&st.granted);
        if !granted.iter().any(|o| o == origin) {
            let id: String = origin.chars().map(|c| if c.is_ascii_alphanumeric() { c } else { '-' }).collect();
            let mut cap = CapabilityBuilder::new(format!("workspace-{id}"))
                .remote(format!("{origin}/*"))
                .local(false)
                .window(MAIN);
            for p in WORKSPACE_COMMANDS {
                cap = cap.permission(p);
            }
            for p in WORKSPACE_MAC {
                cap = cap.permission(p);
            }
            app.add_capability(cap).map_err(|e| e.to_string())?;
            granted.push(origin.to_string());
        }
    }
    lock(&st.config).server = Some(origin.to_string());
    st.save();
    let url = Url::parse(&format!("{origin}{path}")).map_err(|e| e.to_string())?;
    if let Some(w) = app.get_webview_window(MAIN) {
        w.navigate(url.clone()).map_err(|e| e.to_string())?;
    }
    Ok(Opened::Open { url: format!("{origin}{}", if path.contains('#') { "/app" } else { path }) })
}

fn connect_now(app: &AppHandle, chosen: Option<String>) -> Result<Opened, String> {
    let st = app.state::<AppState>();
    let pending = lock(&st.tie).clone();
    let first = |t: &Option<tie::Tie>| match t {
        Some(t) => format!("/app#tie={}", t.secret),
        None => "/app".to_string(),
    };
    let hello = |o: &str| discover::hello(o, Duration::from_millis(2500)).is_some();

    if let Some(raw) = chosen {
        let o = origin::server_origin(&raw).ok_or("That address can't be opened")?;
        if !hello(&o) {
            return Ok(Opened::Away { host: origin::host_of(&o) });
        }
        let path = first(&pending);
        lock(&st.tie).take();
        return open(app, &o, &path);
    }
    // 1. the address the download's tie names
    if let Some(s) = pending.as_ref().and_then(|t| t.server.clone()) {
        if hello(&s) {
            lock(&st.tie).take();
            return open(app, &s, &first(&pending));
        }
    }
    // 2. the workspace this app opened before
    let saved = lock(&st.config).server.clone();
    if let Some(s) = saved {
        if discover::answers(&s, Duration::from_millis(2500)) {
            let path = if pending.is_some() { first(&pending) } else { "/".to_string() };
            lock(&st.tie).take();
            return open(app, &s, &path);
        }
        return Ok(Opened::Away { host: origin::host_of(&s) });
    }
    if let Some(s) = pending.as_ref().and_then(|t| t.server.clone()) {
        return Ok(Opened::Away { host: origin::host_of(&s) });
    }
    // 3. look: this computer, then the local network
    let found = match discover::on_this_computer() {
        Some(f) => vec![f],
        None => discover::on_network(),
    };
    match found.len() {
        0 => Ok(Opened::None),
        1 => {
            lock(&st.tie).take();
            open(app, &found[0].origin, &first(&pending))
        }
        _ => Ok(Opened::Choose { found }),
    }
}

/// The app's own screen asks where to go: the window goes there, or the screen says why not.
#[tauri::command]
async fn connect(app: AppHandle) -> Result<Opened, String> {
    tauri::async_runtime::spawn_blocking(move || connect_now(&app, None))
        .await
        .map_err(|e| e.to_string())?
}

/// The person picked one of several found, or typed an address on the app's own screen.
#[tauri::command]
async fn look_again(app: AppHandle, origin: Option<String>) -> Result<Opened, String> {
    tauri::async_runtime::spawn_blocking(move || connect_now(&app, origin))
        .await
        .map_err(|e| e.to_string())?
}

// --- the workspace's page --------------------------------------------------------------

/// The calling page must be the workspace in force (on top of the capability's own check).
fn workspace_of(webview: &Webview, st: &AppState) -> Result<String, String> {
    let url = webview.url().map_err(|_| "no page".to_string())?;
    let o = st.origin();
    if origin::same_origin(&url, &o) {
        Ok(o)
    } else {
        Err("not this app's workspace".into())
    }
}

#[derive(Serialize)]
struct Info {
    name: String,
    kind: &'static str,
    version: String,
}

#[tauri::command]
fn app_info(app: AppHandle, webview: Webview, state: tauri::State<'_, AppState>) -> Result<Info, String> {
    workspace_of(&webview, &state)?;
    Ok(Info { name: computer::name(), kind: computer::kind(), version: app.package_info().version.to_string() })
}

#[derive(Serialize)]
struct Look {
    /// Session files on this computer (names only: nothing opened).
    count: usize,
    /// Some went to this workspace before.
    sent: bool,
    /// They differ from what went last (or none went yet).
    changed: bool,
    /// The person said yes to sending them to this workspace (asked natively, once).
    consented: bool,
}

fn look_for(st: &AppState, origin: &str) -> Look {
    let (count, print) = st.home.as_deref().map(sessions::look).unwrap_or((0, String::new()));
    let c = lock(&st.config);
    let last = c.sent.get(origin);
    Look {
        count,
        sent: last.is_some(),
        changed: last.map(|p| p != &print).unwrap_or(true),
        consented: Config::has(&c.consented, origin),
    }
}

/// The cheap local check: how many, and whether anything changed since the last send.
#[tauri::command]
async fn sessions_look(app: AppHandle, webview: Webview) -> Result<Look, String> {
    let st = app.state::<AppState>();
    let origin = workspace_of(&webview, &st)?;
    let app2 = app.clone();
    tauri::async_runtime::spawn_blocking(move || look_for(&app2.state::<AppState>(), &origin))
        .await
        .map_err(|e| e.to_string())
}

/// Whether the person said yes to sending this computer's agent sessions to this
/// workspace: asked here, natively, the first time (the page is the server's; the yes
/// is the person's own, in a dialog no page can draw or press).
fn consent(app: &AppHandle, origin: &str, count: usize) -> bool {
    let st = app.state::<AppState>();
    if Config::has(&lock(&st.config).consented, origin) {
        return true;
    }
    #[cfg(debug_assertions)]
    let yes = std::env::var_os("SECOND_SELF_TEST_CONSENT").is_some();
    #[cfg(not(debug_assertions))]
    let yes = false;
    let yes = yes || {
        let mut d = app
            .dialog()
            .message(format!(
                "The opening part of each of the {count} agent sessions on this computer goes to your workspace at {}. Nothing else on this computer is read.",
                origin::host_of(origin)
            ))
            .title("Send agent sessions?")
            .kind(MessageDialogKind::Info)
            .buttons(MessageDialogButtons::OkCancelCustom("Send".into(), "Not now".into()));
        if let Some(w) = app.get_webview_window(MAIN) {
            d = d.parent(&w);
        }
        d.blocking_show()
    };
    if yes {
        Config::set(&mut lock(&st.config).consented, origin, true);
        st.save();
    }
    yes
}

/// This computer's agent sessions, as the body the sessions route takes. Asks the
/// person the first time; after that only the page's own moments call it (a task
/// given, Start pressed, what was brought opened), and only when `changed`.
#[tauri::command]
async fn sessions_read(app: AppHandle, webview: Webview) -> Result<Response, String> {
    let st = app.state::<AppState>();
    let origin = workspace_of(&webview, &st)?;
    let home = st.home.clone().ok_or("no home folder")?;
    let app2 = app.clone();
    tauri::async_runtime::spawn_blocking(move || {
        let (count, print) = sessions::look(&home);
        if count == 0 {
            return Err("no agent sessions on this computer".to_string());
        }
        if !consent(&app2, &origin, count) {
            return Err("not now".to_string());
        }
        let body = sessions::body(&home);
        *lock(&app2.state::<AppState>().last_read) = Some((origin, print));
        Ok(Response::new(body))
    })
    .await
    .map_err(|e| e.to_string())?
}

/// What was read last went in: the next look compares against it.
#[tauri::command]
fn sessions_sent(webview: Webview, state: tauri::State<'_, AppState>) -> Result<Look, String> {
    let origin = workspace_of(&webview, &state)?;
    if let Some((o, print)) = lock(&state.last_read).take() {
        if o == origin {
            lock(&state.config).sent.insert(o, print);
        }
    }
    state.save();
    Ok(look_for(&state, &origin))
}

// --- the microphone (Windows: the system's own dictation; elsewhere the page's) ----------

#[derive(Serialize)]
struct Heard {
    /// What was said ('' when nothing was).
    text: String,
}

/// One spoken line, through the system's own speech recognition. The web view on
/// Windows has none of its own; on a Mac the page uses the web view's.
#[tauri::command]
async fn voice_listen(app: AppHandle, webview: Webview) -> Result<Heard, String> {
    let st = app.state::<AppState>();
    workspace_of(&webview, &st)?;
    tauri::async_runtime::spawn_blocking(voice::listen)
        .await
        .map_err(|e| e.to_string())?
        .map(|text| Heard { text })
}

#[tauri::command]
fn voice_stop(webview: Webview, state: tauri::State<'_, AppState>) -> Result<(), String> {
    workspace_of(&webview, &state)?;
    voice::stop();
    Ok(())
}

// --- the clipboard: plain text only ---------------------------------------------------

/// The most text the clipboard command takes or gives.
const CLIPBOARD_MAX: usize = 1024 * 1024;

#[derive(Serialize)]
struct Clip {
    /// The clipboard holds text (after a write: it was put there).
    has: bool,
    /// The text, on a read.
    #[serde(skip_serializing_if = "Option::is_none")]
    text: Option<String>,
}

/// Read or write the clipboard's plain text (a page on a plain-http network address
/// can't use the browser's own clipboard). Nothing but text; at most `CLIPBOARD_MAX`.
#[tauri::command]
fn clipboard_text(
    webview: Webview,
    state: tauri::State<'_, AppState>,
    read: bool,
    text: Option<String>,
) -> Result<Clip, String> {
    workspace_of(&webview, &state)?;
    let mut board = arboard::Clipboard::new().map_err(|_| "no clipboard".to_string())?;
    if read {
        let got = board.get_text().ok().filter(|t| !t.is_empty() && t.len() <= CLIPBOARD_MAX);
        return Ok(Clip { has: got.is_some(), text: got });
    }
    let text = text.ok_or("no text")?;
    if text.len() > CLIPBOARD_MAX {
        return Err("too much text".into());
    }
    board.set_text(text).map_err(|_| "clipboard refused".to_string())?;
    Ok(Clip { has: true, text: None })
}

// --- the window's colour and the menu bar ----------------------------------------------

/// Give every window `t` (the main window's caption, background; files opened in windows
/// of their own too). On the main thread: the frame is the system's.
fn paint_all(app: &AppHandle, t: Tone) {
    let st = app.state::<AppState>();
    let before = lock(&st.tone).replace(t);
    let redraw = before.map(|b| b.dark() != t.dark()).unwrap_or(false);
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        for w in handle.webview_windows().values() {
            frame::paint(w, t, redraw);
        }
    });
}

/// The page says what colour is under the title bar (its own top left, "#rrggbb"): the
/// window's frame takes it, and the next launch opens in it.
#[tauri::command]
fn window_tone(app: AppHandle, webview: Webview, bar: String) -> Result<(), String> {
    let st = app.state::<AppState>();
    workspace_of(&webview, &st)?;
    let t = Tone::parse(&bar).ok_or("not a colour")?;
    if *lock(&st.tone) != Some(t) {
        paint_all(&app, t);
    } else {
        // the same again: the system may have redrawn the frame its own way (a change of
        // its light or dark), so it is put back
        let handle = app.clone();
        let _ = app.run_on_main_thread(move || {
            if let Some(w) = handle.get_webview_window(MAIN) {
                frame::paint(&w, t, true);
            }
        });
    }
    let hex = t.hex();
    let mut c = lock(&st.config);
    if c.tone.as_deref() != Some(hex.as_str()) {
        c.tone = Some(hex);
        drop(c);
        st.save();
    }
    Ok(())
}

/// The page lists its projects for View > Projects in the menu bar (a Mac; elsewhere
/// there is no menu bar and nothing happens).
#[tauri::command]
fn menu_projects(app: AppHandle, webview: Webview, projects: Vec<menu::Listed>) -> Result<(), String> {
    workspace_of(&webview, &app.state::<AppState>())?;
    menu::set_projects(&app, menu::tidy(projects)).map_err(|e| e.to_string())
}

// --- updates: from the one workspace, signed, never older ------------------------------

#[derive(Serialize)]
struct Available {
    /// The newer version the workspace holds for this computer, if any.
    version: Option<String>,
}

/// Look for (and with `apply`, take) a newer build from the workspace's own server.
/// Every update is checked against the public key built into the app; one that fails
/// is refused and this one carries on. Older or equal versions are never taken.
async fn updater_step(app: &AppHandle, origin: &str, apply: bool) -> Result<Option<String>, String> {
    use tauri_plugin_updater::UpdaterExt;
    if PUBKEY.is_empty() {
        return Ok(None); // a build made without a key never updates itself
    }
    let url = Url::parse(&format!("{origin}/api/app/update/{}/{{{{current_version}}}}", computer::kind()))
        .map_err(|e| e.to_string())?;
    let updater = app
        .updater_builder()
        .endpoints(vec![url])
        .map_err(|e| e.to_string())?
        .timeout(Duration::from_secs(120))
        .build()
        .map_err(|e| e.to_string())?;
    let Some(update) = updater.check().await.map_err(|e| e.to_string())? else {
        return Ok(None);
    };
    let version = update.version.clone();
    if apply {
        update.download_and_install(|_, _| {}, || {}).await.map_err(|e| e.to_string())?;
        app.restart();
    }
    Ok(Some(version))
}

/// The page learned that the server holds a newer build (from what it already
/// fetches): look, or with `apply` (one press) take it now.
#[tauri::command]
async fn update(app: AppHandle, webview: Webview, apply: Option<bool>) -> Result<Available, String> {
    let origin = workspace_of(&webview, &app.state::<AppState>())?;
    let version = updater_step(&app, &origin, apply == Some(true)).await?;
    Ok(Available { version })
}

// --- the window ------------------------------------------------------------------------

/// The data folder: the app's own (a debug build may be given another with
/// `SECOND_SELF_DATA_DIR`, to run a second copy side by side).
fn data_dir(app: &AppHandle) -> PathBuf {
    #[cfg(debug_assertions)]
    if let Some(dir) = std::env::var_os("SECOND_SELF_DATA_DIR") {
        return PathBuf::from(dir);
    }
    app.path().app_config_dir().unwrap_or_else(|_| std::env::temp_dir().join("second-self"))
}

/// The tie a download carried, read once at first launch.
fn pending_tie(app: &AppHandle, dir: &Path, first_launch: bool) -> Option<tie::Tie> {
    let mut notes = vec![dir.join(INSTALLER_NAME)];
    if let Ok(local) = app.path().app_local_data_dir() {
        notes.push(local.join(INSTALLER_NAME));
    }
    for note in notes {
        if let Ok(bytes) = std::fs::read(&note) {
            let _ = std::fs::remove_file(&note); // read once
            // the installer writes it in the system's own code page: the tie is plain ASCII
            let text = String::from_utf8_lossy(&bytes);
            if let Some(t) = tie::from_file_name(text.lines().next().unwrap_or("")) {
                return Some(t);
            }
        }
    }
    if first_launch {
        if let Some(path) = std::env::var_os("APPIMAGE") {
            return tie::from_file_name(&path.to_string_lossy());
        }
    }
    None
}

fn allowed_here(app: &AppHandle, url: &Url) -> bool {
    if origin::is_app_page(url) || url.as_str() == "about:blank" {
        return true;
    }
    let o = app.state::<AppState>().origin();
    if origin::same_origin(url, &o) {
        return true;
    }
    if origin::external_ok(url) {
        let _ = app.opener().open_url(url.as_str(), None::<&str>);
    }
    false
}

/// The first launch's size: the usual one, made smaller on a small screen (the window
/// never opens taller or wider than the screen's free area); it opens centred.
fn first_size(app: &AppHandle) -> (f64, f64) {
    let (mut w, mut h) = (1240.0_f64, 820.0_f64);
    if let Ok(Some(m)) = app.primary_monitor() {
        let s = m.scale_factor().max(1.0);
        let area = m.work_area().size;
        w = w.min(area.width as f64 / s * 0.94);
        h = h.min(area.height as f64 / s * 0.92);
    }
    (w.max(400.0), h.max(540.0))
}

fn workspace_window(app: &AppHandle, label: String, url: WebviewUrl, main: bool) -> WebviewWindowBuilder<'_, tauri::Wry, AppHandle> {
    let nav = app.clone();
    let wins = app.clone();
    let dl = app.clone();
    let tone = *lock(&app.state::<AppState>().tone);
    let mut b = WebviewWindowBuilder::new(app, label, url)
        .title(TITLE)
        .inner_size(1240.0, 820.0)
        .min_inner_size(400.0, 540.0)
        .background_color(tone.unwrap_or(Tone::LIGHT).color())
        // the page takes dropped files itself (the web app's own drop)
        .disable_drag_drop_handler()
        // the microphone for the workspace's own page only (the system then asks the
        // person itself); camera, location, notifications and sensors for no page
        .on_permission_request(|webview, kind| {
            use tauri::webview::{PermissionKind, PermissionResponse};
            let mine = webview
                .url()
                .map(|u| origin::same_origin(&u, &webview.app_handle().state::<AppState>().origin()))
                .unwrap_or(false);
            match kind {
                PermissionKind::Microphone if mine => PermissionResponse::Allow,
                PermissionKind::Microphone
                | PermissionKind::Camera
                | PermissionKind::Geolocation
                | PermissionKind::Notifications
                | PermissionKind::Sensors
                | PermissionKind::Midi => PermissionResponse::Deny,
                _ => PermissionResponse::Default,
            }
        })
        .on_navigation(move |url| allowed_here(&nav, url))
        .on_new_window(move |url, features| {
            let o = wins.state::<AppState>().origin();
            if origin::same_origin(&url, &o) {
                // a page of the workspace in a window of its own (a file opened from Files)
                let n = wins.state::<AppState>().views.fetch_add(1, Ordering::Relaxed);
                match workspace_window(&wins, format!("view-{n}"), WebviewUrl::External(url), false)
                    .window_features(features)
                    .build()
                {
                    Ok(window) => {
                        frame::prepare(&window, false);
                        if let Some(t) = *lock(&wins.state::<AppState>().tone) {
                            frame::paint(&window, t, false);
                        }
                        NewWindowResponse::Create { window }
                    }
                    Err(_) => NewWindowResponse::Deny,
                }
            } else {
                if origin::external_ok(&url) {
                    let _ = wins.opener().open_url(url.as_str(), None::<&str>);
                }
                NewWindowResponse::Deny
            }
        })
        .on_download(move |_webview, event| match event {
            DownloadEvent::Requested { url, destination } => {
                let o = dl.state::<AppState>().origin();
                if !origin::same_origin(&url, &o) {
                    return false;
                }
                lock(&dl.state::<AppState>().downloads).insert(url.to_string(), destination.clone());
                true
            }
            DownloadEvent::Finished { url, path, success } => {
                let at = path.or_else(|| lock(&dl.state::<AppState>().downloads).remove(&url.to_string()));
                if let (true, Some(p)) = (success, at) {
                    let _ = dl.opener().reveal_item_in_dir(p);
                }
                true
            }
            _ => true,
        });
    b = b.initialization_script(NO_DEFAULT_MENU);
    if main {
        b = b.initialization_script(bridge(app, tone));
        // the menu bar's own items are on while the workspace shows (menu.rs)
        b = b.on_page_load(|w: WebviewWindow, load| {
            let o = w.app_handle().state::<AppState>().origin();
            menu::workspace_shown(w.app_handle(), !o.is_empty() && origin::same_origin(load.url(), &o));
        });
        // a Mac: the title bar lies over the page; its band moves the window (frame.rs)
        #[cfg(target_os = "macos")]
        {
            b = b
                .title_bar_style(tauri::TitleBarStyle::Overlay)
                .hidden_title(true)
                .initialization_script(frame::DRAG_BAND);
        }
    }
    #[cfg(debug_assertions)]
    if let Some(dir) = std::env::var_os("SECOND_SELF_DATA_DIR") {
        // a second copy side by side keeps its own sign-ins
        use sha2::{Digest, Sha256};
        let id: [u8; 16] = Sha256::digest(dir.to_string_lossy().as_bytes())[..16].try_into().unwrap();
        #[cfg(target_os = "macos")]
        {
            b = b.data_store_identifier(id);
        }
        #[cfg(not(target_os = "macos"))]
        {
            let _ = id;
            b = b.data_directory(PathBuf::from(dir).join("webview"));
        }
    }
    b
}

/// While the window shows the workspace: if it stops answering for a while, the app's
/// own "can't reach" screen comes up (it keeps trying, and goes back by itself).
fn watch(app: AppHandle) {
    std::thread::spawn(move || {
        let mut misses = 0;
        loop {
            std::thread::sleep(Duration::from_secs(4));
            let o = app.state::<AppState>().origin();
            let Some(w) = app.get_webview_window(MAIN) else { continue };
            let showing = w.url().map(|u| origin::same_origin(&u, &o)).unwrap_or(false);
            if !showing {
                misses = 0;
                continue;
            }
            if discover::answers(&o, Duration::from_millis(2500)) {
                misses = 0;
            } else {
                misses += 1;
                if misses >= 3 {
                    misses = 0;
                    let _ = w.navigate(away_page(&app));
                }
            }
        }
    });
}

pub fn run() {
    // A crash says so in words, never a window that just vanishes.
    #[cfg(windows)]
    std::panic::set_hook(Box::new(|info| {
        eprintln!("{info}");
        windows_message("second-self stopped. Open it again.");
    }));
    let mut builder = tauri::Builder::default();
    #[cfg(debug_assertions)]
    let side_by_side = std::env::var_os("SECOND_SELF_DATA_DIR").is_some();
    #[cfg(not(debug_assertions))]
    let side_by_side = false;
    if !side_by_side {
        builder = builder.plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
            if args.iter().any(|a| a == "--quit") {
                app.exit(0); // the installer is replacing this copy
                return;
            }
            if let Some(w) = app.get_webview_window(MAIN) {
                let _ = w.unminimize();
                let _ = w.show();
                let _ = w.set_focus();
            }
        }));
    }
    // the window's size, place and maximised state are kept between launches; whether it
    // shows is the app's own (it shows once its frame has its colour)
    use tauri_plugin_window_state::StateFlags;
    let kept = StateFlags::all() - StateFlags::VISIBLE - StateFlags::DECORATIONS;
    #[allow(unused_mut)]
    let mut window_state = tauri_plugin_window_state::Builder::default().with_state_flags(kept);
    #[cfg(debug_assertions)]
    if let Some(dir) = std::env::var_os("SECOND_SELF_DATA_DIR") {
        // a second copy side by side keeps its own (an absolute name is taken as it is)
        window_state = window_state.with_filename(PathBuf::from(dir).join("window-state.json").to_string_lossy());
    }
    let result = builder
        .plugin(window_state.build())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_updater::Builder::new().pubkey(PUBKEY).build())
        .invoke_handler(tauri::generate_handler![
            connect,
            look_again,
            app_info,
            sessions_look,
            sessions_read,
            sessions_sent,
            voice_listen,
            voice_stop,
            update,
            clipboard_text,
            window_tone,
            menu_projects
        ])
        .on_menu_event(|app, event| menu::chosen(app, event.id().as_ref(), MAIN))
        .on_window_event(|w, event| {
            if let tauri::WindowEvent::Resized(_) = event {
                if w.label() == MAIN {
                    menu::full_screen(w.app_handle(), w.is_fullscreen().unwrap_or(false));
                }
            }
        })
        .setup(|app| {
            if std::env::args().any(|a| a == "--quit") {
                std::process::exit(0); // asked to close, and nothing was open
            }
            let handle = app.handle().clone();
            let dir = data_dir(&handle);
            let _ = std::fs::create_dir_all(&dir);
            let config = Config::load(&dir);
            let tone = config.tone.as_deref().and_then(Tone::parse);
            let tie = pending_tie(&handle, &dir, config.server.is_none());
            let home = sessions::home(handle.path().home_dir().ok());
            app.manage(AppState {
                dir,
                config: Mutex::new(config),
                origin: Mutex::new(String::new()),
                granted: Mutex::new(Vec::new()),
                tie: Mutex::new(tie),
                home,
                last_read: Mutex::new(None),
                downloads: Mutex::new(HashMap::new()),
                views: AtomicUsize::new(0),
                tone: Mutex::new(tone),
            });
            #[cfg(target_os = "macos")]
            {
                let (bar, mine) = menu::build(&handle, TITLE)?;
                app.set_menu(bar)?;
                app.manage(mine);
            }
            // made hidden, given its colour (the one it last had, else the system's light
            // or dark), then shown: no flash of another colour, no stock caption first
            let (w, h) = first_size(&handle);
            let main = workspace_window(&handle, MAIN.into(), WebviewUrl::App("index.html".into()), true)
                .inner_size(w, h)
                .center()
                .visible(false)
                .build()?;
            frame::prepare(&main, true);
            let t = tone.unwrap_or(match main.theme() {
                Ok(tauri::Theme::Dark) => Tone::DARK,
                _ => Tone::LIGHT,
            });
            frame::paint(&main, t, false);
            *lock(&handle.state::<AppState>().tone) = Some(t);
            let _ = main.show();
            #[cfg(debug_assertions)]
            if std::env::var_os("SECOND_SELF_DATA_DIR").is_some() {
                testhook::start(handle.clone(), handle.state::<AppState>().dir.clone());
            }
            watch(handle);
            Ok(())
        })
        .run(tauri::generate_context!());
    if let Err(e) = result {
        fail(&e.to_string());
    }
}

/// When the window cannot be made at all (on Windows: no system web view), say so
/// plainly instead of vanishing.
fn fail(why: &str) {
    #[cfg(windows)]
    {
        eprintln!("{why}");
        windows_message("second-self can't open its window on this PC. Run Windows Update, then open second-self again.");
    }
    #[cfg(not(windows))]
    {
        eprintln!("second-self could not start: {why}");
    }
    std::process::exit(1);
}

#[cfg(windows)]
fn windows_message(text: &str) {
    use std::os::windows::ffi::OsStrExt;
    #[link(name = "user32")]
    extern "system" {
        fn MessageBoxW(hwnd: *mut core::ffi::c_void, text: *const u16, caption: *const u16, kind: u32) -> i32;
    }
    let wide = |s: &str| std::ffi::OsStr::new(s).encode_wide().chain(Some(0)).collect::<Vec<u16>>();
    let text = wide(text);
    let caption = wide(TITLE);
    // MB_OK | MB_ICONINFORMATION
    unsafe {
        MessageBoxW(std::ptr::null_mut(), text.as_ptr(), caption.as_ptr(), 0x40);
    }
}

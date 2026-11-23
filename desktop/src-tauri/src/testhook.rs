//! Debug builds only (compiled out of every release build): a way for a test run on
//! this machine to see and drive the window without screen-recording rights. It looks
//! in the app's data folder (which a debug run sets with `SECOND_SELF_DATA_DIR`):
//! * `snap.request` holding a file path: the page as drawn is written there as PNG;
//! * `window.request` holding a file path: the whole window as the system draws it (its
//!   title bar and buttons too), as PNG (a Mac: an app may picture its own windows);
//! * `state.request`: the window's state and the menu bar's items go to `state.json`;
//! * `menu.request` holding "Menu > Item": that menu bar item is chosen, as a click does;
//! * `eval.request` holding a script: it runs in the page, as the developer tools would.
//! Each request file is removed once handled.

use std::path::{Path, PathBuf};
use std::time::Duration;

use tauri::{AppHandle, Manager};

pub fn start(app: AppHandle, dir: PathBuf) {
    let mut awake = false;
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_millis(250));
        let Some(w) = app.get_webview_window("main") else { continue };
        if !awake {
            awake = true;
            keep_drawing(&w);
        }
        if let Some(js) = take(&dir.join("eval.request")) {
            let _ = w.eval(js);
        }
        if let Some(out) = take(&dir.join("snap.request")) {
            snapshot(&w, PathBuf::from(out.trim()));
        }
        if let Some(out) = take(&dir.join("window.request")) {
            let out = PathBuf::from(out.trim());
            let w2 = w.clone();
            let _ = app.run_on_main_thread(move || whole_window(&w2, out));
        }
        // `route.request` holding "Menu > Item" lines: for each, whether it is on and what
        // in the window it reaches (its target), to `route.json`; nothing is chosen
        if let Some(paths) = take(&dir.join("route.request")) {
            let out = dir.join("route.json");
            let paths: Vec<Vec<String>> =
                paths.lines().filter(|l| !l.trim().is_empty()).map(|l| l.trim().split(" > ").map(str::to_string).collect()).collect();
            let _ = app.run_on_main_thread(move || {
                let v: Vec<serde_json::Value> = paths.iter().map(|p| route(p)).collect();
                let _ = std::fs::write(&out, serde_json::to_vec_pretty(&v).unwrap_or_default());
            });
        }
        if let Some(path) = take(&dir.join("menu.request")) {
            let path: Vec<String> = path.trim().split(" > ").map(str::to_string).collect();
            let _ = app.run_on_main_thread(move || choose(&path));
        }
        // `front.request`: the window shows on whatever desktop is in front, over it, without
        // taking the keyboard (a hidden window's page draws nothing); `key.request`: it takes
        // the keyboard too (the Edit menu acts on the field that has it); `back.request`: it
        // goes again
        // (`own.request`: as `key.request`, on the window's own desktop: it can go full screen)
        // (`unhide.request`: back where it was, on its own desktop, without coming forward)
        for (name, how) in [("front.request", 1), ("key.request", 2), ("own.request", 3), ("back.request", 0), ("unhide.request", 4)] {
            if take(&dir.join(name)).is_some() {
                let w2 = w.clone();
                let _ = app.run_on_main_thread(move || place(&w2, how));
            }
        }
        // `size.request` holding "width height": the window takes that size (points)
        if let Some(size) = take(&dir.join("size.request")) {
            let n: Vec<f64> = size.split_whitespace().filter_map(|v| v.parse().ok()).collect();
            if let [width, height] = n[..] {
                let _ = w.set_size(tauri::LogicalSize::new(width, height));
            }
        }
        if take(&dir.join("state.request")).is_some() {
            let w2 = w.clone();
            let out = dir.join("state.json");
            let _ = app.run_on_main_thread(move || {
                let state = serde_json::json!({
                    "visible": w2.is_visible().ok(),
                    "focused": w2.is_focused().ok(),
                    "maximized": w2.is_maximized().ok(),
                    "fullscreen": w2.is_fullscreen().ok(),
                    "position": w2.outer_position().ok().map(|p| [p.x, p.y]),
                    "size": w2.inner_size().ok().map(|s| [s.width, s.height]),
                    "scale": w2.scale_factor().ok(),
                    "url": w2.url().ok().map(|u| u.to_string()),
                    "menu": menu_bar(),
                    "system_menus": system_menus(),
                });
                let _ = std::fs::write(&out, serde_json::to_vec_pretty(&state).unwrap_or_default());
            });
        }
    });
}

fn take(p: &Path) -> Option<String> {
    let s = std::fs::read_to_string(p).ok()?;
    let _ = std::fs::remove_file(p);
    Some(s)
}

#[cfg(target_os = "macos")]
fn snapshot(w: &tauri::WebviewWindow, out: PathBuf) {
    let _ = w.with_webview(move |pv| unsafe {
        use block2::RcBlock;
        use objc2::runtime::AnyObject;
        use objc2::{class, msg_send};
        let wk = pv.inner() as *mut AnyObject;
        let block = RcBlock::new(move |img: *mut AnyObject, _err: *mut AnyObject| {
            if img.is_null() {
                return;
            }
            let tiff: *mut AnyObject = msg_send![img, TIFFRepresentation];
            let rep: *mut AnyObject = msg_send![class!(NSBitmapImageRep), imageRepWithData: tiff];
            write_png(rep, &out);
        });
        let _: () = msg_send![wk, takeSnapshotWithConfiguration: std::ptr::null_mut::<AnyObject>(), completionHandler: &*block];
    });
}

#[cfg(target_os = "macos")]
unsafe fn write_png(rep: *mut objc2::runtime::AnyObject, out: &Path) {
    use objc2::runtime::AnyObject;
    use objc2::{class, msg_send};
    if rep.is_null() {
        return;
    }
    let props: *mut AnyObject = msg_send![class!(NSDictionary), dictionary];
    // NSBitmapImageFileTypePNG
    let png: *mut AnyObject = msg_send![rep, representationUsingType: 4usize, properties: props];
    if png.is_null() {
        return;
    }
    let len: usize = msg_send![png, length];
    let bytes: *const u8 = msg_send![png, bytes];
    let _ = std::fs::write(out, std::slice::from_raw_parts(bytes, len));
}

/// The page keeps drawing while its window is behind others or on another desktop (a
/// test run's window is rarely in front), so the window can be pictured as it is.
#[cfg(target_os = "macos")]
fn keep_drawing(w: &tauri::WebviewWindow) {
    let _ = w.with_webview(|pv| unsafe {
        use objc2::runtime::{AnyObject, Bool};
        use objc2::{msg_send, sel};
        let wk = pv.inner() as *mut AnyObject;
        let can: Bool = msg_send![wk, respondsToSelector: sel!(_setWindowOcclusionDetectionEnabled:)];
        if can.as_bool() {
            let _: () = msg_send![wk, _setWindowOcclusionDetectionEnabled: Bool::NO];
        }
    });
}

#[cfg(target_os = "macos")]
fn place(w: &tauri::WebviewWindow, how: u8) {
    use objc2::runtime::AnyObject;
    use objc2::{class, msg_send};
    let Ok(ns) = w.ns_window() else { return };
    let ns = ns as *mut AnyObject;
    unsafe {
        // canJoinAllSpaces | fullScreenAuxiliary
        let all: usize = (1 << 0) | (1 << 8);
        let now: usize = msg_send![ns, collectionBehavior];
        if how == 4 {
            let app: *mut AnyObject = msg_send![class!(NSApplication), sharedApplication];
            let _: () = msg_send![app, unhideWithoutActivation];
            return;
        }
        if how == 0 {
            // gone again, and the app that was in front before is in front again
            let _: () = msg_send![ns, setCollectionBehavior: now & !all];
            let app: *mut AnyObject = msg_send![class!(NSApplication), sharedApplication];
            let _: () = msg_send![app, hide: std::ptr::null_mut::<AnyObject>()];
            return;
        }
        let _: () = msg_send![ns, setCollectionBehavior: if how == 3 { now & !all } else { now | all }];
        let _: () = msg_send![ns, orderFrontRegardless];
        if how >= 2 {
            let app: *mut AnyObject = msg_send![class!(NSApplication), sharedApplication];
            let _: () = msg_send![app, activateIgnoringOtherApps: true];
            let _: () = msg_send![ns, makeKeyAndOrderFront: std::ptr::null_mut::<AnyObject>()];
        }
    }
}

/// The window as the window server composes it: frame, title bar, buttons and page.
#[cfg(target_os = "macos")]
fn whole_window(w: &tauri::WebviewWindow, out: PathBuf) {
    use std::ffi::c_void;

    use objc2::encode::{Encode, Encoding};
    use objc2::runtime::AnyObject;
    use objc2::{class, msg_send};

    #[repr(C)]
    #[derive(Clone, Copy)]
    struct Rect {
        x: f64,
        y: f64,
        w: f64,
        h: f64,
    }
    #[repr(transparent)]
    struct CgImage(*mut c_void);
    unsafe impl Encode for CgImage {
        const ENCODING: Encoding = Encoding::Pointer(&Encoding::Struct("CGImage", &[]));
    }
    extern "C" {
        fn dlsym(handle: *mut c_void, symbol: *const std::ffi::c_char) -> *mut c_void;
    }
    let Ok(ns) = w.ns_window() else { return };
    unsafe {
        let num: isize = msg_send![ns as *mut AnyObject, windowNumber];
        // RTLD_DEFAULT
        let f = dlsym(-2isize as *mut c_void, c"CGWindowListCreateImage".as_ptr());
        if f.is_null() {
            eprintln!("testhook: no window pictures on this system");
            return;
        }
        let create: extern "C" fn(Rect, u32, u32, u32) -> *mut c_void = std::mem::transmute(f);
        let null = Rect { x: f64::INFINITY, y: f64::INFINITY, w: 0.0, h: 0.0 };
        // this one window; its bounds without the shadow, at the screen's own resolution
        let img = create(null, 1 << 3, num as u32, 1 | (1 << 3));
        if img.is_null() {
            eprintln!("testhook: the window could not be pictured");
            return;
        }
        let rep: *mut AnyObject = msg_send![class!(NSBitmapImageRep), alloc];
        let rep: *mut AnyObject = msg_send![rep, initWithCGImage: CgImage(img)];
        write_png(rep, &out);
    }
}

/// Which menus the system treats as its Help menu (its search goes there) and its Window
/// menu (its list of windows goes there).
#[cfg(target_os = "macos")]
fn system_menus() -> serde_json::Value {
    use objc2::runtime::AnyObject;
    use objc2::{class, msg_send};
    unsafe {
        let app: *mut AnyObject = msg_send![class!(NSApplication), sharedApplication];
        let title = |m: *mut AnyObject| -> String {
            if m.is_null() {
                return String::new();
            }
            let t: *mut AnyObject = msg_send![m, title];
            let p: *const std::ffi::c_char = msg_send![t, UTF8String];
            if p.is_null() { String::new() } else { std::ffi::CStr::from_ptr(p).to_string_lossy().into_owned() }
        };
        let help: *mut AnyObject = msg_send![app, helpMenu];
        let windows: *mut AnyObject = msg_send![app, windowsMenu];
        serde_json::json!({ "help": title(help), "windows": title(windows) })
    }
}
#[cfg(not(target_os = "macos"))]
fn system_menus() -> serde_json::Value {
    serde_json::Value::Null
}

/// The menu bar as titles, each item with whether it is on and its key.
#[cfg(target_os = "macos")]
fn menu_bar() -> serde_json::Value {
    use objc2::runtime::AnyObject;
    use objc2::{class, msg_send};
    unsafe fn text(s: *mut AnyObject) -> String {
        if s.is_null() {
            return String::new();
        }
        let p: *const std::ffi::c_char = msg_send![s, UTF8String];
        if p.is_null() {
            String::new()
        } else {
            std::ffi::CStr::from_ptr(p).to_string_lossy().into_owned()
        }
    }
    unsafe fn list(menu: *mut AnyObject) -> serde_json::Value {
        let _: () = msg_send![menu, update];
        let n: isize = msg_send![menu, numberOfItems];
        let mut items = Vec::new();
        for i in 0..n {
            let it: *mut AnyObject = msg_send![menu, itemAtIndex: i];
            let sep: bool = msg_send![it, isSeparatorItem];
            if sep {
                items.push(serde_json::json!("—"));
                continue;
            }
            let title: *mut AnyObject = msg_send![it, title];
            let key: *mut AnyObject = msg_send![it, keyEquivalent];
            let mods: usize = msg_send![it, keyEquivalentModifierMask];
            let on: bool = msg_send![it, isEnabled];
            let sub: *mut AnyObject = msg_send![it, submenu];
            let mut v = serde_json::json!({ "title": text(title), "on": on });
            let k = text(key);
            if !k.is_empty() {
                let mut s = String::new();
                for (bit, c) in [(1usize << 18, "⌃"), (1 << 19, "⌥"), (1 << 17, "⇧"), (1 << 20, "⌘")] {
                    if mods & bit != 0 {
                        s.push_str(c);
                    }
                }
                v["key"] = serde_json::json!(format!("{s}{k}"));
            }
            if !sub.is_null() {
                v["items"] = list(sub);
            }
            items.push(v);
        }
        serde_json::Value::Array(items)
    }
    unsafe {
        let app: *mut AnyObject = msg_send![class!(NSApplication), sharedApplication];
        let main: *mut AnyObject = msg_send![app, mainMenu];
        if main.is_null() {
            return serde_json::Value::Null;
        }
        list(main)
    }
}

/// The item at `path`: whether it is on (as the menu bar would show it now) and the class
/// of what its action reaches.
#[cfg(target_os = "macos")]
fn route(path: &[String]) -> serde_json::Value {
    use objc2::runtime::{AnyObject, Sel};
    use objc2::{class, msg_send};
    unsafe {
        let Some(item) = find(path) else { return serde_json::json!({ "path": path.join(" > "), "missing": true }) };
        let menu: *mut AnyObject = msg_send![item, menu];
        let _: () = msg_send![menu, update];
        let on: bool = msg_send![item, isEnabled];
        let action: Option<Sel> = msg_send![item, action];
        let target: *mut AnyObject = msg_send![item, target];
        let app: *mut AnyObject = msg_send![class!(NSApplication), sharedApplication];
        let reach: *mut AnyObject = match action {
            Some(a) => msg_send![app, targetForAction: a, to: target, from: item],
            None => std::ptr::null_mut(),
        };
        let class = if reach.is_null() { String::new() } else { (*reach).class().name().to_string_lossy().into_owned() };
        serde_json::json!({
            "path": path.join(" > "),
            "on": on,
            "action": action.map(|a| a.name().to_string_lossy().into_owned()),
            "reaches": class,
        })
    }
}

#[cfg(target_os = "macos")]
unsafe fn find(path: &[String]) -> Option<*mut objc2::runtime::AnyObject> {
    use objc2::runtime::AnyObject;
    use objc2::{class, msg_send};
    let app: *mut AnyObject = msg_send![class!(NSApplication), sharedApplication];
    let mut menu: *mut AnyObject = msg_send![app, mainMenu];
    let mut item: *mut AnyObject = std::ptr::null_mut();
    for title in path {
        if menu.is_null() {
            return None;
        }
        let c = std::ffi::CString::new(title.as_str()).ok()?;
        let ns: *mut AnyObject = msg_send![class!(NSString), stringWithUTF8String: c.as_ptr()];
        item = msg_send![menu, itemWithTitle: ns];
        if item.is_null() {
            return None;
        }
        menu = msg_send![item, submenu];
    }
    Some(item)
}

/// Choose the menu bar item at `path` (titles from the bar down), as a click does.
#[cfg(target_os = "macos")]
fn choose(path: &[String]) {
    use objc2::runtime::AnyObject;
    use objc2::{class, msg_send};
    unsafe {
        let app: *mut AnyObject = msg_send![class!(NSApplication), sharedApplication];
        let mut menu: *mut AnyObject = msg_send![app, mainMenu];
        for (depth, title) in path.iter().enumerate() {
            if menu.is_null() {
                return;
            }
            let _: () = msg_send![menu, update];
            let Ok(c) = std::ffi::CString::new(title.as_str()) else { return };
            let ns: *mut AnyObject = msg_send![class!(NSString), stringWithUTF8String: c.as_ptr()];
            let i: isize = msg_send![menu, indexOfItemWithTitle: ns];
            if i < 0 {
                eprintln!("testhook: no menu item {title}");
                return;
            }
            if depth + 1 == path.len() {
                // from the run loop itself, as a click's action is (not from inside the
                // app's own event handling: Quit, for one, must not run there)
                let m = menu as usize;
                let block = block2::RcBlock::new(move || {
                    let _: () = msg_send![m as *mut AnyObject, performActionForItemAtIndex: i];
                });
                let rl: *mut AnyObject = msg_send![class!(NSRunLoop), mainRunLoop];
                let _: () = msg_send![rl, performBlock: &*block];
                return;
            }
            let it: *mut AnyObject = msg_send![menu, itemAtIndex: i];
            menu = msg_send![it, submenu];
        }
    }
}

#[cfg(not(target_os = "macos"))]
fn snapshot(_w: &tauri::WebviewWindow, _out: PathBuf) {}
#[cfg(not(target_os = "macos"))]
fn keep_drawing(_w: &tauri::WebviewWindow) {}
#[cfg(not(target_os = "macos"))]
fn place(_w: &tauri::WebviewWindow, _how: u8) {}
#[cfg(not(target_os = "macos"))]
fn whole_window(_w: &tauri::WebviewWindow, _out: PathBuf) {}
#[cfg(not(target_os = "macos"))]
fn menu_bar() -> serde_json::Value {
    serde_json::Value::Null
}
#[cfg(not(target_os = "macos"))]
fn choose(_path: &[String]) {}
#[cfg(not(target_os = "macos"))]
fn route(_path: &[String]) -> serde_json::Value {
    serde_json::Value::Null
}

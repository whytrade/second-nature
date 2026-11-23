//! The window's own look. The frame stays the system's (resize from every edge, the
//! shadow and rounded corners, snap layouts on the maximise button, double-click,
//! Alt+F4, the taskbar and its thumbnail are all the system's own); it only takes the
//! colour of the page under it, so the title bar reads as part of the app and not as a
//! strip of system grey with a title in it.
//!
//! * Windows 11: the caption takes the page's colour, its buttons light or dark to match,
//!   and no title text or icon is drawn in it (the title stays for the taskbar and
//!   Alt+Tab). Windows 10 has no caption colour: dark or light only. Each call is the
//!   system's own and one it refuses leaves the frame as it was: the worst case is the
//!   plain frame of before, never a window that can't be moved or closed.
//! * Mac: the title bar lies over the page, the window's three buttons on the page's own
//!   surface; a band along the top moves the window (`DRAG_BAND`), as a title bar does.
//!
//! The page says which colour is under the title bar (`window_tone` in lib.rs); the app
//! keeps the last one, so the next launch opens in it with no flash of another colour.

use tauri::window::Color;
use tauri::WebviewWindow;

/// The colour under the title bar. Only ever "#rrggbb" from a page; nothing else is taken.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Tone {
    pub bar: [u8; 3],
}

impl Tone {
    /// The app's own screens, light and dark (desktop/ui/style.css).
    pub const LIGHT: Tone = Tone { bar: [0xff, 0xff, 0xff] };
    pub const DARK: Tone = Tone { bar: [0x1c, 0x1c, 0x1e] };

    pub fn parse(s: &str) -> Option<Tone> {
        let h = s.trim().strip_prefix('#')?;
        if h.len() != 6 || !h.bytes().all(|b| b.is_ascii_hexdigit()) {
            return None;
        }
        let v = |i: usize| u8::from_str_radix(&h[i..i + 2], 16).ok();
        Some(Tone { bar: [v(0)?, v(2)?, v(4)?] })
    }

    pub fn hex(&self) -> String {
        let [r, g, b] = self.bar;
        format!("#{r:02x}{g:02x}{b:02x}")
    }

    /// Dark: what the system draws on it (the window buttons) must be light. Decided by
    /// the colour itself (where black and white text contrast equally), never by a claim.
    pub fn dark(&self) -> bool {
        let lin = |c: u8| {
            let c = c as f64 / 255.0;
            if c <= 0.04045 {
                c / 12.92
            } else {
                ((c + 0.055) / 1.055).powf(2.4)
            }
        };
        let [r, g, b] = self.bar;
        0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b) < 0.179
    }

    /// The title's ink, where a system draws it after all: quiet but readable.
    #[cfg_attr(not(windows), allow(dead_code))]
    pub fn ink(&self) -> [u8; 3] {
        if self.dark() {
            [0x95, 0x95, 0x9c]
        } else {
            [0x67, 0x67, 0x6f]
        }
    }

    /// For the app's own screens: `{"bar":"#rrggbb","dark":true}`.
    pub fn json(&self) -> String {
        format!("{{\"bar\":\"{}\",\"dark\":{}}}", self.hex(), self.dark())
    }

    pub fn color(&self) -> Color {
        let [r, g, b] = self.bar;
        Color(r, g, b, 255)
    }
}

/// Windows keeps colours as 0x00BBGGRR.
#[cfg_attr(not(windows), allow(dead_code))]
pub fn colorref(c: [u8; 3]) -> u32 {
    c[0] as u32 | (c[1] as u32) << 8 | (c[2] as u32) << 16
}

/// The Mac's band along the top of the main window, where the title bar was: a press on
/// the page's own surface there moves the window, a double-click zooms it (on release,
/// as the system's own title bar does); controls in it stay controls. In the app, not the
/// page, so the window can always be moved whatever page it shows.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
pub const DRAG_BAND: &str = r#"(function () {
  if (window.__appBand) return;
  window.__appBand = true;
  var BAND = 28;
  var CONTROL = 'a[href],button,input,textarea,select,summary,label,[role=button],[role=link],[role=tab],[role=menuitem],[role=menuitemradio],[role=option],[role=switch],[role=checkbox],[role=radio],[role=slider],[role=dialog],[role=menu],[role=listbox],dialog,[contenteditable]:not([contenteditable="false"]),[draggable="true"]';
  var at = null;
  function run(cmd) {
    var t = window.__TAURI_INTERNALS__;
    if (t && t.invoke) t.invoke('plugin:window|' + cmd).catch(function () {});
  }
  function inBand(e) {
    return e.button === 0 && e.clientY >= 0 && e.clientY < BAND && !(e.target instanceof Element && e.target.closest(CONTROL));
  }
  window.addEventListener('mousedown', function (e) {
    if (!inBand(e)) return;
    if (e.detail === 2) { at = [e.clientX, e.clientY]; return; }
    if (e.detail !== 1) return;
    e.preventDefault();
    run('start_dragging');
  }, true);
  window.addEventListener('mouseup', function (e) {
    var was = at;
    at = null;
    if (was && e.detail === 2 && inBand(e) && e.clientX === was[0] && e.clientY === was[1]) run('internal_toggle_maximize');
  }, true);
})();"#;

/// Once, when the window is made: the caption draws no title text and no icon (Windows;
/// the title stays for the taskbar and Alt+Tab), and the icons are the app's own at the
/// sizes this screen uses, not one picture scaled.
pub fn prepare(w: &WebviewWindow, plain_caption: bool) {
    #[cfg(windows)]
    if let Ok(hwnd) = w.hwnd() {
        if plain_caption {
            win::plain_caption(hwnd);
        }
        win::crisp_icons(hwnd);
    }
    #[cfg(not(windows))]
    let _ = (w, plain_caption);
}

/// The window takes `t`: its background (what shows before the page paints and while
/// it is resized) and, on Windows, the caption. `redraw`: the frame is drawn again now
/// (light and dark changed; Windows 10 would otherwise wait for the next activation).
pub fn paint(w: &WebviewWindow, t: Tone, redraw: bool) {
    let _ = w.set_background_color(Some(t.color()));
    #[cfg(windows)]
    if let Ok(hwnd) = w.hwnd() {
        win::paint(hwnd, t, redraw);
    }
    #[cfg(not(windows))]
    let _ = redraw;
}

#[cfg(windows)]
mod win {
    use std::ffi::c_void;

    use windows::core::PCWSTR;
    use windows::Win32::Foundation::{HINSTANCE, HWND, LPARAM, WPARAM};
    use windows::Win32::Graphics::Dwm::{DwmSetWindowAttribute, DWMWINDOWATTRIBUTE};
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::UI::Controls::{SetWindowThemeAttribute, WTA_NONCLIENT, WTA_OPTIONS};
    use windows::Win32::UI::HiDpi::{GetDpiForWindow, GetSystemMetricsForDpi};
    use windows::Win32::UI::WindowsAndMessaging::{
        LoadImageW, SendMessageW, SetWindowPos, ICON_BIG, ICON_SMALL, IMAGE_ICON, LR_DEFAULTCOLOR, SM_CXICON,
        SM_CXSMICON, SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER, WM_SETICON,
    };

    use super::{colorref, Tone};

    // The attributes by number: the older systems' headers lack some of the names.
    const DARK_MODE: DWMWINDOWATTRIBUTE = DWMWINDOWATTRIBUTE(20);
    const DARK_MODE_BEFORE_20H1: DWMWINDOWATTRIBUTE = DWMWINDOWATTRIBUTE(19);
    const CAPTION_COLOR: DWMWINDOWATTRIBUTE = DWMWINDOWATTRIBUTE(35); // Windows 11
    const TEXT_COLOR: DWMWINDOWATTRIBUTE = DWMWINDOWATTRIBUTE(36); // Windows 11
    const NO_CAPTION_TEXT: u32 = 0x1;
    const NO_CAPTION_ICON: u32 = 0x2;
    /// The icon the app's file carries (its resource number, as the bundler gives it).
    const ICON_IDS: [usize; 2] = [32512, 1];

    fn set(hwnd: HWND, what: DWMWINDOWATTRIBUTE, value: u32) -> bool {
        unsafe { DwmSetWindowAttribute(hwnd, what, &value as *const u32 as *const c_void, 4).is_ok() }
    }

    pub fn paint(hwnd: HWND, t: Tone, redraw: bool) {
        let dark = t.dark() as u32;
        if !set(hwnd, DARK_MODE, dark) {
            set(hwnd, DARK_MODE_BEFORE_20H1, dark);
        }
        set(hwnd, CAPTION_COLOR, colorref(t.bar));
        set(hwnd, TEXT_COLOR, colorref(t.ink()));
        if redraw {
            unsafe {
                let _ = SetWindowPos(
                    hwnd,
                    None,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
                );
            }
        }
    }

    pub fn plain_caption(hwnd: HWND) {
        let o = WTA_OPTIONS { dwFlags: NO_CAPTION_TEXT | NO_CAPTION_ICON, dwMask: NO_CAPTION_TEXT | NO_CAPTION_ICON };
        unsafe {
            let _ = SetWindowThemeAttribute(
                hwnd,
                WTA_NONCLIENT,
                &o as *const WTA_OPTIONS as *const c_void,
                std::mem::size_of::<WTA_OPTIONS>() as u32,
            );
        }
    }

    pub fn crisp_icons(hwnd: HWND) {
        unsafe {
            let Ok(module) = GetModuleHandleW(PCWSTR::null()) else { return };
            let dpi = GetDpiForWindow(hwnd);
            for (which, metric) in [(ICON_SMALL, SM_CXSMICON), (ICON_BIG, SM_CXICON)] {
                let size = GetSystemMetricsForDpi(metric, dpi);
                if size <= 0 {
                    continue;
                }
                for id in ICON_IDS {
                    let name = PCWSTR(id as *const u16);
                    if let Ok(icon) = LoadImageW(Some(HINSTANCE(module.0)), name, IMAGE_ICON, size, size, LR_DEFAULTCOLOR) {
                        SendMessageW(hwnd, WM_SETICON, Some(WPARAM(which as usize)), Some(LPARAM(icon.0 as isize)));
                        break;
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_plain_colour_is_taken() {
        assert_eq!(Tone::parse("#ececee"), Some(Tone { bar: [0xec, 0xec, 0xee] }));
        assert_eq!(Tone::parse(" #1C1C1E "), Some(Tone { bar: [0x1c, 0x1c, 0x1e] }));
        for bad in ["", "#", "ececee", "#ecec", "#ececeee", "#gggggg", "red", "rgb(1,2,3)", "#ececee;x", "#ec\u{e9}cee"] {
            assert_eq!(Tone::parse(bad), None, "{bad}");
        }
        assert_eq!(Tone::parse("#ECECEE").unwrap().hex(), "#ececee");
    }

    #[test]
    fn light_or_dark_by_the_colour_itself() {
        // the workspace's own surfaces (web/src/styles.css), light and dark
        for light in ["#ffffff", "#f4f4f5", "#ececee"] {
            assert!(!Tone::parse(light).unwrap().dark(), "{light}");
        }
        for dark in ["#1c1c1e", "#19191b", "#000000", "#242426"] {
            assert!(Tone::parse(dark).unwrap().dark(), "{dark}");
        }
        assert!(Tone::DARK.dark() && !Tone::LIGHT.dark());
        assert_eq!(Tone::DARK.json(), r##"{"bar":"#1c1c1e","dark":true}"##);
    }

    #[test]
    fn windows_reads_colours_backwards() {
        assert_eq!(colorref([0x12, 0x34, 0x56]), 0x0056_3412);
        assert_eq!(colorref([0xff, 0xff, 0xff]), 0x00ff_ffff);
    }
}

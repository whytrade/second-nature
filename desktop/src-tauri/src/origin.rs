//! Which addresses the app will open, and which pages may talk to its native side.
//!
//! The window shows one workspace: its origin (`scheme://host[:port]`). Only that
//! origin's pages reach the native commands (the capability is granted to it alone, and
//! every command checks the calling page again); the app's own screens are the only
//! other pages the window shows. Anything else opens in the system browser.

use std::net::IpAddr;

use url::Url;

/// A workspace address as the app keeps it: `scheme://host[:port]`, or None when it
/// is not one the app will open. Plain `http` only to this computer or the local
/// network (where the server runs on someone's own computer); `https` anywhere.
pub fn server_origin(raw: &str) -> Option<String> {
    let url = Url::parse(raw.trim()).ok()?;
    if !matches!(url.scheme(), "http" | "https") {
        return None;
    }
    if !url.username().is_empty() || url.password().is_some() {
        return None;
    }
    let host = url.host_str()?;
    if url.scheme() == "http" && !local_host(host) {
        return None;
    }
    Some(url.origin().ascii_serialization())
}

/// This computer or the local network: loopback, private and link-local addresses,
/// `localhost`, and `.local` names.
pub fn local_host(host: &str) -> bool {
    let bare = host.trim_start_matches('[').trim_end_matches(']');
    if let Ok(ip) = bare.parse::<IpAddr>() {
        return match ip {
            IpAddr::V4(v4) => v4.is_loopback() || v4.is_private() || v4.is_link_local(),
            IpAddr::V6(v6) => {
                let first = v6.segments()[0];
                v6.is_loopback()
                    || (first & 0xfe00) == 0xfc00 // unique local
                    || (first & 0xffc0) == 0xfe80 // link-local
                    || v6.to_ipv4_mapped().is_some_and(|v4| v4.is_loopback() || v4.is_private())
            }
        };
    }
    let name = bare.to_ascii_lowercase();
    name == "localhost" || name.ends_with(".localhost") || (name.ends_with(".local") && name.len() > 6)
}

/// Whether a page's address is on the workspace's origin. A `blob:` address counts
/// by the origin inside it.
pub fn same_origin(url: &Url, origin: &str) -> bool {
    !origin.is_empty() && url.origin().ascii_serialization() == origin
}

/// The app's own bundled screens (opening, can't reach).
pub fn is_app_page(url: &Url) -> bool {
    match url.scheme() {
        "tauri" => url.host_str() == Some("localhost"),
        "http" | "https" => url.host_str() == Some("tauri.localhost"),
        _ => false,
    }
}

/// What the person sees for a workspace's address: its host (and port).
pub fn host_of(origin: &str) -> String {
    Url::parse(origin)
        .ok()
        .and_then(|u| u.host_str().map(|h| match u.port() {
            Some(p) => format!("{h}:{p}"),
            None => h.to_string(),
        }))
        .unwrap_or_default()
}

/// Whether a link may be handed to the system browser: plain web addresses and mail
/// only (never a file, a script or another app's scheme).
pub fn external_ok(url: &Url) -> bool {
    matches!(url.scheme(), "http" | "https" | "mailto")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn u(s: &str) -> Url {
        Url::parse(s).unwrap()
    }

    #[test]
    fn a_workspace_address_is_kept_as_its_origin_only() {
        assert_eq!(server_origin("http://192.168.1.20:5173/app?x=1#tie=abc").as_deref(),
                   Some("http://192.168.1.20:5173"));
        assert_eq!(server_origin(" http://localhost:5173/ ").as_deref(), Some("http://localhost:5173"));
        assert_eq!(server_origin("http://Ada-Mac.local:5173").as_deref(), Some("http://ada-mac.local:5173"));
        assert_eq!(server_origin("http://[::1]:8000").as_deref(), Some("http://[::1]:8000"));
        assert_eq!(server_origin("https://work.example.org").as_deref(), Some("https://work.example.org"));
    }

    #[test]
    fn plain_http_only_on_this_computer_or_the_local_network() {
        for bad in [
            "http://203.0.113.9:5173", "http://example.org", "http://8.8.8.8", "http://100.64.1.2:5173",
            "file:///etc/passwd", "javascript:alert(1)", "ftp://192.168.1.2", "data:text/html,x",
            "http://user:pw@192.168.1.20:5173", "http://.local", "not a url", "",
        ] {
            assert_eq!(server_origin(bad), None, "{bad}");
        }
        for good in ["http://10.0.0.5", "http://172.16.4.4:5173", "http://169.254.1.1", "http://[fe80::1]:5173",
                     "http://[fd00::5]:5173", "http://127.0.0.1:8000", "http://studio.localhost"] {
            assert!(server_origin(good).is_some(), "{good}");
        }
    }

    #[test]
    fn only_the_workspaces_own_origin_is_the_same_origin() {
        let o = "http://192.168.1.20:5173";
        assert!(same_origin(&u("http://192.168.1.20:5173/settings/people"), o));
        assert!(same_origin(&u("blob:http://192.168.1.20:5173/5f0c-11"), o));
        assert!(!same_origin(&u("http://192.168.1.20:8000/"), o));
        assert!(!same_origin(&u("https://192.168.1.20:5173/"), o));
        assert!(!same_origin(&u("http://192.168.1.21:5173/"), o));
        assert!(!same_origin(&u("http://192.168.1.20.evil.example:5173/"), o));
        assert!(!same_origin(&u("about:blank"), o));
        assert!(!same_origin(&u("http://192.168.1.20:5173/"), ""));
    }

    #[test]
    fn the_apps_own_screens_and_what_goes_to_the_browser() {
        assert!(is_app_page(&u("tauri://localhost/index.html#away")));
        assert!(is_app_page(&u("http://tauri.localhost/index.html")));
        assert!(!is_app_page(&u("http://localhost:5173/")));
        assert!(!is_app_page(&u("http://tauri.localhost.evil.example/")));
        assert!(external_ok(&u("https://example.org/docs")));
        assert!(external_ok(&u("mailto:someone@example.org")));
        assert!(!external_ok(&u("file:///C:/Windows/System32/cmd.exe")));
        assert!(!external_ok(&u("ms-settings:privacy")));
        assert!(!external_ok(&u("smb://server/share")));
    }

    #[test]
    fn the_host_people_see() {
        assert_eq!(host_of("http://192.168.1.20:5173"), "192.168.1.20:5173");
        assert_eq!(host_of("https://work.example.org"), "work.example.org");
        assert_eq!(host_of("nonsense"), "");
    }
}

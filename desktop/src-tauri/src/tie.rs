//! The tie a download carries: in the downloaded file's name, between `[` and `]`, a
//! base32 blob = version (1) · 12 secret bytes · the workspace's address. The installer
//! itself is the same signed file for everyone; only its name differs.
//!
//! Where the name comes from (read once, at first launch):
//! * Windows: the installer writes its own file name into the app's data folder
//!   (`installer-name.txt`, windows/hooks.nsh);
//! * Linux: an AppImage runs in place, under the name it was downloaded with (`APPIMAGE`);
//! * a Mac disk image's name does not reach the app: the server ties by the address
//!   that downloaded it instead, and failing that the app asks like any device.
//!
//! The secret only ever goes to the address in the same blob, inside the page's `#`.

use crate::origin;

pub const VERSION: u8 = 1;
pub const SECRET_BYTES: usize = 12;
const ALPHABET: &[u8; 32] = b"abcdefghijklmnopqrstuvwxyz234567";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Tie {
    /// The secret as the server takes it (base32, lower case).
    pub secret: String,
    /// The workspace's origin, when the blob says (an address the app will open).
    pub server: Option<String>,
}

pub fn b32(data: &[u8]) -> String {
    let mut out = String::with_capacity(data.len() * 8 / 5 + 1);
    let (mut buf, mut bits) = (0u32, 0u32);
    for &b in data {
        buf = (buf << 8) | b as u32;
        bits += 8;
        while bits >= 5 {
            bits -= 5;
            out.push(ALPHABET[((buf >> bits) & 31) as usize] as char);
        }
    }
    if bits > 0 {
        out.push(ALPHABET[((buf << (5 - bits)) & 31) as usize] as char);
    }
    out
}

pub fn unb32(text: &str) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(text.len() * 5 / 8);
    let (mut buf, mut bits) = (0u32, 0u32);
    for c in text.bytes() {
        let v = ALPHABET.iter().position(|&a| a == c.to_ascii_lowercase())? as u32;
        buf = ((buf << 5) | v) & 0xffff;
        bits += 5;
        if bits >= 8 {
            bits -= 8;
            out.push((buf >> bits) as u8);
        }
    }
    Some(out)
}

/// The tie in a file name (or a path to the file: either kind of separator), or None.
/// The last `[...]` holding only base32 counts; anything that does not decode to a
/// whole tie, or names an address the app would not open, is no tie at all.
pub fn from_file_name(raw: &str) -> Option<Tie> {
    let name = raw.trim().rsplit(['/', '\\']).next()?;
    let mut rest = name;
    let mut found = None;
    while let Some(start) = rest.find('[') {
        let after = &rest[start + 1..];
        let Some(end) = after.find(']') else { break };
        let inner = &after[..end];
        if inner.len() >= 21 && inner.bytes().all(|c| ALPHABET.contains(&c.to_ascii_lowercase())) {
            found = Some(inner);
        }
        rest = &after[end + 1..];
    }
    let raw = unb32(found?)?;
    if raw.len() < 1 + SECRET_BYTES || raw[0] != VERSION {
        return None;
    }
    let address = std::str::from_utf8(&raw[1 + SECRET_BYTES..]).ok()?;
    let server = if address.is_empty() { None } else { Some(origin::server_origin(address)?) };
    Some(Tie { secret: b32(&raw[1..1 + SECRET_BYTES]), server })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn blob(secret: &[u8], address: &str) -> String {
        let mut raw = vec![VERSION];
        raw.extend_from_slice(secret);
        raw.extend_from_slice(address.as_bytes());
        b32(&raw)
    }

    const SECRET: [u8; 12] = [7, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 250];

    #[test]
    fn base32_round_trips_as_the_server_writes_it() {
        // base64.b32encode(b"hello").decode().rstrip("=").lower() == "nbswy3dp"
        assert_eq!(b32(b"hello"), "nbswy3dp");
        assert_eq!(unb32("NBSWY3DP").unwrap(), b"hello");
        for n in 0..40u8 {
            let data: Vec<u8> = (0..n).map(|i| i.wrapping_mul(37)).collect();
            assert_eq!(unb32(&b32(&data)).unwrap(), data);
        }
        assert!(unb32("not-base32!").is_none());
    }

    #[test]
    fn the_tie_in_a_windows_installers_name() {
        let b = blob(&SECRET, "http://192.168.1.20:5173");
        let want = Tie { secret: b32(&SECRET), server: Some("http://192.168.1.20:5173".into()) };
        for name in [
            format!("second-self_0.1.0_x64-setup [{b}].exe"),
            format!("second-self_0.1.0_x64-setup [{b}] (1).exe"), // a browser's second copy
            format!("C:\\Users\\Zoë Ångström\\Downloads\\second-self_0.1.0_x64-setup [{b}].exe"),
            format!("\\\\?\\C:\\Users\\mara\\{}\\second-self setup [{}].exe", "x".repeat(240), b.to_uppercase()),
            format!("/home/mara/Downloads/second-self_0.1.0_amd64 [{b}].AppImage"),
            format!("[draft] second-self [{b}].exe"),
        ] {
            assert_eq!(from_file_name(&name), Some(want.clone()), "{name}");
        }
    }

    #[test]
    fn no_address_in_it_means_look_for_the_server() {
        let b = blob(&SECRET, "");
        assert_eq!(from_file_name(&format!("x [{b}].exe")), Some(Tie { secret: b32(&SECRET), server: None }));
    }

    #[test]
    fn anything_else_is_no_tie() {
        for name in [
            "second-self_0.1.0_x64-setup.exe".to_string(),
            "second-self_0.1.0_x64-setup (1).exe".to_string(),
            format!("x [{}].exe", blob(&SECRET[..5], "")), // too short
            format!("x [{}].exe", b32(&[2, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])), // another version
            format!("x [{}].exe", blob(&SECRET, "http://203.0.113.9:5173")), // not the local network
            format!("x [{}].exe", blob(&SECRET, "file:///etc/passwd")),
            format!("x [{}].exe", blob(&SECRET, "javascript:alert(1)")),
            "x [!!!!!!!!!!!!!!!!!!!!!!!!!!].exe".to_string(),
            "x [abc.exe".to_string(),
            String::new(),
        ] {
            assert_eq!(from_file_name(&name), None, "{name}");
        }
        let mut bad = vec![VERSION];
        bad.extend_from_slice(&SECRET);
        bad.extend_from_slice(&[0xff, 0xfe]); // not text
        assert_eq!(from_file_name(&format!("x [{}].exe", b32(&bad))), None);
    }
}

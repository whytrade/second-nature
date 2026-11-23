//! This computer: its own name (the one the person sees in their system's settings)
//! and its kind.

pub fn kind() -> &'static str {
    if cfg!(target_os = "macos") {
        "mac"
    } else if cfg!(windows) {
        "windows"
    } else {
        "linux"
    }
}

/// The computer's name: macOS's computer name, Windows's device name, Linux's pretty
/// host name; else its host name; else what kind of computer it is.
pub fn name() -> String {
    let raw = whoami::fallible::devicename()
        .ok()
        .filter(|n| !n.trim().is_empty())
        .or_else(|| std::env::var("COMPUTERNAME").ok())
        .or_else(|| whoami::fallible::hostname().ok())
        .unwrap_or_default();
    let name = clean(&raw);
    if name.is_empty() {
        match kind() {
            "mac" => "Mac".into(),
            "windows" => "Windows PC".into(),
            _ => "Linux computer".into(),
        }
    } else {
        name
    }
}

/// One line, no control characters, at most 60 characters (the server cleans it again).
pub fn clean(raw: &str) -> String {
    let one: String = raw.chars().map(|c| if c.is_control() { ' ' } else { c }).collect();
    let joined = one.split_whitespace().collect::<Vec<_>>().join(" ");
    joined.chars().take(60).collect::<String>().trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_are_one_plain_line() {
        assert_eq!(clean("  Zoë’s\tPC\r\n"), "Zoë’s PC");
        assert_eq!(clean(&"x".repeat(100)).len(), 60);
        assert_eq!(clean("\u{0}\u{7}"), "");
        assert!(!name().is_empty());
    }
}

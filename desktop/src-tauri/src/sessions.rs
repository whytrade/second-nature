//! Agent sessions on this computer, found where the server's own reader looks
//! (backend/intake_ai/history.py `session_files`, the single source of truth; a test on
//! the server side checks these numbers against it): `*.jsonl` inside a `projects` or
//! `sessions` folder of a dot-folder of the home folder, up to four folders down, links
//! never followed below the dot-folder. Nothing here parses them: the app sends each
//! file's opening part, exactly as the browser sends a dropped folder's
//! (web/src/pages/intake/sessions.ts `sessionTexts`), to the same route.
//!
//! No path ever comes from a page: the home folder is this computer's own (in a debug
//! build a test may point it at a fixture folder with `SECOND_SELF_TEST_HOME`; a
//! release build has no such switch).

use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use sha2::{Digest, Sha256};

/// history.SESSION_DIRS
pub const SESSION_DIRS: [&str; 2] = ["projects", "sessions"];
/// history.SESSION_DEPTH
pub const SESSION_DEPTH: usize = 4;
/// history.MAX_FILES
pub const MAX_FILES: usize = 2000;
/// history.HEAD_BYTES
pub const HEAD_BYTES: usize = 256 * 1024;
/// What one send may hold, as the browser: under the server's 64 MB.
pub const MAX_BODY: usize = 60 * 1024 * 1024;

/// Where to look: this computer's home folder.
pub fn home(own: Option<PathBuf>) -> Option<PathBuf> {
    #[cfg(debug_assertions)]
    if let Some(dir) = std::env::var_os("SECOND_SELF_TEST_HOME") {
        return Some(PathBuf::from(dir));
    }
    own
}

fn is_link(p: &Path) -> bool {
    fs::symlink_metadata(p).map(|m| m.file_type().is_symlink()).unwrap_or(true)
}

/// The candidate files, in the server reader's order. Names only: no file is opened.
pub fn session_files(home: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    let Ok(entries) = fs::read_dir(home) else { return out };
    let mut dots: Vec<PathBuf> = entries
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.file_name().and_then(|n| n.to_str()).is_some_and(|n| n.starts_with('.')))
        .filter(|p| p.is_dir())
        .collect();
    dots.sort();
    for dot in dots {
        for sub in SESSION_DIRS {
            let base = dot.join(sub);
            if !base.is_dir() || is_link(&base) {
                continue;
            }
            let mut stack = vec![(base, 0usize)];
            while let Some((folder, depth)) = stack.pop() {
                if out.len() >= MAX_FILES {
                    break;
                }
                let Ok(list) = fs::read_dir(&folder) else { continue };
                let mut names: Vec<PathBuf> = list.flatten().map(|e| e.path()).collect();
                names.sort();
                for e in names {
                    if is_link(&e) {
                        continue;
                    }
                    if e.is_dir() {
                        if depth < SESSION_DEPTH {
                            stack.push((e, depth + 1));
                        }
                    } else if e.extension().is_some_and(|x| x == "jsonl") && e.is_file() {
                        out.push(e);
                    }
                }
            }
        }
    }
    out.truncate(MAX_FILES);
    out
}

fn modified_ms(p: &Path) -> u128 {
    fs::metadata(p)
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_millis())
        .unwrap_or(0)
}

/// How many there are, and a fingerprint of them (names, sizes, times; nothing opened)
/// that changes when one is added or written to.
pub fn look(home: &Path) -> (usize, String) {
    let files = session_files(home);
    let mut h = Sha256::new();
    for f in &files {
        let rel = f.strip_prefix(home).unwrap_or(f).to_string_lossy().replace('\\', "/");
        let size = fs::metadata(f).map(|m| m.len()).unwrap_or(0);
        h.update(format!("{rel}\0{size}\0{}\n", modified_ms(f)).as_bytes());
    }
    let digest = h.finalize();
    (files.len(), digest.iter().map(|b| format!("{b:02x}")).collect())
}

/// What is sent: `{"files": [...]}`, each file's opening part as text, newest first,
/// as many as fit in `MAX_BODY` (a file that does not fit is passed over for smaller
/// ones, as the browser does). Empty or unreadable files are left out.
pub fn body(home: &Path) -> Vec<u8> {
    let mut files: Vec<(u128, PathBuf)> =
        session_files(home).into_iter().map(|p| (modified_ms(&p), p)).collect();
    files.sort_by(|a, b| b.0.cmp(&a.0));
    let mut texts: Vec<String> = Vec::new();
    let mut total = 0usize;
    for (_, path) in files {
        if texts.len() >= MAX_FILES {
            break;
        }
        let Ok(file) = fs::File::open(&path) else { continue };
        let mut head = Vec::with_capacity(HEAD_BYTES.min(64 * 1024));
        if file.take(HEAD_BYTES as u64).read_to_end(&mut head).is_err() || head.is_empty() {
            continue;
        }
        let text = String::from_utf8_lossy(&head).into_owned();
        let size = serde_json::to_string(&text).map(|s| s.len()).unwrap_or(usize::MAX) + 1;
        if total + size > MAX_BODY {
            continue;
        }
        total += size;
        texts.push(text);
    }
    serde_json::to_vec(&serde_json::json!({ "files": texts })).unwrap_or_else(|_| b"{\"files\":[]}".to_vec())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> PathBuf {
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../tests/fixtures/history/remote")
    }

    fn rel(home: &Path, files: &[PathBuf]) -> Vec<String> {
        files.iter().map(|f| f.strip_prefix(home).unwrap().to_string_lossy().replace('\\', "/")).collect()
    }

    #[test]
    fn finds_what_the_servers_reader_finds_in_the_shared_fixture() {
        // the same folder tests/integration/test_history_import.py reads through history.session_files
        let home = fixture();
        let found = rel(&home, &session_files(&home));
        assert_eq!(found, [
            ".agent-a/projects/C--Users-Mara-shop/one.jsonl",
            ".agent-a/projects/C--Users-Mara-shop/two.jsonl",
            ".agent-b/sessions/2026/11/log.jsonl",
            ".agent-b/sessions/2026/11/three.jsonl",
        ]);
        // Documents/price-list.txt is never looked at
        let sent: serde_json::Value = serde_json::from_slice(&body(&home)).unwrap();
        assert_eq!(sent["files"].as_array().unwrap().len(), 4);
    }

    fn write(p: &Path, text: &str) {
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(p, text).unwrap();
    }

    #[test]
    fn only_the_known_places_and_never_through_a_link() {
        let t = tempfile::tempdir().unwrap();
        let home = t.path();
        let outside = tempfile::tempdir().unwrap();
        write(&outside.path().join("secret.jsonl"), "{\"role\":\"user\",\"content\":\"private\"}");
        write(&home.join(".agent/projects/p/a.jsonl"), "{}");
        write(&home.join(".agent/sessions/1/2/3/4/deep.jsonl"), "{}"); // four down: found
        write(&home.join(".agent/sessions/1/2/3/4/5/too-deep.jsonl"), "{}"); // five: not
        write(&home.join(".agent/projects/p/notes.txt"), "x"); // not a session file
        write(&home.join(".agent/projects/p/b.JSONL"), "{}"); // the reader's own rule: .jsonl
        write(&home.join(".agent/other/c.jsonl"), "{}"); // not projects or sessions
        write(&home.join("visible/projects/d.jsonl"), "{}"); // not a dot-folder
        write(&home.join("e.jsonl"), "{}"); // the home folder itself
        #[cfg(unix)]
        {
            use std::os::unix::fs::symlink;
            symlink(outside.path().join("secret.jsonl"), home.join(".agent/projects/p/link.jsonl")).unwrap();
            symlink(outside.path(), home.join(".agent/projects/linked-folder")).unwrap();
            fs::create_dir_all(home.join(".other")).unwrap();
            symlink(outside.path(), home.join(".other/sessions")).unwrap(); // a linked base
        }
        let found = rel(home, &session_files(home));
        assert_eq!(found, [".agent/projects/p/a.jsonl", ".agent/sessions/1/2/3/4/deep.jsonl"]);
        let sent = String::from_utf8(body(home)).unwrap();
        assert!(!sent.contains("private"));
    }

    #[test]
    fn sends_each_files_opening_part_newest_first() {
        let t = tempfile::tempdir().unwrap();
        let home = t.path();
        let old = home.join(".agent/projects/p/old.jsonl");
        write(&old, "{\"role\":\"user\",\"content\":\"old\"}");
        let filetime = std::time::SystemTime::now() - std::time::Duration::from_secs(3600);
        fs::File::options().write(true).open(&old).unwrap().set_modified(filetime).unwrap();
        let big = format!("{{\"role\":\"user\",\"content\":\"new\"}}\n{}", "x".repeat(HEAD_BYTES * 2));
        write(&home.join(".agent/projects/p/new.jsonl"), &big);
        write(&home.join(".agent/projects/p/empty.jsonl"), "");
        let sent: serde_json::Value = serde_json::from_slice(&body(home)).unwrap();
        let files = sent["files"].as_array().unwrap();
        assert_eq!(files.len(), 2);
        assert!(files[0].as_str().unwrap().contains("\"new\""));
        assert_eq!(files[0].as_str().unwrap().len(), HEAD_BYTES);
        assert!(files[1].as_str().unwrap().contains("\"old\""));
    }

    #[test]
    fn the_fingerprint_moves_when_a_session_does() {
        let t = tempfile::tempdir().unwrap();
        let home = t.path();
        assert_eq!(look(home).0, 0);
        write(&home.join(".agent/sessions/a.jsonl"), "{}");
        let (n, one) = look(home);
        assert_eq!(n, 1);
        assert_eq!(look(home).1, one);
        write(&home.join(".agent/sessions/b.jsonl"), "{}");
        assert_ne!(look(home).1, one);
    }

    #[test]
    fn a_home_that_is_missing_or_odd_finds_nothing() {
        assert!(session_files(Path::new("/no/such/home/anywhere")).is_empty());
        let t = tempfile::tempdir().unwrap();
        // a non-ASCII user folder with spaces, as on many Windows PCs
        let home = t.path().join("Zoë Ångström");
        write(&home.join(".agent/projects/C--Users-Zoë/one.jsonl"), "{}");
        assert_eq!(session_files(&home).len(), 1);
    }
}

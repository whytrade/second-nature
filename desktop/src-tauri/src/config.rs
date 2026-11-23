//! What the app remembers, in its own data folder (never anywhere a page can name):
//! the workspace it opens, which workspaces the person let agent sessions go to (an
//! older build's "keep in step" switch counted as that yes), what went last, and the
//! window's colour. One small JSON file, written whole and swapped in.

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

pub const FILE: &str = "settings.json";

#[derive(Debug, Default, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct Config {
    /// The workspace's origin.
    #[serde(default)]
    pub server: Option<String>,
    /// Origins the person let this computer's agent sessions go to (asked natively, once).
    #[serde(default)]
    pub consented: Vec<String>,
    /// Per origin: the fingerprint of the sessions that went there last.
    #[serde(default)]
    pub sent: BTreeMap<String, String>,
    /// The colour under the title bar when the window last showed the workspace
    /// ("#rrggbb"): the next launch opens in it.
    #[serde(default)]
    pub tone: Option<String>,
}

impl Config {
    /// What is kept in `dir`; a missing or damaged file is a fresh start, never a crash.
    pub fn load(dir: &Path) -> Config {
        fs::read(dir.join(FILE))
            .ok()
            .and_then(|b| serde_json::from_slice(&b).ok())
            .unwrap_or_default()
    }

    /// Keep it: the folder is made if it is missing; the file is replaced whole.
    pub fn save(&self, dir: &Path) -> std::io::Result<()> {
        fs::create_dir_all(dir)?;
        let tmp: PathBuf = dir.join(format!("{FILE}.tmp"));
        fs::write(&tmp, serde_json::to_vec_pretty(self).map_err(std::io::Error::other)?)?;
        fs::rename(&tmp, dir.join(FILE))
    }

    pub fn has(list: &[String], origin: &str) -> bool {
        list.iter().any(|o| o == origin)
    }

    pub fn set(list: &mut Vec<String>, origin: &str, on: bool) {
        list.retain(|o| o != origin);
        if on {
            list.push(origin.to_string());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_missing_folder_or_a_damaged_file_is_a_fresh_start() {
        let t = tempfile::tempdir().unwrap();
        let dir = t.path().join("not yet").join("made");
        assert_eq!(Config::load(&dir), Config::default());
        let mut c = Config { server: Some("http://192.168.1.20:5173".into()), ..Default::default() };
        Config::set(&mut c.consented, "http://192.168.1.20:5173", true);
        c.save(&dir).unwrap();
        assert_eq!(Config::load(&dir), c);
        fs::write(dir.join(FILE), b"{ not json").unwrap();
        assert_eq!(Config::load(&dir), Config::default());
    }

    #[test]
    fn switches_are_per_origin() {
        let mut list = vec![];
        Config::set(&mut list, "http://a.local", true);
        Config::set(&mut list, "http://a.local", true);
        Config::set(&mut list, "http://b.local", true);
        Config::set(&mut list, "http://a.local", false);
        assert_eq!(list, ["http://b.local"]);
        assert!(Config::has(&list, "http://b.local") && !Config::has(&list, "http://a.local"));
    }
}

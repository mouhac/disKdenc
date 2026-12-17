//! Parcours rapide d'un dossier : taille, date, exclusions et dossiers illisibles.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::Path;

use glob_match::glob_match;
use serde::{Deserialize, Serialize};

use crate::error::{DiskdencError, Result};
use crate::fsutil::{join_rel, long_path, mtime_ns_of};
use crate::models::{path_key, FileEntry};

pub const DEFAULT_IGNORES: &[&str] = &[
    "Thumbs.db",
    "desktop.ini",
    ".DS_Store",
    "~$*",
    "*.tmp",
    "$RECYCLE.BIN",
    "System Volume Information",
    ".Trash-*",
    ".diskdenc",
    "*.diskdenc-tmp",
    "node_modules",
    "__pycache__",
    ".venv",
];

pub const INTERNAL_IGNORES: &[&str] = &[".diskdenc", "*.diskdenc-tmp"];

#[cfg(windows)]
const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;

#[derive(Debug, Clone)]
pub struct IgnoreRules {
    name_patterns: Vec<String>,
    path_patterns: Vec<String>,
}

impl IgnoreRules {
    pub fn new<S: AsRef<str>>(patterns: &[S]) -> Self {
        let mut seen = HashSet::new();
        let mut name_patterns = Vec::new();
        let mut path_patterns = Vec::new();
        for raw in INTERNAL_IGNORES
            .iter()
            .copied()
            .chain(patterns.iter().map(|s| s.as_ref()))
        {
            let p = raw.replace('\\', "/").trim().to_lowercase();
            if p.is_empty() || !seen.insert(p.clone()) {
                continue;
            }
            if p.contains('/') {
                path_patterns.push(p.trim_matches('/').to_string());
            } else {
                name_patterns.push(p);
            }
        }
        Self {
            name_patterns,
            path_patterns,
        }
    }

    pub fn matches(&self, name: &str, rel: Option<&str>) -> bool {
        let folded = name.to_lowercase();
        if self.name_patterns.iter().any(|p| glob_match(p, &folded)) {
            return true;
        }
        if let Some(r) = rel {
            if !self.path_patterns.is_empty() {
                let rel_folded = r.to_lowercase();
                return self.path_patterns.iter().any(|p| glob_match(p, &rel_folded));
            }
        }
        false
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct ScanResult {
    pub files: HashMap<String, FileEntry>,
    pub unreadable: Vec<String>,
}

pub fn scan<S: AsRef<str>, E: AsRef<str>>(
    root: &Path,
    ignore: &[S],
    exclude: &[E],
    mut progress: Option<&mut dyn FnMut(usize)>,
    should_stop: Option<&dyn Fn() -> bool>,
) -> Result<ScanResult> {
    let rules = IgnoreRules::new(ignore);
    let excluded: HashSet<String> = exclude
        .iter()
        .map(|e| e.as_ref().replace('\\', "/").trim_matches('/').to_string())
        .filter(|e| !e.is_empty())
        .map(|e| path_key(&e))
        .collect();

    let base = long_path(root);
    if !base.is_dir() {
        return Err(DiskdencError::Io(std::io::Error::new(
            std::io::ErrorKind::NotFound,
            format!("Dossier introuvable : {}", root.display()),
        )));
    }

    let mut result = ScanResult::default();
    let mut stack = vec![String::new()];
    let mut checked = 0usize;

    while let Some(rel_dir) = stack.pop() {
        if let Some(stop) = should_stop {
            if stop() {
                return Err(DiskdencError::Interrupted);
            }
        }
        let abs_dir = if rel_dir.is_empty() {
            base.clone()
        } else {
            join_rel(root, &rel_dir)
        };
        let entries = match fs::read_dir(&abs_dir) {
            Ok(rd) => rd,
            Err(_) => {
                if rel_dir.is_empty() {
                    return Err(DiskdencError::Io(std::io::Error::new(
                        std::io::ErrorKind::PermissionDenied,
                        format!("Impossible de lire le dossier : {}", root.display()),
                    )));
                }
                result.unreadable.push(rel_dir);
                continue;
            }
        };

        for entry_res in entries {
            checked += 1;
            if checked % 256 == 0 {
                if let Some(stop) = should_stop {
                    if stop() {
                        return Err(DiskdencError::Interrupted);
                    }
                }
            }
            let Ok(entry) = entry_res else {
                continue;
            };
            let name = entry.file_name().to_string_lossy().into_owned();
            let rel = if rel_dir.is_empty() {
                name.clone()
            } else {
                format!("{rel_dir}/{name}")
            };
            if rules.matches(&name, Some(&rel)) {
                continue;
            }
            let key = path_key(&rel);
            if excluded.contains(&key) {
                continue;
            }
            let meta = match fs::symlink_metadata(entry.path()) {
                Ok(m) => m,
                Err(_) => {
                    result.unreadable.push(rel);
                    continue;
                }
            };
            if meta.file_type().is_symlink() {
                continue;
            }
            if meta.is_dir() {
                #[cfg(windows)]
                {
                    use std::os::windows::fs::MetadataExt;
                    if meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
                        continue;
                    }
                }
                stack.push(rel);
            } else if meta.is_file() {
                let entry_val = FileEntry::new(rel, meta.len(), mtime_ns_of(&meta));
                result.files.insert(key, entry_val);
                if result.files.len() % 2000 == 0 {
                    if let Some(cb) = progress.as_deref_mut() {
                        cb(result.files.len());
                    }
                }
            }
        }
    }

    Ok(result)
}

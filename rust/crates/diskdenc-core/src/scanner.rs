//! Parcours rapide d'un dossier : taille, date, exclusions et dossiers illisibles.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::Path;

use glob_match::glob_match;
use rayon::prelude::*;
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
    "build",
    "target",
    "dist",
    ".gradle",
    ".dart_tool",
    ".next",
    ".nuxt",
    ".svelte-kit",
    ".cache",
    ".turbo",
    ".parcel-cache",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".expo",
    ".angular",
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

struct DirBatch {
    files: Vec<(String, FileEntry)>,
    subdirs: Vec<String>,
    unreadable: Vec<String>,
    root_perm_err: bool,
}

fn scan_one_dir(
    root: &Path,
    base: &Path,
    rel_dir: &str,
    rules: &IgnoreRules,
    excluded: &HashSet<String>,
) -> DirBatch {
    let mut batch = DirBatch {
        files: Vec::new(),
        subdirs: Vec::new(),
        unreadable: Vec::new(),
        root_perm_err: false,
    };
    let abs_dir = if rel_dir.is_empty() {
        base.to_path_buf()
    } else {
        join_rel(root, rel_dir)
    };
    let entries = match fs::read_dir(&abs_dir) {
        Ok(rd) => rd,
        Err(_) => {
            if rel_dir.is_empty() {
                batch.root_perm_err = true;
            } else {
                batch.unreadable.push(rel_dir.to_string());
            }
            return batch;
        }
    };

    for entry_res in entries {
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
                batch.unreadable.push(rel);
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
            batch.subdirs.push(rel);
        } else if meta.is_file() {
            batch
                .files
                .push((key, FileEntry::new(rel, meta.len(), mtime_ns_of(&meta))));
        }
    }
    batch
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
    let mut frontier = vec![String::new()];
    let mut last_reported = 0usize;

    while !frontier.is_empty() {
        if let Some(stop) = should_stop {
            if stop() {
                return Err(DiskdencError::Interrupted);
            }
        }
        let batches: Vec<DirBatch> = if frontier.len() > 1 {
            frontier
                .par_iter()
                .map(|rel_dir| scan_one_dir(root, &base, rel_dir, &rules, &excluded))
                .collect()
        } else {
            vec![scan_one_dir(root, &base, &frontier[0], &rules, &excluded)]
        };

        let mut next_frontier = Vec::new();
        for batch in batches {
            if batch.root_perm_err {
                return Err(DiskdencError::Io(std::io::Error::new(
                    std::io::ErrorKind::PermissionDenied,
                    format!("Impossible de lire le dossier : {}", root.display()),
                )));
            }
            result.unreadable.extend(batch.unreadable);
            next_frontier.extend(batch.subdirs);
            for (k, entry) in batch.files {
                result.files.insert(k, entry);
            }
        }
        if result.files.len() / 2000 > last_reported / 2000 {
            last_reported = result.files.len();
            if let Some(cb) = progress.as_deref_mut() {
                cb(last_reported);
            }
        }
        frontier = next_frontier;
    }

    Ok(result)
}

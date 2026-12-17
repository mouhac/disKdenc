//! Recherche de dossiers jumeaux entre un appareil et le PC (normalisation Unicode, alias, score multi-ensemble).

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use unicode_normalization::UnicodeNormalization;

use crate::fsutil::long_path;
use crate::scanner::IgnoreRules;

pub const SAMPLE_LIMIT: usize = 3000;
pub const SEARCH_DEPTH: usize = 3;

const SKIP_DIRS: &[&str] = &["appdata", "application data", "node_modules", ".git", "$recycle.bin"];

#[cfg(windows)]
const FILE_ATTRIBUTE_HIDDEN: u32 = 0x2;
#[cfg(windows)]
const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;

fn alias_for(name: &str) -> &str {
    match name {
        "bureau" => "desktop",
        "images" => "pictures",
        "telechargements" => "downloads",
        "musique" => "music",
        "videos" => "videos",
        "mes documents" => "documents",
        other => other,
    }
}

/// Normalise un nom : « Sen-Makka_Travels » et « sen makka travels » donnent la même chose.
pub fn normalize(name: &str) -> String {
    let mut out = String::with_capacity(name.len());
    let mut prev_space = true;
    for ch in name.to_lowercase().nfkd() {
        // Ignore les marques diacritiques combinantes Unicode (U+0300..=U+036F et catégorie Mn)
        if ('\u{0300}'..='\u{036F}').contains(&ch)
            || ('\u{1AB0}'..='\u{1AFF}').contains(&ch)
            || ('\u{1DC0}'..='\u{1DFF}').contains(&ch)
            || ('\u{20D0}'..='\u{20FF}').contains(&ch)
            || ('\u{FE20}'..='\u{FE2F}').contains(&ch)
        {
            continue;
        }
        if ch.is_whitespace() || matches!(ch, '_' | '-' | '.') {
            if !prev_space {
                out.push(' ');
                prev_space = true;
            }
        } else {
            out.push(ch);
            prev_space = false;
        }
    }
    out.trim().to_string()
}

pub fn default_pc_roots() -> Vec<PathBuf> {
    let home = std::env::var("USERPROFILE")
        .or_else(|_| std::env::var("HOME"))
        .map(PathBuf::from)
        .unwrap_or_else(|_| PathBuf::from("."));
    let names = [
        "Desktop", "Documents", "Pictures", "Downloads", "Music", "Videos",
        "Bureau", "Images", "Téléchargements", "Musique", "Vidéos",
    ];
    let mut candidates: Vec<PathBuf> = names.iter().map(|n| home.join(n)).collect();

    // Sous Linux/Ubuntu, lit ~/.config/user-dirs.dirs si présent
    let user_dirs = home.join(".config").join("user-dirs.dirs");
    if let Ok(raw) = fs::read_to_string(&user_dirs) {
        let home_str = home.to_string_lossy();
        for line in raw.lines() {
            let trimmed = line.trim();
            if trimmed.starts_with("XDG_") {
                if let Some((_, val)) = trimmed.split_once('=') {
                    let clean = val.trim().trim_matches('"').replace("$HOME", &home_str);
                    if !clean.is_empty() {
                        candidates.push(PathBuf::from(clean));
                    }
                }
            }
        }
    }

    if let Ok(rd) = fs::read_dir(&home) {
        let mut onedrives: Vec<PathBuf> = rd
            .flatten()
            .filter(|e| e.file_name().to_string_lossy().starts_with("OneDrive"))
            .map(|e| e.path())
            .collect();
        onedrives.sort();
        for od in onedrives {
            for n in &names {
                candidates.push(od.join(n));
            }
            candidates.push(od);
        }
    }
    candidates.push(home);

    let mut seen = HashSet::new();
    let mut result = Vec::new();
    for root in candidates {
        let key = root.to_string_lossy().to_lowercase();
        if root.is_dir() && seen.insert(key) {
            result.push(root);
        }
    }
    result
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Suggestion {
    pub device_folder: String,
    pub pc_path: Option<String>,
    pub score: f64,
    pub common: usize,
    pub device_files: usize,
    pub reason: String,
}

fn is_hidden_or_link(path: &Path) -> bool {
    let Ok(meta) = fs::symlink_metadata(path) else {
        return true;
    };
    if meta.file_type().is_symlink() {
        return true;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        let attrs = meta.file_attributes();
        if (attrs & FILE_ATTRIBUTE_REPARSE_POINT != 0) || (attrs & FILE_ATTRIBUTE_HIDDEN != 0) {
            return true;
        }
    }
    false
}

pub fn index_pc_folders(
    roots: &[PathBuf],
    depth: usize,
    should_stop: Option<&dyn Fn() -> bool>,
) -> HashMap<String, Vec<PathBuf>> {
    let mut index: HashMap<String, Vec<PathBuf>> = HashMap::new();
    let mut seen = HashSet::new();

    for root in roots {
        let mut stack = vec![(root.clone(), 0usize)];
        while let Some((folder, level)) = stack.pop() {
            if let Some(stop) = should_stop {
                if stop() {
                    return index;
                }
            }
            let Ok(rd) = fs::read_dir(long_path(&folder)) else {
                continue;
            };
            for entry in rd.flatten() {
                let name = entry.file_name().to_string_lossy().into_owned();
                if name.starts_with('.') || name.starts_with('$') {
                    continue;
                }
                if SKIP_DIRS.contains(&name.to_lowercase().as_str()) {
                    continue;
                }
                let child = folder.join(&name);
                if is_hidden_or_link(&child) {
                    continue;
                }
                let Ok(ft) = entry.file_type() else {
                    continue;
                };
                if !ft.is_dir() {
                    continue;
                }
                let key = child.to_string_lossy().to_lowercase();
                if !seen.insert(key) {
                    continue;
                }
                index.entry(normalize(&name)).or_default().push(child.clone());
                if level + 1 < depth {
                    stack.push((child, level + 1));
                }
            }
        }
    }
    index
}

pub fn sample(
    root: &Path,
    rules: &IgnoreRules,
    limit: usize,
    should_stop: Option<&dyn Fn() -> bool>,
) -> HashMap<String, u64> {
    let mut found = HashMap::new();
    let base = long_path(root);
    let mut stack = vec![String::new()];

    while let Some(rel_dir) = stack.pop() {
        if let Some(stop) = should_stop {
            if stop() {
                return found;
            }
        }
        let abs = if rel_dir.is_empty() {
            base.clone()
        } else {
            let mut p = base.clone();
            for seg in rel_dir.split('/') {
                p.push(seg);
            }
            p
        };
        let Ok(rd) = fs::read_dir(&abs) else {
            continue;
        };
        for entry in rd.flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            let rel = if rel_dir.is_empty() {
                name.clone()
            } else {
                format!("{rel_dir}/{name}")
            };
            if rules.matches(&name, Some(&rel)) {
                continue;
            }
            let Ok(meta) = fs::symlink_metadata(entry.path()) else {
                continue;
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
                found.insert(rel.to_lowercase(), meta.len());
                if found.len() >= limit {
                    return found;
                }
            }
        }
    }
    found
}

fn score_pair(
    device_dir: &Path,
    pc_dir: &Path,
    rules: &IgnoreRules,
    should_stop: Option<&dyn Fn() -> bool>,
) -> (f64, usize, usize) {
    let dev = sample(device_dir, rules, SAMPLE_LIMIT, should_stop);
    if let Some(stop) = should_stop {
        if stop() {
            return (0.0, 0, dev.len());
        }
    }
    let pc = sample(pc_dir, rules, SAMPLE_LIMIT, should_stop);
    let exact = dev
        .iter()
        .filter(|(p, &sz)| pc.get(*p) == Some(&sz))
        .count();

    let mut dev_counts: HashMap<(&str, u64), usize> = HashMap::new();
    for (p, &sz) in &dev {
        let base = p.rsplit('/').next().unwrap_or(p);
        *dev_counts.entry((base, sz)).or_insert(0) += 1;
    }
    let mut pc_counts: HashMap<(&str, u64), usize> = HashMap::new();
    for (p, &sz) in &pc {
        let base = p.rsplit('/').next().unwrap_or(p);
        *pc_counts.entry((base, sz)).or_insert(0) += 1;
    }
    let loose: usize = dev_counts
        .iter()
        .map(|(k, &v)| v.min(*pc_counts.get(k).unwrap_or(&0)))
        .sum();

    let common = exact.max(loose);
    let score = if dev.is_empty() {
        0.0
    } else {
        common as f64 / dev.len() as f64
    };
    (score, common, dev.len())
}

pub fn find_matches<S: AsRef<str>>(
    device_root: &Path,
    folders: &[String],
    pc_roots: Option<Vec<PathBuf>>,
    ignore: &[S],
    should_stop: Option<&dyn Fn() -> bool>,
) -> Vec<Suggestion> {
    let rules = IgnoreRules::new(ignore);
    let roots = pc_roots.unwrap_or_else(default_pc_roots);
    let index = index_pc_folders(&roots, SEARCH_DEPTH, should_stop);

    let mut specials: HashMap<String, Vec<PathBuf>> = HashMap::new();
    for r in &roots {
        if let Some(n) = r.file_name() {
            specials
                .entry(normalize(&n.to_string_lossy()))
                .or_default()
                .push(r.clone());
        }
    }

    let mut results = Vec::new();
    for folder in folders {
        if let Some(stop) = should_stop {
            if stop() {
                break;
            }
        }
        let folder_name = Path::new(folder)
            .file_name()
            .map(|s| s.to_string_lossy().into_owned())
            .unwrap_or_else(|| folder.clone());
        let norm = normalize(&folder_name);
        let mut seen = HashSet::new();
        let mut candidates: Vec<(PathBuf, String)> = Vec::new();

        if let Some(paths) = index.get(&norm) {
            for p in paths {
                let key = p.to_string_lossy().to_lowercase();
                if seen.insert(key) {
                    candidates.push((p.clone(), "même nom".to_string()));
                }
            }
        }
        let alias = alias_for(&norm);
        if let Some(sp_list) = specials.get(alias) {
            for sp in sp_list {
                let key = sp.to_string_lossy().to_lowercase();
                if seen.insert(key) {
                    let sp_name = sp
                        .file_name()
                        .map(|s| s.to_string_lossy().into_owned())
                        .unwrap_or_default();
                    candidates.push((sp.clone(), format!("« {folder_name} » = {sp_name}")));
                }
            }
        }

        let mut best = Suggestion {
            device_folder: folder.clone(),
            pc_path: None,
            score: 0.0,
            common: 0,
            device_files: 0,
            reason: String::new(),
        };
        for (path, reason) in candidates.into_iter().take(6) {
            if let Some(stop) = should_stop {
                if stop() {
                    break;
                }
            }
            let (score, common, count) =
                score_pair(&device_root.join(folder), &path, &rules, should_stop);
            if best.pc_path.is_none() || (score, common) > (best.score, best.common) {
                best = Suggestion {
                    device_folder: folder.clone(),
                    pc_path: Some(path.to_string_lossy().into_owned()),
                    score,
                    common,
                    device_files: count,
                    reason,
                };
            }
        }
        results.push(best);
    }
    results
}

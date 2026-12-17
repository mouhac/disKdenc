//! Orchestration préparation (prepare) et application (apply) d'une paire de dossiers.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};

use rayon::prelude::*;
use serde::{Deserialize, Serialize};

use crate::config::Pair;
use crate::error::{DiskdencError, Result};
use crate::executor::{execute, ExecutionReport};
use crate::fsutil::{file_hash, join_rel, long_path, now_iso, purge_trash};
use crate::models::{path_key, BaseRecord, DecisionKind, FileEntry, Plan, Reason, Side};
use crate::planner::build_plan;
use crate::scanner::{scan, ScanResult};
use crate::state::StateStore;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PairSync {
    pub pair: Pair,
    pub pc_root: PathBuf,
    pub dev_root: PathBuf,
    pub plan: Plan,
    pub ignore: Vec<String>,
    pub unreadable: Vec<String>,
    pub blocked: Vec<String>,
}

fn under(key: &str, prefixes: &[String]) -> bool {
    prefixes
        .iter()
        .any(|p| key == p || key.starts_with(&format!("{p}/")))
}

fn without<V: Clone>(entries: &HashMap<String, V>, blocked: &[String]) -> HashMap<String, V> {
    if blocked.is_empty() {
        return entries.clone();
    }
    entries
        .iter()
        .filter(|(k, _)| !under(k, blocked))
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect()
}

fn ensure_root(root: &Path, has_history: bool, label: &str, read_only: bool) -> Result<bool> {
    let lp = long_path(root);
    if lp.is_dir() {
        return Ok(true);
    }
    if has_history {
        return Err(DiskdencError::Sync(format!(
            "{label} est introuvable : {}. Rien n'a été modifié.",
            root.display()
        )));
    }
    if read_only {
        return Ok(false);
    }
    fs::create_dir_all(&lp)?;
    Ok(true)
}

fn same_content(pc_root: &Path, dev_root: &Path, pc_rel: &str, dev_rel: &str) -> bool {
    match (
        file_hash(&join_rel(pc_root, pc_rel)),
        file_hash(&join_rel(dev_root, dev_rel)),
    ) {
        (Ok(h1), Ok(h2)) => h1 == h2,
        _ => false,
    }
}

pub fn prepare(
    pair: &Pair,
    device_root: &Path,
    store: &mut StateStore,
    ignore: &[String],
    read_only: bool,
    mut progress: Option<&mut dyn FnMut(&str)>,
    should_stop: Option<&dyn Fn() -> bool>,
) -> Result<PairSync> {
    let pc_root = PathBuf::from(&pair.pc_path);
    let dev_root = if pair.device_path.is_empty() {
        device_root.to_path_buf()
    } else {
        device_root.join(&pair.device_path)
    };

    let mut base = store.load_base(&pair.id)?;
    let has_history = !base.is_empty();
    let pc_exists = ensure_root(&pc_root, has_history, "Le dossier du PC", read_only)?;
    let dev_exists = ensure_root(&dev_root, has_history, "Le dossier de l'appareil", read_only)?;

    if let Some(say) = progress.as_deref_mut() {
        say("Je parcours le dossier du PC…");
    }
    let pc_scan = if pc_exists {
        let mut p_cb = |n: usize| {
            if let Some(say) = progress.as_deref_mut() {
                say(&format!("Je parcours le dossier du PC : {n} fichiers"));
            }
        };
        scan(
            &pc_root,
            ignore,
            &pair.exclude,
            Some(&mut p_cb),
            should_stop,
        )?
    } else {
        ScanResult::default()
    };

    if let Some(say) = progress.as_deref_mut() {
        say("Je parcours l'appareil…");
    }
    let dev_scan = if dev_exists {
        let mut d_cb = |n: usize| {
            if let Some(say) = progress.as_deref_mut() {
                say(&format!("Je parcours l'appareil : {n} fichiers"));
            }
        };
        scan(
            &dev_root,
            ignore,
            &pair.exclude,
            Some(&mut d_cb),
            should_stop,
        )?
    } else {
        ScanResult::default()
    };

    let mut unreadable = pc_scan.unreadable;
    unreadable.extend(dev_scan.unreadable);

    let mut blocked: Vec<String> = unreadable.iter().map(|p| path_key(p)).collect();
    for e in &pair.exclude {
        let clean = e.replace('\\', "/").trim_matches('/').to_string();
        if !clean.is_empty() {
            blocked.push(path_key(&clean));
        }
    }

    let pc_files = without(&pc_scan.files, &blocked);
    let dev_files = without(&dev_scan.files, &blocked);
    base = without(&base, &blocked);

    let check_move = |src_side: Side, new_rel: &str, other_old_rel: &str| -> bool {
        if src_side == Side::Pc {
            same_content(&pc_root, &dev_root, new_rel, other_old_rel)
        } else {
            same_content(&pc_root, &dev_root, other_old_rel, new_rel)
        }
    };

    let mut plan = build_plan(&pc_files, &dev_files, &base, pair.mode, Some(check_move));

    // Candidats identiques : conflits de même taille + décalage exact d'1 h (DST FAT32).
    let mut to_check: Vec<(FileEntry, FileEntry)> = Vec::new();
    for d in &plan.decisions {
        if d.kind == DecisionKind::Conflict {
            if let (Some(p), Some(dv)) = (&d.pc, &d.dev) {
                if p.size == dv.size {
                    to_check.push((p.clone(), dv.clone()));
                }
            }
        }
    }
    for a in &plan.actions {
        if a.kind.is_copy() && a.reason == Reason::Modified {
            let k = path_key(&a.path);
            if let (Some(p), Some(dv)) = (pc_files.get(&k), dev_files.get(&k)) {
                if p.is_dst_shifted(dv) {
                    to_check.push((p.clone(), dv.clone()));
                }
            }
        }
    }

    if !to_check.is_empty() {
        if let Some(stop) = should_stop {
            if stop() {
                return Err(DiskdencError::Interrupted);
            }
        }
        if let Some(say) = progress.as_deref_mut() {
            say(&format!(
                "Je compare le contenu de {} fichier(s)…",
                to_check.len()
            ));
        }
        // Comparaison BLAKE3 en parallèle avec rayon !
        let identical: HashMap<String, BaseRecord> = to_check
            .into_par_iter()
            .filter(|(p, dv)| same_content(&pc_root, &dev_root, &p.path, &dv.path))
            .map(|(p, dv)| (path_key(&p.path), BaseRecord { pc: p, dev: dv }))
            .collect();

        if !identical.is_empty() {
            if !read_only {
                let mut merged = store.load_base(&pair.id)?;
                merged.extend(identical.clone());
                store.save_base(&pair.id, &merged)?;
            }
            base.extend(identical);
            plan = build_plan(&pc_files, &dev_files, &base, pair.mode, Some(check_move));
        }
    }

    Ok(PairSync {
        pair: pair.clone(),
        pc_root,
        dev_root,
        plan,
        ignore: ignore.to_vec(),
        unreadable,
        blocked,
    })
}

pub fn next_base(
    pc: &HashMap<String, FileEntry>,
    dev: &HashMap<String, FileEntry>,
    old: &HashMap<String, BaseRecord>,
    blocked: &[String],
) -> HashMap<String, BaseRecord> {
    let mut keys: HashSet<&String> = HashSet::new();
    keys.extend(pc.keys());
    keys.extend(dev.keys());
    keys.extend(old.keys());

    let mut new_base = HashMap::new();
    for key in keys {
        if under(key, blocked) {
            if let Some(rec) = old.get(key) {
                new_base.insert(key.clone(), rec.clone());
            }
            continue;
        }
        match (pc.get(key), dev.get(key)) {
            (Some(p), Some(d)) if p.same_as(d) => {
                new_base.insert(
                    key.clone(),
                    BaseRecord {
                        pc: p.clone(),
                        dev: d.clone(),
                    },
                );
            }
            (Some(_), _) | (_, Some(_)) => {
                if let Some(rec) = old.get(key) {
                    new_base.insert(key.clone(), rec.clone());
                }
            }
            (None, None) => {}
        }
    }
    new_base
}

pub fn apply(
    sync: &PairSync,
    store: &mut StateStore,
    device_id: &str,
    verify: bool,
    trash_days: i64,
    progress: Option<&mut dyn FnMut(u64, u64, Option<&str>)>,
    should_stop: Option<&dyn Fn() -> bool>,
) -> Result<ExecutionReport> {
    let started = now_iso();
    let report = execute(
        &sync.plan,
        &sync.pc_root,
        &sync.dev_root,
        verify,
        None,
        progress,
        should_stop,
    )?;

    if let (Ok(pc_scan), Ok(dev_scan)) = (
        scan(&sync.pc_root, &sync.ignore, &sync.pair.exclude, None, None),
        scan(&sync.dev_root, &sync.ignore, &sync.pair.exclude, None, None),
    ) {
        let mut blocked = sync.blocked.clone();
        blocked.extend(pc_scan.unreadable.iter().map(|p| path_key(p)));
        blocked.extend(dev_scan.unreadable.iter().map(|p| path_key(p)));
        let old = store.load_base(&sync.pair.id)?;
        let updated = next_base(&pc_scan.files, &dev_scan.files, &old, &blocked);
        store.save_base(&sync.pair.id, &updated)?;
    }

    if trash_days > 0 {
        let _ = purge_trash(&sync.pc_root, trash_days, None);
        let _ = purge_trash(&sync.dev_root, trash_days, None);
    }

    let finished = now_iso();
    store.add_history(&sync.pair.id, device_id, &started, &finished, &report)?;
    Ok(report)
}

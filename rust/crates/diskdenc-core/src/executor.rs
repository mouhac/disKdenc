//! Exécution sécurisée d'un plan validé : déplacements ordonnés, copies atomiques + BLAKE3 + fsync, corbeille.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::Instant;

use rayon::prelude::*;
use serde::{Deserialize, Serialize};

use crate::error::{DiskdencError, Result};
use crate::fsutil::{
    conflict_name, free_space, join_rel, long_path, move_file, move_to_trash, mtime_ns_of,
    now_stamp, safe_copy, safe_copy_precreated, TMP_SUFFIX,
};
use crate::models::{path_key, Action, ActionKind, Choice, FileEntry, Plan, Side};

pub const SPACE_MARGIN: u64 = 50 * 1024 * 1024; // 50 Mo de marge

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct ExecutionReport {
    pub copied_to_device: u64,
    pub copied_to_pc: u64,
    pub moved: u64,
    pub trashed: u64,
    pub bytes_copied: u64,
    pub errors: Vec<(String, String)>,
    pub cancelled: bool,
    pub aborted: bool,
}

impl ExecutionReport {
    pub fn status(&self) -> &'static str {
        if self.aborted {
            "interrompue"
        } else if self.cancelled {
            "arrêtée"
        } else if !self.errors.is_empty() {
            "partielle"
        } else {
            "réussie"
        }
    }
}

pub fn required_space(plan: &Plan) -> (u64, u64) {
    let mut need_pc = 0u64;
    let mut need_dev = 0u64;
    for a in &plan.actions {
        if a.kind.is_copy() {
            match a.kind.writes_to() {
                Side::Pc => need_pc += a.size,
                Side::Device => need_dev += a.size,
            }
        }
    }
    for d in &plan.decisions {
        if matches!(d.choice, Some(Choice::CopyToDevice | Choice::KeepBoth)) {
            if let Some(pc) = &d.pc {
                need_dev += pc.size;
            }
        }
        if matches!(d.choice, Some(Choice::CopyToPc | Choice::KeepBoth)) {
            if let Some(dev) = &d.dev {
                need_pc += dev.size;
            }
        }
    }
    (need_pc, need_dev)
}

pub fn check_space(plan: &Plan, pc_root: &Path, dev_root: &Path) -> Result<()> {
    let (need_pc, need_dev) = required_space(plan);
    if need_pc > 0 {
        let free = free_space(pc_root)?;
        if need_pc.saturating_add(SPACE_MARGIN) > free {
            return Err(DiskdencError::NotEnoughSpace {
                side: Side::Pc,
                needed: need_pc,
                free,
            });
        }
    }
    if need_dev > 0 {
        let free = free_space(dev_root)?;
        if need_dev.saturating_add(SPACE_MARGIN) > free {
            return Err(DiskdencError::NotEnoughSpace {
                side: Side::Device,
                needed: need_dev,
                free,
            });
        }
    }
    Ok(())
}

enum Step {
    Move {
        side: Side,
        src: String,
        dst: String,
        expected: Option<FileEntry>,
        count: bool,
    },
    Copy {
        src_side: Side,
        src_rel: String,
        dst_side: Side,
        dst_rel: String,
        expected: Option<FileEntry>,
        size: u64,
    },
    Trash {
        side: Side,
        rel: String,
    },
    KeepBoth {
        pc_rel: String,
        dev_rel: String,
        size: u64,
    },
}

impl Step {
    fn display_path(&self) -> &str {
        match self {
            Step::Move { dst, .. } => dst,
            Step::Copy { dst_rel, .. } => dst_rel,
            Step::Trash { rel, .. } => rel,
            Step::KeepBoth { pc_rel, .. } => pc_rel,
        }
    }

    fn size(&self) -> u64 {
        match self {
            Step::Move { .. } | Step::Trash { .. } => 0,
            Step::Copy { size, .. } | Step::KeepBoth { size, .. } => *size,
        }
    }
}

fn order_moves(moves: Vec<&Action>, side: Side) -> Vec<Step> {
    let mut remaining: BTreeMap<String, Action> = BTreeMap::new();
    for a in moves {
        if let Some(src) = &a.source_path {
            remaining.insert(path_key(src), a.clone());
        }
    }
    let mut steps = Vec::new();
    let mut temp_counter = 0usize;

    while !remaining.is_empty() {
        let ready: Vec<String> = remaining
            .iter()
            .filter(|(_, a)| !remaining.contains_key(&path_key(&a.path)))
            .map(|(k, _)| k.clone())
            .collect();
        if !ready.is_empty() {
            for k in ready {
                if let Some(a) = remaining.remove(&k) {
                    if let Some(src) = a.source_path {
                        steps.push(Step::Move {
                            side,
                            src,
                            dst: a.path,
                            expected: a.expected,
                            count: true,
                        });
                    }
                }
            }
            continue;
        }
        // Cycle (ex. a -> b et b -> a) : déplacement temporaire pour casser le cycle
        let first_key = remaining.keys().next().cloned().unwrap();
        let a = remaining.remove(&first_key).unwrap();
        temp_counter += 1;
        let src = a.source_path.unwrap();
        let tmp_rel = format!("{src}.move-{temp_counter}{TMP_SUFFIX}");
        steps.push(Step::Move {
            side,
            src,
            dst: tmp_rel.clone(),
            expected: a.expected,
            count: false,
        });
        remaining.insert(
            path_key(&tmp_rel),
            Action {
                kind: a.kind,
                path: a.path,
                size: a.size,
                reason: a.reason,
                source_path: Some(tmp_rel),
                expected: None,
            },
        );
    }
    steps
}

fn build_steps(plan: &Plan) -> Vec<Step> {
    let mut steps = Vec::new();
    let dev_moves: Vec<&Action> = plan
        .actions
        .iter()
        .filter(|a| a.kind == ActionKind::MoveOnDevice)
        .collect();
    let pc_moves: Vec<&Action> = plan
        .actions
        .iter()
        .filter(|a| a.kind == ActionKind::MoveOnPc)
        .collect();
    steps.extend(order_moves(dev_moves, Side::Device));
    steps.extend(order_moves(pc_moves, Side::Pc));

    for a in &plan.actions {
        match a.kind {
            ActionKind::CopyToDevice => steps.push(Step::Copy {
                src_side: Side::Pc,
                src_rel: a.path.clone(),
                dst_side: Side::Device,
                dst_rel: a.path.clone(),
                expected: a.expected.clone(),
                size: a.size,
            }),
            ActionKind::CopyToPc => steps.push(Step::Copy {
                src_side: Side::Device,
                src_rel: a.path.clone(),
                dst_side: Side::Pc,
                dst_rel: a.path.clone(),
                expected: a.expected.clone(),
                size: a.size,
            }),
            ActionKind::MoveOnDevice | ActionKind::MoveOnPc => {}
        }
    }

    for d in &plan.decisions {
        match d.choice {
            Some(Choice::CopyToDevice) => {
                if let Some(pc) = &d.pc {
                    let dst = d.dev.as_ref().map(|e| e.path.clone()).unwrap_or_else(|| pc.path.clone());
                    steps.push(Step::Copy {
                        src_side: Side::Pc,
                        src_rel: pc.path.clone(),
                        dst_side: Side::Device,
                        dst_rel: dst,
                        expected: d.dev.clone(),
                        size: pc.size,
                    });
                }
            }
            Some(Choice::CopyToPc) => {
                if let Some(dev) = &d.dev {
                    let dst = d.pc.as_ref().map(|e| e.path.clone()).unwrap_or_else(|| dev.path.clone());
                    steps.push(Step::Copy {
                        src_side: Side::Device,
                        src_rel: dev.path.clone(),
                        dst_side: Side::Pc,
                        dst_rel: dst,
                        expected: d.pc.clone(),
                        size: dev.size,
                    });
                }
            }
            Some(Choice::DeleteOnPc) => {
                if let Some(pc) = &d.pc {
                    steps.push(Step::Trash {
                        side: Side::Pc,
                        rel: pc.path.clone(),
                    });
                }
            }
            Some(Choice::DeleteOnDevice) => {
                if let Some(dev) = &d.dev {
                    steps.push(Step::Trash {
                        side: Side::Device,
                        rel: dev.path.clone(),
                    });
                }
            }
            Some(Choice::KeepBoth) => {
                if let (Some(pc), Some(dev)) = (&d.pc, &d.dev) {
                    steps.push(Step::KeepBoth {
                        pc_rel: pc.path.clone(),
                        dev_rel: dev.path.clone(),
                        size: pc.size + dev.size,
                    });
                }
            }
            Some(Choice::Skip) | None => {}
        }
    }
    steps
}

fn ensure_unchanged(root: &Path, rel: &str, expected: Option<&FileEntry>) -> Result<()> {
    let p = join_rel(root, rel);
    let current = match fs::metadata(&p) {
        Ok(meta) => Some(FileEntry::new(rel, meta.len(), mtime_ns_of(&meta))),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
        Err(e) => return Err(e.into()),
    };
    let same = match (current, expected) {
        (None, None) => true,
        (Some(cur), Some(exp)) => cur.same_as(exp),
        _ => false,
    };
    if !same {
        return Err(DiskdencError::ChangedSinceAnalysis);
    }
    Ok(())
}

fn explain_error(err: &DiskdencError) -> String {
    match err {
        DiskdencError::Io(io_err) => match io_err.kind() {
            std::io::ErrorKind::PermissionDenied => {
                "fichier ouvert dans un autre logiciel ou protégé".to_string()
            }
            std::io::ErrorKind::NotFound => {
                "fichier introuvable (modifié ou déplacé entre-temps ?)".to_string()
            }
            std::io::ErrorKind::AlreadyExists => {
                "un fichier du même nom existe déjà".to_string()
            }
            _ => io_err.to_string(),
        },
        other => other.to_string(),
    }
}

pub fn execute(
    plan: &Plan,
    pc_root: &Path,
    dev_root: &Path,
    verify: bool,
    stamp: Option<&str>,
    mut progress: Option<&mut dyn FnMut(u64, u64, Option<&str>)>,
    should_stop: Option<&dyn Fn() -> bool>,
) -> Result<ExecutionReport> {
    let pending = plan.pending_count();
    if pending > 0 {
        return Err(DiskdencError::Validation(format!(
            "{pending} décision(s) attendent encore ta réponse."
        )));
    }
    check_space(plan, pc_root, dev_root)?;

    let mut roots: HashMap<Side, PathBuf> = HashMap::new();
    roots.insert(Side::Pc, pc_root.to_path_buf());
    roots.insert(Side::Device, dev_root.to_path_buf());

    let stamp_str = stamp.map(|s| s.to_string()).unwrap_or_else(now_stamp);
    let steps = build_steps(plan);
    let total: u64 = steps.iter().map(|s| s.size()).sum();
    let mut done: u64 = 0;
    let mut report = ExecutionReport::default();

    for step in &steps {
        if let Some(stop) = should_stop {
            if stop() {
                report.cancelled = true;
                break;
            }
        }
        let path_label = step.display_path();
        if let Some(cb) = progress.as_deref_mut() {
            cb(done, total, Some(path_label));
        }

        let mut in_step: u64 = 0;
        let step_res: Result<()> = match step {
            Step::Move {
                side,
                src,
                dst,
                expected,
                count,
            } => {
                let root = &roots[side];
                if let Some(exp) = expected {
                    ensure_unchanged(root, src, Some(exp))?;
                }
                move_file(root, src, dst)?;
                if *count {
                    report.moved += 1;
                }
                Ok(())
            }
            Step::Copy {
                src_side,
                src_rel,
                dst_side,
                dst_rel,
                expected,
                ..
            } => {
                let dst_root = roots[dst_side].clone();
                let src_path = join_rel(&roots[src_side], src_rel);
                let dst_path = join_rel(&dst_root, dst_rel);
                ensure_unchanged(&dst_root, dst_rel, expected.as_ref())?;
                let mut trashed_here = false;
                let mut before = || -> Result<()> {
                    move_to_trash(&dst_root, dst_rel, &stamp_str)?;
                    trashed_here = true;
                    Ok(())
                };
                let mut chunk_cb = |delta: u64| {
                    in_step += delta;
                    if let Some(cb) = progress.as_deref_mut() {
                        cb((done + in_step).min(total), total, Some(path_label));
                    }
                };
                let copied = safe_copy(
                    &src_path,
                    &dst_path,
                    verify,
                    Some(&mut before),
                    Some(&mut chunk_cb),
                    should_stop,
                );
                if trashed_here {
                    report.trashed += 1;
                }
                let size = copied?;
                report.bytes_copied += size;
                if *dst_side == Side::Device {
                    report.copied_to_device += 1;
                } else {
                    report.copied_to_pc += 1;
                }
                Ok(())
            }
            Step::Trash { side, rel } => {
                move_to_trash(&roots[side], rel, &stamp_str)?;
                report.trashed += 1;
                Ok(())
            }
            Step::KeepBoth {
                pc_rel, dev_rel, ..
            } => {
                let pc_r = roots[&Side::Pc].clone();
                let dev_r = roots[&Side::Device].clone();
                let alt = conflict_name(dev_rel, "version appareil", |cand| {
                    join_rel(&pc_r, cand).exists() || join_rel(&dev_r, cand).exists()
                });
                move_file(&dev_r, dev_rel, &alt)?;
                report.moved += 1;

                let mut chunk_cb = |delta: u64| {
                    in_step += delta;
                    if let Some(cb) = progress.as_deref_mut() {
                        cb((done + in_step).min(total), total, Some(path_label));
                    }
                };
                let s1 = safe_copy(
                    &join_rel(&dev_r, &alt),
                    &join_rel(&pc_r, &alt),
                    verify,
                    None,
                    Some(&mut chunk_cb),
                    should_stop,
                )?;
                report.bytes_copied += s1;
                report.copied_to_pc += 1;

                let s2 = safe_copy(
                    &join_rel(&pc_r, pc_rel),
                    &join_rel(&dev_r, pc_rel),
                    verify,
                    None,
                    Some(&mut chunk_cb),
                    should_stop,
                )?;
                report.bytes_copied += s2;
                report.copied_to_device += 1;
                Ok(())
            }
        };

        match step_res {
            Ok(()) => {}
            Err(DiskdencError::Interrupted) => {
                report.cancelled = true;
                break;
            }
            Err(err) => {
                report.errors.push((path_label.to_string(), explain_error(&err)));
                if !long_path(pc_root).is_dir() || !long_path(dev_root).is_dir() {
                    report.aborted = true;
                    break;
                }
            }
        }
        done += step.size();
    }

    if let Some(cb) = progress.as_deref_mut() {
        cb(done, total, None);
    }
    Ok(report)
}

/// Tâche de copie indépendante pour le moteur parallèle par lots.
#[derive(Debug, Clone)]
pub struct CopyJob {
    pub src_side: Side,
    pub src_rel: String,
    pub dst_side: Side,
    pub dst_rel: String,
    pub expected: Option<FileEntry>,
    pub size: u64,
    pub check: bool,
}

const SMALL_FILE_THRESHOLD: u64 = 4 * 1024 * 1024; // 4 Mo

/// Exécute un lot de copies indépendantes en parallèle (6 threads sur petits fichiers, 2 sur gros fichiers),
/// avec pré-création unique des dossiers parents, tampons réutilisés par thread, contrôle de plan périmé,
/// corbeille automatique et progression/pause synchronisées sans contention GIL.
pub fn execute_copies_parallel<P, S>(
    jobs: &[CopyJob],
    pc_root: &Path,
    dev_root: &Path,
    verify: bool,
    stamp: &str,
    base_done: u64,
    grand_total: u64,
    progress: Option<P>,
    should_stop: Option<S>,
) -> ExecutionReport
where
    P: Fn(u64, u64, Option<&str>) + Sync,
    S: Fn() -> bool + Sync,
{
    let mut report = ExecutionReport::default();
    if jobs.is_empty() {
        return report;
    }

    // 1) Pré-création unique de tous les dossiers parents de destination (supprime des milliers de syscalls)
    let mut parents: HashSet<PathBuf> = HashSet::new();
    for job in jobs {
        let dst_root = match job.dst_side {
            Side::Pc => pc_root,
            Side::Device => dev_root,
        };
        let dst = join_rel(dst_root, &job.dst_rel);
        if let Some(parent) = dst.parent() {
            parents.insert(parent.to_path_buf());
        }
    }
    for parent in parents {
        let _ = fs::create_dir_all(parent);
    }

    let start = Instant::now();
    const NEVER: u64 = u64::MAX;
    let last_poll_ms = AtomicU64::new(NEVER);
    let last_prog_ms = AtomicU64::new(NEVER);
    let throttle_ms: u64 = if jobs.len() <= 2 { 0 } else { 40 };
    let stop_lock = Mutex::new(());
    let prog_lock = Mutex::new(());

    let done_bytes = AtomicU64::new(base_done);
    let copied_to_device = AtomicU64::new(0);
    let copied_to_pc = AtomicU64::new(0);
    let trashed = AtomicU64::new(0);
    let bytes_copied = AtomicU64::new(0);
    let cancelled = AtomicBool::new(false);
    let aborted = AtomicBool::new(false);
    let errors: Mutex<Vec<(String, String)>> = Mutex::new(Vec::new());

    let poll_stop = || -> bool {
        if cancelled.load(Ordering::Relaxed) || aborted.load(Ordering::Relaxed) {
            return true;
        }
        let Some(ref stop_fn) = should_stop else {
            return false;
        };
        let now_ms = start.elapsed().as_millis() as u64;
        let prev = last_poll_ms.load(Ordering::Relaxed);
        if prev != NEVER && throttle_ms > 0 && now_ms.saturating_sub(prev) < throttle_ms {
            return false;
        }
        // Verrou partagé : si l'utilisateur clique Pause, tous les threads se figent ensemble.
        let _guard = stop_lock.lock().unwrap();
        if cancelled.load(Ordering::Relaxed) || aborted.load(Ordering::Relaxed) {
            return true;
        }
        let prev2 = last_poll_ms.load(Ordering::Relaxed);
        let now2 = start.elapsed().as_millis() as u64;
        if prev2 != NEVER && throttle_ms > 0 && now2.saturating_sub(prev2) < throttle_ms {
            return false;
        }
        let stop_now = stop_fn();
        last_poll_ms.store(start.elapsed().as_millis() as u64, Ordering::Relaxed);
        if stop_now {
            cancelled.store(true, Ordering::Relaxed);
            return true;
        }
        false
    };

    let emit_progress = |path: &str| {
        let Some(ref prog_fn) = progress else {
            return;
        };
        let now_ms = start.elapsed().as_millis() as u64;
        let prev = last_prog_ms.load(Ordering::Relaxed);
        if prev != NEVER && throttle_ms > 0 && now_ms.saturating_sub(prev) < throttle_ms {
            return;
        }
        if let Ok(_guard) = prog_lock.try_lock() {
            last_prog_ms.store(now_ms, Ordering::Relaxed);
            let cur = done_bytes.load(Ordering::Relaxed).min(grand_total);
            prog_fn(cur, grand_total, Some(path));
        }
    };

    let run_one = |job: &CopyJob| {
        if poll_stop() {
            return;
        }
        emit_progress(&job.dst_rel);

        let src_root = match job.src_side {
            Side::Pc => pc_root,
            Side::Device => dev_root,
        };
        let dst_root = match job.dst_side {
            Side::Pc => pc_root,
            Side::Device => dev_root,
        };
        let src_path = join_rel(src_root, &job.src_rel);
        let dst_path = join_rel(dst_root, &job.dst_rel);

        if job.check {
            if let Err(err) = ensure_unchanged(dst_root, &job.dst_rel, job.expected.as_ref()) {
                errors
                    .lock()
                    .unwrap()
                    .push((job.dst_rel.clone(), explain_error(&err)));
                return;
            }
        }

        let mut trashed_here = false;
        let mut before = || -> Result<()> {
            move_to_trash(dst_root, &job.dst_rel, stamp)?;
            trashed_here = true;
            Ok(())
        };
        let mut accounted: u64 = 0;
        let mut on_chunk = |delta: u64| {
            accounted += delta;
            done_bytes.fetch_add(delta, Ordering::Relaxed);
            emit_progress(&job.dst_rel);
        };

        let res = safe_copy_precreated(
            &src_path,
            &dst_path,
            verify,
            Some(&mut before),
            Some(&mut on_chunk),
            Some(&poll_stop),
        );
        if trashed_here {
            trashed.fetch_add(1, Ordering::Relaxed);
        }

        match res {
            Ok(size) => {
                if job.size > accounted {
                    done_bytes.fetch_add(job.size - accounted, Ordering::Relaxed);
                }
                bytes_copied.fetch_add(size, Ordering::Relaxed);
                match job.dst_side {
                    Side::Device => copied_to_device.fetch_add(1, Ordering::Relaxed),
                    Side::Pc => copied_to_pc.fetch_add(1, Ordering::Relaxed),
                };
            }
            Err(DiskdencError::Interrupted) => {
                cancelled.store(true, Ordering::Relaxed);
            }
            Err(err) => {
                errors
                    .lock()
                    .unwrap()
                    .push((job.dst_rel.clone(), explain_error(&err)));
                if !long_path(pc_root).is_dir() || !long_path(dev_root).is_dir() {
                    aborted.store(true, Ordering::Relaxed);
                }
            }
        }
    };

    let (small, large): (Vec<&CopyJob>, Vec<&CopyJob>) =
        jobs.iter().partition(|j| j.size < SMALL_FILE_THRESHOLD);

    // Petits fichiers (< 4 Mo) : 6 threads parallèles (sature la latence création/renommage/contrôleur)
    if !small.is_empty() && !cancelled.load(Ordering::Relaxed) && !aborted.load(Ordering::Relaxed) {
        let small_threads = std::thread::available_parallelism()
            .map(|n| n.get().clamp(4, 8))
            .unwrap_or(6);
        if let Ok(pool) = rayon::ThreadPoolBuilder::new()
            .num_threads(small_threads)
            .build()
        {
            pool.install(|| small.par_iter().for_each(|job| run_one(job)));
        } else {
            small.par_iter().for_each(|job| run_one(job));
        }
    }

    // Gros fichiers (>= 4 Mo) : 2 flux parallèles (sature le débit séquentiel SSD/SD sans fragmentation)
    if !large.is_empty() && !cancelled.load(Ordering::Relaxed) && !aborted.load(Ordering::Relaxed) {
        if let Ok(pool) = rayon::ThreadPoolBuilder::new().num_threads(2).build() {
            pool.install(|| large.par_iter().for_each(|job| run_one(job)));
        } else {
            large.iter().for_each(|job| run_one(job));
        }
    }

    report.copied_to_device = copied_to_device.load(Ordering::Relaxed);
    report.copied_to_pc = copied_to_pc.load(Ordering::Relaxed);
    report.trashed = trashed.load(Ordering::Relaxed);
    report.bytes_copied = bytes_copied.load(Ordering::Relaxed);
    report.cancelled = cancelled.load(Ordering::Relaxed);
    report.aborted = aborted.load(Ordering::Relaxed);
    report.errors = errors.into_inner().unwrap();
    report
}

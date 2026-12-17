//! Exécution sécurisée d'un plan validé : déplacements ordonnés, copies atomiques + BLAKE3 + fsync, corbeille.

use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::error::{DiskdencError, Result};
use crate::fsutil::{
    conflict_name, free_space, join_rel, long_path, move_file, move_to_trash, mtime_ns_of,
    now_stamp, safe_copy, TMP_SUFFIX,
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

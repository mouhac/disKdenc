//! Comparaison à trois voies (PC, appareil, base mémorisée) et regroupement des actions/décisions.

use std::collections::{BTreeSet, HashMap, HashSet};

use crate::models::{
    decision_options, path_key, Action, ActionGroup, ActionKind, BaseRecord, Decision,
    DecisionGroup, DecisionKind, FileEntry, Mode, Plan, Reason, Side,
};

struct Builder {
    plan: Plan,
    forbidden: Option<Side>,
}

impl Builder {
    fn new(mode: Mode) -> Self {
        Self {
            plan: Plan::default(),
            forbidden: mode.forbidden_side(),
        }
    }

    fn copy(
        &mut self,
        kind: ActionKind,
        entry: &FileEntry,
        reason: Reason,
        pc: Option<&FileEntry>,
        dev: Option<&FileEntry>,
    ) {
        if self.forbidden == Some(kind.writes_to()) {
            if reason == Reason::Modified {
                self.decision(DecisionKind::Conflict, &entry.path, pc.cloned(), dev.cloned(), false);
            } else {
                self.plan.ignored.push(entry.path.clone());
            }
            return;
        }
        let expected = if kind == ActionKind::CopyToDevice {
            dev.cloned()
        } else {
            pc.cloned()
        };
        self.plan.actions.push(Action {
            kind,
            path: entry.path.clone(),
            size: entry.size,
            reason,
            source_path: None,
            expected,
        });
    }

    fn mv(&mut self, kind: ActionKind, new_entry: &FileEntry, current: &FileEntry) {
        self.plan.actions.push(Action {
            kind,
            path: new_entry.path.clone(),
            size: new_entry.size,
            reason: Reason::Moved,
            source_path: Some(current.path.clone()),
            expected: Some(current.clone()),
        });
    }

    fn decision(
        &mut self,
        kind: DecisionKind,
        path: &str,
        pc: Option<FileEntry>,
        dev: Option<FileEntry>,
        modified: bool,
    ) {
        let options = decision_options(kind, self.forbidden);
        self.plan.decisions.push(Decision {
            kind,
            path: path.to_string(),
            options,
            pc,
            dev,
            modified,
            choice: None,
        });
    }
}

pub fn build_plan<F>(
    pc: &HashMap<String, FileEntry>,
    dev: &HashMap<String, FileEntry>,
    base: &HashMap<String, BaseRecord>,
    mode: Mode,
    mut same_move_content: Option<F>,
) -> Plan
where
    F: FnMut(Side, &str, &str) -> bool,
{
    let mut b = Builder::new(mode);
    let mut new_pc: Vec<FileEntry> = Vec::new();
    let mut new_dev: Vec<FileEntry> = Vec::new();
    let mut gone_pc: Vec<(BaseRecord, FileEntry)> = Vec::new();
    let mut gone_dev: Vec<(BaseRecord, FileEntry)> = Vec::new();

    let mut all_keys: BTreeSet<&String> = BTreeSet::new();
    all_keys.extend(pc.keys());
    all_keys.extend(dev.keys());
    all_keys.extend(base.keys());

    for key in all_keys {
        let p = pc.get(key);
        let d = dev.get(key);
        let rec = base.get(key);

        match rec {
            None => match (p, d) {
                (Some(pe), Some(de)) => {
                    if !pe.same_as(de) {
                        b.decision(
                            DecisionKind::Conflict,
                            &pe.path,
                            Some(pe.clone()),
                            Some(de.clone()),
                            false,
                        );
                    }
                }
                (Some(pe), None) => new_pc.push(pe.clone()),
                (None, Some(de)) => new_dev.push(de.clone()),
                (None, None) => {}
            },
            Some(r) => match (p, d) {
                (None, None) => {}
                (None, Some(de)) => {
                    if de.same_as(&r.dev) {
                        gone_pc.push((r.clone(), de.clone()));
                    } else {
                        b.decision(
                            DecisionKind::DeletedOnPc,
                            &de.path,
                            None,
                            Some(de.clone()),
                            true,
                        );
                    }
                }
                (Some(pe), None) => {
                    if pe.same_as(&r.pc) {
                        gone_dev.push((r.clone(), pe.clone()));
                    } else {
                        b.decision(
                            DecisionKind::DeletedOnDevice,
                            &pe.path,
                            Some(pe.clone()),
                            None,
                            true,
                        );
                    }
                }
                (Some(pe), Some(de)) => {
                    let pc_changed = !pe.same_as(&r.pc);
                    let dev_changed = !de.same_as(&r.dev);
                    if pc_changed && dev_changed {
                        if !pe.same_as(de) {
                            b.decision(
                                DecisionKind::Conflict,
                                &pe.path,
                                Some(pe.clone()),
                                Some(de.clone()),
                                false,
                            );
                        }
                    } else if pc_changed {
                        b.copy(ActionKind::CopyToDevice, pe, Reason::Modified, Some(pe), Some(de));
                    } else if dev_changed {
                        b.copy(ActionKind::CopyToPc, de, Reason::Modified, Some(pe), Some(de));
                    }
                }
            },
        }
    }

    if b.forbidden != Some(Side::Device) {
        match_moves(
            &mut b,
            &mut new_pc,
            &mut gone_pc,
            ActionKind::MoveOnDevice,
            true,
            &mut same_move_content,
        );
    }
    if b.forbidden != Some(Side::Pc) {
        match_moves(
            &mut b,
            &mut new_dev,
            &mut gone_dev,
            ActionKind::MoveOnPc,
            false,
            &mut same_move_content,
        );
    }

    for entry in &new_pc {
        b.copy(ActionKind::CopyToDevice, entry, Reason::New, None, None);
    }
    for entry in &new_dev {
        b.copy(ActionKind::CopyToPc, entry, Reason::New, None, None);
    }
    for (_, pe) in &gone_dev {
        b.decision(
            DecisionKind::DeletedOnDevice,
            &pe.path,
            Some(pe.clone()),
            None,
            false,
        );
    }
    for (_, de) in &gone_pc {
        b.decision(
            DecisionKind::DeletedOnPc,
            &de.path,
            None,
            Some(de.clone()),
            false,
        );
    }

    let mut plan = b.plan;
    plan.actions.sort_by_key(|a| path_key(&a.path));
    plan.decisions.sort_by_key(|d| path_key(&d.path));
    plan.groups = group_decisions(&plan.decisions, pc, dev);
    plan.action_groups = group_actions(&plan.actions, pc, dev);
    plan
}

fn match_moves<F>(
    b: &mut Builder,
    new_list: &mut Vec<FileEntry>,
    gone_list: &mut Vec<(BaseRecord, FileEntry)>,
    kind: ActionKind,
    use_pc: bool,
    same_move_content: &mut Option<F>,
) where
    F: FnMut(Side, &str, &str) -> bool,
{
    fn old_entry(rec: &BaseRecord, use_pc: bool) -> &FileEntry {
        if use_pc { &rec.pc } else { &rec.dev }
    }
    let mut new_by_size: HashMap<u64, Vec<usize>> = HashMap::new();
    for (i, e) in new_list.iter().enumerate() {
        if e.size > 0 {
            new_by_size.entry(e.size).or_default().push(i);
        }
    }
    let mut gone_by_size: HashMap<u64, Vec<usize>> = HashMap::new();
    for (j, (rec, _)) in gone_list.iter().enumerate() {
        gone_by_size.entry(old_entry(rec, use_pc).size).or_default().push(j);
    }

    let src_side = if use_pc { Side::Pc } else { Side::Device };
    let mut used_new = HashSet::new();
    let mut used_gone = HashSet::new();

    for (size, new_ids) in &new_by_size {
        let Some(gone_ids) = gone_by_size.get(size) else {
            continue;
        };
        for &i in new_ids {
            let candidates: Vec<usize> = gone_ids
                .iter()
                .copied()
                .filter(|&j| new_list[i].same_as(old_entry(&gone_list[j].0, use_pc)))
                .collect();
            if candidates.len() != 1 {
                continue;
            }
            let j = candidates[0];
            let rivals = new_ids
                .iter()
                .filter(|&&k| new_list[k].same_as(old_entry(&gone_list[j].0, use_pc)))
                .count();
            if rivals != 1 {
                continue;
            }
            if let Some(check) = same_move_content.as_mut() {
                if !check(src_side, &new_list[i].path, &gone_list[j].1.path) {
                    continue;
                }
            }
            used_new.insert(i);
            used_gone.insert(j);
            b.mv(kind, &new_list[i], &gone_list[j].1);
        }
    }

    let mut idx = 0;
    new_list.retain(|_| {
        let keep = !used_new.contains(&idx);
        idx += 1;
        keep
    });
    let mut jdx = 0;
    gone_list.retain(|_| {
        let keep = !used_gone.contains(&jdx);
        jdx += 1;
        keep
    });
}

fn ancestors(path: &str) -> Vec<String> {
    let parts: Vec<&str> = path.split('/').collect();
    (1..parts.len()).map(|i| parts[..i].join("/")).collect()
}

fn present_dirs(entries: &HashMap<String, FileEntry>) -> HashSet<String> {
    let mut dirs = HashSet::new();
    for entry in entries.values() {
        for anc in ancestors(&entry.path) {
            dirs.insert(path_key(&anc));
        }
    }
    dirs
}

pub fn group_actions(
    actions: &[Action],
    pc: &HashMap<String, FileEntry>,
    dev: &HashMap<String, FileEntry>,
) -> Vec<ActionGroup> {
    let pc_dirs = present_dirs(pc);
    let dev_dirs = present_dirs(dev);
    let mut index_by_key: HashMap<(Side, bool, String), usize> = HashMap::new();
    let mut groups: Vec<ActionGroup> = Vec::new();

    for (idx, action) in actions.iter().enumerate() {
        let side = action.kind.writes_to();
        let parent = action
            .path
            .rsplit_once('/')
            .map(|(p, _)| p.to_string())
            .unwrap_or_default();
        let present = if side == Side::Pc { &pc_dirs } else { &dev_dirs };
        let new_folder = if action.kind.is_copy() {
            ancestors(&action.path)
                .into_iter()
                .find(|a| !present.contains(&path_key(a)))
        } else {
            None
        };
        let label_key = match &new_folder {
            Some(nf) => format!("nouveau:{}", path_key(nf)),
            None => format!("parent:{}", path_key(&parent)),
        };
        let key = (side, action.kind.is_copy(), label_key);
        if let Some(&pos) = index_by_key.get(&key) {
            groups[pos].action_indices.push(idx);
        } else {
            let pos = groups.len();
            index_by_key.insert(key, pos);
            groups.push(ActionGroup {
                side,
                is_move: !action.kind.is_copy(),
                new_folder,
                parent,
                action_indices: vec![idx],
            });
        }
    }
    groups
}

pub fn group_decisions(
    decisions: &[Decision],
    pc: &HashMap<String, FileEntry>,
    dev: &HashMap<String, FileEntry>,
) -> Vec<DecisionGroup> {
    let pc_dirs = present_dirs(pc);
    let dev_dirs = present_dirs(dev);
    let mut index_by_key: HashMap<(DecisionKind, String), usize> = HashMap::new();
    let mut groups: Vec<DecisionGroup> = Vec::new();

    for (idx, dec) in decisions.iter().enumerate() {
        let folder = if dec.kind != DecisionKind::Conflict && !dec.modified {
            let missing_dirs = if dec.kind == DecisionKind::DeletedOnDevice {
                &dev_dirs
            } else {
                &pc_dirs
            };
            ancestors(&dec.path)
                .into_iter()
                .find(|a| !missing_dirs.contains(&path_key(a)))
        } else {
            None
        };
        let key_str = match &folder {
            Some(f) => path_key(f),
            None => format!("fichier:{}", path_key(&dec.path)),
        };
        let key = (dec.kind, key_str);
        if let Some(&pos) = index_by_key.get(&key) {
            groups[pos].decision_indices.push(idx);
        } else {
            let pos = groups.len();
            index_by_key.insert(key, pos);
            groups.push(DecisionGroup {
                kind: dec.kind,
                folder,
                decision_indices: vec![idx],
            });
        }
    }
    groups
}

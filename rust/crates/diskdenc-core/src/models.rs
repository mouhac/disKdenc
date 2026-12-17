//! Structures de données du moteur de synchronisation à trois voies (PC, appareil, base).

use serde::{Deserialize, Serialize};

/// Tolérance de date (FAT32 / exFAT : précision à 2 secondes).
pub const MTIME_TOLERANCE_NS: i64 = 2_000_000_000;
/// Décalage d'une heure typique de FAT32 lors du changement d'heure (DST).
pub const DST_SHIFT_NS: i64 = 3600 * 1_000_000_000;

/// Clé de comparaison d'un chemin relatif (insensible à la casse sous Windows).
pub fn path_key(rel: &str) -> String {
    if cfg!(windows) {
        rel.to_lowercase()
    } else {
        rel.to_string()
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Side {
    Pc,
    Device,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    #[default]
    Both,
    PcToDevice,
    DeviceToPc,
}

impl Mode {
    pub fn forbidden_side(self) -> Option<Side> {
        match self {
            Mode::Both => None,
            Mode::PcToDevice => Some(Side::Pc),
            Mode::DeviceToPc => Some(Side::Device),
        }
    }

    pub fn from_str_lossy(s: &str) -> Self {
        match s {
            "pc_to_device" | "pc-vers-appareil" => Mode::PcToDevice,
            "device_to_pc" | "appareil-vers-pc" => Mode::DeviceToPc,
            _ => Mode::Both,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Mode::Both => "both",
            Mode::PcToDevice => "pc_to_device",
            Mode::DeviceToPc => "device_to_pc",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FileEntry {
    pub path: String,
    pub size: u64,
    pub mtime_ns: i64,
}

impl FileEntry {
    pub fn new(path: impl Into<String>, size: u64, mtime_ns: i64) -> Self {
        Self {
            path: path.into(),
            size,
            mtime_ns,
        }
    }

    pub fn same_as(&self, other: &FileEntry) -> bool {
        self.size == other.size && (self.mtime_ns - other.mtime_ns).abs() <= MTIME_TOLERANCE_NS
    }

    pub fn is_dst_shifted(&self, other: &FileEntry) -> bool {
        self.size == other.size
            && ((self.mtime_ns - other.mtime_ns).abs() - DST_SHIFT_NS).abs() <= MTIME_TOLERANCE_NS
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BaseRecord {
    pub pc: FileEntry,
    pub dev: FileEntry,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ActionKind {
    CopyToDevice,
    CopyToPc,
    MoveOnDevice,
    MoveOnPc,
}

impl ActionKind {
    pub fn writes_to(self) -> Side {
        match self {
            ActionKind::CopyToDevice | ActionKind::MoveOnDevice => Side::Device,
            ActionKind::CopyToPc | ActionKind::MoveOnPc => Side::Pc,
        }
    }

    pub fn is_copy(self) -> bool {
        matches!(self, ActionKind::CopyToDevice | ActionKind::CopyToPc)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Reason {
    New,
    Modified,
    Moved,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Action {
    pub kind: ActionKind,
    pub path: String,
    pub size: u64,
    pub reason: Reason,
    pub source_path: Option<String>,
    pub expected: Option<FileEntry>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DecisionKind {
    DeletedOnDevice,
    DeletedOnPc,
    Conflict,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Choice {
    CopyToDevice,
    CopyToPc,
    DeleteOnPc,
    DeleteOnDevice,
    KeepBoth,
    Skip,
}

impl Choice {
    pub fn writes_to_side(self, side: Side) -> bool {
        match self {
            Choice::CopyToDevice | Choice::DeleteOnDevice => side == Side::Device,
            Choice::CopyToPc | Choice::DeleteOnPc => side == Side::Pc,
            Choice::KeepBoth => true,
            Choice::Skip => false,
        }
    }
}

pub fn decision_options(kind: DecisionKind, forbidden: Option<Side>) -> Vec<Choice> {
    let base: &[Choice] = match kind {
        DecisionKind::DeletedOnDevice => &[Choice::CopyToDevice, Choice::DeleteOnPc, Choice::Skip],
        DecisionKind::DeletedOnPc => &[Choice::DeleteOnDevice, Choice::CopyToPc, Choice::Skip],
        DecisionKind::Conflict => &[
            Choice::CopyToDevice,
            Choice::CopyToPc,
            Choice::KeepBoth,
            Choice::Skip,
        ],
    };
    base.iter()
        .copied()
        .filter(|c| forbidden.map_or(true, |s| !c.writes_to_side(s)))
        .collect()
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Decision {
    pub kind: DecisionKind,
    pub path: String,
    pub options: Vec<Choice>,
    pub pc: Option<FileEntry>,
    pub dev: Option<FileEntry>,
    pub modified: bool,
    pub choice: Option<Choice>,
}

impl Decision {
    pub fn choose(&mut self, choice: Choice) -> crate::error::Result<()> {
        if !self.options.contains(&choice) {
            return Err(crate::error::DiskdencError::Validation(format!(
                "Choix impossible pour {} : {:?}",
                self.path, choice
            )));
        }
        self.choice = Some(choice);
        Ok(())
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DecisionGroup {
    pub kind: DecisionKind,
    pub folder: Option<String>,
    pub decision_indices: Vec<usize>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ActionGroup {
    pub side: Side,
    pub is_move: bool,
    pub new_folder: Option<String>,
    pub parent: String,
    pub action_indices: Vec<usize>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct Plan {
    pub actions: Vec<Action>,
    pub decisions: Vec<Decision>,
    pub groups: Vec<DecisionGroup>,
    pub action_groups: Vec<ActionGroup>,
    pub ignored: Vec<String>,
}

impl Plan {
    pub fn is_empty(&self) -> bool {
        self.actions.is_empty() && self.decisions.is_empty()
    }

    pub fn pending_count(&self) -> usize {
        self.decisions.iter().filter(|d| d.choice.is_none()).count()
    }
}

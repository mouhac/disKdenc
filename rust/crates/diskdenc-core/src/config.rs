//! Configuration JSON (config.json) : appareils, paires, exclusions et réglages.

use std::fs;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use uuid::Uuid;

use crate::error::{DiskdencError, Result};
use crate::models::Mode;
use crate::scanner::DEFAULT_IGNORES;

pub fn default_data_dir() -> PathBuf {
    if let Ok(appdata) = std::env::var("APPDATA") {
        if !appdata.is_empty() {
            return PathBuf::from(appdata).join("disKdenc");
        }
    }
    if let Ok(home) = std::env::var("HOME").or_else(|_| std::env::var("USERPROFILE")) {
        return PathBuf::from(home).join(".config").join("diskdenc");
    }
    PathBuf::from(".diskdenc-data")
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Device {
    pub id: String,
    pub name: String,
    #[serde(default = "default_kind")]
    pub kind: String,
}

fn default_kind() -> String {
    "disk".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Pair {
    pub id: String,
    pub name: String,
    pub device_id: String,
    pub pc_path: String,
    pub device_path: String,
    #[serde(default)]
    pub mode: Mode,
    #[serde(default)]
    pub exclude: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct ConfigFile {
    #[serde(default)]
    devices: Vec<Device>,
    #[serde(default)]
    pairs: Vec<Pair>,
    #[serde(default = "default_ignores")]
    ignore: Vec<String>,
    #[serde(default)]
    settings: Map<String, Value>,
}

fn default_ignores() -> Vec<String> {
    DEFAULT_IGNORES.iter().map(|s| (*s).to_string()).collect()
}

#[derive(Debug, Clone)]
pub struct Config {
    pub path: PathBuf,
    pub devices: Vec<Device>,
    pub pairs: Vec<Pair>,
    pub ignore: Vec<String>,
    pub settings: Map<String, Value>,
}

fn norm_pc(p: &str) -> String {
    let abs = if Path::new(p).is_absolute() {
        PathBuf::from(p)
    } else {
        std::env::current_dir()
            .map(|c| c.join(p))
            .unwrap_or_else(|_| PathBuf::from(p))
    };
    #[cfg(windows)]
    {
        let s = abs.to_string_lossy().replace('/', "\\");
        s.trim_end_matches('\\').to_lowercase()
    }
    #[cfg(not(windows))]
    {
        let s = abs.to_string_lossy().into_owned();
        let trimmed = s.trim_end_matches('/');
        if trimmed.is_empty() {
            "/".to_string()
        } else {
            trimmed.to_string()
        }
    }
}

fn norm_dev(p: &str) -> String {
    p.replace('\\', "/").trim_matches('/').to_lowercase()
}

fn nested_pc(a: &str, b: &str) -> bool {
    let (a, b) = (norm_pc(a), norm_pc(b));
    if a.is_empty() || b.is_empty() {
        return true;
    }
    let sep = if cfg!(windows) { '\\' } else { '/' };
    a == b || a.starts_with(&format!("{b}{sep}")) || b.starts_with(&format!("{a}{sep}"))
}

fn nested_dev(a: &str, b: &str) -> bool {
    let (a, b) = (norm_dev(a), norm_dev(b));
    if a.is_empty() || b.is_empty() {
        return true;
    }
    a == b || a.starts_with(&format!("{b}/")) || b.starts_with(&format!("{a}/"))
}

impl Config {
    pub fn empty(path: PathBuf) -> Self {
        Self {
            path,
            devices: Vec::new(),
            pairs: Vec::new(),
            ignore: default_ignores(),
            settings: Map::new(),
        }
    }

    pub fn load(path: &Path) -> Self {
        if !path.exists() {
            return Self::empty(path.to_path_buf());
        }
        let Ok(raw) = fs::read_to_string(path) else {
            return Self::empty(path.to_path_buf());
        };
        let Ok(mut parsed) = serde_json::from_str::<ConfigFile>(&raw) else {
            let _ = fs::copy(path, path.with_extension("corrompu.json"));
            return Self::empty(path.to_path_buf());
        };
        let has_v2 = parsed
            .settings
            .get("ignore_v2")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);
        let has_v3 = parsed
            .settings
            .get("ignore_v3")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);
        if !has_v2 || !has_v3 {
            for &item in DEFAULT_IGNORES {
                if !parsed.ignore.iter().any(|x| x == item) {
                    parsed.ignore.push(item.to_string());
                }
            }
            parsed.settings.insert("ignore_v2".to_string(), Value::Bool(true));
            parsed.settings.insert("ignore_v3".to_string(), Value::Bool(true));
        }
        Self {
            path: path.to_path_buf(),
            devices: parsed.devices,
            pairs: parsed.pairs,
            ignore: parsed.ignore,
            settings: parsed.settings,
        }
    }

    pub fn verify(&self) -> bool {
        self.settings
            .get("verify")
            .and_then(|v| v.as_bool())
            .unwrap_or(true)
    }

    pub fn trash_days(&self) -> i64 {
        self.settings
            .get("trash_days")
            .and_then(|v| v.as_i64())
            .unwrap_or(0)
    }

    pub fn save(&self) -> Result<()> {
        if let Some(parent) = self.path.parent() {
            fs::create_dir_all(parent)?;
        }
        let file = ConfigFile {
            devices: self.devices.clone(),
            pairs: self.pairs.clone(),
            ignore: self.ignore.clone(),
            settings: self.settings.clone(),
        };
        let tmp = self.path.with_extension("tmp");
        let content = serde_json::to_string_pretty(&file)?;
        fs::write(&tmp, content)?;
        #[cfg(windows)]
        if self.path.exists() {
            let _ = fs::remove_file(&self.path);
        }
        fs::rename(&tmp, &self.path)?;
        Ok(())
    }

    pub fn find_device(&self, name_or_id: &str) -> Option<&Device> {
        let wanted = name_or_id.to_lowercase();
        self.devices
            .iter()
            .find(|d| d.id == name_or_id || d.name.to_lowercase() == wanted)
    }

    pub fn device(&self, id: &str) -> Option<&Device> {
        self.devices.iter().find(|d| d.id == id)
    }

    pub fn pairs_for(&self, device_id: &str) -> Vec<Pair> {
        self.pairs
            .iter()
            .filter(|p| p.device_id == device_id)
            .cloned()
            .collect()
    }

    pub fn add_device(&mut self, id: String, name: String, kind: String) -> Result<Device> {
        if let Some(dev) = self.devices.iter_mut().find(|d| d.id == id) {
            dev.name = name;
            dev.kind = kind;
            return Ok(dev.clone());
        }
        if self.find_device(&name).is_some() {
            return Err(DiskdencError::Validation(format!(
                "Un appareil s'appelle déjà « {name} »."
            )));
        }
        let dev = Device { id, name, kind };
        self.devices.push(dev.clone());
        Ok(dev)
    }

    pub fn rename_device(&mut self, device_id: &str, new_name: &str) -> Result<Device> {
        let trimmed = new_name.trim();
        if trimmed.is_empty() {
            return Err(DiskdencError::Validation(
                "Le nom de l'appareil ne peut pas être vide.".to_string(),
            ));
        }
        if let Some(conflict) = self.find_device(trimmed) {
            if conflict.id != device_id {
                return Err(DiskdencError::Validation(format!(
                    "Un appareil s'appelle déjà « {trimmed} »."
                )));
            }
        }
        let dev = self
            .devices
            .iter_mut()
            .find(|d| d.id == device_id)
            .ok_or_else(|| DiskdencError::Validation("Appareil introuvable.".to_string()))?;
        dev.name = trimmed.to_string();
        Ok(dev.clone())
    }

    pub fn remove_device(&mut self, device_id: &str) -> Vec<String> {
        let removed: Vec<String> = self
            .pairs
            .iter()
            .filter(|p| p.device_id == device_id)
            .map(|p| p.id.clone())
            .collect();
        self.pairs.retain(|p| p.device_id != device_id);
        self.devices.retain(|d| d.id != device_id);
        removed
    }

    pub fn add_pair(
        &mut self,
        name: String,
        device_id: String,
        pc_path: String,
        device_path: String,
        mode: Mode,
    ) -> Result<Pair> {
        let dev_path = device_path.replace('\\', "/").trim_matches('/').to_string();
        for p in self.pairs.iter().filter(|p| p.device_id == device_id) {
            if nested_pc(&p.pc_path, &pc_path) {
                return Err(DiskdencError::Validation(format!(
                    "Le dossier PC chevauche la paire « {} » ({}).",
                    p.name, p.pc_path
                )));
            }
            if nested_dev(&p.device_path, &dev_path) {
                return Err(DiskdencError::Validation(format!(
                    "Le dossier « {} » de l'appareil chevauche la paire « {} ».",
                    if dev_path.is_empty() { "racine" } else { &dev_path },
                    p.name
                )));
            }
        }
        let id = Uuid::new_v4().simple().to_string()[..12].to_string();
        let pair = Pair {
            id,
            name,
            device_id,
            pc_path,
            device_path: dev_path,
            mode,
            exclude: Vec::new(),
        };
        self.pairs.push(pair.clone());
        Ok(pair)
    }

    pub fn overlapping(&self, pair: &Pair) -> Option<Pair> {
        let siblings = self.pairs_for(&pair.device_id);
        let my_idx = siblings.iter().position(|p| p.id == pair.id)?;
        let sep = if cfg!(windows) { '\\' } else { '/' };
        for (other_idx, other) in siblings.iter().enumerate() {
            if other.id == pair.id {
                continue;
            }
            let (a_pc, b_pc) = (norm_pc(&pair.pc_path), norm_pc(&other.pc_path));
            let pc_inside = b_pc.is_empty() || a_pc.starts_with(&format!("{b_pc}{sep}"));
            let pc_same = a_pc == b_pc && other_idx < my_idx;

            let (a_dev, b_dev) = (norm_dev(&pair.device_path), norm_dev(&other.device_path));
            let dev_inside = b_dev.is_empty() || a_dev.starts_with(&format!("{b_dev}/"));
            let dev_same = a_dev == b_dev && other_idx < my_idx;

            if pc_inside || pc_same || dev_inside || dev_same {
                return Some(other.clone());
            }
        }
        None
    }

    pub fn remove_pair(&mut self, pair_id: &str) {
        self.pairs.retain(|p| p.id != pair_id);
    }
}

//! Reconnaissance des appareils (identite.json) et détection des lecteurs Windows/Unix.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::config::Config;
use crate::error::Result;
use crate::fsutil::{app_dir, now_iso, APP_DIR};

pub const IDENTITY_FILE: &str = "identite.json";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Identity {
    pub id: String,
    #[serde(default)]
    pub nom: String,
    #[serde(rename = "type", default)]
    pub kind: String,
    #[serde(default)]
    pub cree_le: String,
}

pub fn read_identity(root: &Path) -> Option<Identity> {
    let path = root.join(APP_DIR).join(IDENTITY_FILE);
    let raw = fs::read_to_string(path).ok()?;
    let ident: Identity = serde_json::from_str(&raw).ok()?;
    if ident.id.is_empty() {
        None
    } else {
        Some(ident)
    }
}

pub fn write_identity(root: &Path, name: &str, kind: &str) -> Result<Identity> {
    let ident = Identity {
        id: Uuid::new_v4().simple().to_string(),
        nom: name.to_string(),
        kind: kind.to_string(),
        cree_le: now_iso(),
    };
    let dir = app_dir(root)?;
    let raw = serde_json::to_string_pretty(&ident)?;
    fs::write(dir.join(IDENTITY_FILE), raw)?;
    Ok(ident)
}

pub fn update_identity_name(root: &Path, name: &str) {
    if let Some(mut ident) = read_identity(root) {
        ident.nom = name.to_string();
        if let Ok(dir) = app_dir(root) {
            if let Ok(raw) = serde_json::to_string_pretty(&ident) {
                let _ = fs::write(dir.join(IDENTITY_FILE), raw);
            }
        }
    }
}

#[cfg(windows)]
pub fn list_drive_roots() -> Vec<PathBuf> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::{GetDriveTypeW, GetLogicalDrives};
    use windows_sys::Win32::System::Diagnostics::Debug::SetErrorMode;

    unsafe {
        SetErrorMode(0x0001 | 0x8000);
    }
    let mask = unsafe { GetLogicalDrives() };
    let mut roots = Vec::new();
    for i in 0..26u32 {
        if (mask >> i) & 1 != 0 {
            let letter = (b'A' + i as u8) as char;
            let s = format!("{letter}:\\");
            let wide: Vec<u16> = std::ffi::OsStr::new(&s)
                .encode_wide()
                .chain(Some(0))
                .collect();
            let dtype = unsafe { GetDriveTypeW(wide.as_ptr()) };
            if matches!(dtype, 2 | 3 | 4) {
                roots.push(PathBuf::from(s));
            }
        }
    }
    roots
}

#[cfg(target_os = "linux")]
mod linux {
    use std::collections::HashSet;
    use std::fs;
    use std::path::{Path, PathBuf};

    const VIRTUAL_FS: &[&str] = &[
        "proc", "sysfs", "tmpfs", "devtmpfs", "devpts", "cgroup", "cgroup2", "pstore",
        "securityfs", "debugfs", "tracefs", "configfs", "fusectl", "hugetlbfs", "mqueue",
        "autofs", "squashfs", "overlay", "ramfs", "rpc_pipefs", "binfmt_misc", "efivarfs",
        "fuse.portal", "fuse.gvfsd-fuse", "nsfs",
    ];
    const MOUNT_PREFIXES: &[&str] = &["/media/", "/run/media/", "/mnt/"];

    pub fn unescape_mount_path(raw: &str) -> String {
        let bytes = raw.as_bytes();
        let mut out = Vec::with_capacity(bytes.len());
        let mut i = 0;
        while i < bytes.len() {
            if bytes[i] == b'\\' && i + 3 < bytes.len() {
                let d1 = bytes[i + 1];
                let d2 = bytes[i + 2];
                let d3 = bytes[i + 3];
                if (b'0'..=b'7').contains(&d1)
                    && (b'0'..=b'7').contains(&d2)
                    && (b'0'..=b'7').contains(&d3)
                {
                    let val = ((d1 - b'0') << 6) | ((d2 - b'0') << 3) | (d3 - b'0');
                    out.push(val);
                    i += 4;
                    continue;
                }
            }
            out.push(bytes[i]);
            i += 1;
        }
        String::from_utf8_lossy(&out).into_owned()
    }

    pub fn read_mounts() -> Vec<(String, String, String)> {
        let Ok(raw) = fs::read_to_string("/proc/mounts") else {
            return Vec::new();
        };
        let mut mounts = Vec::new();
        for line in raw.lines() {
            let mut parts = line.split_whitespace();
            if let (Some(dev), Some(mp), Some(fstype)) = (parts.next(), parts.next(), parts.next()) {
                mounts.push((
                    unescape_mount_path(dev),
                    unescape_mount_path(mp),
                    fstype.to_string(),
                ));
            }
        }
        mounts
    }

    pub fn device_for_mount(root: &Path) -> Option<String> {
        let target = root.to_string_lossy().trim_end_matches('/').to_string();
        let target = if target.is_empty() { "/".to_string() } else { target };
        for (dev, mp, _) in read_mounts() {
            let norm = mp.trim_end_matches('/');
            let norm = if norm.is_empty() { "/" } else { norm };
            if norm == target {
                return Some(dev);
            }
        }
        None
    }

    fn by_dir_lookup(by_dir: &str, device_path: &str) -> Option<String> {
        let real_dev = fs::canonicalize(device_path).ok()?;
        let rd = fs::read_dir(by_dir).ok()?;
        for entry in rd.flatten() {
            if let Ok(target) = fs::canonicalize(entry.path()) {
                if target == real_dev {
                    return Some(entry.file_name().to_string_lossy().replace("\\x20", " "));
                }
            }
        }
        None
    }

    pub fn list_drive_roots() -> Vec<PathBuf> {
        let mut roots = Vec::new();
        let mut seen = HashSet::new();
        for (dev, mp, fstype) in read_mounts() {
            if VIRTUAL_FS.contains(&fstype.as_str()) {
                continue;
            }
            if !MOUNT_PREFIXES.iter().any(|p| mp.starts_with(p)) {
                continue;
            }
            if !dev.starts_with("/dev/") && !fstype.starts_with("fuse") {
                continue;
            }
            let p = PathBuf::from(&mp);
            if p.is_dir() && seen.insert(mp) {
                roots.push(p);
            }
        }
        roots
    }

    pub fn volume_label(root: &Path) -> String {
        if let Some(dev) = device_for_mount(root) {
            if let Some(lbl) = by_dir_lookup("/dev/disk/by-label", &dev) {
                return lbl;
            }
        }
        root.file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default()
    }

    pub fn volume_serial(root: &Path) -> String {
        if let Some(dev) = device_for_mount(root) {
            if let Some(uid) = by_dir_lookup("/dev/disk/by-uuid", &dev) {
                return uid;
            }
        }
        String::new()
    }
}

#[cfg(target_os = "linux")]
pub(crate) fn linux_device_for_mount(root: &Path) -> Option<String> {
    linux::device_for_mount(root)
}

#[cfg(target_os = "linux")]
pub fn list_drive_roots() -> Vec<PathBuf> {
    linux::list_drive_roots()
}

#[cfg(not(any(windows, target_os = "linux")))]
pub fn list_drive_roots() -> Vec<PathBuf> {
    let mut roots = Vec::new();
    let p = Path::new("/Volumes");
    if let Ok(rd) = fs::read_dir(p) {
        for entry in rd.flatten() {
            let child = entry.path();
            if child.is_dir() && !child.is_symlink() {
                roots.push(child);
            }
        }
    }
    roots
}

#[cfg(windows)]
pub fn volume_label(root: &Path) -> String {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::GetVolumeInformationW;

    let wide: Vec<u16> = root.as_os_str().encode_wide().chain(Some(0)).collect();
    let mut buf = [0u16; 261];
    let ok = unsafe {
        GetVolumeInformationW(
            wide.as_ptr(),
            buf.as_mut_ptr(),
            buf.len() as u32,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            0,
        )
    };
    if ok == 0 {
        return String::new();
    }
    let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    String::from_utf16_lossy(&buf[..len])
}

#[cfg(target_os = "linux")]
pub fn volume_label(root: &Path) -> String {
    linux::volume_label(root)
}

#[cfg(not(any(windows, target_os = "linux")))]
pub fn volume_label(root: &Path) -> String {
    root.file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default()
}

#[cfg(windows)]
pub fn volume_serial(root: &Path) -> String {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::GetVolumeInformationW;

    let wide: Vec<u16> = root.as_os_str().encode_wide().chain(Some(0)).collect();
    let mut serial = 0u32;
    let ok = unsafe {
        GetVolumeInformationW(
            wide.as_ptr(),
            std::ptr::null_mut(),
            0,
            &mut serial,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            0,
        )
    };
    if ok == 0 {
        String::new()
    } else {
        format!("{serial:08X}")
    }
}

#[cfg(target_os = "linux")]
pub fn volume_serial(root: &Path) -> String {
    linux::volume_serial(root)
}

#[cfg(not(any(windows, target_os = "linux")))]
pub fn volume_serial(_root: &Path) -> String {
    String::new()
}

pub fn find_connected(config: &Config, extra_roots: &[PathBuf]) -> HashMap<String, PathBuf> {
    let known: HashSet<&str> = config.devices.iter().map(|d| d.id.as_str()).collect();
    let mut found = HashMap::new();
    for root in list_drive_roots().into_iter().chain(extra_roots.iter().cloned()) {
        if let Some(ident) = read_identity(&root) {
            if known.contains(ident.id.as_str()) {
                found.entry(ident.id).or_insert(root);
            }
        }
    }
    found
}

#[cfg(windows)]
pub fn find_unknown(config: &Config) -> Vec<PathBuf> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::GetDriveTypeW;

    let system = std::env::var("SystemDrive")
        .unwrap_or_else(|_| "C:".to_string())
        .to_uppercase();
    let known: HashSet<&str> = config.devices.iter().map(|d| d.id.as_str()).collect();
    let mut unknown = Vec::new();
    for root in list_drive_roots() {
        let s = root.to_string_lossy().to_uppercase();
        if s.starts_with(&system) {
            continue;
        }
        let wide: Vec<u16> = root.as_os_str().encode_wide().chain(Some(0)).collect();
        let dtype = unsafe { GetDriveTypeW(wide.as_ptr()) };
        if !matches!(dtype, 2 | 3) {
            continue;
        }
        if let Some(ident) = read_identity(&root) {
            if known.contains(ident.id.as_str()) {
                continue;
            }
        }
        let Ok(mut rd) = fs::read_dir(&root) else {
            continue;
        };
        if rd.next().is_none() && volume_serial(&root).is_empty() {
            continue;
        }
        unknown.push(root);
    }
    unknown
}

#[cfg(target_os = "linux")]
pub fn find_unknown(config: &Config) -> Vec<PathBuf> {
    let known: HashSet<&str> = config.devices.iter().map(|d| d.id.as_str()).collect();
    let mut unknown = Vec::new();
    for root in list_drive_roots() {
        if let Some(ident) = read_identity(&root) {
            if known.contains(ident.id.as_str()) {
                continue;
            }
        }
        if fs::read_dir(&root).is_ok() {
            unknown.push(root);
        }
    }
    unknown
}

#[cfg(not(any(windows, target_os = "linux")))]
pub fn find_unknown(_config: &Config) -> Vec<PathBuf> {
    Vec::new()
}

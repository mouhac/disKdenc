//! Opérations fichiers sécurisées : chemins longs Windows (\\?\), copie atomique + BLAKE3 + fsync, corbeille.

use std::cell::RefCell;
use std::fs::{self, File, FileTimes, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use chrono::{Duration, Local, NaiveDateTime};

use crate::error::{DiskdencError, Result};

pub const APP_DIR: &str = ".diskdenc";
pub const TRASH_DIR: &str = "corbeille";
pub const TMP_SUFFIX: &str = ".diskdenc-tmp";
pub const DEFAULT_CHUNK_SIZE: usize = 4 * 1024 * 1024; // 4 Mo (débit séquentiel optimal sur SSD/SD/USB 3)
pub const FSYNC_THRESHOLD: u64 = 16 * 1024 * 1024; // fsync uniquement sur gros fichiers (>= 16 Mo)

thread_local! {
    /// Tampon I/O réutilisé par thread : évite d'allouer/zéroter plusieurs Mo sur chaque petit fichier.
    static IO_BUF: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) };
}

fn with_io_buf<R>(desired: usize, f: impl FnOnce(&mut [u8]) -> R) -> R {
    IO_BUF.with(|cell| {
        let mut buf = cell.borrow_mut();
        let cap = desired.clamp(64 * 1024, DEFAULT_CHUNK_SIZE);
        if buf.len() < cap {
            buf.resize(cap, 0);
        }
        f(&mut buf[..cap])
    })
}

fn open_sequential_read(path: &Path, size_hint: u64) -> std::io::Result<File> {
    #[cfg(windows)]
    {
        if size_hint >= 1024 * 1024 {
            use std::os::windows::fs::OpenOptionsExt;
            const FILE_FLAG_SEQUENTIAL_SCAN: u32 = 0x0800_0000;
            return OpenOptions::new()
                .read(true)
                .custom_flags(FILE_FLAG_SEQUENTIAL_SCAN)
                .open(path);
        }
    }
    let _ = size_hint;
    OpenOptions::new().read(true).open(path)
}

/// Préfixe `\\?\` sous Windows pour prendre en charge les chemins > 260 caractères.
pub fn long_path(path: &Path) -> PathBuf {
    let abs = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir()
            .map(|cwd| cwd.join(path))
            .unwrap_or_else(|_| path.to_path_buf())
    };
    #[cfg(windows)]
    {
        let s = abs.to_string_lossy();
        if s.starts_with(r"\\?\") {
            return abs;
        }
        let cleaned = normalize_win_slashes(&s);
        if let Some(rest) = cleaned.strip_prefix(r"\\") {
            return PathBuf::from(format!(r"\\?\UNC\{rest}"));
        }
        PathBuf::from(format!(r"\\?\{cleaned}"))
    }
    #[cfg(not(windows))]
    {
        abs
    }
}

#[cfg(windows)]
fn normalize_win_slashes(s: &str) -> String {
    let replaced = s.replace('/', "\\");
    let mut parts: Vec<&str> = Vec::new();
    let is_unc = replaced.starts_with(r"\\");
    let prefix = if is_unc { r"\\" } else { "" };
    let body = if is_unc { &replaced[2..] } else { &replaced };
    for comp in body.split('\\') {
        match comp {
            "" | "." => {}
            ".." => {
                if parts.len() > 1 {
                    parts.pop();
                }
            }
            other => parts.push(other),
        }
    }
    let mut out = format!("{prefix}{}", parts.join("\\"));
    // Conserve le backslash final d'une racine de lecteur ("C:" -> "C:\")
    if !is_unc && out.len() == 2 && out.as_bytes()[1] == b':' {
        out.push('\\');
    }
    out
}

/// Joint une racine et un chemin relatif au format POSIX ("a/b/c.txt") en chemin système long.
pub fn join_rel(root: &Path, rel: &str) -> PathBuf {
    let mut p = long_path(root);
    for seg in rel.split('/').filter(|s| !s.is_empty()) {
        p.push(seg);
    }
    p
}

#[cfg(windows)]
pub fn make_hidden(path: &Path) {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::{SetFileAttributesW, FILE_ATTRIBUTE_HIDDEN};

    let wide: Vec<u16> = path.as_os_str().encode_wide().chain(Some(0)).collect();
    unsafe {
        SetFileAttributesW(wide.as_ptr(), FILE_ATTRIBUTE_HIDDEN);
    }
}

#[cfg(not(windows))]
pub fn make_hidden(_path: &Path) {}

pub fn app_dir(root: &Path) -> Result<PathBuf> {
    let p = join_rel(root, APP_DIR);
    if !p.is_dir() {
        fs::create_dir_all(&p)?;
        make_hidden(&p);
    }
    Ok(p)
}

pub fn clear_readonly(path: &Path) {
    if let Ok(meta) = fs::metadata(path) {
        let mut perms = meta.permissions();
        if perms.readonly() {
            perms.set_readonly(false);
            let _ = fs::set_permissions(path, perms);
        }
    }
}

/// Hash BLAKE3 haute vitesse (SIMD) d'un fichier avec tampon réutilisé par thread.
pub fn file_hash(path: &Path) -> Result<blake3::Hash> {
    let size_hint = fs::metadata(path).map(|m| m.len()).unwrap_or(DEFAULT_CHUNK_SIZE as u64);
    let mut file = open_sequential_read(path, size_hint)?;
    let mut hasher = blake3::Hasher::new();
    let chunk = (size_hint as usize).clamp(64 * 1024, DEFAULT_CHUNK_SIZE);
    with_io_buf(chunk, |buf| -> Result<()> {
        loop {
            let n = file.read(buf)?;
            if n == 0 {
                break;
            }
            hasher.update(&buf[..n]);
        }
        Ok(())
    })?;
    Ok(hasher.finalize())
}

pub fn file_hash_hex(path: &Path) -> Result<String> {
    Ok(file_hash(path)?.to_hex().to_string())
}

pub fn mtime_ns_of(meta: &fs::Metadata) -> i64 {
    let modified = meta.modified().unwrap_or(UNIX_EPOCH);
    match modified.duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_nanos().min(i64::MAX as u128) as i64,
        Err(e) => -(e.duration().as_nanos().min(i64::MAX as u128) as i64),
    }
}

/// Copie atomique streamée avec hash BLAKE3 à la volée, tampon réutilisé, `fsync` intelligent,
/// progression par bloc et arrêt en cours de fichier.
pub fn safe_copy(
    src: &Path,
    dst: &Path,
    verify: bool,
    before_replace: Option<&mut dyn FnMut() -> Result<()>>,
    on_chunk: Option<&mut dyn FnMut(u64)>,
    should_stop: Option<&dyn Fn() -> bool>,
) -> Result<u64> {
    safe_copy_inner(src, dst, verify, true, before_replace, on_chunk, should_stop)
}

/// Variante haute performance quand le dossier parent a déjà été pré-créé en lot.
pub fn safe_copy_precreated(
    src: &Path,
    dst: &Path,
    verify: bool,
    before_replace: Option<&mut dyn FnMut() -> Result<()>>,
    on_chunk: Option<&mut dyn FnMut(u64)>,
    should_stop: Option<&dyn Fn() -> bool>,
) -> Result<u64> {
    safe_copy_inner(src, dst, verify, false, before_replace, on_chunk, should_stop)
}

fn safe_copy_inner(
    src: &Path,
    dst: &Path,
    verify: bool,
    ensure_parent: bool,
    before_replace: Option<&mut dyn FnMut() -> Result<()>>,
    mut on_chunk: Option<&mut dyn FnMut(u64)>,
    should_stop: Option<&dyn Fn() -> bool>,
) -> Result<u64> {
    let parent = dst.parent().ok_or_else(|| {
        DiskdencError::Validation(format!("Chemin de destination sans parent : {}", dst.display()))
    })?;
    if ensure_parent {
        fs::create_dir_all(parent)?;
    }

    let file_name = dst
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_else(|| "fichier".to_string());
    let tmp = parent.join(format!(".{file_name}{TMP_SUFFIX}"));

    let copy_result: Result<u64> = (|| {
        let mut fsrc = open_sequential_read(src, DEFAULT_CHUNK_SIZE as u64)?;
        let src_meta = fsrc.metadata()?;
        let expected_size = src_meta.len();
        let mut times = FileTimes::new();
        if let Ok(m) = src_meta.modified() {
            times = times.set_modified(m);
        }
        if let Ok(a) = src_meta.accessed() {
            times = times.set_accessed(a);
        }

        let mut fdst = match File::create(&tmp) {
            Ok(f) => f,
            Err(_) => {
                // Fichier temporaire résiduel (éventuellement lecture seule) ou dossier absent
                let _ = fs::create_dir_all(parent);
                clear_readonly(&tmp);
                let _ = fs::remove_file(&tmp);
                File::create(&tmp)?
            }
        };

        let mut hasher = if verify { Some(blake3::Hasher::new()) } else { None };
        let mut written: u64 = 0;
        let chunk = if expected_size >= FSYNC_THRESHOLD {
            DEFAULT_CHUNK_SIZE // 4 Mo sur gros fichiers (>= 16 Mo)
        } else {
            (expected_size as usize).clamp(64 * 1024, 1024 * 1024)
        };

        with_io_buf(chunk, |buf| -> Result<()> {
            loop {
                if let Some(stop) = should_stop {
                    if stop() {
                        return Err(DiskdencError::Interrupted);
                    }
                }
                let n = fsrc.read(buf)?;
                if n == 0 {
                    break;
                }
                fdst.write_all(&buf[..n])?;
                if let Some(h) = hasher.as_mut() {
                    h.update(&buf[..n]);
                }
                written += n as u64;
                if let Some(cb) = on_chunk.as_deref_mut() {
                    cb(n as u64);
                }
            }
            Ok(())
        })?;

        fdst.flush()?;
        if expected_size >= FSYNC_THRESHOLD {
            let _ = fdst.sync_all();
        }
        let _ = fdst.set_times(times);
        let tmp_size = fdst.metadata().map(|m| m.len()).unwrap_or(written);
        drop(fdst);
        let final_src_size = fsrc.metadata().map(|m| m.len()).unwrap_or(expected_size);
        drop(fsrc);

        if written != final_src_size || tmp_size != final_src_size || final_src_size != expected_size {
            return Err(DiskdencError::Io(std::io::Error::new(
                std::io::ErrorKind::Other,
                format!("taille différente après la copie de {}", src.display()),
            )));
        }

        if let Some(h) = hasher {
            let src_digest = h.finalize();
            let tmp_digest = file_hash(&tmp)?;
            if tmp_digest != src_digest {
                return Err(DiskdencError::Io(std::io::Error::new(
                    std::io::ErrorKind::Other,
                    format!("contenu différent après la copie de {}", src.display()),
                )));
            }
        }

        if dst.exists() {
            clear_readonly(dst);
            if let Some(hook) = before_replace {
                hook()?;
            }
        }
        // Sur Windows, fs::rename ne remplace pas toujours un fichier existant s'il reste en place.
        #[cfg(windows)]
        {
            if dst.exists() {
                clear_readonly(dst);
                fs::remove_file(dst)?;
            }
        }
        fs::rename(&tmp, dst)?;
        Ok(final_src_size)
    })();

    if copy_result.is_err() {
        clear_readonly(&tmp);
        let _ = fs::remove_file(&tmp);
    }
    copy_result
}

pub fn remove_empty_parents(root: &Path, rel: &str) {
    let mut parts: Vec<&str> = rel.split('/').filter(|s| !s.is_empty()).collect();
    if !parts.is_empty() {
        parts.pop();
    }
    while !parts.is_empty() {
        let dir = join_rel(root, &parts.join("/"));
        if fs::remove_dir(&dir).is_err() {
            break;
        }
        parts.pop();
    }
}

pub fn move_file(root: &Path, src_rel: &str, dst_rel: &str) -> Result<()> {
    let src = join_rel(root, src_rel);
    let dst = join_rel(root, dst_rel);
    let same_ci = cfg!(windows)
        && src.to_string_lossy().to_lowercase() == dst.to_string_lossy().to_lowercase();
    if dst.exists() && !same_ci {
        return Err(DiskdencError::Io(std::io::Error::new(
            std::io::ErrorKind::AlreadyExists,
            format!("{dst_rel} existe déjà"),
        )));
    }
    if let Some(parent) = dst.parent() {
        fs::create_dir_all(parent)?;
    }
    fs::rename(&src, &dst)?;
    remove_empty_parents(root, src_rel);
    Ok(())
}

pub fn move_to_trash(root: &Path, rel: &str, stamp: &str) -> Result<PathBuf> {
    let src = join_rel(root, rel);
    clear_readonly(&src);
    let base_trash = app_dir(root)?.join(TRASH_DIR).join(stamp);
    let mut dst = base_trash.clone();
    for seg in rel.split('/').filter(|s| !s.is_empty()) {
        dst.push(seg);
    }
    if dst.exists() {
        let alt = conflict_name(rel, "copie", |cand| {
            let mut p = base_trash.clone();
            for seg in cand.split('/').filter(|s| !s.is_empty()) {
                p.push(seg);
            }
            p.exists()
        });
        dst = base_trash;
        for seg in alt.split('/').filter(|s| !s.is_empty()) {
            dst.push(seg);
        }
    }
    if let Some(parent) = dst.parent() {
        fs::create_dir_all(parent)?;
    }
    fs::rename(&src, &dst)?;
    remove_empty_parents(root, rel);
    Ok(dst)
}

pub fn trash_path(root: &Path) -> PathBuf {
    join_rel(root, APP_DIR).join(TRASH_DIR)
}

pub fn trash_usage(root: &Path) -> (u64, u64) {
    let base = trash_path(root);
    if !base.is_dir() {
        return (0, 0);
    }
    let mut count = 0u64;
    let mut size = 0u64;
    let mut stack = vec![base];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let Ok(ft) = entry.file_type() else {
                continue;
            };
            if ft.is_dir() {
                stack.push(entry.path());
            } else if ft.is_file() {
                if let Ok(m) = entry.metadata() {
                    size += m.len();
                    count += 1;
                }
            }
        }
    }
    (count, size)
}

fn remove_tree_force(path: &Path) -> Result<()> {
    if !path.exists() {
        return Ok(());
    }
    let mut dirs = Vec::new();
    let mut stack = vec![path.to_path_buf()];
    while let Some(cur) = stack.pop() {
        clear_readonly(&cur);
        if cur.is_dir() {
            dirs.push(cur.clone());
            if let Ok(rd) = fs::read_dir(&cur) {
                for entry in rd.flatten() {
                    stack.push(entry.path());
                }
            }
        } else {
            fs::remove_file(&cur)?;
        }
    }
    for dir in dirs.into_iter().rev() {
        clear_readonly(&dir);
        fs::remove_dir(&dir)?;
    }
    Ok(())
}

pub fn empty_trash(root: &Path) -> Result<()> {
    let path = trash_path(root);
    if path.is_dir() {
        remove_tree_force(&path)?;
    }
    Ok(())
}

pub fn purge_trash(root: &Path, days: i64, now: Option<NaiveDateTime>) -> Result<usize> {
    let limit = now.unwrap_or_else(|| Local::now().naive_local()) - Duration::days(days);
    let path = trash_path(root);
    if !path.is_dir() {
        return Ok(0);
    }
    let mut removed = 0;
    for entry in fs::read_dir(&path)? {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy().into_owned();
        let Ok(when) = NaiveDateTime::parse_from_str(&name, "%Y-%m-%d_%H%M%S") else {
            continue;
        };
        if when < limit {
            remove_tree_force(&entry.path())?;
            removed += 1;
        }
    }
    Ok(removed)
}

pub fn conflict_name<F: Fn(&str) -> bool>(rel: &str, label: &str, exists: F) -> String {
    let (folder, name) = match rel.rsplit_once('/') {
        Some((f, n)) => (Some(f), n),
        None => (None, rel),
    };
    let (stem, dot_ext) = match name.rsplit_once('.') {
        Some((s, e)) if !s.is_empty() => (s, format!(".{e}")),
        _ => (name, String::new()),
    };
    let mut n = 1usize;
    loop {
        let suffix = if n == 1 {
            format!(" ({label})")
        } else {
            format!(" ({label} {n})")
        };
        let file = format!("{stem}{suffix}{dot_ext}");
        let candidate = match folder {
            Some(f) => format!("{f}/{file}"),
            None => file,
        };
        if !exists(&candidate) {
            return candidate;
        }
        n += 1;
    }
}

/// Espace disque disponible (octets) sur le volume contenant `path`.
pub fn free_space(path: &Path) -> Result<u64> {
    #[cfg(windows)]
    {
        use std::os::windows::ffi::OsStrExt;
        use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;

        let target = long_path(path);
        let wide: Vec<u16> = target.as_os_str().encode_wide().chain(Some(0)).collect();
        let mut free_avail = 0u64;
        let mut total = 0u64;
        let mut total_free = 0u64;
        let ok = unsafe {
            GetDiskFreeSpaceExW(
                wide.as_ptr(),
                &mut free_avail,
                &mut total,
                &mut total_free,
            )
        };
        if ok == 0 {
            return Err(DiskdencError::Io(std::io::Error::last_os_error()));
        }
        Ok(free_avail)
    }
    #[cfg(unix)]
    {
        use std::ffi::CString;
        use std::os::unix::ffi::OsStrExt;

        let cpath = CString::new(path.as_os_str().as_bytes()).map_err(|e| {
            DiskdencError::Validation(format!("Chemin invalide : {e}"))
        })?;
        let mut stat: libc::statvfs = unsafe { std::mem::zeroed() };
        let res = unsafe { libc::statvfs(cpath.as_ptr(), &mut stat) };
        if res != 0 {
            return Err(DiskdencError::Io(std::io::Error::last_os_error()));
        }
        Ok((stat.f_bavail as u64).saturating_mul(stat.f_frsize as u64))
    }
    #[cfg(not(any(windows, unix)))]
    {
        let _ = path;
        Ok(u64::MAX)
    }
}

pub fn now_stamp() -> String {
    Local::now().format("%Y-%m-%d_%H%M%S").to_string()
}

pub fn now_iso() -> String {
    Local::now().format("%Y-%m-%dT%H:%M:%S").to_string()
}

pub fn system_time_to_ns(t: SystemTime) -> i64 {
    match t.duration_since(UNIX_EPOCH) {
        Ok(d) => d.as_nanos().min(i64::MAX as u128) as i64,
        Err(e) => -(e.duration().as_nanos().min(i64::MAX as u128) as i64),
    }
}

//! Extension Python native (PyO3) exposant le backend Rust `diskdenc-core` à l'UI PySide6 et à Python.

use std::path::{Path, PathBuf};

use chrono::NaiveDateTime;
use pyo3::exceptions::{PyFileExistsError, PyFileNotFoundError, PyInterruptedError, PyOSError, PyPermissionError};
use pyo3::prelude::*;

use diskdenc_core::error::DiskdencError;
use diskdenc_core::executor::{execute_copies_parallel, CopyJob};
use diskdenc_core::models::{FileEntry, Side};
use diskdenc_core::{device, eject, fsutil, matcher, scanner, VERSION};

fn to_py_err(err: DiskdencError) -> PyErr {
    match err {
        DiskdencError::Interrupted => PyInterruptedError::new_err(err.to_string()),
        DiskdencError::Io(ref io_err) => match io_err.kind() {
            std::io::ErrorKind::NotFound => PyFileNotFoundError::new_err(io_err.to_string()),
            std::io::ErrorKind::PermissionDenied => PyPermissionError::new_err(io_err.to_string()),
            std::io::ErrorKind::AlreadyExists => PyFileExistsError::new_err(io_err.to_string()),
            _ => PyOSError::new_err(io_err.to_string()),
        },
        other => PyOSError::new_err(other.to_string()),
    }
}

/// Informations sur le moteur Rust actif.
#[pyfunction]
fn backend_info() -> String {
    let platform = if cfg!(windows) {
        "Win32 natif"
    } else if cfg!(target_os = "linux") {
        "Linux natif"
    } else {
        "natif"
    };
    format!("Rust (diskdenc-core {VERSION} · BLAKE3 parallèle + {platform})")
}

/// Hash BLAKE3 natif (libère le GIL).
#[pyfunction]
fn file_hash_blake3(py: Python<'_>, path: &str) -> PyResult<String> {
    let p = PathBuf::from(path);
    py.allow_threads(|| fsutil::file_hash_hex(&p))
        .map_err(to_py_err)
}

/// Parcours ultra-rapide d'un dossier en Rust (libère le GIL entre les callbacks).
/// Renvoie `(files: list[(key, path, size, mtime_ns)], unreadable: list[str])`.
#[pyfunction]
#[pyo3(signature = (root, ignore, exclude=vec![], progress=None, should_stop=None))]
fn scan_dir(
    py: Python<'_>,
    root: &str,
    ignore: Vec<String>,
    exclude: Vec<String>,
    progress: Option<Py<PyAny>>,
    should_stop: Option<Py<PyAny>>,
) -> PyResult<(Vec<(String, String, u64, i64)>, Vec<String>)> {
    let root_path = PathBuf::from(root);

    let res = py.allow_threads(move || {
        let mut prog_cb = |n: usize| {
            if let Some(ref cb) = progress {
                Python::with_gil(|py| {
                    let _ = cb.call1(py, (n,));
                });
            }
        };
        let stop_cb = || -> bool {
            if let Some(ref cb) = should_stop {
                Python::with_gil(|py| {
                    cb.call0(py)
                        .and_then(|v| v.is_truthy(py))
                        .unwrap_or(false)
                })
            } else {
                false
            }
        };
        scanner::scan(
            &root_path,
            &ignore,
            &exclude,
            Some(&mut prog_cb),
            Some(&stop_cb),
        )
    });

    let scanned = res.map_err(to_py_err)?;
    let files = scanned
        .files
        .into_iter()
        .map(|(k, e)| (k, e.path, e.size, e.mtime_ns))
        .collect();
    Ok((files, scanned.unreadable))
}

/// Copie atomique streamée avec BLAKE3 à la volée, fsync, progression intra-fichier et arrêt immédiat.
#[pyfunction]
#[pyo3(signature = (src, dst, verify=true, before_replace=None, on_chunk=None, should_stop=None))]
fn safe_copy_file(
    py: Python<'_>,
    src: &str,
    dst: &str,
    verify: bool,
    before_replace: Option<Py<PyAny>>,
    on_chunk: Option<Py<PyAny>>,
    should_stop: Option<Py<PyAny>>,
) -> PyResult<u64> {
    let src_p = PathBuf::from(src);
    let dst_p = PathBuf::from(dst);

    let res = py.allow_threads(move || {
        let mut before_fn = || -> diskdenc_core::error::Result<()> {
            if let Some(ref cb) = before_replace {
                Python::with_gil(|py| {
                    cb.call0(py).map_err(|e| {
                        DiskdencError::Io(std::io::Error::new(
                            std::io::ErrorKind::Other,
                            e.to_string(),
                        ))
                    })?;
                    Ok(())
                })
            } else {
                Ok(())
            }
        };
        let mut chunk_fn = |delta: u64| {
            if let Some(ref cb) = on_chunk {
                Python::with_gil(|py| {
                    let _ = cb.call1(py, (delta,));
                });
            }
        };
        let stop_fn = || -> bool {
            if let Some(ref cb) = should_stop {
                Python::with_gil(|py| {
                    cb.call0(py)
                        .and_then(|v| v.is_truthy(py))
                        .unwrap_or(false)
                })
            } else {
                false
            }
        };

        fsutil::safe_copy(
            &src_p,
            &dst_p,
            verify,
            Some(&mut before_fn),
            Some(&mut chunk_fn),
            Some(&stop_fn),
        )
    });

    res.map_err(to_py_err)
}

#[pyfunction]
fn trash_usage_dir(py: Python<'_>, root: &str) -> (u64, u64) {
    let p = PathBuf::from(root);
    py.allow_threads(|| fsutil::trash_usage(&p))
}

#[pyfunction]
fn empty_trash_dir(py: Python<'_>, root: &str) -> PyResult<()> {
    let p = PathBuf::from(root);
    py.allow_threads(|| fsutil::empty_trash(&p)).map_err(to_py_err)
}

#[pyfunction]
#[pyo3(signature = (root, days, now_iso=None))]
fn purge_trash_dir(
    py: Python<'_>,
    root: &str,
    days: i64,
    now_iso: Option<&str>,
) -> PyResult<usize> {
    let p = PathBuf::from(root);
    let now = now_iso.and_then(|s| NaiveDateTime::parse_from_str(s, "%Y-%m-%dT%H:%M:%S").ok());
    py.allow_threads(|| fsutil::purge_trash(&p, days, now))
        .map_err(to_py_err)
}

#[pyfunction]
fn move_file_rel(root: &str, src_rel: &str, dst_rel: &str) -> PyResult<()> {
    fsutil::move_file(Path::new(root), src_rel, dst_rel).map_err(to_py_err)
}

#[pyfunction]
fn move_to_trash_rel(root: &str, rel: &str, stamp: &str) -> PyResult<String> {
    fsutil::move_to_trash(Path::new(root), rel, stamp)
        .map(|p| p.to_string_lossy().into_owned())
        .map_err(to_py_err)
}

/// Recherche des dossiers jumeaux en Rust (libère le GIL).
/// Renvoie list[(device_folder, pc_path, score, common, device_files, reason)].
#[pyfunction]
#[pyo3(signature = (device_root, folders, pc_roots=None, ignore=vec![], should_stop=None))]
fn find_twin_matches(
    py: Python<'_>,
    device_root: &str,
    folders: Vec<String>,
    pc_roots: Option<Vec<String>>,
    ignore: Vec<String>,
    should_stop: Option<Py<PyAny>>,
) -> Vec<(String, Option<String>, f64, usize, usize, String)> {
    let dev_p = PathBuf::from(device_root);
    let roots = pc_roots.map(|v| v.into_iter().map(PathBuf::from).collect());

    let res = py.allow_threads(move || {
        let stop_fn = || -> bool {
            if let Some(ref cb) = should_stop {
                Python::with_gil(|py| {
                    cb.call0(py)
                        .and_then(|v| v.is_truthy(py))
                        .unwrap_or(false)
                })
            } else {
                false
            }
        };
        matcher::find_matches(&dev_p, &folders, roots, &ignore, Some(&stop_fn))
    });

    res.into_iter()
        .map(|s| {
            (
                s.device_folder,
                s.pc_path,
                s.score,
                s.common,
                s.device_files,
                s.reason,
            )
        })
        .collect()
}

#[pyfunction]
fn normalize_name(name: &str) -> String {
    matcher::normalize(name)
}

#[pyfunction]
fn list_drive_roots_native() -> Vec<String> {
    device::list_drive_roots()
        .into_iter()
        .map(|p| p.to_string_lossy().into_owned())
        .collect()
}

#[pyfunction]
fn volume_label_native(root: &str) -> String {
    device::volume_label(Path::new(root))
}

#[pyfunction]
fn volume_serial_native(root: &str) -> String {
    device::volume_serial(Path::new(root))
}

#[pyfunction]
fn can_eject_native(py: Python<'_>, root: &str) -> bool {
    let r = root.to_string();
    py.allow_threads(|| eject::can_eject(&r))
}

#[pyfunction]
fn eject_native(py: Python<'_>, root: &str) -> Option<String> {
    let r = root.to_string();
    py.allow_threads(|| eject::eject(&r))
}

/// Exécute tout un lot de copies en parallèle dans Rust (zéro boucle Python, 6 threads sur petits fichiers, 2 sur gros).
/// `jobs` : list[(src_is_pc: bool, src_rel: str, dst_is_pc: bool, dst_rel: str,
///               expected_size: Optional[int], expected_mtime_ns: Optional[int], size: int, check: bool)]
/// Renvoie `(copied_to_device, copied_to_pc, trashed, bytes_copied, errors, cancelled, aborted)`.
#[pyfunction]
#[pyo3(signature = (jobs, pc_root, dev_root, verify, stamp, base_done, grand_total, progress=None, should_stop=None))]
#[allow(clippy::too_many_arguments)]
fn copy_batch_parallel(
    py: Python<'_>,
    jobs: Vec<(bool, String, bool, String, Option<u64>, Option<i64>, u64, bool)>,
    pc_root: &str,
    dev_root: &str,
    verify: bool,
    stamp: &str,
    base_done: u64,
    grand_total: u64,
    progress: Option<Py<PyAny>>,
    should_stop: Option<Py<PyAny>>,
) -> (u64, u64, u64, u64, Vec<(String, String)>, bool, bool) {
    let rust_jobs: Vec<CopyJob> = jobs
        .into_iter()
        .map(|(src_pc, src_rel, dst_pc, dst_rel, exp_sz, exp_mt, size, check)| {
            let expected = match (exp_sz, exp_mt) {
                (Some(sz), Some(mt)) => Some(FileEntry::new(dst_rel.clone(), sz, mt)),
                _ => None,
            };
            CopyJob {
                src_side: if src_pc { Side::Pc } else { Side::Device },
                src_rel,
                dst_side: if dst_pc { Side::Pc } else { Side::Device },
                dst_rel,
                expected,
                size,
                check,
            }
        })
        .collect();

    let pc_p = PathBuf::from(pc_root);
    let dev_p = PathBuf::from(dev_root);
    let stamp_s = stamp.to_string();

    let report = py.allow_threads(move || {
        let prog_opt = progress.map(|cb| {
            move |done: u64, total: u64, current: Option<&str>| {
                Python::with_gil(|py| {
                    let _ = cb.call1(py, (done, total, current));
                });
            }
        });
        let stop_opt = should_stop.map(|cb| {
            move || -> bool {
                Python::with_gil(|py| {
                    cb.call0(py)
                        .and_then(|v| v.is_truthy(py))
                        .unwrap_or(false)
                })
            }
        });
        execute_copies_parallel(
            &rust_jobs,
            &pc_p,
            &dev_p,
            verify,
            &stamp_s,
            base_done,
            grand_total,
            prog_opt,
            stop_opt,
        )
    });

    (
        report.copied_to_device,
        report.copied_to_pc,
        report.trashed,
        report.bytes_copied,
        report.errors,
        report.cancelled,
        report.aborted,
    )
}

#[pymodule]
fn _diskdenc_rust(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(backend_info, m)?)?;
    m.add_function(wrap_pyfunction!(file_hash_blake3, m)?)?;
    m.add_function(wrap_pyfunction!(scan_dir, m)?)?;
    m.add_function(wrap_pyfunction!(safe_copy_file, m)?)?;
    m.add_function(wrap_pyfunction!(copy_batch_parallel, m)?)?;
    m.add_function(wrap_pyfunction!(trash_usage_dir, m)?)?;
    m.add_function(wrap_pyfunction!(empty_trash_dir, m)?)?;
    m.add_function(wrap_pyfunction!(purge_trash_dir, m)?)?;
    m.add_function(wrap_pyfunction!(move_file_rel, m)?)?;
    m.add_function(wrap_pyfunction!(move_to_trash_rel, m)?)?;
    m.add_function(wrap_pyfunction!(find_twin_matches, m)?)?;
    m.add_function(wrap_pyfunction!(normalize_name, m)?)?;
    m.add_function(wrap_pyfunction!(list_drive_roots_native, m)?)?;
    m.add_function(wrap_pyfunction!(volume_label_native, m)?)?;
    m.add_function(wrap_pyfunction!(volume_serial_native, m)?)?;
    m.add_function(wrap_pyfunction!(can_eject_native, m)?)?;
    m.add_function(wrap_pyfunction!(eject_native, m)?)?;
    Ok(())
}

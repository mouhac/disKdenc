use std::fs::{self, FileTimes};
use std::path::Path;
use std::time::{Duration, UNIX_EPOCH};

use chrono::NaiveDateTime;
use diskdenc_core::config::{Config, Pair};
use diskdenc_core::device::{read_identity, write_identity};
use diskdenc_core::executor::execute;
use diskdenc_core::fsutil::{
    empty_trash, join_rel, purge_trash, trash_usage, APP_DIR, TRASH_DIR,
};
use diskdenc_core::matcher::{find_matches, normalize};
use diskdenc_core::models::{
    Action, ActionKind, Choice, DecisionKind, Mode, Plan, Reason,
};
use diskdenc_core::scanner::DEFAULT_IGNORES;
use diskdenc_core::state::StateStore;
use diskdenc_core::sync::{apply, prepare};
use tempfile::TempDir;

const T0: u64 = 1_700_000_000;

fn default_ignores() -> Vec<String> {
    DEFAULT_IGNORES.iter().map(|s| (*s).to_string()).collect()
}

fn set_mtime(path: &Path, unix_secs: u64) {
    let f = fs::File::options().write(true).open(path).unwrap();
    let t = UNIX_EPOCH + Duration::from_secs(unix_secs);
    f.set_times(FileTimes::new().set_modified(t)).unwrap();
}

fn write_at(root: &Path, rel: &str, text: &str, secs: u64) {
    let p = join_rel(root, rel);
    if let Some(parent) = p.parent() {
        fs::create_dir_all(parent).unwrap();
    }
    fs::write(&p, text).unwrap();
    set_mtime(&p, T0 + secs);
}

fn read_text(root: &Path, rel: &str) -> String {
    fs::read_to_string(join_rel(root, rel)).unwrap()
}

#[test]
fn full_sync_lifecycle_and_safety() {
    let tmp = TempDir::new().unwrap();
    let pc = tmp.path().join("pc");
    let disk = tmp.path().join("disk");
    fs::create_dir_all(&pc).unwrap();
    fs::create_dir_all(&disk).unwrap();
    let dev = disk.join("Backup");

    let mut store = StateStore::open(&tmp.path().join("etat.db")).unwrap();
    let pair = Pair {
        id: "p1".into(),
        name: "Docs".into(),
        device_id: "dev1".into(),
        pc_path: pc.to_string_lossy().into(),
        device_path: "Backup".into(),
        mode: Mode::Both,
        exclude: vec!["cache".into()],
    };
    let ignores = default_ignores();

    write_at(&pc, "a.txt", "bonjour", 10);
    write_at(&pc, "cache/skip.bin", "ignored", 10);
    write_at(&dev, "b.txt", "appareil", 20);

    let sync = prepare(&pair, &disk, &mut store, &ignores, false, None, None).unwrap();
    assert_eq!(sync.plan.actions.len(), 2);
    let report = apply(&sync, &mut store, "dev1", true, 0, None, None).unwrap();
    assert_eq!(report.copied_to_device, 1);
    assert_eq!(report.copied_to_pc, 1);
    assert_eq!(report.status(), "réussie");
    assert_eq!(read_text(&dev, "a.txt"), "bonjour");
    assert_eq!(read_text(&pc, "b.txt"), "appareil");
    assert!(!join_rel(&dev, "cache/skip.bin").exists());

    // Deuxième passe : tout est à jour
    let sync2 = prepare(&pair, &disk, &mut store, &ignores, false, None, None).unwrap();
    assert!(sync2.plan.is_empty());

    // Suppression côté appareil -> jamais automatique, demande une décision
    fs::remove_file(join_rel(&dev, "a.txt")).unwrap();
    let mut sync3 = prepare(&pair, &disk, &mut store, &ignores, false, None, None).unwrap();
    assert!(sync3.plan.actions.is_empty());
    assert_eq!(sync3.plan.decisions.len(), 1);
    assert_eq!(sync3.plan.decisions[0].kind, DecisionKind::DeletedOnDevice);
    sync3.plan.decisions[0].choose(Choice::DeleteOnPc).unwrap();

    let rep3 = apply(&sync3, &mut store, "dev1", true, 0, None, None).unwrap();
    assert_eq!(rep3.trashed, 1);
    assert!(!join_rel(&pc, "a.txt").exists());
    let (trash_count, _) = trash_usage(&pc);
    assert_eq!(trash_count, 1);
    empty_trash(&pc).unwrap();
    assert_eq!(trash_usage(&pc), (0, 0));
}

#[test]
fn rejects_false_move_when_content_differs() {
    let tmp = TempDir::new().unwrap();
    let pc = tmp.path().join("pc");
    let disk = tmp.path().join("disk");
    fs::create_dir_all(&pc).unwrap();
    fs::create_dir_all(&disk).unwrap();

    let mut store = StateStore::open(&tmp.path().join("etat.db")).unwrap();
    let pair = Pair {
        id: "p1".into(),
        name: "Test".into(),
        device_id: "dev1".into(),
        pc_path: pc.to_string_lossy().into(),
        device_path: "Sub".into(),
        mode: Mode::Both,
        exclude: vec![],
    };
    let ignores = default_ignores();

    write_at(&pc, "a.txt", "0123456789", 10);
    let s1 = prepare(&pair, &disk, &mut store, &ignores, false, None, None).unwrap();
    apply(&s1, &mut store, "dev1", true, 0, None, None).unwrap();

    // Supprime a.txt et crée b.txt avec MÊME taille et MÊME date mais contenu différent
    fs::remove_file(join_rel(&pc, "a.txt")).unwrap();
    write_at(&pc, "b.txt", "abcdefghij", 10);

    let s2 = prepare(&pair, &disk, &mut store, &ignores, false, None, None).unwrap();
    assert_eq!(s2.plan.actions.len(), 1);
    assert_eq!(s2.plan.actions[0].kind, ActionKind::CopyToDevice);
    assert_eq!(s2.plan.decisions.len(), 1);
    assert_eq!(s2.plan.decisions[0].kind, DecisionKind::DeletedOnPc);
}

#[test]
fn topological_and_cyclic_moves_succeed() {
    let tmp = TempDir::new().unwrap();
    let pc = tmp.path().join("pc");
    let dev = tmp.path().join("dev");
    fs::create_dir_all(&pc).unwrap();
    fs::create_dir_all(&dev).unwrap();

    // Chaîne a -> b -> c
    write_at(&dev, "a.txt", "AAA", 10);
    write_at(&dev, "b.txt", "BBBB", 10);
    let chain = Plan {
        actions: vec![
            Action {
                kind: ActionKind::MoveOnDevice,
                path: "b.txt".into(),
                size: 3,
                reason: Reason::Moved,
                source_path: Some("a.txt".into()),
                expected: None,
            },
            Action {
                kind: ActionKind::MoveOnDevice,
                path: "c.txt".into(),
                size: 4,
                reason: Reason::Moved,
                source_path: Some("b.txt".into()),
                expected: None,
            },
        ],
        ..Default::default()
    };
    let rep = execute(&chain, &pc, &dev, true, None, None, None).unwrap();
    assert!(rep.errors.is_empty());
    assert_eq!(read_text(&dev, "b.txt"), "AAA");
    assert_eq!(read_text(&dev, "c.txt"), "BBBB");

    // Cycle b <-> c
    let swap = Plan {
        actions: vec![
            Action {
                kind: ActionKind::MoveOnDevice,
                path: "c.txt".into(),
                size: 3,
                reason: Reason::Moved,
                source_path: Some("b.txt".into()),
                expected: None,
            },
            Action {
                kind: ActionKind::MoveOnDevice,
                path: "b.txt".into(),
                size: 4,
                reason: Reason::Moved,
                source_path: Some("c.txt".into()),
                expected: None,
            },
        ],
        ..Default::default()
    };
    let rep2 = execute(&swap, &pc, &dev, true, None, None, None).unwrap();
    assert!(rep2.errors.is_empty());
    assert_eq!(read_text(&dev, "b.txt"), "BBBB");
    assert_eq!(read_text(&dev, "c.txt"), "AAA");
}

#[test]
fn fat32_dst_one_hour_shift_identical_content_no_recopy() {
    let tmp = TempDir::new().unwrap();
    let pc = tmp.path().join("pc");
    let disk = tmp.path().join("disk");
    fs::create_dir_all(&pc).unwrap();
    fs::create_dir_all(&disk).unwrap();

    let mut store = StateStore::open(&tmp.path().join("etat.db")).unwrap();
    let pair = Pair {
        id: "p1".into(),
        name: "Photos".into(),
        device_id: "dev1".into(),
        pc_path: pc.to_string_lossy().into(),
        device_path: "Photos".into(),
        mode: Mode::Both,
        exclude: vec![],
    };
    let ignores = default_ignores();

    write_at(&pc, "img.jpg", "photo-bytes", 10);
    let s1 = prepare(&pair, &disk, &mut store, &ignores, false, None, None).unwrap();
    apply(&s1, &mut store, "dev1", true, 0, None, None).unwrap();

    // Décalage +3600s sur l'appareil (FAT32 heure d'été)
    let dev_file = join_rel(&disk.join("Photos"), "img.jpg");
    set_mtime(&dev_file, T0 + 10 + 3600);

    let s2 = prepare(&pair, &disk, &mut store, &ignores, false, None, None).unwrap();
    assert!(s2.plan.is_empty());
}

#[test]
fn long_paths_purge_trash_config_and_matcher() {
    let tmp = TempDir::new().unwrap();
    // Chemin > 300 caractères
    let pc = tmp.path().join("pc");
    let disk = tmp.path().join("disk");
    fs::create_dir_all(&pc).unwrap();
    fs::create_dir_all(&disk).unwrap();
    let deep = (0..8)
        .map(|i| format!("sous-dossier-numero-{i:02}-avec-un-nom-long"))
        .collect::<Vec<_>>()
        .join("/")
        + "/fichier.txt";
    write_at(&pc, &deep, "profond", 10);

    let mut store = StateStore::open(&tmp.path().join("etat.db")).unwrap();
    let pair = Pair {
        id: "p-long".into(),
        name: "Long".into(),
        device_id: "dev1".into(),
        pc_path: pc.to_string_lossy().into(),
        device_path: "Long".into(),
        mode: Mode::Both,
        exclude: vec![],
    };
    let ignores = default_ignores();
    let s = prepare(&pair, &disk, &mut store, &ignores, false, None, None).unwrap();
    let rep = apply(&s, &mut store, "dev1", true, 0, None, None).unwrap();
    assert!(rep.errors.is_empty());
    assert_eq!(read_text(&disk.join("Long"), &deep), "profond");

    // Purge corbeille
    let trash = tmp.path().join(APP_DIR).join(TRASH_DIR);
    for name in ["2026-01-01_120000", "2026-10-28_120000", "autre"] {
        fs::create_dir_all(trash.join(name)).unwrap();
        fs::write(trash.join(name).join("f.txt"), "x").unwrap();
    }
    let now = NaiveDateTime::parse_from_str("2026-10-29_000000", "%Y-%m-%d_%H%M%S").unwrap();
    assert_eq!(purge_trash(tmp.path(), 30, Some(now)).unwrap(), 1);
    assert!(!trash.join("2026-01-01_120000").exists());
    assert!(trash.join("2026-10-28_120000").exists());

    // Identité & Config (renommage, suppression, reprise JSON corrompu)
    let ident = write_identity(&disk, "Sauvegarde", "disk").unwrap();
    assert_eq!(read_identity(&disk).unwrap().id, ident.id);
    let cfg_path = tmp.path().join("config.json");
    let mut cfg = Config::load(&cfg_path);
    cfg.add_device(ident.id.clone(), "Sauvegarde".into(), "disk".into()).unwrap();
    cfg.rename_device(&ident.id, "Mon Disque").unwrap();
    assert_eq!(cfg.device(&ident.id).unwrap().name, "Mon Disque");
    cfg.save().unwrap();
    let reloaded = Config::load(&cfg_path);
    assert_eq!(reloaded.device(&ident.id).unwrap().name, "Mon Disque");

    // Matcher : normalisation + multi-ensemble
    assert_eq!(normalize("Sen-Makka_Travels"), normalize("sen makka travels"));
    assert_eq!(normalize("Téléchargements"), "telechargements");
    let m_disk = tmp.path().join("m_disk");
    let m_home = tmp.path().join("m_home");
    for i in 0..5 {
        write_at(&m_disk, &format!("Projets/d{i}/index.html"), "x", 10);
    }
    write_at(&m_home, "Projets/index.html", "x", 10);
    let matches = find_matches(
        &m_disk,
        &["Projets".into()],
        Some(vec![m_home]),
        &ignores,
        None,
    );
    assert_eq!(matches[0].common, 1);
}

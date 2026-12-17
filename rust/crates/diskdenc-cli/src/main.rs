//! Interface ligne de commande native en Rust pour disKdenc.

use std::io::{self, Write};
use std::path::PathBuf;
use std::process::ExitCode;

use clap::{Parser, Subcommand};
use diskdenc_core::config::{default_data_dir, Config, Device};
use diskdenc_core::device::{find_connected, read_identity, update_identity_name, write_identity};
use diskdenc_core::eject::eject;
use diskdenc_core::error::{DiskdencError, Result};
use diskdenc_core::fsutil::{empty_trash, trash_usage};
use diskdenc_core::models::{Choice, DecisionKind, Mode, Side};
use diskdenc_core::state::StateStore;
use diskdenc_core::sync::{apply, prepare, PairSync};

#[derive(Parser)]
#[command(
    name = "diskdenc",
    version,
    about = "Synchronise tes dossiers entre le PC et un disque externe ou une carte mémoire (moteur Rust)."
)]
struct Cli {
    /// Dossier des réglages (par défaut %APPDATA%\disKdenc)
    #[arg(long)]
    donnees: Option<PathBuf>,

    #[command(subcommand)]
    cmd: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Liste les appareils enregistrés
    Appareils,
    /// Enregistre un disque ou une carte mémoire
    AjouterAppareil {
        racine: PathBuf,
        #[arg(long)]
        nom: String,
        #[arg(long = "type", default_value = "disque")]
        kind: String,
    },
    /// Renomme un appareil enregistré
    RenommerAppareil {
        appareil: String,
        #[arg(long)]
        nom: String,
    },
    /// Retire un appareil (aucun fichier n'est supprimé)
    SupprimerAppareil { appareil: String },
    /// Relie un dossier du PC à un dossier de l'appareil
    AjouterPaire {
        #[arg(long)]
        appareil: String,
        #[arg(long)]
        pc: PathBuf,
        #[arg(long)]
        cible: String,
        #[arg(long)]
        nom: Option<String>,
        #[arg(long, default_value = "deux-sens")]
        sens: String,
    },
    /// Retire une paire (aucun fichier n'est supprimé)
    SupprimerPaire { paire: String },
    /// Liste les paires de dossiers
    Paires,
    /// Montre ce qui changerait sans rien modifier
    Plan {
        #[arg(long)]
        appareil: Option<String>,
        #[arg(long)]
        racine: Option<PathBuf>,
    },
    /// Synchronise après ta validation
    Synchroniser {
        #[arg(long)]
        appareil: Option<String>,
        #[arg(long)]
        racine: Option<PathBuf>,
        #[arg(long)]
        sans_verification: bool,
    },
    /// Liste les dernières synchronisations
    Historique {
        #[arg(long, default_value_t = 20)]
        nombre: usize,
    },
    /// Éjecte un disque USB ou une carte mémoire en sécurité
    Ejecter { appareil: String },
    /// Affiche ou vide les corbeilles de disKdenc
    Corbeille {
        #[arg(long)]
        vider: bool,
    },
}

fn human_size(n: u64) -> String {
    let mut size = n as f64;
    for unit in ["octets", "Ko", "Mo", "Go"] {
        if size < 1024.0 {
            if unit == "octets" {
                return format!("{n} octets");
            }
            return format!("{size:.1} {unit}").replace('.', ",");
        }
        size /= 1024.0;
    }
    format!("{size:.1} To").replace('.', ",")
}

fn choice_label(kind: DecisionKind, c: Choice) -> &'static str {
    match (kind, c) {
        (_, Choice::Skip) => "Ne rien faire cette fois",
        (DecisionKind::DeletedOnDevice, Choice::CopyToDevice) => "Le recopier sur l'appareil",
        (DecisionKind::DeletedOnDevice, Choice::DeleteOnPc) => {
            "Le retirer aussi du PC (va dans la corbeille)"
        }
        (DecisionKind::DeletedOnPc, Choice::DeleteOnDevice) => {
            "Le retirer de l'appareil (va dans la corbeille)"
        }
        (DecisionKind::DeletedOnPc, Choice::CopyToPc) => "Le remettre sur le PC",
        (DecisionKind::Conflict, Choice::CopyToDevice) => "Garder la version du PC",
        (DecisionKind::Conflict, Choice::CopyToPc) => "Garder la version de l'appareil",
        (DecisionKind::Conflict, Choice::KeepBoth) => "Garder les deux",
        _ => "Autre",
    }
}

fn confirm(prompt: &str) -> bool {
    print!("{prompt}");
    let _ = io::stdout().flush();
    let mut line = String::new();
    if io::stdin().read_line(&mut line).is_err() {
        return false;
    }
    matches!(line.trim().to_lowercase().as_str(), "o" | "oui" | "y" | "yes")
}

fn find_targets(
    config: &Config,
    appareil: Option<&str>,
    racine: Option<&PathBuf>,
) -> Result<Vec<(Device, PathBuf)>> {
    if let Some(root) = racine {
        let ident = read_identity(root).ok_or_else(|| {
            DiskdencError::Sync(format!(
                "Aucun appareil enregistré à cet emplacement : {}",
                root.display()
            ))
        })?;
        let dev = config.device(&ident.id).cloned().ok_or_else(|| {
            DiskdencError::Sync(format!(
                "Aucun appareil enregistré à cet emplacement : {}",
                root.display()
            ))
        })?;
        return Ok(vec![(dev, root.clone())]);
    }
    let connected = find_connected(config, &[]);
    let mut targets: Vec<(Device, PathBuf)> = config
        .devices
        .iter()
        .filter_map(|d| connected.get(&d.id).map(|r| (d.clone(), r.clone())))
        .collect();
    if let Some(wanted_name) = appareil {
        let wanted = config
            .find_device(wanted_name)
            .ok_or_else(|| DiskdencError::Sync(format!("Appareil inconnu : « {wanted_name} ».")))?;
        targets.retain(|(d, _)| d.id == wanted.id);
    }
    if targets.is_empty() {
        return Err(DiskdencError::Sync(
            "Aucun appareil enregistré n'est branché.".to_string(),
        ));
    }
    Ok(targets)
}

fn print_plan(sync: &PairSync) {
    println!("\nPaire « {} » ({})", sync.pair.name, sync.pair.mode.as_str());
    println!("  PC       : {}", sync.pc_root.display());
    println!("  Appareil : {}", sync.dev_root.display());
    if !sync.unreadable.is_empty() {
        println!("  Illisibles laissés de côté : {}", sync.unreadable.join(", "));
    }
    if sync.plan.is_empty() {
        println!("  Tout est à jour.");
        return;
    }
    for (side, title) in [
        (Side::Device, "Du PC vers l'appareil"),
        (Side::Pc, "De l'appareil vers le PC"),
    ] {
        let copies: Vec<_> = sync
            .plan
            .actions
            .iter()
            .filter(|a| a.kind.is_copy() && a.kind.writes_to() == side)
            .collect();
        if !copies.is_empty() {
            let total: u64 = copies.iter().map(|a| a.size).sum();
            println!("  {title} : {} fichier(s) ({})", copies.len(), human_size(total));
            for a in copies.iter().take(15) {
                println!("      + {}", a.path);
            }
            if copies.len() > 15 {
                println!("      ... et {} autres", copies.len() - 15);
            }
        }
    }
    let moves: Vec<_> = sync.plan.actions.iter().filter(|a| !a.kind.is_copy()).collect();
    if !moves.is_empty() {
        println!("  Déplacements (sans recopie) : {}", moves.len());
    }
    if !sync.plan.groups.is_empty() {
        println!("  À décider : {} question(s)", sync.plan.groups.len());
    }
}

fn ask_decisions(sync: &mut PairSync) -> bool {
    let groups = sync.plan.groups.clone();
    for (i, group) in groups.iter().enumerate() {
        let first = &sync.plan.decisions[group.decision_indices[0]];
        let what = match &group.folder {
            Some(f) => format!("Dossier {f}/ ({} fichier(s))", group.decision_indices.len()),
            None => first.path.clone(),
        };
        let title = match group.kind {
            DecisionKind::DeletedOnDevice => "Supprimé de l'appareil, toujours sur le PC",
            DecisionKind::DeletedOnPc => "Supprimé du PC, toujours sur l'appareil",
            DecisionKind::Conflict => "Deux versions différentes",
        };
        println!("\n  [{}/{}] {title} : {what}", i + 1, groups.len());
        let opts = first.options.clone();
        for (n, opt) in opts.iter().enumerate() {
            println!("      {}) {}", n + 1, choice_label(group.kind, *opt));
        }
        loop {
            print!("      Ton choix (numéro, ou a pour abandonner) : ");
            let _ = io::stdout().flush();
            let mut line = String::new();
            if io::stdin().read_line(&mut line).is_err() {
                return false;
            }
            let ans = line.trim().to_lowercase();
            if ans == "a" {
                return false;
            }
            if let Ok(idx) = ans.parse::<usize>() {
                if (1..=opts.len()).contains(&idx) {
                    let chosen = opts[idx - 1];
                    for &di in &group.decision_indices {
                        let _ = sync.plan.decisions[di].choose(chosen);
                    }
                    break;
                }
            }
            println!("      Réponse non comprise.");
        }
    }
    true
}

fn run(cli: Cli) -> Result<()> {
    let data_dir = cli.donnees.unwrap_or_else(default_data_dir);
    let mut config = Config::load(&data_dir.join("config.json"));
    let mut store = StateStore::open(&data_dir.join("etat.db"))?;

    match cli.cmd {
        Command::Appareils => {
            if config.devices.is_empty() {
                println!("Aucun appareil enregistré.");
                return Ok(());
            }
            let connected = find_connected(&config, &[]);
            for dev in &config.devices {
                let state = match connected.get(&dev.id) {
                    Some(r) => format!("branché sur {}", r.display()),
                    None => "non branché".to_string(),
                };
                println!(
                    "- {} ({}) : {state}, {} paire(s)",
                    dev.name,
                    dev.kind,
                    config.pairs_for(&dev.id).len()
                );
            }
        }
        Command::AjouterAppareil { racine, nom, kind } => {
            if !racine.is_dir() {
                return Err(DiskdencError::Sync(format!(
                    "Lecteur ou dossier introuvable : {}",
                    racine.display()
                )));
            }
            let k = if kind == "carte" { "card" } else { "disk" };
            let ident = match read_identity(&racine) {
                Some(i) => i,
                None => write_identity(&racine, &nom, k)?,
            };
            let dev = config.add_device(ident.id, nom, k.to_string())?;
            config.save()?;
            println!("Appareil « {} » enregistré.", dev.name);
        }
        Command::RenommerAppareil { appareil, nom } => {
            let dev = config
                .find_device(&appareil)
                .cloned()
                .ok_or_else(|| DiskdencError::Sync(format!("Appareil inconnu : « {appareil} ».")))?;
            let updated = config.rename_device(&dev.id, &nom)?;
            config.save()?;
            let connected = find_connected(&config, &[]);
            if let Some(root) = connected.get(&dev.id) {
                update_identity_name(root, &updated.name);
            }
            println!("Appareil « {} » renommé en « {} ».", dev.name, updated.name);
        }
        Command::SupprimerAppareil { appareil } => {
            let dev = config
                .find_device(&appareil)
                .cloned()
                .ok_or_else(|| DiskdencError::Sync(format!("Appareil inconnu : « {appareil} ».")))?;
            let removed = config.remove_device(&dev.id);
            for pid in &removed {
                store.forget_pair(pid)?;
            }
            config.save()?;
            println!(
                "Appareil « {} » retiré ({} paire(s)). Aucun fichier n'a été effacé.",
                dev.name,
                removed.len()
            );
        }
        Command::AjouterPaire {
            appareil,
            pc,
            cible,
            nom,
            sens,
        } => {
            let dev = config
                .find_device(&appareil)
                .cloned()
                .ok_or_else(|| DiskdencError::Sync(format!("Appareil inconnu : « {appareil} ».")))?;
            if !pc.is_dir() {
                return Err(DiskdencError::Sync(format!(
                    "Dossier du PC introuvable : {}",
                    pc.display()
                )));
            }
            let pair_name = nom.unwrap_or_else(|| {
                pc.file_name()
                    .map(|n| n.to_string_lossy().into_owned())
                    .unwrap_or_else(|| "Dossier".to_string())
            });
            let pair = config.add_pair(
                pair_name,
                dev.id,
                pc.to_string_lossy().into_owned(),
                cible,
                Mode::from_str_lossy(&sens),
            )?;
            config.save()?;
            println!("Paire « {} » créée.", pair.name);
        }
        Command::SupprimerPaire { paire } => {
            let wanted = paire.to_lowercase();
            let matches: Vec<_> = config
                .pairs
                .iter()
                .filter(|p| p.id == paire || p.name.to_lowercase() == wanted)
                .cloned()
                .collect();
            if matches.is_empty() {
                return Err(DiskdencError::Sync(format!("Paire introuvable : « {paire} ».")));
            }
            if matches.len() > 1 {
                return Err(DiskdencError::Sync(
                    "Plusieurs paires portent ce nom : indique son identifiant.".to_string(),
                ));
            }
            let p = &matches[0];
            config.remove_pair(&p.id);
            store.forget_pair(&p.id)?;
            config.save()?;
            println!("Paire « {} » supprimée. Aucun fichier n'a été effacé.", p.name);
        }
        Command::Paires => {
            if config.pairs.is_empty() {
                println!("Aucune paire de dossiers.");
            }
            for dev in &config.devices {
                for p in config.pairs_for(&dev.id) {
                    println!(
                        "- {} : {} <-> {}:\\{} ({})",
                        p.name,
                        p.pc_path,
                        dev.name,
                        p.device_path,
                        p.mode.as_str()
                    );
                }
            }
        }
        Command::Plan { appareil, racine } => {
            for (dev, root) in find_targets(&config, appareil.as_deref(), racine.as_ref())? {
                for pair in config.pairs_for(&dev.id) {
                    if let Some(other) = config.overlapping(&pair) {
                        println!(
                            "\nPaire « {} » ignorée : déjà incluse dans « {} ».",
                            pair.name, other.name
                        );
                        continue;
                    }
                    match prepare(&pair, &root, &mut store, &config.ignore, true, None, None) {
                        Ok(sync) => print_plan(&sync),
                        Err(e) => println!("\nPaire « {} » ignorée : {e}", pair.name),
                    }
                }
            }
        }
        Command::Synchroniser {
            appareil,
            racine,
            sans_verification,
        } => {
            let verify = config.verify() && !sans_verification;
            let trash_days = config.trash_days();
            for (dev, root) in find_targets(&config, appareil.as_deref(), racine.as_ref())? {
                println!("\n=== {} ({}) ===", dev.name, root.display());
                for pair in config.pairs_for(&dev.id) {
                    if let Some(other) = config.overlapping(&pair) {
                        println!(
                            "\nPaire « {} » ignorée : déjà incluse dans « {} ».",
                            pair.name, other.name
                        );
                        continue;
                    }
                    let mut sync = match prepare(
                        &pair,
                        &root,
                        &mut store,
                        &config.ignore,
                        false,
                        None,
                        None,
                    ) {
                        Ok(s) => s,
                        Err(e) => {
                            println!("\nPaire « {} » ignorée : {e}", pair.name);
                            continue;
                        }
                    };
                    print_plan(&sync);
                    if sync.plan.is_empty() {
                        continue;
                    }
                    if !sync.plan.groups.is_empty() && !ask_decisions(&mut sync) {
                        println!("  Synchro de cette paire annulée.");
                        continue;
                    }
                    if !confirm("\n  Lancer la synchronisation de cette paire ? (o/n) ") {
                        println!("  Rien n'a été modifié.");
                        continue;
                    }
                    let mut prog = |done: u64, total: u64, current: Option<&str>| {
                        let pct = if total == 0 { 100 } else { done * 100 / total };
                        let label = current.unwrap_or("terminé");
                        print!("\r  {pct:3} %  {label:<60}");
                        if current.is_none() {
                            println!();
                        }
                        let _ = io::stdout().flush();
                    };
                    let report = apply(
                        &sync,
                        &mut store,
                        &dev.id,
                        verify,
                        trash_days,
                        Some(&mut prog),
                        None,
                    )?;
                    println!(
                        "  Synchro {} : {} vers l'appareil, {} vers le PC, {} déplacés, {} corbeille ({}).",
                        report.status(),
                        report.copied_to_device,
                        report.copied_to_pc,
                        report.moved,
                        report.trashed,
                        human_size(report.bytes_copied)
                    );
                    for (p, err) in &report.errors {
                        println!("    ! {p} : {err}");
                    }
                }
            }
        }
        Command::Historique { nombre } => {
            let rows = store.history(nombre)?;
            if rows.is_empty() {
                println!("Aucune synchronisation pour l'instant.");
            }
            for r in rows {
                let pair_name = config
                    .pairs
                    .iter()
                    .find(|p| p.id == r.pair_id)
                    .map(|p| p.name.as_str())
                    .unwrap_or("?");
                println!(
                    "- {}  {:<20} {:<11} dev: {}, pc: {}, dépl: {}, corb: {}, err: {}",
                    r.started_at.replace('T', " "),
                    pair_name,
                    r.status,
                    r.to_device,
                    r.to_pc,
                    r.moved,
                    r.trashed,
                    r.errors
                );
            }
        }
        Command::Ejecter { appareil } => {
            let dev = config
                .find_device(&appareil)
                .ok_or_else(|| DiskdencError::Sync(format!("Appareil inconnu : « {appareil} ».")))?;
            let connected = find_connected(&config, &[]);
            let root = connected.get(&dev.id).ok_or_else(|| {
                DiskdencError::Sync(format!("L'appareil « {} » n'est pas branché.", dev.name))
            })?;
            if let Some(reason) = eject(&root.to_string_lossy()) {
                return Err(DiskdencError::Sync(reason));
            }
            println!(
                "Tu peux débrancher « {} » ({}) en toute sécurité.",
                dev.name,
                root.display()
            );
        }
        Command::Corbeille { vider } => {
            let connected = find_connected(&config, &[]);
            let mut non_empty = Vec::new();
            for p in &config.pairs {
                let pc = PathBuf::from(&p.pc_path);
                let (c, sz) = trash_usage(&pc);
                if c > 0 {
                    println!("- « {} » (PC) : {c} fichier(s) ({})", p.name, human_size(sz));
                    non_empty.push(pc);
                }
                if let Some(mount) = connected.get(&p.device_id) {
                    let dev_root = if p.device_path.is_empty() {
                        mount.clone()
                    } else {
                        mount.join(&p.device_path)
                    };
                    let (c2, sz2) = trash_usage(&dev_root);
                    if c2 > 0 {
                        println!(
                            "- « {} » (appareil) : {c2} fichier(s) ({})",
                            p.name,
                            human_size(sz2)
                        );
                        non_empty.push(dev_root);
                    }
                }
            }
            if non_empty.is_empty() {
                println!("Toutes les corbeilles sont vides.");
            } else if vider && confirm("Vider définitivement toutes ces corbeilles ? (o/n) ") {
                for r in non_empty {
                    empty_trash(&r)?;
                }
                println!("Corbeilles vidées.");
            }
        }
    }
    Ok(())
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    match run(cli) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("Erreur : {e}");
            ExitCode::FAILURE
        }
    }
}

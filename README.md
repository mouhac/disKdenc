<p align="center"><img src="assets/logo.png" width="128" alt="Logo disKdenc"></p>

<h1 align="center">disKdenc</h1>

<p align="center">
  Synchronise tes dossiers entre ton PC et tes disques externes, cartes mémoire ou clés USB.<br>
  Seules les différences sont transférées, et <b>rien n'est jamais supprimé sans ta validation</b>.
</p>

<p align="center">
  <a href="https://github.com/mouhac/disKdenc/releases/latest"><b>⬇️ Télécharger disKdenc (Windows .exe &amp; Ubuntu Linux .deb)</b></a>
</p>

---

> **Version 0.5.0 (Open Source · MIT)** — Windows & Ubuntu Linux : cœur natif en **Rust** (`diskdenc-core`, `diskdenc-cli`, extension PyO3 BLAKE3 SIMD), interface **PySide6**, détection automatique des disques/cartes/clés USB, éjection sécurisée, icône système, thème clair/sombre et schémas de transfert adaptés au support identifié.

## Installer disKdenc

### Sur Windows
1. Télécharge **`disKdenc-installation-0.5.0.exe`** depuis la page [Releases](https://github.com/mouhac/disKdenc/releases/latest).
2. Double-clique dessus : aucun droit administrateur n'est demandé (`%LOCALAPPDATA%\Programs\disKdenc`).
3. Raccourci menu Démarrer, icône bureau et lancement au démarrage de session en option.

Pour refabriquer l'installeur Windows depuis les sources (Inno Setup 6 requis) :
```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

### Sur Ubuntu / Linux (`.deb`)
1. Télécharge **`diskdenc_0.5.0_amd64.deb`** depuis la page [Releases](https://github.com/mouhac/disKdenc/releases/latest).
2. Installe-le en une commande :
   ```bash
   sudo apt install ./diskdenc_*_amd64.deb
   ```
3. Lance **disKdenc** depuis ton lanceur d'applications Ubuntu ou avec la commande `diskdenc`.

Le paquet installe disKdenc dans `/opt/diskdenc`, ajoute les commandes `diskdenc` et `diskdenc-cli`, l'icône officielle dans le lanceur et prend en charge :
- la détection automatique des disques externes, cartes mémoire et clés USB montés sous `/media`, `/run/media` et `/mnt` ;
- l'éjection sécurisée via `udisksctl` (`udisks2`) ;
- le lancement automatique à l'ouverture de session via XDG Autostart (`~/.config/autostart/diskdenc.desktop`) ;
- les dossiers français Ubuntu (`Bureau`, `Documents`, `Images`, `Téléchargements`, `Musique`, `Vidéos`).

Pour compiler le paquet `.deb` soi-même sur Ubuntu :
```bash
sudo apt install dpkg-dev libegl1 libgl1 libxkbcommon0 libxkbcommon-x11-0 libdbus-1-3 libxcb-cursor0 libfontconfig1
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt pyinstaller
PYTHON="$(realpath .venv/bin/python)" bash packaging/linux/build-deb.sh
```

## Lancer depuis les sources (Windows ou Linux)

```bash
python3 -m venv .venv
# Windows : .venv\Scripts\python -m pip install -r requirements.txt
# Linux   : .venv/bin/python -m pip install -r requirements.txt
python -m diskdenc.ui
```

disKdenc reconnaît automatiquement un support enregistré dès qu'il est branché, compare les dossiers en
arrière-plan et affiche clairement ce qui va de **ton PC vers ton disque / ta carte / ta clé USB** et inversement.
Rien ne bouge tant que tu n'as pas cliqué sur **Lancer la synchronisation**.

## Ce que fait le moteur

| Situation | Ce que fait disKdenc |
|---|---|
| Nouveau fichier d'un côté | Le copie de l'autre côté |
| Fichier modifié d'un côté | Remplace l'ancienne version (l'ancienne va en corbeille) |
| Fichier déplacé ou renommé | Le déplace aussi de l'autre côté, sans recopie |
| Fichier ou dossier supprimé d'un côté | **Te demande** : recopier, retirer aussi (corbeille), ou ne rien faire |
| Modifié des deux côtés | **Te demande** : version du PC, version du support, ou garder les deux |

**Sécurités :**
- rien n'est effacé définitivement : tout élément retiré ou remplacé va dans `.diskdenc/corbeille/<date>/` ;
- chaque copie passe par un fichier provisoire, est vérifiée par empreinte BLAKE3 + `fsync`, puis mise en place atomiquement ;
- débranchement accidentel géré sans corruption : la synchro reprend au branchement suivant ;
- espace libre vérifié avant le transfert sur chaque volume (Win32 & Unix `statvfs`) ;
- chemins longs (> 260 caractères sous Windows) pris en charge.

Chaque support est reconnu grâce à `.diskdenc/identite.json`, même si sa lettre de lecteur ou son point de montage change.

## Utilisation en ligne de commande

```bash
# 1. Enregistrer un support (disque, carte ou cle)
python -m diskdenc ajouter-appareil /media/moi/Sauvegarde --nom Sauvegarde --type disque

# 2. Relier un dossier du PC à un dossier du support
python -m diskdenc ajouter-paire --appareil Sauvegarde --pc ~/Documents --cible Documents

# 3. Voir le plan (sans rien modifier)
python -m diskdenc plan

# 4. Synchroniser (avec validation)
python -m diskdenc synchroniser
```

## Tests

```bash
# Tests Python (utilisent automatiquement le moteur natif Rust)
python -m unittest discover -s tests -v

# Tests natifs Rust
cargo test --manifest-path rust/Cargo.toml
```

## Licence

Distribué sous licence **MIT** — voir [LICENSE](LICENSE).

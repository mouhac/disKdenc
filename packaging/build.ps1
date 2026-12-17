# Fabrique tout d'un coup : moteur Rust (PyO3 + CLI), logo, disKdenc.exe (PyInstaller), puis installeur (Inno Setup).
# Usage, depuis la racine du projet :  powershell -ExecutionPolicy Bypass -File packaging\build.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"

Write-Host "1/4 Moteur Rust..."
$env:PYO3_PYTHON = (Resolve-Path ".venv\Scripts\python.exe").Path
cargo build --release --manifest-path rust\Cargo.toml -p diskdenc-py -p diskdenc-cli
Copy-Item rust\target\release\_diskdenc_rust.dll diskdenc\_diskdenc_rust.pyd -Force

Write-Host "2/4 Logo..."
.venv\Scripts\python.exe tools\export_logo.py

Write-Host "3/4 disKdenc.exe..."
.venv\Scripts\pyinstaller.exe packaging\disKdenc.spec --noconfirm --log-level WARN --distpath dist --workpath build

Write-Host "4/4 Installeur..."
$iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
# L'antivirus bloque parfois l'écriture du nouvel .exe un court instant : on réessaie.
foreach ($i in 1..5) {
    & $iscc /Q packaging\installer.iss
    if ($LASTEXITCODE -eq 0) { break }
    if ($i -eq 5) { throw "Inno Setup a échoué 5 fois." }
    Start-Sleep -Seconds 3
}
Write-Host "Terminé : dist\disKdenc-installation-*.exe"

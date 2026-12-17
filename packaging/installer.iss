; Installeur de disKdenc (Inno Setup 6)
; Fabrication : "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" packaging\installer.iss
; À lancer après PyInstaller (il emballe le dossier dist\disKdenc).

#define AppVersion "0.5.0"

[Setup]
AppId={{8E0B6C3A-5D2F-4E7A-9C1B-3F6D2A9E7B41}
AppName=disKdenc
AppVersion={#AppVersion}
AppVerName=disKdenc {#AppVersion}
AppPublisher=disKdenc
; Installation pour l'utilisateur seul : aucun droit administrateur demandé.
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\disKdenc
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=disKdenc-installation-{#AppVersion}
SetupIconFile=..\assets\diskdenc.ico
UninstallDisplayIcon={app}\disKdenc.exe
UninstallDisplayName=disKdenc
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; disKdenc crée ce repère quand il tourne : l'installeur demande alors de le fermer.
AppMutex=disKdencRunning
CloseApplications=yes

[Languages]
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[Tasks]
Name: "desktopicon"; Description: "Créer une icône sur le bureau"; GroupDescription: "Raccourcis :"
Name: "autostart"; Description: "Lancer disKdenc à l'ouverture de ma session (discrètement, près de l'horloge)"; GroupDescription: "Démarrage :"

[Files]
Source: "..\dist\disKdenc\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\disKdenc"; Filename: "{app}\disKdenc.exe"
Name: "{autodesktop}\disKdenc"; Filename: "{app}\disKdenc.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "disKdenc"; ValueData: """{app}\disKdenc.exe"" --tray"; Tasks: autostart; Flags: uninsdeletevalue

[Run]
Filename: "{app}\disKdenc.exe"; Description: "Ouvrir disKdenc maintenant"; Flags: nowait postinstall skipifsilent

[Code]
// À la désinstallation, on retire aussi le lancement automatique activé depuis les Paramètres.
// Les réglages (%APPDATA%\disKdenc) et les fichiers synchronisés ne sont jamais touchés.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'disKdenc');
end;

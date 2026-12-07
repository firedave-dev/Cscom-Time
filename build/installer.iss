; ============================================================================
;  Installeur CSCOM Socoura — Inno Setup 6
;
;  PyInstaller produit un dossier, pas un installeur. Ce script en fait un
;  programme d'installation Windows classique : raccourcis, désinstallation
;  propre, lancement au démarrage pour le poste de pointage.
;
;  Compilation :
;      "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" build\installer.iss
;  ou, plus simplement :
;      .\build\build.ps1
;
;  Deux principes tiennent tout ce fichier :
;
;  1. Les données du centre vivent HORS de Program Files, dans ProgramData.
;     Un dossier de programme est en lecture seule pour les comptes ordinaires
;     et se fait remplacer à chaque mise à jour : y mettre la base reviendrait
;     à perdre les pointages au premier correctif.
;
;  2. La désinstallation ne touche JAMAIS aux données. Un centre qui
;     désinstalle pour réinstaller ne doit pas y perdre trois ans d'historique.
; ============================================================================

#define AppName        "CSCOM Socoura"
#define AppVersion     "1.2.0"
#define AppPublisher   "Centre de Sante Communautaire de Socoura"
#define AppExe         "CSCOM Socoura.exe"
#define AppDataDir     "{commonappdata}\CSCOM"

[Setup]
AppId={{7B3A1C4E-9F2D-4A6B-8E11-C5C0M5OC0URA}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
VersionInfoVersion={#AppVersion}

DefaultDirName={autopf}\CSCOM Socoura
UsePreviousAppDir=yes
DefaultGroupName=CSCOM Socoura
DisableProgramGroupPage=yes
DisableDirPage=no
AllowNoIcons=yes

OutputDir=..\build\output
OutputBaseFilename=CSCOM-Socoura-Setup-{#AppVersion}
SetupIconFile=cscom.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}

Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern

; Droits administrateur : nécessaires pour écrire dans Program Files et pour
; créer les dossiers de données accessibles à toutes les sessions Windows.
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible

; L'application ne tourne que sur Windows 10 et 11.
MinVersion=10.0

[Languages]
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[Tasks]
Name: "desktopicon"; \
    Description: "Créer un raccourci sur le Bureau"; \
    GroupDescription: "Raccourcis"

Name: "startup"; \
    Description: "Lancer automatiquement au démarrage de l'ordinateur"; \
    GroupDescription: "Poste de pointage"; \
    Flags: unchecked

[Files]
Source: "..\build\dist\CSCOM Socoura\*"; DestDir: "{app}"; \
    Flags: ignoreversion recursesubdirs createallsubdirs

[Dirs]
; Les données vivent hors de Program Files : elles survivent aux mises à jour
; et restent accessibles à toutes les sessions Windows du poste.
Name: "{#AppDataDir}";          Permissions: users-modify
Name: "{#AppDataDir}\db";       Permissions: users-modify
Name: "{#AppDataDir}\vault";    Permissions: users-modify
Name: "{#AppDataDir}\backups";  Permissions: users-modify
Name: "{#AppDataDir}\logs";     Permissions: users-modify
Name: "{#AppDataDir}\exports";  Permissions: users-modify

[Icons]
Name: "{group}\{#AppName}";                  Filename: "{app}\{#AppExe}"
Name: "{group}\Désinstaller {#AppName}";     Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}";            Filename: "{app}\{#AppExe}"; Tasks: desktopicon

; Dossier Démarrage plutôt qu'une clé de registre Run : les antivirus bloquent
; souvent la seconde méthode, silencieusement.
;
; {commonstartup} et non {userstartup} : l'installation tourne en
; administrateur, donc {userstartup} désignerait le dossier Démarrage de
; l'administrateur qui installe — pas celui de l'agent qui se servira du
; kiosque. Le raccourci ne se serait jamais déclenché.
Name: "{commonstartup}\{#AppName}";         Filename: "{app}\{#AppExe}"; Tasks: startup

[Run]
Filename: "{app}\{#AppExe}"; \
    Description: "Lancer {#AppName} maintenant"; \
    Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Uniquement les fichiers produits par l'application dans son propre dossier.
; Les données du centre, dans ProgramData, ne sont jamais touchées.
Type: filesandordirs; Name: "{app}\_internal"
Type: dirifempty;     Name: "{app}"

[Code]
{ ---------------------------------------------------------------------------
  Refuse d'installer par-dessus une application en cours d'exécution : le
  remplacement des fichiers échouerait à mi-chemin et laisserait une
  installation cassée.
  --------------------------------------------------------------------------- }
function InitializeSetup(): Boolean;
begin
  Result := True;
  if CheckForMutexes('CscomSocouraRunning') then
  begin
    MsgBox('CSCOM Socoura est actuellement ouvert.' + #13#10#13#10 +
           'Fermez l''application, puis relancez cette installation.',
           mbError, MB_OK);
    Result := False;
  end;
end;

{ Prévient que les données seront conservées : sans ce message, on croit
  toujours qu''une désinstallation efface tout. }
function InitializeUninstall(): Boolean;
begin
  Result := MsgBox('Désinstaller CSCOM Socoura ?' + #13#10#13#10 +
                   'Les données du centre (employés, pointages, congés, ' +
                   'sauvegardes) seront CONSERVÉES dans :' + #13#10 +
                   ExpandConstant('{commonappdata}\CSCOM') + #13#10#13#10 +
                   'Elles seront retrouvées telles quelles en cas de ' +
                   'réinstallation.',
                   mbConfirmation, MB_YESNO) = IDYES;
end;

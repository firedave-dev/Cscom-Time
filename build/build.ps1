# ============================================================================
#  Construction complète : exécutable puis installeur.
#
#      .\build\build.ps1              construction normale
#      .\build\build.ps1 -SkipTests   sauter les tests (déconseillé)
#      .\build\build.ps1 -ExeOnly     s'arrêter après PyInstaller
#
#  Le script s'arrête au premier problème plutôt que de produire un installeur
#  discrètement cassé : un centre de santé n'a personne pour diagnostiquer.
# ============================================================================

[CmdletBinding()]
param(
    [switch]$SkipTests,
    [switch]$ExeOnly
)

$ErrorActionPreference = "Stop"
$root   = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
$started = Get-Date

function Step([string]$text) {
    Write-Host ""
    Write-Host "=== $text ===" -ForegroundColor Cyan
}

function Ok([string]$text)   { Write-Host "    $text" -ForegroundColor Green }
function Warn([string]$text) { Write-Host "    $text" -ForegroundColor Yellow }

# --- 1. Vérifications -------------------------------------------------------

Step "Verifications"

if (-not (Test-Path $python)) {
    throw "Environnement Python introuvable : $python`n" +
          "Creez-le avec : py -3.11 -m venv .venv"
}

$version = & $python --version
if ($version -notmatch "3\.11") {
    throw "Python 3.11 est requis, trouve : $version`n" +
          "Les dependances de vision n'existent pas pour les autres versions."
}
Ok $version

# Sans les modeles, l'installeur produirait un kiosque incapable de
# reconnaitre qui que ce soit. On refuse de le fabriquer.
$models = Join-Path $root "assets\models"
foreach ($file in @("face_detection_yunet_2023mar.onnx",
                    "face_recognition_sface_2021dec.onnx")) {
    if (-not (Test-Path (Join-Path $models $file))) {
        throw "Modele de reconnaissance faciale manquant : $file`n" +
              "Sans lui, le poste de pointage ne pourrait reconnaitre personne."
    }
}
Ok "Modeles de reconnaissance faciale presents"

foreach ($asset in @("assets\images\etoile_de_vie.png", "build\cscom.ico")) {
    if (-not (Test-Path (Join-Path $root $asset))) {
        Warn "Absent : $asset"
    }
}

# --- 2. Tests ---------------------------------------------------------------

if ($SkipTests) {
    Warn "Tests sautes a la demande. A ne pas faire pour une livraison."
} else {
    Step "Tests"
    Push-Location $root
    try {
        & $python -m pytest -q -p no:warnings
        if ($LASTEXITCODE -ne 0) {
            throw "Les tests echouent : construction annulee.`n" +
                  "Livrer un installeur dont les tests echouent, c'est livrer un probleme."
        }
    } finally { Pop-Location }
    Ok "Tous les tests passent"
}

# --- 3. Exécutable ----------------------------------------------------------

Step "PyInstaller"

& $python -m pip install --quiet --upgrade pyinstaller
if ($LASTEXITCODE -ne 0) { throw "Installation de PyInstaller impossible." }

Push-Location $root
try {
    & $python -m PyInstaller --noconfirm --clean `
        --distpath "build\dist" --workpath "build\work" "build\cscom.spec"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller a echoue." }
} finally { Pop-Location }

$exe = Join-Path $root "build\dist\CSCOM Socoura\CSCOM Socoura.exe"
if (-not (Test-Path $exe)) { throw "L'executable n'a pas ete produit." }

$folderSize = (Get-ChildItem (Split-Path $exe) -Recurse -File |
               Measure-Object -Property Length -Sum).Sum / 1MB
Ok ("Executable produit ({0:N0} Mo)" -f $folderSize)

# Verifier les fichiers dans le dossier PRODUIT, et pas seulement dans les
# sources : le .spec peut tres bien oublier d'en copier un. C'est arrive avec
# l'animation de demarrage, absente de l'application livree alors qu'elle
# fonctionnait depuis les sources.
$internal = Join-Path (Split-Path $exe) "_internal"
$required = @(
    "assets\2_clyde_animated.gif",
    "assets\images\etoile_de_vie.png",
    "assets\models\face_detection_yunet_2023mar.onnx",
    "assets\models\face_recognition_sface_2021dec.onnx",
    "alembic.ini",
    "migrations"
)
foreach ($item in $required) {
    if (-not (Test-Path (Join-Path $internal $item))) {
        throw "Absent de l'application produite : _internal\$item`n" +
              "Le fichier existe peut-etre dans les sources, mais build\cscom.spec " +
              "ne le copie pas. Corrigez 'datas' avant de livrer."
    }
}
Ok "Ressources embarquees verifiees"

if ($ExeOnly) {
    Write-Host ""
    Write-Host "Termine : build\dist\CSCOM Socoura\" -ForegroundColor Green
    exit 0
}

# --- 4. Installeur ----------------------------------------------------------

Step "Inno Setup"

# Inno Setup s'installe soit pour tous les utilisateurs (Program Files), soit
# pour l'utilisateur courant (LOCALAPPDATA) — c'est le cas d'une installation
# par winget. On cherche les deux.
$iscc = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles}\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $iscc) {
    Warn "Inno Setup 6 introuvable."
    Warn "Telechargez-le sur https://jrsoftware.org/isdl.php puis relancez."
    Warn "En attendant, le dossier build\dist\CSCOM Socoura\ est utilisable tel quel."
    exit 0
}

New-Item -ItemType Directory -Force (Join-Path $root "build\output") | Out-Null

Push-Location $root
try {
    & $iscc "build\installer.iss"
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup a echoue." }
} finally { Pop-Location }

$setup = Get-ChildItem (Join-Path $root "build\output") -Filter "*.exe" |
         Sort-Object LastWriteTime -Descending | Select-Object -First 1

# --- 5. Résumé --------------------------------------------------------------

$elapsed = (Get-Date) - $started
Write-Host ""
Write-Host ("=" * 68) -ForegroundColor Green
Write-Host "  INSTALLEUR PRET" -ForegroundColor Green
Write-Host ("=" * 68) -ForegroundColor Green
Write-Host ""
Write-Host "  $($setup.FullName)"
Write-Host ("  {0:N0} Mo — construit en {1:mm\:ss}" -f ($setup.Length / 1MB), $elapsed)
Write-Host ""
Write-Host "  Sur le poste du centre :"
Write-Host "    1. Copier ce fichier sur une cle USB"
Write-Host "    2. Clic droit -> Executer en tant qu'administrateur"
Write-Host "    3. Sur le poste de pointage, cocher le lancement au demarrage"
Write-Host ""
Write-Host ("=" * 68) -ForegroundColor Green

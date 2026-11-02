# -*- mode: python ; coding: utf-8 -*-
"""Recette PyInstaller pour CSCOM Socoura.

Mode ``--onedir`` : le démarrage est trois à cinq fois plus rapide qu'en
``--onefile``, qui décompresse tout à chaque lancement. Sur un poste de
pointage allumé le matin et utilisé toute la journée, c'est le bon compromis.

Les modèles ONNX de reconnaissance faciale (39 Mo) sont embarqués : c'est ce
qui permet à l'application de fonctionner sans jamais rien télécharger.
"""

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
SRC = ROOT / "src"

datas = [
    (str(ROOT / "assets" / "images"), "assets/images"),
    (str(ROOT / "assets" / "models"), "assets/models"),
    # L'animation de démarrage vit à la racine d'assets, pas dans images/.
    # Sans cette ligne, l'écran de chargement de l'application livrée reste
    # vide : le fichier n'existe que dans les sources.
    (str(ROOT / "assets" / "2_clyde_animated.gif"), "assets"),
    (str(ROOT / "migrations"), "migrations"),
    (str(ROOT / "alembic.ini"), "."),
]

hiddenimports = [
    "cscom.biometrics.face_opencv",
    "cscom.sync.backend",
    "pythoncom",
    "pywintypes",
    "win32com.client",
    *collect_submodules("alembic"),
    *collect_submodules("sqlalchemy.dialects.sqlite"),
]

# Modules lourds dont l'application n'a aucun usage : les exclure fait gagner
# une centaine de mégaoctets et autant de surface de bogue.
excludes = [
    "tkinter", "PySide6", "PyQt5", "IPython", "jupyter", "notebook",
    "pytest", "ruff", "scipy", "pandas",
    # OpenCV lit les modèles ONNX lui-même : onnxruntime ferait 50 Mo pour rien.
    "onnxruntime",
    "matplotlib.backends.backend_qt5agg",
    "matplotlib.backends.backend_tkagg",
]

a = Analysis(
    [str(SRC / "cscom" / "__main__.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="CSCOM Socoura",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # application graphique : aucune console noire au démarrage
    icon=str(ROOT / "build" / "cscom.ico") if (ROOT / "build" / "cscom.ico").exists() else None,
    version=str(ROOT / "build" / "version_info.txt")
    if (ROOT / "build" / "version_info.txt").exists()
    else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="CSCOM Socoura",
)

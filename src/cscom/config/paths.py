"""Résolution des chemins de l'application.

En production (exécutable PyInstaller), les données vivent dans ``%PROGRAMDATA%``
pour être partagées entre les sessions Windows du poste. En développement, tout
reste dans ``.data/`` à la racine du projet : aucun droit administrateur requis,
et on n'écrase jamais les données d'une installation réelle.
"""

from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path


def is_frozen() -> bool:
    """Vrai si l'on tourne depuis un exécutable PyInstaller."""
    return getattr(sys, "frozen", False)


@lru_cache(maxsize=1)
def project_root() -> Path:
    """Racine du dépôt (mode développement uniquement)."""
    return Path(__file__).resolve().parents[3]


@lru_cache(maxsize=1)
def resource_root() -> Path:
    """Dossier des ressources en lecture seule (assets, modèles, migrations)."""
    if is_frozen():
        # PyInstaller extrait les données embarquées dans _MEIPASS.
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return project_root()


@lru_cache(maxsize=1)
def data_root() -> Path:
    """Racine des données inscriptibles."""
    override = os.environ.get("CSCOM_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if is_frozen():
        program_data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        return Path(program_data) / "CSCOM"
    return project_root() / ".data"


# --- Sous-dossiers de données ------------------------------------------------

def db_dir() -> Path:
    return data_root() / "db"


def db_path() -> Path:
    return db_dir() / "cscom.db"


def vault_dir() -> Path:
    """Photos et pièces jointes chiffrées. Jamais de fichier en clair ici."""
    return data_root() / "vault"


def backups_dir() -> Path:
    return data_root() / "backups"


def logs_dir() -> Path:
    return data_root() / "logs"


def exports_dir() -> Path:
    """PDF et exports générés, ouverts ensuite par l'utilisateur."""
    return data_root() / "exports"


def config_path() -> Path:
    return data_root() / "config.json"


# --- Ressources --------------------------------------------------------------

def assets_dir() -> Path:
    return resource_root() / "assets"


def emblem_path() -> Path:
    """Étoile de vie — emblème de l'app et des documents (décision R1)."""
    return assets_dir() / "images" / "etoile_de_vie.png"


def styles_dir() -> Path:
    return assets_dir() / "styles"


def models_dir() -> Path:
    """Modèles ONNX de détection et de reconnaissance faciale."""
    return assets_dir() / "models"


def migrations_dir() -> Path:
    return resource_root() / "migrations"


def ensure_directories() -> None:
    """Crée l'arborescence de données. Idempotent, appelé au démarrage."""
    for directory in (
        data_root(),
        db_dir(),
        vault_dir(),
        backups_dir(),
        logs_dir(),
        exports_dir(),
    ):
        directory.mkdir(parents=True, exist_ok=True)

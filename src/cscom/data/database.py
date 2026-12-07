"""Connexion SQLite et cycle de vie de la base.

Choix de configuration et leurs raisons :

``journal_mode=WAL``    l'écran de pointage écrit pendant qu'un poste consulte un
                       rapport ; sans WAL, le lecteur bloquerait l'écrivain et un
                       agent verrait son pointage échouer au mauvais moment.
``foreign_keys=ON``     désactivé par défaut dans SQLite. Sans cela, les
                       contraintes du schéma seraient purement décoratives.
``busy_timeout=5000``   plutôt que d'échouer immédiatement sur un verrou, on
                       patiente : personne ne doit voir « base verrouillée ».
``synchronous=NORMAL``  compromis retenu avec WAL : sûr en cas de plantage de
                       l'application, et bien plus rapide que FULL sur les
                       disques lents des postes d'accueil.
"""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import Connection

from cscom.config import paths
from cscom.core.clock import utc_now

_engine: Engine | None = None


def _configure_connection(dbapi_connection: sqlite3.Connection, _record: object) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA temp_store=MEMORY")
    cursor.close()


def create_db_engine(db_path: Path | None = None, *, echo: bool = False) -> Engine:
    """Construit un moteur SQLAlchemy correctement configuré."""
    target = db_path or paths.db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{target}",
        echo=echo,
        future=True,
        # L'interface Qt et les threads de synchronisation partagent le moteur.
        pool_pre_ping=True,
        connect_args={"check_same_thread": False},
    )
    event.listen(engine, "connect", _configure_connection)
    return engine


def get_engine() -> Engine:
    """Moteur partagé de l'application. Créé à la première demande."""
    global _engine
    if _engine is None:
        paths.ensure_directories()
        _engine = create_db_engine()
    return _engine


def set_engine(engine: Engine | None) -> None:
    """Remplace le moteur partagé. Réservé aux tests et à l'outillage."""
    global _engine
    _engine = engine


@contextmanager
def connection() -> Iterator[Connection]:
    """Connexion en lecture seule ou en écriture autonome (auto-commit)."""
    with get_engine().connect() as conn:
        yield conn


@contextmanager
def transaction() -> Iterator[Connection]:
    """Transaction atomique : tout est écrit, ou rien ne l'est.

    Indispensable partout où une écriture métier s'accompagne d'une entrée dans
    le journal d'audit et dans la file de synchronisation : ces trois écritures
    doivent être solidaires, sinon on obtient des actions non tracées ou des
    données jamais synchronisées.
    """
    with get_engine().begin() as conn:
        yield conn


# --- Sauvegarde et intégrité -------------------------------------------------


def backup_database(label: str = "auto", *, engine: Engine | None = None) -> Path:
    """Crée et vérifie une copie cohérente de la base, y compris en mode WAL.

    L'API de sauvegarde SQLite inclut les écritures validées présentes dans WAL,
    contrairement à une copie brute du seul fichier principal.
    """
    paths.ensure_directories()
    stamp = utc_now().strftime("%Y%m%d-%H%M%S-%f")
    destination = paths.backups_dir() / f"cscom-{label}-{stamp}.db"
    source_path = Path(engine.url.database).resolve() if engine else paths.db_path()
    try:
        with (
            closing(sqlite3.connect(f"{source_path.as_uri()}?mode=ro", uri=True)) as source_db,
            closing(sqlite3.connect(destination)) as target_db,
        ):
            source_db.backup(target_db)
        healthy, message = check_sqlite_file(destination)
        if not healthy:
            raise RuntimeError(f"La sauvegarde SQLite est invalide : {message}")
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return destination


def check_sqlite_file(path: Path) -> tuple[bool, str]:
    """Vérifie l'intégrité physique et référentielle d'un fichier SQLite."""
    uri = f"{path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        integrity = [row[0] for row in conn.execute("PRAGMA integrity_check")]
        if integrity != ["ok"]:
            return False, "; ".join(integrity)
        foreign_key_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if foreign_key_errors:
            return False, f"{len(foreign_key_errors)} violation(s) de clé étrangère."
    return True, "Base de données saine."


def daily_backup(max_age_hours: float = 20.0) -> Path | None:
    """Sauvegarde quotidienne, faite au démarrage si la dernière est trop ancienne.

    Sans elle, seule une migration produisait une copie : une base abîmée ou
    supprimée par erreur faisait perdre tout ce qui n'était pas encore au
    central. Un échec ne bloque jamais le démarrage.
    """
    folder = paths.backups_dir()
    newest = max(
        (backup.stat().st_mtime for backup in folder.glob("cscom-*.db")),
        default=0.0,
    ) if folder.exists() else 0.0
    if utc_now().timestamp() - newest < max_age_hours * 3600:
        return None
    if not paths.db_path().exists():
        return None
    try:
        return backup_database(label="quotidienne")
    except Exception:
        return None


def prune_backups(keep_days: int = 30) -> int:
    """Supprime les sauvegardes trop anciennes (décision S5)."""
    if not paths.backups_dir().exists():
        return 0
    cutoff = utc_now().timestamp() - keep_days * 86400
    removed = 0
    for backup in paths.backups_dir().glob("cscom-*.db"):
        if backup.stat().st_mtime < cutoff:
            backup.unlink(missing_ok=True)
            removed += 1
    return removed


def restore_database(backup_path: Path) -> None:
    """Restaure une sauvegarde. La base courante est mise de côté, pas détruite."""
    if not backup_path.exists():
        raise FileNotFoundError(f"Sauvegarde introuvable : {backup_path}")

    global _engine
    if _engine is not None:
        _engine.dispose()
        _engine = None

    current = paths.db_path()
    if current.exists():
        safety = current.with_name(f"cscom-avant-restauration-{datetime.now():%Y%m%d-%H%M%S}.db")
        shutil.move(str(current), str(safety))
    # Les fichiers annexes du WAL appartiennent à l'ancienne base : les laisser
    # en place corromprait la base restaurée.
    for suffix in ("-wal", "-shm"):
        current.with_name(current.name + suffix).unlink(missing_ok=True)
    shutil.copy2(backup_path, current)


def check_integrity() -> tuple[bool, str]:
    """Contrôle d'intégrité, exécuté au démarrage et avant chaque migration."""
    with connection() as conn:
        result = conn.execute(text("PRAGMA integrity_check")).scalar_one()
    ok = result == "ok"
    return ok, ("Base de données saine." if ok else f"Anomalie détectée : {result}")


def database_exists() -> bool:
    return paths.db_path().exists() and paths.db_path().stat().st_size > 0

"""Exécution des migrations au démarrage de l'application.

L'utilisateur du centre n'ouvrira jamais un terminal. La mise à niveau du schéma
doit donc être automatique, silencieuse quand tout va bien, et explicite quand
elle échoue. Une sauvegarde est prise avant toute migration : si une évolution
future tourne mal, la base d'origine est encore là.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine

from cscom.config import paths
from cscom.data.database import backup_database, database_exists, get_engine


@dataclass(frozen=True, slots=True)
class MigrationResult:
    applied: bool
    from_revision: str | None
    to_revision: str | None
    backup_path: Path | None
    message: str


def _alembic_config(engine: Engine) -> Config:
    config = Config()
    config.set_main_option("script_location", str(paths.migrations_dir()))
    config.set_main_option("sqlalchemy.url", str(engine.url))
    return config


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def head_revision(engine: Engine) -> str | None:
    script = ScriptDirectory.from_config(_alembic_config(engine))
    return script.get_current_head()


def is_up_to_date(engine: Engine | None = None) -> bool:
    engine = engine or get_engine()
    return current_revision(engine) == head_revision(engine)


def upgrade_to_head(engine: Engine | None = None) -> MigrationResult:
    """Amène la base au dernier schéma connu. Idempotent."""
    engine = engine or get_engine()
    was_new = not database_exists()
    before = None if was_new else current_revision(engine)
    target = head_revision(engine)

    if before == target:
        return MigrationResult(
            applied=False,
            from_revision=before,
            to_revision=target,
            backup_path=None,
            message="La base de données est à jour.",
        )

    # Une base neuve n'a rien à sauvegarder ; une base existante, si.
    backup_path = None
    if not was_new and before is not None:
        backup_path = backup_database(label="avant-migration")

    config = _alembic_config(engine)
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "head")

    return MigrationResult(
        applied=True,
        from_revision=before,
        to_revision=target,
        backup_path=backup_path,
        message=(
            "Base de données créée."
            if was_new
            else "Base de données mise à jour vers la dernière version."
        ),
    )

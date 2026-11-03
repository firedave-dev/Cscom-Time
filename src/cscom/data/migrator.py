"""Exécution prudente des migrations au démarrage de l'application."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.script.revision import ResolutionError
from alembic.util.exc import CommandError
from sqlalchemy import Engine, create_engine, inspect
from sqlalchemy.engine import Connection

from cscom.config import paths
from cscom.data.database import backup_database, check_sqlite_file, get_engine

_VERSION_TABLE = "alembic_version"
_INITIAL_REVISION = "0001_socle_initial"


class MigrationSafetyError(RuntimeError):
    """Raised when a database cannot be migrated without risking its data."""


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
    database_path = _database_path(engine)
    if not database_path.exists():
        return None
    with closing(sqlite3.connect(_read_only_uri(database_path), uri=True)) as conn:
        version_table = _table_exists(conn, _VERSION_TABLE)
        if not version_table:
            return None
        revisions = [row[0] for row in conn.execute(f'SELECT version_num FROM "{_VERSION_TABLE}"')]
    if not revisions:
        raise MigrationSafetyError(
            "La table alembic_version est vide. Sa version est inconnue ; "
            "la base n'a pas été modifiée."
        )
    if len(revisions) != 1:
        raise MigrationSafetyError(
            "La table alembic_version contient plusieurs révisions. La base n'a pas été modifiée."
        )
    return revisions[0]


def head_revision(engine: Engine) -> str | None:
    script = ScriptDirectory.from_config(_alembic_config(engine))
    return script.get_current_head()


def is_up_to_date(engine: Engine | None = None) -> bool:
    engine = engine or get_engine()
    revision = current_revision(engine)
    return revision is not None and revision == head_revision(engine)


def upgrade_to_head(engine: Engine | None = None) -> MigrationResult:
    """Upgrade a verified copy, then atomically replace the original database."""
    engine = engine or get_engine()
    database_path = _database_path(engine)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    was_new = not database_path.exists()
    target = head_revision(engine)
    if target is None:
        raise MigrationSafetyError("Aucune révision Alembic cible n'est disponible.")
    before: str | None = None

    if not was_new:
        has_version_table = _table_exists_at_path(database_path, _VERSION_TABLE)
        before = current_revision(engine)
        if has_version_table and before == target:
            healthy, message = check_sqlite_file(database_path)
            if not healthy:
                raise MigrationSafetyError(
                    f"La base existante n'est pas saine ({message}). "
                    "Aucune migration n'a été exécutée."
                )
            return MigrationResult(
                applied=False,
                from_revision=before,
                to_revision=target,
                backup_path=None,
                message="La base de données est à jour.",
            )
        if has_version_table and before is None:
            raise MigrationSafetyError(
                "La base contient une table alembic_version vide. "
                "Sa version est inconnue ; aucune migration n'a été exécutée."
            )
        if before is not None:
            _validate_revision_path(engine, before, target)

    try:
        backup_path = None if was_new else backup_database(label="avant-migration", engine=engine)
    except Exception as error:
        raise MigrationSafetyError(
            "Impossible de créer et vérifier une sauvegarde cohérente. "
            "Aucune migration n'a été exécutée."
        ) from error
    inferred_revision = None
    if not was_new and before is None:
        healthy, message = check_sqlite_file(backup_path)
        if not healthy:
            raise MigrationSafetyError(
                f"La sauvegarde de la base n'a pas passé le contrôle d'intégrité "
                f"({message}). La base d'origine n'a pas été modifiée."
            )
        inferred_revision = _identify_unversioned_schema(backup_path)

    staging_path = _staging_path(database_path)
    staging_engine: Engine | None = None
    try:
        if was_new:
            staging_engine = _create_sqlite_engine(staging_path)
        else:
            shutil.copy2(backup_path, staging_path)
            staging_engine = _create_sqlite_engine(staging_path)

        config = _alembic_config(staging_engine)
        with staging_engine.begin() as conn:
            config.attributes["connection"] = conn
            if inferred_revision is not None:
                command.stamp(config, inferred_revision)
            command.upgrade(config, "head")

        healthy, message = check_sqlite_file(staging_path)
        if not healthy:
            raise MigrationSafetyError(
                f"La copie migrée n'a pas passé le contrôle d'intégrité ({message})."
            )
        if current_revision(staging_engine) != target:
            raise MigrationSafetyError(
                "La copie migrée n'a pas atteint la révision Alembic attendue."
            )
        if not was_new:
            _verify_data_preserved(backup_path, staging_path)

        staging_engine.dispose()
        staging_engine = None
        engine.dispose()
        if not was_new:
            original_journal_mode = _prepare_original_for_replace(database_path)
        else:
            original_journal_mode = None
        try:
            os.replace(staging_path, database_path)
        except OSError:
            if not was_new and original_journal_mode == "wal":
                _restore_wal_mode(database_path)
            raise

    except Exception as error:
        if staging_engine is not None:
            staging_engine.dispose()
        _remove_staging_files(staging_path)
        if isinstance(error, MigrationSafetyError):
            raise
        backup_note = (
            f" La sauvegarde vérifiée est conservée dans : {backup_path}." if backup_path else ""
        )
        raise MigrationSafetyError(
            "La migration a échoué sur une copie ; la base d'origine n'a pas "
            f"été remplacée.{backup_note}"
        ) from error

    return MigrationResult(
        applied=True,
        from_revision=inferred_revision if inferred_revision is not None else before,
        to_revision=target,
        backup_path=backup_path,
        message=(
            "Base de données créée."
            if was_new
            else "Base de données mise à jour après vérification de la sauvegarde."
        ),
    )


def _database_path(engine: Engine) -> Path:
    if not engine.url.drivername.startswith("sqlite"):
        raise MigrationSafetyError("Les migrations de production exigent une base SQLite.")
    database = engine.url.database
    if not database or database == ":memory:" or database.startswith("file:"):
        raise MigrationSafetyError("La migration sécurisée exige un fichier SQLite persistant.")
    return Path(database).resolve()


def _read_only_uri(path: Path) -> str:
    return f"{path.resolve().as_uri()}?mode=ro"


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (name,),
        ).fetchone()
        is not None
    )


def _table_exists_at_path(path: Path, name: str) -> bool:
    if not path.exists():
        return False
    with closing(sqlite3.connect(_read_only_uri(path), uri=True)) as conn:
        return _table_exists(conn, name)


def _validate_revision_path(engine: Engine, revision: str, target: str) -> None:
    script = ScriptDirectory.from_config(_alembic_config(engine))
    try:
        current = script.get_revision(revision)
    except (CommandError, ResolutionError) as error:
        raise MigrationSafetyError(
            f"La révision Alembic {revision!r} n'est pas connue de cette version. "
            "Aucune migration n'a été exécutée."
        ) from error
    if current is None:
        raise MigrationSafetyError(
            f"La révision Alembic {revision!r} n'est pas connue de cette version. "
            "Aucune migration n'a été exécutée."
        )
    ancestor = script.get_revision(target)
    while ancestor is not None and ancestor.revision != revision:
        parent = ancestor.down_revision
        ancestor = None if not isinstance(parent, str) else script.get_revision(parent)
    if ancestor is None:
        raise MigrationSafetyError(
            f"La base est à la révision {revision!r}, qui n'est pas une "
            f"révision antérieure à {target!r}. Aucune migration n'a été exécutée."
        )


def _staging_path(database_path: Path) -> Path:
    return database_path.with_name(f".{database_path.stem}.migration-{uuid4().hex}.db")


def _create_sqlite_engine(path: Path) -> Engine:
    return create_engine(f"sqlite:///{path.as_posix()}", future=True)


def _normalized_sql(sql: str | None) -> str:
    return re.sub(r"\s+", " ", (sql or "").replace('"', "")).strip()


def _schema_signature(conn: Connection) -> tuple[str, ...]:
    inspector = inspect(conn)
    tables = sorted(
        table
        for table in inspector.get_table_names()
        if table != _VERSION_TABLE and not table.startswith("sqlite_")
    )
    signature: list[str] = []
    for table in tables:
        signature.append(json.dumps(["table", table]))
        columns = [
            (
                column["name"],
                str(column["type"]).upper(),
                bool(column["nullable"]),
                _normalized_sql(column["default"]),
                int(column["primary_key"]),
            )
            for column in inspector.get_columns(table)
        ]
        signature.append(json.dumps(["columns", table, columns]))
        checks = sorted(
            (constraint.get("name"), _normalized_sql(constraint.get("sqltext")))
            for constraint in inspector.get_check_constraints(table)
        )
        signature.append(json.dumps(["checks", table, checks]))
        foreign_keys = sorted(
            (
                key.get("name"),
                tuple(key["constrained_columns"]),
                key["referred_table"],
                tuple(key["referred_columns"]),
                tuple(sorted((key.get("options") or {}).items())),
            )
            for key in inspector.get_foreign_keys(table)
        )
        signature.append(json.dumps(["foreign_keys", table, foreign_keys]))
        unique_constraints = sorted(
            (
                constraint.get("name"),
                tuple(constraint["column_names"]),
            )
            for constraint in inspector.get_unique_constraints(table)
        )
        signature.append(json.dumps(["unique", table, unique_constraints]))
        indexes = sorted(
            (
                index.get("name"),
                tuple(index["column_names"]),
                bool(index["unique"]),
                tuple(
                    sorted(
                        (key, _normalized_sql(str(value)))
                        for key, value in (index.get("dialect_options") or {}).items()
                    )
                ),
            )
            for index in inspector.get_indexes(table)
        )
        signature.append(json.dumps(["indexes", table, indexes]))

    for view in sorted(inspector.get_view_names()):
        signature.append(
            json.dumps(["view", view, _normalized_sql(inspector.get_view_definition(view))])
        )
    triggers = conn.exec_driver_sql(
        "SELECT name, tbl_name, sql FROM sqlite_master WHERE type='trigger' ORDER BY name"
    )
    signature.extend(
        json.dumps(["trigger", name, table, _normalized_sql(sql)]) for name, table, sql in triggers
    )
    return tuple(sorted(signature))


@lru_cache(maxsize=1)
def _known_unversioned_schemas() -> dict[tuple[str, ...], str]:
    """Build exact signatures from the migration scripts shipped with the app."""
    reference_engine = create_engine("sqlite://", future=True)
    config = _alembic_config(reference_engine)
    try:
        with reference_engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "head")
            latest = _schema_signature(conn)
            command.downgrade(config, _INITIAL_REVISION)
            initial = _schema_signature(conn)
        target = head_revision(reference_engine)
        if target is None:
            raise MigrationSafetyError("Aucune révision Alembic cible n'est disponible.")
        return {latest: target, initial: _INITIAL_REVISION}
    finally:
        reference_engine.dispose()


def _identify_unversioned_schema(path: Path) -> str:
    engine = create_engine(f"sqlite:///{path.as_posix()}", future=True)
    try:
        with engine.connect() as conn:
            signature = _schema_signature(conn)
    except Exception as error:
        raise MigrationSafetyError(
            "La base existante sans révision Alembic est illisible. "
            "Aucune migration n'a été exécutée."
        ) from error
    finally:
        engine.dispose()
    revision = _known_unversioned_schemas().get(signature)
    if revision is None:
        raise MigrationSafetyError(
            "La base existante ne possède pas de révision Alembic et son schéma "
            "ne correspond exactement à aucune version connue. Elle est "
            "conservée sans modification ; une analyse manuelle est requise."
        )
    return revision


def _quote_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _table_columns(conn: sqlite3.Connection, database: str, table: str) -> list[str]:
    return [
        row[1] for row in conn.execute(f"PRAGMA {database}.table_info({_quote_identifier(table)})")
    ]


def _verify_data_preserved(original_path: Path, migrated_path: Path) -> None:
    with closing(sqlite3.connect(migrated_path)) as conn:
        conn.execute("ATTACH DATABASE ? AS original", (str(original_path),))
        original_tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM original.sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name != ?",
                (_VERSION_TABLE,),
            )
        }
        migrated_tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM main.sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name != ?",
                (_VERSION_TABLE,),
            )
        }
        missing_tables = original_tables - migrated_tables
        if missing_tables:
            raise MigrationSafetyError(
                "La migration aurait supprimé des tables existantes : "
                + ", ".join(sorted(missing_tables))
            )

        for table in sorted(original_tables):
            old_columns = _table_columns(conn, "original", table)
            new_columns = _table_columns(conn, "main", table)
            missing_columns = set(old_columns) - set(new_columns)
            if missing_columns:
                raise MigrationSafetyError(
                    f"La migration aurait supprimé des colonnes de {table} : "
                    + ", ".join(sorted(missing_columns))
                )
            quoted_table = _quote_identifier(table)
            old_count = conn.execute(f"SELECT count(*) FROM original.{quoted_table}").fetchone()[0]
            new_count = conn.execute(f"SELECT count(*) FROM main.{quoted_table}").fetchone()[0]
            if old_count != new_count:
                raise MigrationSafetyError(
                    f"Le nombre de lignes de {table} a changé ({old_count} -> {new_count})."
                )
            columns = ", ".join(_quote_identifier(name) for name in old_columns)
            differences = conn.execute(
                f"SELECT {columns} FROM original.{quoted_table} "
                f"EXCEPT SELECT {columns} FROM main.{quoted_table} LIMIT 1"
            ).fetchone()
            reverse_differences = conn.execute(
                f"SELECT {columns} FROM main.{quoted_table} "
                f"EXCEPT SELECT {columns} FROM original.{quoted_table} LIMIT 1"
            ).fetchone()
            if differences or reverse_differences:
                raise MigrationSafetyError(
                    f"Les données existantes de {table} ont changé pendant la migration."
                )


def _prepare_original_for_replace(path: Path) -> str:
    with closing(sqlite3.connect(path, timeout=5)) as conn:
        checkpoint = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if checkpoint and checkpoint[0]:
            raise MigrationSafetyError(
                "La base est encore utilisée ; impossible de sécuriser le remplacement."
            )
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        if journal_mode.lower() == "wal":
            changed_mode = conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
            if changed_mode.lower() != "delete":
                raise MigrationSafetyError(
                    "Impossible de fermer proprement le journal WAL avant remplacement."
                )
    return journal_mode.lower()


def _restore_wal_mode(path: Path) -> None:
    with closing(sqlite3.connect(path, timeout=5)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")


def _remove_staging_files(path: Path) -> None:
    for candidate in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        candidate.unlink(missing_ok=True)

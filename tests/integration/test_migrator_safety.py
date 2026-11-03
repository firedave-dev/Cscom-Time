from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, insert, select, text

from cscom.config import paths
from cscom.data import database, migrator, schema
from cscom.data.migrator import MigrationSafetyError, upgrade_to_head

_EMPLOYEE_UUID = "employee-migration-test"
_DEVICE_UUID = "device-migration-test"
_EVENT_UUID = "event-migration-test"


def _create_database_at(path: Path, revision: str) -> None:
    engine = create_engine(f"sqlite:///{path.as_posix()}", future=True)
    config = Config()
    config.set_main_option("script_location", str(paths.migrations_dir()))
    config.set_main_option("sqlalchemy.url", str(engine.url))
    try:
        with engine.begin() as conn:
            config.attributes["connection"] = conn
            if revision == "0001_socle_initial":
                command.upgrade(config, "head")
                command.downgrade(config, revision)
            else:
                command.upgrade(config, revision)
    finally:
        engine.dispose()


def _seed_records(engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(schema.employees),
            {
                "uuid": _EMPLOYEE_UUID,
                "matricule": "MIG-001",
                "last_name": "Test",
                "first_name": "Migration",
                "hire_date": "2026-01-01",
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
            },
        )
        conn.execute(
            insert(schema.devices),
            {
                "uuid": _DEVICE_UUID,
                "name": "Poste fictif",
                "device_type": "KIOSK",
                "activation_code": "activated-test",
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
            },
        )
        conn.execute(
            insert(schema.attendance_events),
            {
                "uuid": _EVENT_UUID,
                "employee_uuid": _EMPLOYEE_UUID,
                "device_uuid": _DEVICE_UUID,
                "work_date": "2026-01-02",
                "event_type": "IN",
                "event_time": "2026-01-02T08:00:00Z",
                "local_time": "2026-01-02T08:00:00",
                "method": "QR_ONLY",
                "status": "VALID",
                "created_at": "2026-01-02T08:00:00Z",
                "updated_at": "2026-01-02T08:00:00Z",
            },
        )
        conn.execute(
            insert(schema.sync_outbox),
            {
                "entity_table": "attendance_events",
                "entity_uuid": _EVENT_UUID,
                "operation": "UPSERT",
                "payload_json": '{"event_type":"IN"}',
                "base_rev": 1,
                "hlc": "0000000000001:00001:device-migration-test",
                "status": "PENDING",
                "created_at": "2026-01-02T08:00:00Z",
            },
        )
        conn.execute(
            insert(schema.sync_state),
            {
                "collection": "attendance_events",
                "last_pull_cursor": "cursor-test",
                "pending_count": 1,
                "updated_at": "2026-01-02T08:00:00Z",
            },
        )


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_new_database_is_created_at_head(isolated_data_dir: Path) -> None:
    engine = database.get_engine()

    result = upgrade_to_head(engine)

    assert result.applied is True
    assert result.from_revision is None
    assert result.to_revision == "0003_durable_sync_inbox"
    assert result.backup_path is None
    assert migrator.current_revision(engine) == result.to_revision


def test_unversioned_known_legacy_database_migrates_without_data_loss(
    isolated_data_dir: Path,
) -> None:
    db_path = paths.db_path()
    _create_database_at(db_path, "0001_socle_initial")
    engine = database.create_db_engine(db_path)
    _seed_records(engine)
    engine.dispose()
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DROP TABLE alembic_version")
        conn.commit()

    config_path = paths.config_path()
    config_path.write_text('{"device_uuid":"device-migration-test"}', encoding="utf-8")
    secret_files = {
        paths.vault_dir() / "device.key": b"dpapi-test-key",
        paths.vault_dir() / "secrets.enc": b"encrypted-test-secrets",
    }
    for path, contents in secret_files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)

    result = upgrade_to_head(database.create_db_engine(db_path))

    assert result.applied is True
    assert result.from_revision == "0001_socle_initial"
    assert result.backup_path is not None
    assert database.check_sqlite_file(result.backup_path) == (True, "Base de données saine.")
    engine = database.create_db_engine(db_path)
    with engine.connect() as conn:
        assert conn.execute(select(schema.employees.c.uuid)).scalars().all() == [_EMPLOYEE_UUID]
        assert conn.execute(select(schema.attendance_events.c.event_type)).scalars().all() == ["IN"]
        assert conn.execute(select(schema.devices.c.activation_code)).scalar_one() == (
            "activated-test"
        )
        assert conn.execute(select(schema.sync_outbox.c.status)).scalar_one() == "PENDING"
        assert conn.execute(select(schema.sync_state.c.last_pull_cursor)).scalar_one() == (
            "cursor-test"
        )
    engine.dispose()
    assert migrator.current_revision(database.create_db_engine(db_path)) == (
        "0003_durable_sync_inbox"
    )
    assert config_path.read_text(encoding="utf-8") == ('{"device_uuid":"device-migration-test"}')
    assert {path: path.read_bytes() for path in secret_files} == secret_files


def test_unversioned_unknown_schema_is_refused_without_modification(
    isolated_data_dir: Path,
) -> None:
    db_path = paths.db_path()
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("CREATE TABLE employees (uuid TEXT PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO employees VALUES ('keep-me', 'Unknown schema')")
        conn.commit()
    original_hash = _file_hash(db_path)

    with pytest.raises(MigrationSafetyError, match="ne correspond exactement"):
        upgrade_to_head(database.create_db_engine(db_path))

    assert _file_hash(db_path) == original_hash
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT name FROM employees").fetchone() == ("Unknown schema",)


def test_existing_empty_database_is_not_treated_as_new(
    isolated_data_dir: Path,
) -> None:
    db_path = paths.db_path()
    db_path.touch()
    original_hash = _file_hash(db_path)

    with pytest.raises(MigrationSafetyError):
        upgrade_to_head(database.create_db_engine(db_path))

    assert _file_hash(db_path) == original_hash


def test_empty_alembic_version_table_is_refused_without_modification(
    isolated_data_dir: Path,
) -> None:
    db_path = paths.db_path()
    _create_database_at(db_path, "0001_socle_initial")
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DELETE FROM alembic_version")
        conn.commit()
    original_hash = _file_hash(db_path)

    with pytest.raises(MigrationSafetyError, match="alembic_version est vide"):
        upgrade_to_head(database.create_db_engine(db_path))

    assert _file_hash(db_path) == original_hash


def test_unknown_alembic_revision_is_refused_without_modification(
    isolated_data_dir: Path,
) -> None:
    db_path = paths.db_path()
    _create_database_at(db_path, "0001_socle_initial")
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("UPDATE alembic_version SET version_num='future_unknown_revision'")
        conn.commit()
    original_hash = _file_hash(db_path)

    with pytest.raises(MigrationSafetyError, match="n'est pas connue"):
        upgrade_to_head(database.create_db_engine(db_path))

    assert _file_hash(db_path) == original_hash


def test_revision_0001_migration_preserves_existing_rows(
    isolated_data_dir: Path,
) -> None:
    db_path = paths.db_path()
    _create_database_at(db_path, "0001_socle_initial")
    engine = database.create_db_engine(db_path)
    _seed_records(engine)
    engine.dispose()

    result = upgrade_to_head(database.create_db_engine(db_path))

    assert result.from_revision == "0001_socle_initial"
    assert result.to_revision == "0003_durable_sync_inbox"
    assert result.backup_path is not None
    assert database.check_sqlite_file(db_path)[0] is True
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT uuid FROM employees").fetchall() == [(_EMPLOYEE_UUID,)]
        assert conn.execute("SELECT uuid, event_type FROM attendance_events").fetchall() == [
            (_EVENT_UUID, "IN")
        ]
        assert conn.execute("SELECT status FROM sync_outbox").fetchall() == [("PENDING",)]


def test_revision_0002_adds_sync_inbox_and_keeps_new_movement_types(
    isolated_data_dir: Path,
) -> None:
    db_path = paths.db_path()
    _create_database_at(db_path, "0002_explicit_attendance_movements")
    engine = database.create_db_engine(db_path)
    _seed_records(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO attendance_events "
                "(uuid, employee_uuid, device_uuid, work_date, event_type, "
                "event_time, local_time, method, status, created_at, updated_at) "
                "VALUES ('return-test', :employee, :device, '2026-01-02', 'RETURN', "
                "'2026-01-02T12:00:00Z', '2026-01-02T12:00:00', 'QR_ONLY', 'VALID', "
                "'2026-01-02T12:00:00Z', '2026-01-02T12:00:00Z')"
            ),
            {"employee": _EMPLOYEE_UUID, "device": _DEVICE_UUID},
        )
    engine.dispose()
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DROP TABLE sync_inbox")
        conn.commit()

    result = upgrade_to_head(database.create_db_engine(db_path))

    assert result.applied is True
    assert result.backup_path is not None
    assert migrator.current_revision(database.create_db_engine(db_path)) == (
        "0003_durable_sync_inbox"
    )
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute(
            "SELECT event_type FROM attendance_events ORDER BY uuid"
        ).fetchall() == [("IN",), ("RETURN",)]
        assert conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name='sync_inbox'"
        ).fetchone() == (1,)


def test_downgrade_refuses_to_drop_retained_inbox_documents(
    isolated_data_dir: Path,
) -> None:
    engine = database.get_engine()
    upgrade_to_head(engine)
    with engine.begin() as conn:
        conn.execute(
            insert(schema.sync_inbox),
            {
                "collection": "employees",
                "entity_uuid": "employee-retained",
                "server_updated_at": "2026-01-01T00:00:00Z",
                "hlc": "0001",
                "payload_json": '{"data":{}}',
                "status": "REJECTED",
                "attempts": 1,
                "first_seen_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
            },
        )

    config = Config()
    config.set_main_option("script_location", str(paths.migrations_dir()))
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        with pytest.raises(RuntimeError, match="inbox documents are retained"):
            command.downgrade(config, "0002_explicit_attendance_movements")

    with engine.connect() as conn:
        assert conn.execute(select(schema.sync_inbox.c.entity_uuid)).scalar_one() == (
            "employee-retained"
        )


def test_failed_migration_leaves_original_database_unchanged(
    isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = paths.db_path()
    _create_database_at(db_path, "0001_socle_initial")
    engine = database.create_db_engine(db_path)
    _seed_records(engine)
    engine.dispose()
    original_hash = _file_hash(db_path)

    def fail_upgrade(*_args, **_kwargs) -> None:
        raise RuntimeError("simulated migration failure")

    monkeypatch.setattr(migrator.command, "upgrade", fail_upgrade)

    with pytest.raises(MigrationSafetyError, match="base d'origine n'a pas été remplacée"):
        upgrade_to_head(database.create_db_engine(db_path))

    assert _file_hash(db_path) == original_hash
    assert list(paths.backups_dir().glob("cscom-avant-migration-*.db"))


def test_data_change_during_migration_prevents_replacement(
    isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = paths.db_path()
    _create_database_at(db_path, "0001_socle_initial")
    engine = database.create_db_engine(db_path)
    _seed_records(engine)
    engine.dispose()
    original_hash = _file_hash(db_path)
    real_upgrade = command.upgrade

    def delete_employee(config: Config, revision: str) -> None:
        real_upgrade(config, revision)
        conn = config.attributes["connection"]
        conn.exec_driver_sql("DELETE FROM attendance_events")
        conn.exec_driver_sql("DELETE FROM employees WHERE uuid = ?", (_EMPLOYEE_UUID,))

    monkeypatch.setattr(migrator.command, "upgrade", delete_employee)

    with pytest.raises(
        MigrationSafetyError, match="nombre de lignes de attendance_events a changé"
    ):
        upgrade_to_head(database.create_db_engine(db_path))

    assert _file_hash(db_path) == original_hash
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT uuid FROM employees").fetchall() == [(_EMPLOYEE_UUID,)]


def test_backup_failure_prevents_migration(
    isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = paths.db_path()
    _create_database_at(db_path, "0001_socle_initial")
    original_hash = _file_hash(db_path)

    def fail_backup(*_args, **_kwargs) -> Path:
        raise OSError("simulated backup failure")

    monkeypatch.setattr(migrator, "backup_database", fail_backup)

    with pytest.raises(MigrationSafetyError, match="Impossible de créer"):
        upgrade_to_head(database.create_db_engine(db_path))

    assert _file_hash(db_path) == original_hash


def test_revision_0001_down_to_head_checker_accepts_only_forward_migration(
    isolated_data_dir: Path,
) -> None:
    _create_database_at(paths.db_path(), "0002_explicit_attendance_movements")
    engine = database.create_db_engine(paths.db_path())

    with pytest.raises(MigrationSafetyError, match="n'est pas une révision antérieure"):
        migrator._validate_revision_path(
            engine, "0002_explicit_attendance_movements", "0001_socle_initial"
        )

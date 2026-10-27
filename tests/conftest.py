"""Fixtures communes aux tests.

Chaque test travaille sur une base neuve dans un dossier temporaire : aucun test
ne peut toucher les données réelles d'un poste, et l'ordre d'exécution n'a
aucune influence sur les résultats.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from cscom.config import paths, secrets
from cscom.core.clock import HybridClock
from cscom.core.enums import DeviceType
from cscom.data import database
from cscom.data.migrator import upgrade_to_head
from cscom.data.repositories.base_repo import WriteContext
from cscom.services.context import AppContext, CurrentUser, DeviceInfo


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("CSCOM_DATA_DIR", str(tmp_path))
    paths.data_root.cache_clear()
    paths.ensure_directories()

    database.set_engine(None)
    secrets.set_store(secrets.SecretStore(tmp_path / "vault"))

    yield tmp_path

    engine = database._engine
    if engine is not None:
        engine.dispose()
    database.set_engine(None)
    secrets.set_store(None)
    paths.data_root.cache_clear()


@pytest.fixture
def migrated_db(isolated_data_dir: Path):
    upgrade_to_head()
    return database.get_engine()


@pytest.fixture
def device() -> DeviceInfo:
    return DeviceInfo(
        uuid="device-test-0001",
        name="Poste de test",
        device_type=DeviceType.ADMIN,
        hostname="TEST-PC",
        activated=True,
    )


@pytest.fixture
def context(migrated_db, device: DeviceInfo) -> AppContext:
    return AppContext(device)


@pytest.fixture
def write_context(device: DeviceInfo) -> WriteContext:
    return WriteContext(device_uuid=device.uuid, clock=HybridClock(device.uuid))


@pytest.fixture
def dev_user() -> CurrentUser:
    """Utilisateur disposant de tous les droits, pour tester la logique métier."""
    from cscom.core.enums import Role

    return CurrentUser(
        uuid="user-dev-0001",
        username="dev",
        full_name="Compte de test",
        role=Role.DEV,
        must_change_password=False,
    )

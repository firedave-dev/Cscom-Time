"""Sauvegarde quotidienne au démarrage."""

from __future__ import annotations

from cscom.config import paths
from cscom.data.database import daily_backup, get_engine
from cscom.data.migrator import upgrade_to_head


def test_one_backup_per_day() -> None:
    upgrade_to_head(get_engine())
    first = daily_backup()
    assert first is not None and first.exists()
    assert daily_backup() is None
    assert len(list(paths.backups_dir().glob("cscom-quotidienne-*.db"))) == 1

"""Outil de rattrapage : ce qu'un poste a gardé pour lui part vers le central."""

from __future__ import annotations

import runpy
from pathlib import Path

import pytest
from sqlalchemy import create_engine, insert

from cscom.data import schema

TOOL = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "tools" / "rattrapage_central.py"),
    run_name="rattrapage",
)


class _Result:
    def __init__(self, modified: int) -> None:
        self.modified_count = modified


class _Collection:
    def __init__(self) -> None:
        self.docs: dict[str, dict] = {}
        self.indexes: dict[str, dict] = {"_id_": {"key": [("_id", 1)]}}

    def index_information(self):
        return dict(self.indexes)

    def drop_index(self, name):
        del self.indexes[name]

    def create_index(self, field, **options):
        self.indexes[options["name"]] = {"key": [(field, 1)], **options}

    def find(self, _query, projection):
        return [
            {"_id": key, **{k: doc.get(k) for k in projection}}
            for key, doc in self.docs.items()
        ]

    def insert_one(self, document):
        self.docs[document["_id"]] = dict(document)

    def find_one(self, query):
        return next(
            (doc for doc in self.docs.values() if all(doc.get(k) == v for k, v in query.items())),
            None,
        )

    def update_one(self, query, change):
        current = self.docs.get(query["_id"])
        if current is None:
            return _Result(0)
        if "hlc" in query and not current.get("hlc", "") < query["hlc"]["$lt"]:
            return _Result(0)
        current.update(change["$set"])
        return _Result(1)


class _Database(dict):
    def __missing__(self, name):
        self[name] = _Collection()
        return self[name]


@pytest.fixture
def station(tmp_path: Path) -> Path:
    """Base d'un poste : deux services, dont un que le central connaît déjà."""
    path = tmp_path / "cscom.db"
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    schema.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            insert(schema.services),
            [
                {
                    "uuid": "svc-local-only",
                    "code": "MAT",
                    "name": "Maternité",
                    "is_active": 1,
                    "created_at": "2026-09-01T08:00:00.000Z",
                    "updated_at": "2026-09-01T08:00:00.000Z",
                },
                {
                    "uuid": "svc-shared",
                    "code": "DISPE",
                    "name": "Dispensaire (renommé ici)",
                    "is_active": 1,
                    "created_at": "2026-09-01T08:00:00.000Z",
                    "updated_at": "2026-10-01T08:00:00.000Z",
                },
                {
                    "uuid": "svc-other-station",
                    "code": "LAB",
                    "name": "Laboratoire",
                    "is_active": 1,
                    "created_at": "2026-09-01T08:00:00.000Z",
                    "updated_at": "2026-09-01T08:00:00.000Z",
                },
            ],
        )
    engine.dispose()
    return path


def _central() -> _Database:
    db = _Database()
    db["services"].insert_one(
        {
            "_id": "svc-shared",
            "code": "DISPE",
            "name": "Dispensaire",
            "hlc": "1756713600000:00000:x",
        }
    )
    # Même code, autre identifiant : créé par un autre poste.
    db["services"].insert_one(
        {"_id": "svc-elsewhere", "code": "LAB", "name": "Labo", "hlc": "1756713600000:00000:y"}
    )
    return db


def test_simulation_writes_nothing(station: Path) -> None:
    db = _central()
    assert TOOL["main"](["--base", str(station)], db=db) == 0
    assert set(db["services"].docs) == {"svc-shared", "svc-elsewhere"}


def test_missing_rows_are_sent_and_newer_ones_win(station: Path) -> None:
    db = _central()
    assert TOOL["main"](["--base", str(station), "--appliquer"], db=db) == 0

    services = db["services"].docs
    assert services["svc-local-only"]["code"] == "MAT"
    assert services["svc-local-only"]["is_active"] is True  # 0/1 SQLite → booléen
    assert services["svc-shared"]["name"] == "Dispensaire (renommé ici)"
    # Le doublon de code n'est jamais envoyé.
    assert "svc-other-station" not in services


def test_iso_dates_compare_with_central_hlc() -> None:
    order_key = TOOL["order_key"]
    assert order_key("2026-10-01T08:00:00.000Z") > order_key("1756713600000:00000:x")
    assert order_key("2025-01-01T00:00:00.000Z") < order_key("1756713600000:00000:x")


def test_an_empty_file_is_refused_before_asking_for_the_central(tmp_path: Path) -> None:
    import sqlite3

    empty = tmp_path / "cscom.db"
    sqlite3.connect(empty).close()
    (tmp_path / "db").mkdir(exist_ok=True)
    sqlite3.connect(tmp_path / "db" / "cscom.db").close()

    with pytest.raises(SystemExit) as stop:
        TOOL["main"](["--base", str(empty)], db=_central())
    assert "vide" in str(stop.value)
    assert str(tmp_path / "db" / "cscom.db") in str(stop.value)


def test_recent_writes_still_in_the_wal_are_read(station: Path) -> None:
    """Une copie faite application ouverte garde ses dernières écritures dans -wal."""
    import sqlite3

    writer = sqlite3.connect(station)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute(
        "INSERT INTO services (uuid, code, name, is_active, created_at, updated_at) "
        "VALUES ('svc-in-wal', 'PHARM', 'Pharmacie', 1, "
        "'2026-11-01T08:00:00.000Z', '2026-11-01T08:00:00.000Z')"
    )
    writer.commit()
    assert Path(str(station) + "-wal").stat().st_size > 0

    db = _central()
    try:
        TOOL["main"](["--base", str(station), "--appliquer"], db=db)
    finally:
        writer.close()
    assert "svc-in-wal" in db["services"].docs


def test_a_taken_matricule_can_be_freed_without_deleting_anything(tmp_path: Path) -> None:
    path = tmp_path / "cscom.db"
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    schema.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(
            insert(schema.employees),
            {
                "uuid": "emp-real",
                "matricule": "CSC-2026-001",
                "last_name": "Arby",
                "first_name": "Fatoumata",
                "hire_date": "2026-01-01",
                "status": "ACTIVE",
                "created_at": "2026-09-01T08:00:00.000Z",
                "updated_at": "2026-09-01T08:00:00.000Z",
            },
        )
    engine.dispose()

    db = _central()
    db["employees"].insert_one(
        {"_id": "emp-test", "matricule": "CSC-2026-001", "hlc": "1756713600000:00000:z"}
    )

    TOOL["main"](["--base", str(path), "--appliquer"], db=db)
    assert "emp-real" not in db["employees"].docs  # refusé sans l'option

    TOOL["main"](
        ["--base", str(path), "--appliquer", "--liberer-matricule", "CSC-2026-001"], db=db
    )
    employees = db["employees"].docs
    assert employees["emp-real"]["matricule"] == "CSC-2026-001"
    assert employees["emp-test"]["matricule"] == "CSC-2026-001-ANCIEN"


def test_the_wrong_badge_index_is_replaced(station: Path) -> None:
    """L'index sur « badgeCode » (champ absent) ne laissait entrer qu'un badge."""
    db = _central()
    db["employee_badges"].indexes["badgeCode_1"] = {"key": [("badgeCode", 1)], "unique": True}

    TOOL["main"](["--base", str(station), "--appliquer", "--corriger-index-badges"], db=db)

    indexes = db["employee_badges"].indexes
    assert "badgeCode_1" not in indexes
    assert indexes["badge_code_unique"]["key"] == [("badge_code", 1)]
    assert indexes["badge_code_unique"]["unique"] is True

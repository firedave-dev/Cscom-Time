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

    def find(self, _query, projection):
        return [
            {"_id": key, **{k: doc.get(k) for k in projection}}
            for key, doc in self.docs.items()
        ]

    def insert_one(self, document):
        self.docs[document["_id"]] = dict(document)

    def update_one(self, query, change):
        current = self.docs.get(query["_id"])
        if current is None or not current.get("hlc", "") < query["hlc"]["$lt"]:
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

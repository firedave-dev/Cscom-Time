"""Réémission des codes d'activation et des mots de passe centraux.

``tools/seed_mongo.py`` n'est pas empaqueté dans l'application, mais c'est lui
qui met en service la base centrale. Une erreur ici ne se voit qu'au moment où
l'on tente de réinstaller un poste — c'est-à-dire au pire moment. Ces tests
tournent sur une fausse base MongoDB : ils vérifient la logique, pas le réseau.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load_seed_module():
    spec = importlib.util.spec_from_file_location(
        "seed_mongo", ROOT / "tools" / "seed_mongo.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


seed = _load_seed_module()


class FakeCollection:
    """Le strict minimum de l'API pymongo utilisé par le script."""

    def __init__(self, documents: list[dict[str, Any]] | None = None) -> None:
        self.documents = documents or []
        self.updates: list[tuple[dict, dict]] = []

    @staticmethod
    def _matches(document: dict, query: dict) -> bool:
        return all(document.get(key) == value for key, value in query.items())

    def delete_many(self, query: dict):
        before = len(self.documents)
        self.documents = [d for d in self.documents if not self._matches(d, query)]
        removed = before - len(self.documents)
        return type("Result", (), {"deleted_count": removed})()

    def insert_one(self, document: dict) -> None:
        self.documents.append(document)

    def find_one(self, query: dict, projection: dict | None = None):
        return next((d for d in self.documents if self._matches(d, query)), None)

    def update_one(self, query: dict, update: dict) -> None:
        self.updates.append((query, update["$set"]))


@pytest.fixture
def db() -> dict[str, FakeCollection]:
    return {
        "users": FakeCollection(
            [
                {"_id": "u-pointage", "username": "pointage", "rev": 1},
                {"_id": "u-admin", "username": "administration", "rev": 1},
                {"_id": "u-dev", "username": "dev", "rev": 7},
            ]
        ),
        "devices": FakeCollection(
            [
                {"name": "Poste de pointage", "status": "APPROVED"},
                {
                    "name": "Poste d'administration",
                    "status": "PENDING",
                    "activationCode": "ANCIEN-CODE",
                },
            ]
        ),
    }


def test_reissue_codes_emits_one_per_device(db) -> None:
    issued = seed.reissue_codes(db)

    assert len(issued) == len(seed.DEVICES)
    assert {name for name, _kind, _code in issued} == {n for n, _k in seed.DEVICES}
    for _name, _kind, code in issued:
        assert len(code) == 14 and code.count("-") == 2


def test_reissue_codes_leaves_activated_devices_alone(db) -> None:
    """Un poste en service ne doit pas être renvoyé à l'écran d'installation."""
    seed.reissue_codes(db)

    approved = [d for d in db["devices"].documents if d.get("status") == "APPROVED"]
    assert len(approved) == 1
    assert approved[0]["name"] == "Poste de pointage"


def test_reissue_codes_discards_the_unused_pending_code(db) -> None:
    """Un code non consommé qui traîne est un code de trop."""
    seed.reissue_codes(db)

    codes = [d.get("activationCode") for d in db["devices"].documents]
    assert "ANCIEN-CODE" not in codes
    assert sum(1 for d in db["devices"].documents if d.get("status") == "PENDING") == 2


def test_reissue_passwords_returns_every_account(db) -> None:
    issued = seed.reissue_passwords(db)

    assert {username for username, _label, _password in issued} == {
        username for username, _role, _name in seed.ACCOUNTS
    }
    for _username, _label, password in issued:
        assert len(password) == 14


def test_reissue_passwords_stores_only_a_hash(db) -> None:
    """La base centrale ne doit jamais contenir le mot de passe en clair."""
    issued = seed.reissue_passwords(db)
    passwords = {password for _u, _l, password in issued}

    for _query, values in db["users"].updates:
        assert values["password_hash"] not in passwords
        assert values["password_hash"].startswith("$argon2")


def test_reissue_passwords_bumps_revision_so_posts_adopt_it(db) -> None:
    """Sans incrément, un poste garderait l'ancien en se croyant plus à jour."""
    seed.reissue_passwords(db)

    revisions = {query["_id"]: values["rev"] for query, values in db["users"].updates}
    assert revisions == {"u-pointage": 2, "u-admin": 2, "u-dev": 8}

    for _query, values in db["users"].updates:
        assert values["hlc"].endswith(":seed")
        assert values["hlc"] == values["updated_at"]


def test_reissue_passwords_unlocks_the_account(db) -> None:
    """Un compte perdu est souvent aussi un compte verrouillé par les essais."""
    seed.reissue_passwords(db)

    for _query, values in db["users"].updates:
        assert values["failed_attempts"] == 0
        assert values["locked_until"] is None
        assert values["is_active"] is True
        assert values["must_change_password"] is False


def test_reissue_passwords_skips_accounts_that_do_not_exist(db) -> None:
    db["users"].documents = [{"_id": "u-dev", "username": "dev", "rev": 1}]

    issued = seed.reissue_passwords(db)

    assert [username for username, _l, _p in issued] == ["dev"]


def test_print_reminders_shows_the_passwords(capsys) -> None:
    """Les taire reviendrait à les perdre à l'instant même où ils sont créés.

    C'est exactement ce que faisait la première version : les mots de passe
    étaient engendrés, passés à cette fonction, et jamais affichés.
    """
    seed.print_reminders(
        [("Poste de pointage", "KIOSK", "AAAA-BBBB-CCCC")],
        [("dev", "Développeur", "DDDD-EEEE-FFFF")],
    )

    output = capsys.readouterr().out
    assert "AAAA-BBBB-CCCC" in output
    assert "DDDD-EEEE-FFFF" in output
    assert "dev" in output

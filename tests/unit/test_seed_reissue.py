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
        self.indexes: list[tuple[list, dict]] = []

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

    def update_one(self, query: dict, update: dict) -> Any:
        self.updates.append((query, update["$set"]))
        document = self.find_one(query)
        if document is None:
            return type("Result", (), {"matched_count": 0})()
        document.update(update.get("$set", {}))
        for key in update.get("$unset", {}):
            document.pop(key, None)
        return type("Result", (), {"matched_count": 1})()

    def find(self, query: dict):
        return [d for d in self.documents if self._matches(d, query)]

    def create_index(self, keys: list, **options) -> str:
        self.indexes.append((keys, options))
        return options.get("name", "test-index")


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
                {
                    "name": "Poste de pointage",
                    "deviceType": "KIOSK",
                    "status": "APPROVED",
                },
                {
                    "_id": "pending-admin",
                    "name": "Poste d'administration",
                    "deviceType": "ADMIN",
                    "status": "PENDING",
                    "activationCode": "ANCIEN-CODE",
                },
            ]
        ),
    }


def test_reissue_codes_only_targets_default_pending_devices(db) -> None:
    issued = seed.reissue_codes(db)

    assert len(issued) == 1
    assert {name for name, _kind, _code in issued} == {"Poste d'administration"}
    pending = next(
        row for row in db["devices"].documents if row.get("status") == "PENDING"
    )
    assert pending["activationCodeHash"] == seed.secret_digest(issued[0][2])
    assert "activationCode" not in pending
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
    assert sum(1 for d in db["devices"].documents if d.get("status") == "PENDING") == 1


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


def test_create_device_allows_duplicate_names_and_types(db) -> None:
    before = [dict(document) for document in db["devices"].documents]
    codes = iter(("AAAA-BBBB-CCCC", "DDDD-EEEE-FFFF"))

    first = seed.create_device(
        db, "Poste partagé", "ADMIN", code_factory=lambda: next(codes)
    )
    second = seed.create_device(
        db, "Poste partagé", "ADMIN", code_factory=lambda: next(codes)
    )

    assert first[:2] == second[:2] == ("Poste partagé", "ADMIN")
    assert first[2] != second[2]
    assert db["devices"].documents[: len(before)] == before
    assert len(db["devices"].documents) == len(before) + 2
    assert all(
        document["status"] == "PENDING"
        for document in db["devices"].documents[len(before) :]
    )
    assert all(
        "activationCode" not in document
        and document.get("activationCodeHash")
        for document in db["devices"].documents[len(before) :]
    )
    assert not db["users"].updates


@pytest.mark.parametrize("count", [1, 2, 3, 5, 10])
def test_device_provisioning_has_no_small_fixed_limit(db, count: int) -> None:
    db["devices"].documents.clear()
    for index in range(count):
        seed.create_device(db, f"Poste {index}", "KIOSK")

    pending = [
        document
        for document in db["devices"].documents
        if document.get("name", "").startswith("Poste ")
    ]
    assert len(pending) == count


def test_create_device_retries_a_code_already_in_use(db) -> None:
    db["devices"].documents.append(
        {"_id": "existing", "activationCode": "USED-CODE"}
    )
    codes = iter(("USED-CODE", "NEW-CODE"))

    device = seed.create_device(
        db, "Kiosque", "KIOSK", code_factory=lambda: next(codes)
    )

    assert device == ("Kiosque", "KIOSK", "NEW-CODE")
    assert len(db["devices"].documents) == 4


def test_create_device_retries_a_code_collision_during_insert(db) -> None:
    from pymongo.errors import DuplicateKeyError

    devices = db["devices"]
    insert_one = devices.insert_one
    collided = False

    def insert_with_collision(document: dict) -> None:
        nonlocal collided
        if not collided:
            collided = True
            devices.documents.append(
                {
                    "_id": "concurrent",
                    "activationCodeHash": document["activationCodeHash"],
                }
            )
            raise DuplicateKeyError("duplicate activation code")
        insert_one(document)

    devices.insert_one = insert_with_collision
    codes = iter(("RACE-CODE", "UNIQUE-CODE"))

    device = seed.create_device(
        db, "Poste", "ADMIN", code_factory=lambda: next(codes)
    )

    assert device == ("Poste", "ADMIN", "UNIQUE-CODE")
    assert len(devices.documents) == 4


def test_create_device_rejects_invalid_name_and_type(db) -> None:
    with pytest.raises(ValueError, match="nom"):
        seed.create_device(db, "   ", "ADMIN")
    with pytest.raises(ValueError, match="ADMIN ou KIOSK"):
        seed.create_device(db, "Poste", "MIXED")
    assert len(db["devices"].documents) == 2


def test_create_device_fails_after_repeated_code_collisions(db) -> None:
    db["devices"].documents.append({"activationCode": "SAME-CODE"})

    with pytest.raises(RuntimeError, match="2 tentatives"):
        seed.create_device(
            db, "Poste", "ADMIN", code_factory=lambda: "SAME-CODE", max_code_attempts=2
        )
    assert len(db["devices"].documents) == 3


def test_device_lifecycle_targets_one_id_and_hashes_replacement_code(db) -> None:
    target = db["devices"].documents[1]
    target.update({"_id": "device-target", "tokenHash": "old-token-hash"})
    other = dict(db["devices"].documents[0], _id="device-other")

    seed.revoke_device(db, "device-target")

    assert target["status"] == "REVOKED"
    assert target["tokenHash"] == "old-token-hash"
    assert other["status"] == "APPROVED"
    assert "activationCode" not in target

    code = seed.reissue_device_code(db, "device-target")

    assert target["status"] == "PENDING"
    assert target["activationCodeHash"] == seed.secret_digest(code)
    assert "activationCode" not in target
    assert "tokenHash" not in target
    assert other["status"] == "APPROVED"


def test_device_replacement_requires_revocation_first(db) -> None:
    db["devices"].documents[0]["_id"] = "approved"

    with pytest.raises(ValueError, match="Révoquez d'abord"):
        seed.reissue_device_code(db, "approved")


def test_menu_adds_multiple_devices_and_handles_invalid_selections(db) -> None:
    answers = iter(
        (
            "invalide",
            "1",
            "Poste partagé",
            "x",
            "2",
            "1",
            "Poste partagé",
            "1",
            "0",
        )
    )
    codes = iter(("AAAA-BBBB-CCCC", "DDDD-EEEE-FFFF"))
    messages: list[str] = []

    issued = seed.add_devices_interactively(
        db,
        input_func=lambda _prompt: next(answers),
        print_func=messages.append,
        code_factory=lambda: next(codes),
    )

    assert issued == [
        ("Poste partagé", "KIOSK", "AAAA-BBBB-CCCC"),
        ("Poste partagé", "ADMIN", "DDDD-EEEE-FFFF"),
    ]
    assert len(db["devices"].documents) == 4
    assert db["devices"].indexes == [
        (
            [("activationCodeHash", 1)],
            {
                "unique": True,
                "sparse": True,
                "name": "ux_devices_activation_code_hash",
            },
        )
    ]
    assert any("Choix invalide" in message for message in messages)
    assert any("Type invalide" in message for message in messages)
    assert not db["users"].updates


@pytest.mark.parametrize("exception", [KeyboardInterrupt, EOFError])
def test_menu_handles_user_interruptions(db, exception) -> None:
    messages: list[str] = []

    def interrupted_input(_prompt: str) -> str:
        raise exception

    assert seed.add_devices_interactively(
        db, input_func=interrupted_input, print_func=messages.append
    ) == []
    assert len(db["devices"].documents) == 2
    assert any("interrompu" in message for message in messages)

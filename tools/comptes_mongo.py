"""Gestion des comptes dans la base centrale MongoDB, sans console Atlas.

    .\\.venv\\Scripts\\python.exe tools\\comptes_mongo.py

Menu :

    1. lister les comptes (identifiant, rôle, nombre de doublons) ;
    2. vider tous les comptes, avec leurs sessions et compteurs d'échec API ;
    3. créer un compte avec un mot de passe que vous choisissez ;
    4. tout refaire : vider, puis créer les trois comptes de base.

L'adresse de connexion est lue dans ``CSCOM_MONGO_URI`` ou demandée sans écho.
Les mots de passe sont saisis sans écho, vérifiés, puis stockés hachés
(Argon2id) : ni la base ni ce script ne peuvent les restituer.

À lancer dans un vrai terminal (PowerShell) : la saisie masquée ne fonctionne
pas à travers un tube.
"""

from __future__ import annotations

import os
import sys
import uuid
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

from cscom.core.enums import Role  # noqa: E402
from cscom.core.security.passwords import (  # noqa: E402
    check_strength,
    hash_password,
    verify_password,
)

DATABASE = "cscom_socoura"

# Les trois comptes du centre : identifiants fixes (docs/03-mongodb-sync.md §4).
ACCOUNTS: dict[str, tuple[Role, str]] = {
    "pointage": (Role.POINTAGE, "Chargé de pointage"),
    "administration": (Role.ADMIN, "Administration du centre"),
    "dev": (Role.DEV, "Compte développeur"),
}


# --- Connexion -----------------------------------------------------------------


def read_uri() -> str:
    uri = os.environ.get("CSCOM_MONGO_URI", "").strip()
    if not uri:
        print("Adresse de connexion Atlas (elle ne s'affichera pas) :")
        uri = getpass("  mongodb+srv://… : ").strip()
    if not uri.startswith(("mongodb://", "mongodb+srv://")):
        raise SystemExit("Adresse invalide : elle doit commencer par mongodb+srv://")
    return uri


def connect(uri: str):
    try:
        from pymongo import MongoClient
    except ImportError:
        raise SystemExit(
            "pymongo n'est pas installé : pip install -r requirements.txt"
        ) from None

    print("\nConnexion à la base centrale…")
    client = MongoClient(uri, serverSelectionTimeoutMS=8000)
    try:
        client.admin.command("ping")
    except Exception as error:
        raise SystemExit(
            f"Connexion impossible : {error}\n\n"
            "Vérifiez Network Access sur Atlas, ainsi que l'utilisateur et le "
            "mot de passe contenus dans l'adresse."
        ) from None
    print("Connexion établie.\n")
    return client


# --- Actions -------------------------------------------------------------------


def list_accounts(db) -> None:
    rows = list(
        db["users"].find(
            {}, {"username": 1, "role": 1, "is_active": 1, "deleted_at": 1}
        ).sort("username", 1)
    )
    if not rows:
        print("Aucun compte dans la base centrale.")
        return
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.get("username", "?")] = counts.get(row.get("username", "?"), 0) + 1
    print(f"{len(rows)} compte(s) :")
    for row in rows:
        state = "supprimé" if row.get("deleted_at") else (
            "actif" if row.get("is_active") else "désactivé"
        )
        name, role = row.get("username", "?"), row.get("role", "?")
        print(f"  {name:<16} {role:<9} {state:<10} {row['_id']}")
    duplicates = {name: n for name, n in counts.items() if n > 1}
    if duplicates:
        print("\n⚠ Doublons : " + ", ".join(f"{k} ×{v}" for k, v in duplicates.items()))


def purge_accounts(db) -> bool:
    total = db["users"].count_documents({})
    print(f"⚠ {total} compte(s) vont être supprimés de la base centrale,")
    print("  avec toutes les sessions API et les compteurs d'échec de connexion.")
    if input("  Confirmer en tapant SUPPRIMER : ").strip() != "SUPPRIMER":
        print("Annulé, rien n'a été touché.")
        return False

    users = db["users"].delete_many({}).deleted_count
    sessions = db["api_user_sessions"].delete_many({}).deleted_count
    attempts = db["api_login_attempts"].delete_many({}).deleted_count
    print(
        f"  {users} compte(s), {sessions} session(s), "
        f"{attempts} compteur(s) supprimés."
    )
    ensure_unique_username(db)
    return True


def ensure_unique_username(db) -> None:
    """Empêche les postes de recréer des doublons d'identifiant."""
    try:
        db["users"].create_index("username", unique=True, name="username_unique")
        print("  Index d'unicité sur l'identifiant en place.")
    except Exception as error:
        print(f"  ⚠ Index d'unicité non créé ({error}). Videz d'abord les doublons.")


def ask_password(username: str) -> str:
    while True:
        password = getpass(f"  Mot de passe pour « {username} » : ")
        strength = check_strength(password)
        if not strength.ok:
            print(f"  {strength.message}")
            continue
        if getpass("  Confirmation : ") != password:
            print("  Les deux saisies diffèrent, recommencez.")
            continue
        return password


def create_account(db, username: str | None = None) -> bool:
    if username is None:
        print("Quel compte créer ?")
        names = list(ACCOUNTS)
        for index, name in enumerate(names, start=1):
            print(f"  {index}. {name} ({ACCOUNTS[name][0].value})")
        choice = input("  Choix : ").strip()
        if not choice.isdigit() or not 1 <= int(choice) <= len(names):
            print("Choix invalide.")
            return False
        username = names[int(choice) - 1]

    role, default_name = ACCOUNTS[username]
    if db["users"].find_one({"username": username}) is not None:
        print(f"« {username} » existe déjà dans la base centrale : rien n'est créé.")
        return False

    full_name = input(f"  Nom affiché [{default_name}] : ").strip() or default_name
    password = ask_password(username)
    digest = hash_password(password)
    if not verify_password(password, digest):  # garde-fou, ne doit jamais arriver
        raise SystemExit("Échec du hachage : compte non créé.")

    now = datetime.now(UTC)
    # Horodatage logique au format des postes ; « seed » le distingue d'un poste.
    stamp = f"{int(now.timestamp() * 1000):013d}:00000:seed"
    db["users"].insert_one(
        {
            "_id": str(uuid.uuid4()),
            "username": username,
            "password_hash": digest,
            "full_name": full_name,
            "role": role.value,
            "is_active": True,
            "must_change_password": False,
            "is_system": True,
            "failed_attempts": 0,
            "locked_until": None,
            "email": None,
            "phone": None,
            "employee_uuid": None,
            "password_changed_at": now.isoformat(),
            "created_at": now.isoformat(),
            "updated_at": stamp,
            "hlc": stamp,
            "rev": 1,
            "origin_device": "seed",
            "updated_by": None,
            "deleted_at": None,
            "serverUpdatedAt": now,
        }
    )
    print(f"  ✓ Compte « {username} » ({role.value}) créé.\n")
    return True


def rebuild_all(db) -> None:
    if not purge_accounts(db):
        return
    print()
    for username in ACCOUNTS:
        create_account(db, username)


# --- Menu ----------------------------------------------------------------------


def main() -> int:
    client = connect(read_uri())
    db = client[DATABASE]
    actions = {
        "1": ("Lister les comptes", lambda: list_accounts(db)),
        "2": ("Vider tous les comptes", lambda: purge_accounts(db)),
        "3": ("Créer un compte", lambda: create_account(db)),
        "4": ("Tout refaire (vider + créer les 3 comptes)", lambda: rebuild_all(db)),
    }
    try:
        while True:
            print("\n=== Comptes de la base centrale ===")
            for key, (label, _) in actions.items():
                print(f"  {key}. {label}")
            print("  0. Quitter")
            choice = input("Choix : ").strip()
            if choice == "0":
                return 0
            if choice not in actions:
                print("Choix invalide.")
                continue
            print()
            actions[choice][1]()
    except (KeyboardInterrupt, EOFError):
        print("\nInterrompu.")
        return 1
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())

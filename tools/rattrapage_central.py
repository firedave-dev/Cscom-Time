"""Rattrape dans MongoDB ce qu'un poste a gardé pour lui.

Cas d'origine : le « Poste Directrice Technique » détient des services, postes,
horaires, types de garde et deux employés que la base centrale n'a jamais
reçus. Les autres postes reçoivent donc des fiches qui pointent vers rien.

L'outil lit une **copie** de la base SQLite du poste et envoie à MongoDB :

* tout enregistrement absent de la base centrale ;
* tout enregistrement modifiable dont la version locale est plus récente
  (dernier écrivain gagne, comme la synchronisation normale).

Il n'efface jamais rien, ne touche ni aux comptes (``users``) ni aux postes
(``devices``), et ne réécrit jamais un enregistrement en ajout seul.

Par défaut il **n'écrit rien** : il affiche ce qu'il ferait. Ajouter
``--appliquer`` pour envoyer.

    # 1. Sur le poste, fermer l'application puis copier le dossier
    #    C:\\ProgramData\\CSCOM\\db\\ entier : cscom.db ET cscom.db-wal,
    #    qui contient les modifications récentes.
    # 2. Sur la machine de développement :
    python tools\\rattrapage_central.py --base D:\\CSCOM\\db\\cscom.db
    python tools\\rattrapage_central.py --base D:\\CSCOM\\db\\cscom.db --appliquer

``--corriger-index-badges`` remplace l'index d'unicité posé à tort sur
``badgeCode`` (champ inexistant : il ne laissait entrer qu'un seul badge) par
un index sur ``badge_code``.

Un matricule déjà pris au central par une autre fiche (une fiche de test,
typiquement) peut être libéré : ``--liberer-matricule CSC-2026-001`` renomme la
fiche centrale qui l'occupe en ``CSC-2026-001-ANCIEN``, sans rien effacer.

Les encodages faciaux restent chiffrés : ils sont transmis tels quels.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

from sqlalchemy import Boolean  # noqa: E402

from cscom.core.clock import hlc_order_key  # noqa: E402
from cscom.data import schema  # noqa: E402
from cscom.sync.backend import APPEND_ONLY, SYNC_ORDER  # noqa: E402

DATABASE = "cscom_socoura"
EXCLUDED = {"users", "devices"}
TABLES = tuple(table for table in SYNC_ORDER if table not in EXCLUDED)

_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T")

# Identité métier : deux postes qui ont créé chacun « MAT » ou le même
# matricule ont produit deux enregistrements distincts. On n'envoie jamais le
# second : la base centrale aurait deux « Maternité ».
NATURAL_KEYS = {
    "services": "code",
    "positions": "code",
    "leave_types": "code",
    "shift_types": "code",
    "holidays": "holiday_date",
    "employees": "matricule",
}


# --- Horodatage ----------------------------------------------------------------


order_key = hlc_order_key


def hlc_of(row: dict[str, Any]) -> str:
    value = row.get("updated_at") or row.get("created_at") or ""
    if value and not _ISO.match(value):
        return value  # déjà un HLC reçu de la base centrale
    key = order_key(value) or f"{0:013d}:00000:"
    return key + str(row.get("origin_device") or "rattrapage")


# --- Lecture locale ------------------------------------------------------------


def local_rows(conn: sqlite3.Connection, table_name: str) -> list[dict[str, Any]]:
    table = schema.metadata.tables[table_name]
    booleans = {c.name for c in table.columns if isinstance(c.type, Boolean)}
    conn.row_factory = sqlite3.Row
    rows = []
    for raw in conn.execute(f'SELECT * FROM "{table_name}"'):
        row = dict(raw)
        for name in booleans:
            if row.get(name) is not None:
                row[name] = bool(row[name])
        rows.append(row)
    return rows


def to_document(row: dict[str, Any], now: datetime) -> dict[str, Any]:
    document = {key: value for key, value in row.items() if key != "uuid"}
    document["_id"] = row["uuid"]
    document["hlc"] = hlc_of(row)
    document["serverUpdatedAt"] = now
    return document


# --- Analyse -------------------------------------------------------------------


def plan(
    conn: sqlite3.Connection, db, freed: frozenset[str] = frozenset()
) -> dict[str, dict[str, list]]:
    """Pour chaque table : ce qui manque au central, ce qui y est plus ancien.

    ``freed`` : matricules que l'appel libérera au central avant d'envoyer.
    """
    result: dict[str, dict[str, list]] = {}
    for table_name in TABLES:
        rows = local_rows(conn, table_name)
        if not rows:
            continue
        remote = {
            doc["_id"]: doc.get("hlc", "")
            for doc in db[table_name].find({}, {"hlc": 1})
        }
        missing = [row for row in rows if row["uuid"] not in remote]
        clashes = []
        key = NATURAL_KEYS.get(table_name)
        if key and missing:
            taken = {
                doc.get(key): doc["_id"]
                for doc in db[table_name].find({}, {key: 1})
                if doc.get(key) is not None
                and not (table_name == "employees" and doc.get(key) in freed)
            }
            clashes = [row for row in missing if row.get(key) in taken]
            missing = [row for row in missing if row.get(key) not in taken]
        newer = []
        if table_name not in APPEND_ONLY:
            newer = [
                row
                for row in rows
                if row["uuid"] in remote
                and order_key(hlc_of(row)) > order_key(remote[row["uuid"]])
            ]
        if missing or newer or clashes:
            result[table_name] = {"missing": missing, "newer": newer, "clashes": clashes}
    return result


def dangling_references(conn: sqlite3.Connection, db, todo: dict) -> list[str]:
    """Références qui resteraient cassées même après le rattrapage."""
    known: dict[str, set[str]] = {}

    def ids(table_name: str) -> set[str]:
        if table_name not in known:
            central = {doc["_id"] for doc in db[table_name].find({}, {"_id": 1})}
            pushed = {row["uuid"] for row in todo.get(table_name, {}).get("missing", [])}
            known[table_name] = central | pushed
        return known[table_name]

    problems = []
    for table_name in TABLES:
        table = schema.metadata.tables[table_name]
        foreign = [
            (fk.parent.name, fk.column.table.name)
            for fk in table.foreign_keys
            if fk.column.table.name in SYNC_ORDER and fk.column.table.name not in EXCLUDED
        ]
        if not foreign:
            continue
        for row in local_rows(conn, table_name):
            for column, target in foreign:
                value = row.get(column)
                if value and value not in ids(target):
                    problems.append(f"{table_name}/{row['uuid']} : {column}={value}")
    return problems


def describe_employees(rows: list[dict[str, Any]]) -> None:
    for row in rows:
        name = f"{row.get('last_name') or ''} {row.get('first_name') or ''}".strip()
        print(f"       · {row.get('matricule')}  {name}")


# --- Écriture ------------------------------------------------------------------


def free_matricules(
    db, matricules: frozenset[str], local_uuids: set[str], now: datetime
) -> list[str]:
    """Renomme la fiche centrale qui occupe chaque matricule, sans l'effacer."""
    done = []
    stamp = f"{int(now.timestamp() * 1000):013d}:00000:rattrapage"
    for matricule in sorted(matricules):
        holder = db["employees"].find_one({"matricule": matricule})
        if holder is None or holder["_id"] in local_uuids:
            continue  # libre, ou déjà occupé par la bonne fiche
        renamed = f"{matricule}-ANCIEN"
        db["employees"].update_one(
            {"_id": holder["_id"]},
            {
                "$set": {
                    "matricule": renamed,
                    "hlc": stamp,
                    "updated_at": stamp,
                    "serverUpdatedAt": now,
                }
            },
        )
        done.append(f"{matricule} → {renamed} ({holder['_id']})")
    return done


def fix_badge_index(db) -> list[str]:
    """Remplace l'index unique sur « badgeCode » par un index sur « badge_code »."""
    collection = db["employee_badges"]
    done = []
    for name, spec in collection.index_information().items():
        if [field for field, _ in spec.get("key", [])] == ["badgeCode"]:
            collection.drop_index(name)
            done.append(f"index {name} (badgeCode) supprimé")
    collection.create_index(
        "badge_code",
        unique=True,
        name="badge_code_unique",
        partialFilterExpression={"badge_code": {"$type": "string"}},
    )
    done.append("index badge_code_unique (badge_code) en place")
    return done


def apply(db, todo: dict) -> tuple[int, int, list[str]]:
    from pymongo.errors import DuplicateKeyError

    now = datetime.now(UTC)
    inserted = updated = 0
    errors: list[str] = []
    for table_name in TABLES:  # parents d'abord, comme la synchronisation
        work = todo.get(table_name)
        if not work:
            continue
        collection = db[table_name]
        for row in work["missing"]:
            try:
                collection.insert_one(to_document(row, now))
                inserted += 1
            except DuplicateKeyError as error:
                errors.append(f"{table_name}/{row['uuid']} : doublon ({error.details})")
        for row in work["newer"]:
            document = to_document(row, now)
            # N'écrase que si personne n'a écrit plus récent entre-temps.
            result = collection.update_one(
                {"_id": row["uuid"], "hlc": {"$lt": document["hlc"]}},
                {"$set": {k: v for k, v in document.items() if k != "_id"}},
            )
            updated += result.modified_count
    return inserted, updated, errors


# --- Programme -----------------------------------------------------------------


def open_copy(path: Path) -> tuple[sqlite3.Connection, Path]:
    """Ouvre une copie temporaire de la base, journal WAL compris.

    Les écritures récentes d'un poste vivent dans ``cscom.db-wal`` tant
    qu'elles n'ont pas été reportées dans ``cscom.db`` : lire le fichier seul
    les ignorerait. On copie les trois fichiers pour ne jamais toucher à
    l'original (clé USB, lecture seule…).
    """
    workdir = Path(tempfile.mkdtemp(prefix="cscom-rattrapage-"))
    for suffix in ("", "-wal", "-shm"):
        source = path.with_name(path.name + suffix)
        if source.is_file():
            shutil.copy2(source, workdir / source.name)
    return sqlite3.connect(workdir / path.name), workdir


def station_name(path: Path) -> str | None:
    """Nom du poste, lu dans le config.json voisin (…\\CSCOM\\config.json)."""
    import json

    for folder in (path.parent, path.parent.parent):
        config = folder / "config.json"
        if config.is_file():
            try:
                return json.loads(config.read_text(encoding="utf-8")).get("device_name")
            except (OSError, ValueError):
                return None
    return None


def check_station_base(conn: sqlite3.Connection, path: Path) -> None:
    tables = {
        row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if {"employees", "devices"} <= tables:
        return
    hint = ""
    nested = path.parent / "db" / path.name
    if nested.is_file():
        hint = f"\nLa base du poste est sans doute : {nested}"
    raise SystemExit(
        f"{path} n'est pas une base de poste CSCOM "
        f"({'vide' if not tables else 'tables manquantes'}).{hint}"
    )



def read_uri() -> str:
    uri = os.environ.get("CSCOM_MONGO_URI", "").strip()
    if not uri:
        print("Adresse de connexion Atlas (elle ne s'affichera pas) :")
        uri = getpass("  mongodb+srv://… : ").strip()
    if not uri.startswith(("mongodb://", "mongodb+srv://")):
        raise SystemExit("Adresse invalide : elle doit commencer par mongodb+srv://")
    return uri


def main(argv: list[str] | None = None, *, db=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", required=True, help="copie du fichier cscom.db du poste")
    parser.add_argument("--appliquer", action="store_true", help="écrire dans MongoDB")
    parser.add_argument(
        "--liberer-matricule",
        action="append",
        default=[],
        metavar="MATRICULE",
        help="renommer la fiche centrale qui occupe ce matricule (répétable)",
    )
    parser.add_argument(
        "--corriger-index-badges",
        action="store_true",
        help="remplacer l'index unique erroné sur badgeCode par badge_code",
    )
    args = parser.parse_args(argv)
    freed = frozenset(args.liberer_matricule)

    path = Path(args.base)
    if not path.is_file():
        raise SystemExit(f"Fichier introuvable : {path}")
    conn, workdir = open_copy(path)
    try:
        check_station_base(conn, path)
    except SystemExit:
        conn.close()
        shutil.rmtree(workdir, ignore_errors=True)
        raise

    client = None
    if db is None:
        from pymongo import MongoClient

        client = MongoClient(read_uri(), serverSelectionTimeoutMS=8000)
        client.admin.command("ping")
        db = client[DATABASE]

    try:
        origin = station_name(path)
        print(f"\nBase lue : {path}" + (f" (poste « {origin} »)" if origin else ""))

        if freed:
            print("\nMatricules à libérer au central : " + ", ".join(sorted(freed)))
        todo = plan(conn, db, freed)
        if not todo:
            print("La base centrale a déjà tout ce que contient ce poste.")
        else:
            print("\nÀ envoyer vers la base centrale :")
            for table_name, work in todo.items():
                print(
                    f"  {table_name:<20} {len(work['missing']):>4} absent(s)"
                    f"  {len(work['newer']):>4} plus récent(s) ici"
                )
                if table_name == "employees":
                    describe_employees(work["missing"] + work["newer"])
                key = NATURAL_KEYS.get(table_name)
                for row in work["clashes"]:
                    print(
                        f"       ⚠ non envoyé : {key}={row.get(key)!r} existe déjà au "
                        f"central sous un autre identifiant ({row['uuid']})"
                    )

        problems = dangling_references(conn, db, todo)
        if problems:
            print(f"\n⚠ {len(problems)} référence(s) resteront cassées (absentes ici aussi) :")
            for line in problems[:30]:
                print(f"    {line}")
        else:
            print("\nAprès rattrapage, toutes les références de ce poste seront résolues.")

        if not args.appliquer:
            print("\nSimulation uniquement. Relancez avec --appliquer pour envoyer.")
            return 0
        if not todo:
            return 0

        local_employees = {
            row[0] for row in conn.execute("SELECT uuid FROM employees")
        }
        if args.corriger_index_badges:
            for line in fix_badge_index(db):
                print(f"  ✓ {line}")
        for line in free_matricules(db, freed, local_employees, datetime.now(UTC)):
            print(f"  ✓ matricule libéré : {line}")
        inserted, updated, errors = apply(db, todo)
        print(f"\n✓ {inserted} enregistrement(s) ajouté(s), {updated} mis à jour.")
        for line in errors:
            print(f"  ⚠ {line}")
        return 1 if errors else 0
    finally:
        conn.close()
        shutil.rmtree(workdir, ignore_errors=True)
        if client is not None:
            client.close()


if __name__ == "__main__":
    sys.exit(main())

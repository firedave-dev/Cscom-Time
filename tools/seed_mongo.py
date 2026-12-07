"""Préparation de la base centrale MongoDB.

    .\\.venv\\Scripts\\python.exe tools\\seed_mongo.py

Options, pour revenir sur une base déjà préparée :

    --ajouter-poste    ouvre un menu pour ajouter un ou plusieurs postes ADMIN
                       ou KIOSK sans modifier les postes existants ;
    --gerer-postes     liste, révoque ou réactive un poste sélectionné par son ID ;
    --codes            réémet des codes d'activation neufs. Un code ne sert
                       qu'une fois : après une installation, il faut en
                       redemander un pour réinstaller le poste.
    --mots-de-passe    réémet les mots de passe des trois comptes et les
                       affiche. À utiliser quand ils ont été perdus : ils ne
                       sont stockés que hachés, donc irrécupérables autrement.
                       Les postes déjà installés reçoivent les nouveaux à leur
                       prochaine synchronisation.
    --reset            vide les données métier (comptes et postes conservés).

Ce que le script crée :
  * les **index** de chaque collection, dont ``serverUpdatedAt`` sans lequel la
    synchronisation relirait tout à chaque cycle ;
  * le document ``org_config``, carte d'identité du centre ;
  * les **codes d'activation** des postes, à saisir au premier lancement.

  * les **trois comptes du centre**, avec leurs mots de passe définitifs. Ils
    sont les mêmes sur tous les postes : à l'installation, chaque poste les
    reçoit de la base centrale et l'agent se connecte directement. Il n'y a
    plus de mot de passe provisoire à noter, ni à changer.

Ce que le script ne fait **pas** : il ne crée ni l'utilisateur Atlas ni la
liste d'accès. Cela se fait dans la console Atlas, et le script rappelle quoi
y régler.

Les mots de passe sont affichés **une seule fois**. Seul le compte développeur
peut les réinitialiser ensuite, depuis l'écran d'administration.

L'adresse de connexion n'est jamais passée en argument de ligne de commande —
elle finirait dans l'historique du terminal. Le script la lit dans la variable
d'environnement ``CSCOM_MONGO_URI``, ou la demande à la saisie.
"""

from __future__ import annotations

import os
import secrets
import sys
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

from cscom.constants import APP_VERSION, ORG_HEADER_LINES, TIMEZONE  # noqa: E402
from cscom.core.enums import Role  # noqa: E402
from cscom.core.security.activation import secret_digest  # noqa: E402
from cscom.core.security.passwords import hash_password  # noqa: E402
from cscom.sync.backend import ORG_DOCUMENT_ID, SYNC_ORDER  # noqa: E402

# Les trois comptes du centre. Identifiants fixes, connus de tous.
ACCOUNTS = (
    ("pointage", Role.POINTAGE, "Chargé de pointage"),
    ("administration", Role.ADMIN, "Administration du centre"),
    ("dev", Role.DEV, "Compte développeur"),
)

DATABASE = "cscom_socoura"

# Postes à préparer. Chacun reçoit un code d'activation à usage unique.
DEVICES = (
    ("Poste d'administration", "ADMIN"),
    ("Poste de pointage", "KIOSK"),
)

# Codes lisibles à voix haute : ni O/0 ni I/1.
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def activation_code() -> str:
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(12))
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"


def read_uri() -> str:
    uri = os.environ.get("CSCOM_MONGO_URI", "").strip()
    if not uri:
        print("Adresse de connexion Atlas (elle ne s'affichera pas) :")
        uri = getpass("  mongodb+srv://… : ").strip()
    if not uri.startswith(("mongodb://", "mongodb+srv://")):
        raise SystemExit("Adresse invalide : elle doit commencer par mongodb+srv://")
    return uri


# Index uniques : ils échouent si la collection contient déjà des doublons.
# On les déclare à part pour pouvoir diagnostiquer proprement.
UNIQUE_INDEXES = {
    "employees": "matricule",
    "employee_badges": "badge_code",
    "users": "username",
}


def find_duplicates(db, collection: str, field: str) -> list[tuple[str, int]]:
    """Valeurs présentes plusieurs fois. Vide si tout est sain."""
    try:
        rows = db[collection].aggregate(
            [
                {"$match": {field: {"$ne": None}}},
                {"$group": {"_id": f"${field}", "n": {"$sum": 1}}},
                {"$match": {"n": {"$gt": 1}}},
                {"$sort": {"n": -1}},
                {"$limit": 20},
            ]
        )
    except Exception:
        return []
    return [(row["_id"], row["n"]) for row in rows]


def report_duplicates(db) -> bool:
    """Diagnostique les doublons avant de créer les index uniques.

    Un index unique qui échoue laisse un message illisible. Mieux vaut dire
    précisément quelles valeurs posent problème, et pourquoi.
    """
    found = False
    for collection, field in UNIQUE_INDEXES.items():
        duplicates = find_duplicates(db, collection, field)
        if not duplicates:
            continue

        found = True
        print()
        print(f"  ⚠ Doublons dans « {collection} », champ « {field} » :")
        for value, count in duplicates:
            print(f"       {value}  ({count} enregistrements)")

    if found:
        print()
        print("  Ces doublons empêchent la création des index d'unicité.")
        print("  Deux causes possibles :")
        print("    · des installations de test successives ont poussé les mêmes")
        print("      matricules depuis des bases locales différentes ;")
        print("    · deux postes ont créé des employés hors ligne en même temps.")
        print()
        print("  Si ce sont des données de test, relancez avec --reset pour vider")
        print("  la base centrale et repartir proprement.")
    return found


def reset_collections(db) -> int:
    """Vide les collections métier. Ne touche ni aux comptes ni aux postes."""
    protected = {"org_config", "users", "devices"}
    removed = 0
    for name in db.list_collection_names():
        if name in protected:
            continue
        removed += db[name].delete_many({}).deleted_count
    return removed


def create_indexes(db) -> int:
    """Index de synchronisation et index métier."""
    from pymongo import ASCENDING, DESCENDING

    created = 0
    # Sans cet index, chaque cycle relirait la collection entière.
    for collection in SYNC_ORDER:
        db[collection].create_index([("serverUpdatedAt", ASCENDING)])
        created += 1

    business = {
        "employees": [([("matricule", ASCENDING)], {"unique": True})],
        # Le champ s'appelle badge_code dans les documents. Un index sur un
        # champ absent (« badgeCode ») les voit tous à null : un seul badge
        # entrait dans la collection, tous les autres étaient refusés.
        "employee_badges": [
            (
                [("badge_code", ASCENDING)],
                {
                    "unique": True,
                    "name": "badge_code_unique",
                    "partialFilterExpression": {"badge_code": {"$type": "string"}},
                },
            )
        ],
        "users": [([("username", ASCENDING)], {"unique": True})],
        "attendance_events": [
            ([("employee_uuid", ASCENDING), ("work_date", DESCENDING)], {}),
            ([("work_date", DESCENDING)], {}),
        ],
        "leave_requests": [
            ([("employee_uuid", ASCENDING), ("start_date", DESCENDING)], {}),
            ([("status", ASCENDING), ("start_date", DESCENDING)], {}),
        ],
        "leave_ledger": [([("employee_uuid", ASCENDING), ("period_year", ASCENDING)], {})],
        "shift_assignments": [([("shift_date", ASCENDING), ("service_uuid", ASCENDING)], {})],
        "audit_logs": [
            ([("occurred_at", DESCENDING)], {}),
            ([("category", ASCENDING), ("severity", ASCENDING), ("occurred_at", DESCENDING)], {}),
        ],
        "devices": [
            ([("activationCode", ASCENDING)], {"sparse": True}),
            (
                [("activationCodeHash", ASCENDING)],
                {"unique": True, "sparse": True},
            ),
        ],
    }

    skipped: list[str] = []
    for collection, definitions in business.items():
        for keys, options in definitions:
            try:
                db[collection].create_index(keys, **options)
                created += 1
            except Exception as error:
                # Un index unique refusé n'empêche pas l'application de
                # fonctionner : il empêche seulement de garantir l'unicité.
                # On le signale plutôt que d'interrompre toute la préparation.
                field = keys[0][0] if isinstance(keys, list) else keys
                skipped.append(f"{collection}.{field}")
                if "E11000" not in str(error):
                    print(f"     index {collection}.{field} : {error}")

    if skipped:
        print(f"     {len(skipped)} index d'unicité non créés : {', '.join(skipped)}")
    return created


def create_org_config(db) -> bool:
    existing = db["org_config"].find_one({"_id": ORG_DOCUMENT_ID})
    if existing is not None:
        return False

    db["org_config"].insert_one(
        {
            "_id": ORG_DOCUMENT_ID,
            "centerName": "Centre de Santé Communautaire de Socoura",
            "headerLines": list(ORG_HEADER_LINES),
            "district": "Mopti",
            "timezone": TIMEZONE,
            "schemaVersion": 1,
            "minAppVersion": APP_VERSION,
            "bootstrapCompleted": True,
            "encryptionKeyId": "org:v1",
            "createdAt": datetime.now(UTC),
        }
    )
    return True


def account_password() -> str:
    """Mot de passe définitif, lisible et dictable à voix haute."""
    return "-".join(
        "".join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(3)
    )


def create_accounts(db) -> list[tuple[str, str, str]]:
    """Crée les trois comptes, s'ils n'existent pas déjà.

    Le mot de passe n'est stocké que **haché** (Argon2id) : la base centrale
    ne peut pas le restituer, et une fuite de l'adresse de connexion ne livre
    pas les mots de passe.
    """
    import uuid as uuid_module
    from datetime import datetime as dt

    issued: list[tuple[str, str, str]] = []
    now = dt.now(UTC)

    for username, role, full_name in ACCOUNTS:
        if db["users"].find_one({"username": username}) is not None:
            print(f"  · « {username} » existe déjà, mot de passe inchangé.")
            continue

        password = account_password()
        stamp = f"{int(now.timestamp() * 1000)}:0000:seed"
        db["users"].insert_one(
            {
                "_id": str(uuid_module.uuid4()),
                "username": username,
                "password_hash": hash_password(password),
                "full_name": full_name,
                "role": role.value,
                "is_active": True,
                # Plus de mot de passe provisoire : celui-ci est définitif.
                "must_change_password": False,
                "is_system": True,
                "failed_attempts": 0,
                "created_at": now.isoformat(),
                "updated_at": stamp,
                "hlc": stamp,
                "rev": 1,
                "origin_device": "seed",
                "deleted_at": None,
                "serverUpdatedAt": now,
            }
        )
        issued.append((username, role.label, password))
    return issued


def create_devices(db) -> list[tuple[str, str, str]]:
    """Prépare un poste en attente par entrée de ``DEVICES``."""
    issued: list[tuple[str, str, str]] = []
    for name, kind in DEVICES:
        if db["devices"].find_one({"name": name}) is not None:
            print(f"  · « {name} » existe déjà, laissé tel quel.")
            continue

        code = activation_code()
        db["devices"].insert_one(
            {
                "_id": f"pending-{secrets.token_hex(8)}",
                "name": name,
                "deviceType": kind,
                "status": "PENDING",
                "activationCodeHash": secret_digest(code),
                "createdAt": datetime.now(UTC),
                "serverUpdatedAt": datetime.now(UTC),
            }
        )
        issued.append((name, kind, code))
    return issued


def ensure_unique_activation_code_index(db) -> None:
    """Garantit l'unicité des codes, y compris pour deux ajouts concurrents."""
    from pymongo import ASCENDING

    db["devices"].create_index(
        [("activationCodeHash", ASCENDING)],
        unique=True,
        sparse=True,
        name="ux_devices_activation_code_hash",
    )


def create_device(
    db,
    name: str,
    kind: str,
    *,
    code_factory=activation_code,
    max_code_attempts: int = 10,
) -> tuple[str, str, str]:
    """Ajoute un poste sans rechercher ni modifier les postes déjà enregistrés."""
    name = name.strip()
    kind = kind.strip().upper()
    if not name:
        raise ValueError("Le nom du poste ne peut pas être vide.")
    if kind not in {"ADMIN", "KIOSK"}:
        raise ValueError("Le type doit être ADMIN ou KIOSK.")
    if max_code_attempts < 1:
        raise ValueError("max_code_attempts doit être supérieur à zéro.")

    from pymongo.errors import DuplicateKeyError

    devices = db["devices"]
    for _attempt in range(max_code_attempts):
        code = code_factory()
        if (
            devices.find_one({"activationCodeHash": secret_digest(code)}) is not None
            or devices.find_one({"activationCode": code}) is not None
        ):
            continue

        document = {
            "_id": f"pending-{secrets.token_hex(16)}",
            "name": name,
            "deviceType": kind,
            "status": "PENDING",
            "activationCodeHash": secret_digest(code),
            "createdAt": datetime.now(UTC),
            "serverUpdatedAt": datetime.now(UTC),
        }
        try:
            devices.insert_one(document)
        except DuplicateKeyError:
            # L'index unique ferme la fenêtre entre la vérification et l'insertion.
            if (
                devices.find_one({"activationCodeHash": secret_digest(code)}) is not None
                or devices.find_one({"activationCode": code}) is not None
            ):
                continue
            raise
        return name, kind, code

    raise RuntimeError(
        f"Impossible de générer un code unique après {max_code_attempts} tentatives."
    )


def add_devices_interactively(
    db,
    *,
    input_func=None,
    print_func=None,
    code_factory=activation_code,
) -> list[tuple[str, str, str]]:
    """Menu additif permettant d'ajouter autant de postes que souhaité."""
    prompt = input if input_func is None else input_func
    output = print if print_func is None else print_func
    issued: list[tuple[str, str, str]] = []

    try:
        ensure_unique_activation_code_index(db)
        while True:
            output("\nAjout de postes — aucune donnée existante ne sera modifiée.")
            output("  1. Ajouter un poste")
            output("  0. Terminer")
            choice = prompt("Votre choix : ").strip()
            if choice == "0":
                return issued
            if choice != "1":
                output("Choix invalide : saisissez 1 ou 0.")
                continue

            name = prompt("Nom du poste : ").strip()
            if not name:
                output("Le nom du poste ne peut pas être vide.")
                continue

            while True:
                output("Type du poste : 1. ADMIN   2. KIOSK")
                kind_choice = prompt("Votre choix : ").strip()
                if kind_choice in {"1", "2"}:
                    kind = "ADMIN" if kind_choice == "1" else "KIOSK"
                    break
                output("Type invalide : saisissez 1 (ADMIN) ou 2 (KIOSK).")

            device = create_device(db, name, kind, code_factory=code_factory)
            issued.append(device)
            output(f"Poste ajouté : {device[0]} ({device[1]})")
            output(f"Code d'activation à usage unique : {device[2]}")
    except (KeyboardInterrupt, EOFError):
        output("\nMenu interrompu. Les postes déjà ajoutés restent enregistrés.")
        return issued


def _stamp(now: datetime) -> str:
    """Horodatage HLC. Plus grand que celui des postes : il gagne l'arbitrage."""
    return f"{int(now.timestamp() * 1000)}:0000:seed"


def reissue_codes(db) -> list[tuple[str, str, str]]:
    """Renouvelle les codes des seuls postes par défaut encore en attente.

    Les postes approuvés et les postes ajoutés manuellement ne sont jamais
    ciblés ici ; utilisez ``--gerer-postes`` pour une opération par identifiant.
    """
    issued: list[tuple[str, str, str]] = []
    for name, kind in DEVICES:
        pending = [
            row
            for row in db["devices"].find({"name": name, "status": "PENDING"})
            if row.get("deviceType", kind) == kind
        ]
        if not pending:
            continue
        if len(pending) > 1:
            raise RuntimeError(
                f"Plusieurs postes « {name} » sont en attente ; "
                "utilisez --gerer-postes pour les cibler par ID."
            )

        code = activation_code()
        now = datetime.now(UTC)
        db["devices"].update_one(
            {"_id": pending[0]["_id"], "status": "PENDING"},
            {
                "$set": {
                    "activationCodeHash": secret_digest(code),
                    "serverUpdatedAt": now,
                },
                "$unset": {"activationCode": ""},
            },
        )
        issued.append((name, kind, code))
    return issued


def revoke_device(db, device_id: str) -> None:
    """Révoque un poste identifié sans toucher aux autres enregistrements."""
    devices = db["devices"]
    if devices.find_one({"_id": device_id}) is None:
        raise ValueError("ID de poste introuvable.")

    now = datetime.now(UTC)
    devices.update_one(
        {"_id": device_id},
        {
            "$set": {
                "status": "REVOKED",
                "serverUpdatedAt": now,
                "updated_at": now.isoformat(),
            },
            "$unset": {"activationCode": "", "activationCodeHash": ""},
        },
    )


def reissue_device_code(db, device_id: str) -> str:
    """Prépare une réactivation ciblée, en invalidant l'ancien jeton."""
    devices = db["devices"]
    document = devices.find_one({"_id": device_id})
    if document is None:
        raise ValueError("ID de poste introuvable.")
    if document.get("status") not in {"PENDING", "REVOKED"}:
        raise ValueError("Révoquez d'abord le poste avant de le remplacer.")

    code = activation_code()
    now = datetime.now(UTC)
    result = devices.update_one(
        {"_id": device_id, "status": document["status"]},
        {
            "$set": {
                "status": "PENDING",
                "activationCodeHash": secret_digest(code),
                "serverUpdatedAt": now,
                "updated_at": now.isoformat(),
            },
            "$unset": {"activationCode": "", "tokenHash": ""},
        },
    )
    if not result.matched_count:
        raise RuntimeError("Le poste a changé d'état. Relisez la liste puis réessayez.")
    return code


def manage_devices_interactively(
    db,
    *,
    input_func=None,
    print_func=None,
) -> None:
    """Menu de cycle de vie des postes, les opérations ciblent toujours leur ID."""
    prompt = input if input_func is None else input_func
    output = print if print_func is None else print_func
    devices = db["devices"]

    def show_devices() -> list[dict]:
        rows = list(devices.find({}))
        rows.sort(key=lambda row: (str(row.get("name", "")).casefold(), str(row["_id"])))
        if not rows:
            output("Aucun poste enregistré.")
            return rows
        output("\nPostes enregistrés :")
        for row in rows:
            output(
                f"  {row['_id']} — {row.get('name', 'Sans nom')} "
                f"({row.get('deviceType', row.get('device_type', '?'))}) "
                f"[{row.get('status', 'UNKNOWN')}]"
            )
        return rows

    try:
        while True:
            output("\nGestion des postes")
            output("  1. Lister les postes")
            output("  2. Révoquer un poste")
            output("  3. Réactiver/remplacer un poste")
            output("  0. Terminer")
            choice = prompt("Votre choix : ").strip()
            if choice == "0":
                return
            if choice == "1":
                show_devices()
                continue
            if choice not in {"2", "3"}:
                output("Choix invalide : saisissez 1, 2, 3 ou 0.")
                continue

            rows = show_devices()
            device_id = prompt("ID exact du poste : ").strip()
            device = next((row for row in rows if str(row["_id"]) == device_id), None)
            if device is None:
                output("ID introuvable ; aucun poste n'a été modifié.")
                continue
            output(f"Poste sélectionné : {device.get('name', 'Sans nom')} ({device_id})")
            if prompt("Confirmer en tapant OUI : ").strip() != "OUI":
                output("Opération annulée.")
                continue
            if choice == "2":
                revoke_device(db, device_id)
                output("Poste révoqué.")
            else:
                code = reissue_device_code(db, device_id)
                output(f"Nouveau code à usage unique : {code}")
    except (KeyboardInterrupt, EOFError):
        output("\nMenu interrompu. Les opérations déjà confirmées restent enregistrées.")


def reissue_passwords(db) -> list[tuple[str, str, str]]:
    """Réémet les mots de passe des trois comptes.

    ``rev`` et ``hlc`` sont incrémentés pour que les postes déjà installés
    adoptent le nouveau mot de passe à leur prochaine synchronisation, au lieu
    de garder l'ancien en se croyant plus à jour.
    """
    issued: list[tuple[str, str, str]] = []
    now = datetime.now(UTC)
    stamp = _stamp(now)

    for username, role, _full_name in ACCOUNTS:
        document = db["users"].find_one({"username": username}, {"rev": 1})
        if document is None:
            print(f"  · « {username} » n'existe pas encore, ignoré.")
            continue

        password = account_password()
        db["users"].update_one(
            {"_id": document["_id"]},
            {
                "$set": {
                    "password_hash": hash_password(password),
                    "must_change_password": False,
                    "is_active": True,
                    "failed_attempts": 0,
                    "locked_until": None,
                    "updated_at": stamp,
                    "hlc": stamp,
                    "rev": int(document.get("rev") or 1) + 1,
                    "origin_device": "seed",
                    "serverUpdatedAt": now,
                }
            },
        )
        issued.append((username, role.label, password))
    return issued


def print_reminders(
    issued: list[tuple[str, str, str]],
    accounts: list[tuple[str, str, str]],
) -> None:
    width = 74
    print()
    print("═" * width)
    print("  BASE CENTRALE PRÊTE".center(width))
    print("═" * width)

    if issued:
        print("\n  CODES D'ACTIVATION — à saisir au premier lancement de chaque poste :\n")
        for name, kind, code in issued:
            print(f"     {name} ({kind})")
            print(f"        {code}\n")
        print("  Notez-les : ils ne seront plus affichés, et chacun ne sert qu'une fois.")
    else:
        print("\n  Aucun nouveau code : les postes étaient déjà déclarés.")
        print("  Pour en réémettre un, relancez avec --codes.")

    # Les mots de passe ne sont stockés que hachés : cet affichage est la seule
    # occasion de les lire. Les taire ici reviendrait à les perdre à l'instant même
    # où ils sont créés.
    print("─" * width)
    if accounts:
        print("\n  COMPTES DU CENTRE — identiques sur tous les postes :\n")
        for username, label, password in accounts:
            print(f"     {label}")
            print(f"        identifiant     : {username}")
            print(f"        mot de passe    : {password}\n")
        print("  À NOTER MAINTENANT. Ils ne seront plus jamais affichés : la base")
        print("  centrale n'en garde qu'une empreinte, elle ne peut pas les relire.")
        print("  En cas de perte, seule une réémission (--mots-de-passe) les remplace.")
    else:
        print("\n  Aucun nouveau mot de passe : les comptes existaient déjà.")
        print("  S'ils ont été perdus, relancez avec --mots-de-passe.")

    print("─" * width)
    print("  À FAIRE DANS LA CONSOLE ATLAS\n")
    print("  1. Network Access → Add IP Address → 0.0.0.0/0")
    print("     (obligatoire : la liste d'IP ne se désactive pas, et le centre")
    print("      n'a pas d'adresse fixe)")
    print()
    print("  2. Database Access → l'utilisateur de l'application doit avoir un")
    print("     rôle personnalisé, PAS 'atlasAdmin' ni 'readWriteAnyDatabase' :")
    print(f"        base    : {DATABASE}")
    print("        actions : find, insert, update  (surtout PAS dropCollection,")
    print("                  dropDatabase, ni accès à la base 'admin')")
    print("     Une fuite de l'adresse permet alors de lire, jamais de détruire.")
    print()
    print("  3. Dans l'application, compte développeur → Administration →")
    print("     Synchronisation → coller l'adresse et l'enregistrer.")
    print("═" * width)
    print()


def main() -> int:
    reset = "--reset" in sys.argv
    want_codes = "--codes" in sys.argv
    want_passwords = "--mots-de-passe" in sys.argv
    add_device_mode = "--ajouter-poste" in sys.argv
    manage_device_mode = "--gerer-postes" in sys.argv
    if (add_device_mode or manage_device_mode) and (
        reset or want_codes or want_passwords or (add_device_mode and manage_device_mode)
    ):
        raise SystemExit(
            "--ajouter-poste et --gerer-postes ne peuvent pas être combinés "
            "entre eux ni avec --reset, --codes ou --mots-de-passe."
        )
    uri = read_uri()

    try:
        from pymongo import MongoClient
    except ImportError:
        raise SystemExit(
            "pymongo n'est pas installé : lancez d'abord "
            "pip install -r requirements.txt"
        ) from None

    print("\nConnexion à la base centrale…")
    client = MongoClient(uri, serverSelectionTimeoutMS=8000)
    try:
        client.admin.command("ping")
    except Exception as error:
        raise SystemExit(
            f"Connexion impossible : {error}\n\n"
            "Vérifiez que 0.0.0.0/0 figure bien dans Network Access, et que "
            "l'utilisateur et le mot de passe de l'adresse sont corrects."
        ) from None

    db = client[DATABASE]
    print("Connexion établie.\n")

    if add_device_mode:
        try:
            add_devices_interactively(db)
        except Exception as error:
            print(f"Impossible d'ajouter un poste : {error}", file=sys.stderr)
            return 1
        finally:
            client.close()
        return 0

    if manage_device_mode:
        try:
            manage_devices_interactively(db)
        except Exception as error:
            print(f"Impossible de gérer les postes : {error}", file=sys.stderr)
            return 1
        finally:
            client.close()
        return 0

    if reset:
        print("⚠ Vidage des données métier (comptes et postes conservés)…")
        if input("  Confirmer en tapant OUI : ").strip() != "OUI":
            raise SystemExit("Annulé, rien n'a été touché.")
        removed = reset_collections(db)
        print(f"  {removed} enregistrement(s) supprimé(s).\n")

    print("Vérification des doublons…")
    if not report_duplicates(db):
        print("  Aucun doublon.")
    print()

    print("Création des index…")
    count = create_indexes(db)
    print(f"  {count} index en place.\n")

    print("Document d'organisation…")
    print("  créé." if create_org_config(db) else "  déjà présent, laissé tel quel.")
    print()

    print("Comptes du centre…")
    accounts = create_accounts(db)
    if want_passwords:
        print("  Réémission des mots de passe…")
        # Une réémission remplace ce qu'une création vient d'émettre pour le
        # même compte : on garde la valeur la plus récente, seule valide.
        reissued = {row[0]: row for row in reissue_passwords(db)}
        accounts = [reissued.pop(row[0], row) for row in accounts]
        accounts.extend(reissued.values())
    print()

    print("Postes en attente d'activation…")
    issued = create_devices(db)
    if want_codes:
        print("  Réémission des codes d'activation…")
        issued = reissue_codes(db)

    client.close()
    print_reminders(issued, accounts)
    return 0


if __name__ == "__main__":
    sys.exit(main())

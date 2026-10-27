"""Réinitialisation des mots de passe des comptes de base.

À utiliser quand les mots de passe provisoires affichés à l'installation ont été
perdus, ou qu'un compte est verrouillé et que plus personne ne peut ouvrir
l'application.

    .\\.venv\\Scripts\\python.exe tools\\reinitialiser_mots_de_passe.py
    .\\.venv\\Scripts\\python.exe tools\\reinitialiser_mots_de_passe.py dev
    .\\.venv\\Scripts\\python.exe tools\\reinitialiser_mots_de_passe.py --liste

Ce que fait l'outil :
  * tire de nouveaux mots de passe provisoires et les affiche une fois ;
  * force leur changement à la prochaine connexion ;
  * déverrouille les comptes bloqués par les tentatives ratées ;
  * **inscrit la réinitialisation au journal d'audit**, en niveau CRITIQUE.

Ce dernier point est le plus important : la remise à zéro d'un mot de passe est
une opération sensible, elle doit rester visible. Le journal indique la date, la
machine et les comptes concernés.

⚠️ **Cet outil ne doit pas être inclus dans l'installeur livré au centre.**
Il vit dans ``tools/``, hors du paquet applicatif. Il suppose de toute façon un
accès au fichier de base de données : quiconque peut le lancer peut déjà ouvrir
la base directement. Il n'abaisse donc aucune barrière — il évite seulement
qu'une perte de mot de passe ne devienne une perte de données.
"""

from __future__ import annotations

import argparse
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# La console Windows est en cp1252 par défaut : sans cela, les accents des
# libellés ressortent en caractères parasites. L'outil affiche des mots de passe
# qui doivent être recopiés à l'identique, la lisibilité n'est pas négociable.
for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

from sqlalchemy import select, update  # noqa: E402

from cscom.config import paths  # noqa: E402
from cscom.core.clock import local_now, utc_iso  # noqa: E402
from cscom.core.enums import Role  # noqa: E402
from cscom.core.security.passwords import (  # noqa: E402
    generate_temporary_password,
    hash_password,
)
from cscom.data import schema  # noqa: E402
from cscom.data.database import database_exists, transaction  # noqa: E402
from cscom.data.repositories.base_repo import new_uuid  # noqa: E402


def list_accounts() -> int:
    with transaction() as conn:
        rows = conn.execute(
            select(
                schema.users.c.username,
                schema.users.c.full_name,
                schema.users.c.role,
                schema.users.c.is_active,
                schema.users.c.locked_until,
                schema.users.c.last_login_at,
            ).where(schema.users.c.deleted_at.is_(None))
        ).all()

    if not rows:
        print("Aucun compte : ce poste n'a pas encore été installé.")
        return 1

    print(f"\n{len(rows)} compte(s) sur ce poste :\n")
    for row in rows:
        state = "actif" if row.is_active else "désactivé"
        if row.locked_until:
            state += f", bloqué jusqu'à {row.locked_until}"
        print(f"  {row.username:<16} {Role(row.role).label:<22} {state}")
        print(f"  {'':<16} dernière connexion : {row.last_login_at or 'jamais'}")
    print()
    return 0


def reset(usernames: list[str] | None) -> int:
    with transaction() as conn:
        query = select(schema.users).where(schema.users.c.deleted_at.is_(None))
        if usernames:
            lowered = [name.strip().lower() for name in usernames]
            rows = [
                row
                for row in conn.execute(query).all()
                if row.username.lower() in lowered
            ]
            missing = set(lowered) - {row.username.lower() for row in rows}
            if missing:
                print(f"Compte(s) introuvable(s) : {', '.join(sorted(missing))}")
                print("Utilisez --liste pour voir les comptes existants.")
                return 1
        else:
            rows = [row for row in conn.execute(query).all() if row.is_system]

        if not rows:
            print("Aucun compte à réinitialiser.")
            return 1

        issued: list[tuple[str, str, str]] = []
        for row in rows:
            password = generate_temporary_password()
            conn.execute(
                update(schema.users)
                .where(schema.users.c.uuid == row.uuid)
                .values(
                    password_hash=hash_password(password),
                    must_change_password=True,
                    failed_attempts=0,
                    locked_until=None,
                    password_changed_at=utc_iso(),
                    updated_at=utc_iso(),
                    rev=int(row.rev) + 1,
                )
            )
            issued.append((row.username, Role(row.role).label, password))

        # La réinitialisation doit rester visible dans le journal du centre.
        now = utc_iso()
        conn.execute(
            schema.audit_logs.insert(),
            {
                "uuid": new_uuid(),
                "occurred_at": now,
                "category": "SECURITY",
                "action": "user.password_reset_offline",
                "severity": "CRITICAL",
                "user_uuid": None,
                "username_snapshot": "outil de maintenance",
                "role_snapshot": Role.DEV.value,
                "device_uuid": None,
                "device_name": socket.gethostname(),
                "entity_type": "users",
                "entity_uuid": None,
                "entity_label": ", ".join(name for name, _, _ in issued),
                "message": (
                    "Réinitialisation hors application des mots de passe de "
                    f"{len(issued)} compte(s) : "
                    f"{', '.join(name for name, _, _ in issued)}."
                ),
                "justification": "Mots de passe provisoires perdus.",
                "app_version": None,
                "created_at": now,
                "updated_at": now,
                "rev": 1,
                "origin_device": None,
                "deleted_at": None,
            },
        )

    _print_credentials(issued)
    return 0


def _print_credentials(issued: list[tuple[str, str, str]]) -> None:
    width = 66
    print()
    print("═" * width)
    print("  NOUVEAUX MOTS DE PASSE PROVISOIRES".center(width))
    print("═" * width)
    print(f"  Poste : {socket.gethostname()}")
    print(f"  Date  : {local_now():%d/%m/%Y à %H:%M}")
    print("─" * width)
    for username, role, password in issued:
        print(f"  {role}")
        print(f"     identifiant   : {username}")
        print(f"     mot de passe  : {password}")
        print()
    print("─" * width)
    print("  Notez-les maintenant : ils ne seront plus affichés.")
    print("  Chaque compte devra choisir son mot de passe à la connexion.")
    print("═" * width)
    print()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Réinitialise les mots de passe des comptes CSCOM Socoura.",
        epilog="Sans argument, les trois comptes de base sont réinitialisés.",
    )
    parser.add_argument(
        "comptes",
        nargs="*",
        help="identifiants à réinitialiser (ex : dev administration)",
    )
    parser.add_argument(
        "--liste", action="store_true", help="affiche les comptes sans rien modifier"
    )
    args = parser.parse_args()

    paths.ensure_directories()
    if not database_exists():
        print(f"Aucune base de données dans {paths.db_path()}.")
        print("Lancez d'abord l'application pour installer le poste.")
        return 1

    if args.liste:
        return list_accounts()
    return reset(args.comptes or None)


if __name__ == "__main__":
    sys.exit(main())

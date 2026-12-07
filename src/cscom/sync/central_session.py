"""Réouverture automatique de la session centrale.

Les envois vers l'API exigent une session utilisateur centrale. Elle n'était
ouverte qu'à la connexion : un agent connecté hors ligne, ou un kiosque resté
allumé toute la nuit (la session expire après 12 h d'inactivité), gardait ses
écritures en local jusqu'à la connexion suivante.

L'identifiant et le mot de passe saisis à la connexion restent donc **en
mémoire** pour la durée de la session (``AppContext.central_credentials``),
jamais sur disque. Dès que le réseau revient ou que l'API refuse une session
expirée, le fil de synchronisation rouvre la session avec eux.

Si l'API refuse le mot de passe (changé entre-temps, compte bloqué), les
identifiants sont oubliés aussitôt : réessayer en boucle verrouillerait le
compte. Il faudra alors se reconnecter.

**Le central fait référence pour les comptes.** Un poste installé avant une
remise à zéro des comptes centraux garde ses propres comptes, avec d'autres
identifiants internes : le central refusait alors toute écriture signée par
eux, et plus rien ne partait. Quand le central reconnaît l'identifiant et le
mot de passe, le compte local adopte l'identifiant central
(``adopt_central_identity``) et les écritures en attente sont réattribuées.
"""

from __future__ import annotations

import json
from dataclasses import replace

import requests
from sqlalchemy import select, update
from sqlalchemy.engine import Connection

from cscom.config.secrets import get_store
from cscom.core.enums import AuditCategory, OutboxStatus, Severity
from cscom.data import schema
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.services.context import AppContext
from cscom.sync.api_backend import ApiBackend, ApiError


def reauthenticate(context: AppContext) -> str | None:
    """Rouvre la session centrale de l'utilisateur connecté. Renvoie le jeton."""
    credentials = context.central_credentials
    user = context.user
    if not credentials or user is None:
        return None

    store = get_store()
    api_url = store.api_url()
    device_token = store.device_token()
    if not api_url or not device_token:
        return None

    backend = ApiBackend(api_url, device_token)
    try:
        identity = backend.authenticate_user(*credentials)
        token = backend.user_token
    except ApiError as error:
        if error.status_code in (401, 403):
            context.central_credentials = None
        return None
    except (OSError, requests.RequestException, ValueError, KeyError):
        return None  # réseau indisponible : on réessaiera
    finally:
        backend.close()

    if not token:
        return None
    central_uuid = str(identity.get("user_uuid") or "")
    if central_uuid != user.uuid:
        from cscom.data.database import transaction

        with transaction() as conn:
            adopted = adopt_central_identity(conn, context, user.uuid, central_uuid)
        if not adopted:
            # Le compte central n'est pas celui de ce poste : inutile d'insister.
            context.central_credentials = None
            return None
        switch_current_user(context, central_uuid)

    store.set_api_user_token(api_url, central_uuid, token)
    context.api_user_token = token
    return token


# --- Comptes : le central fait référence -------------------------------------

_UNSENT = (
    OutboxStatus.PENDING.value,
    OutboxStatus.FAILED.value,
    OutboxStatus.IN_FLIGHT.value,
)


def adopt_central_identity(
    conn: Connection, context: AppContext, local_uuid: str, central_uuid: str
) -> bool:
    """Le compte local prend l'identifiant du compte central de même nom.

    Les écritures encore en file, signées par l'ancien identifiant, sont
    réattribuées : sans cela l'API les refuserait toutes. Les autres comptes
    connus du central sont rattachés dans la foulée. Renvoie ``False`` si
    l'identifiant central est déjà porté ici par un autre compte.
    """
    if not central_uuid or local_uuid == central_uuid:
        return bool(central_uuid)
    users = schema.users
    if conn.execute(select(users.c.uuid).where(users.c.uuid == central_uuid)).first():
        return False
    local = conn.execute(select(users).where(users.c.uuid == local_uuid)).one_or_none()
    if local is None:
        return False

    _rekey_account(conn, local_uuid, central_uuid)
    AuditRepository(context.write).write(
        conn,
        AuditEntry(
            category=AuditCategory.SECURITY,
            action="auth.account_linked",
            message=(
                f"Compte « {local.username} » rattaché à son identifiant central : "
                "les écritures en attente sont réattribuées."
            ),
            severity=Severity.WARNING,
            entity_type="users",
            entity_uuid=central_uuid,
            entity_label=local.username,
            details={"local": local_uuid, "central": central_uuid},
        ),
    )
    link_known_accounts(conn)
    return True


def link_known_accounts(conn: Connection) -> int:
    """Rattache les autres comptes locaux à leur version centrale déjà reçue.

    La version centrale la plus récente de chaque identifiant figure dans la
    file de réception (refusée jusqu'ici comme doublon de nom). Un compte
    rattaché garde son mot de passe local ; la réinitialisation faite sur ce
    poste, encore en file, partira vers le bon compte central.
    """
    users = schema.users
    inbox = schema.sync_inbox
    latest: dict[str, str] = {}
    rows = conn.execute(
        select(inbox.c.entity_uuid, inbox.c.payload_json)
        .where(inbox.c.collection == "users", inbox.c.payload_json != "{}")
        .order_by(inbox.c.server_updated_at, inbox.c.id)
    ).all()
    for row in rows:
        try:
            data = json.loads(row.payload_json).get("data") or {}
        except (ValueError, AttributeError):
            continue
        username = data.get("username")
        if not username:
            continue
        if data.get("deleted_at"):
            latest.pop(username, None)
        else:
            latest[username] = row.entity_uuid

    linked = 0
    for local in conn.execute(
        select(users.c.uuid, users.c.username).where(users.c.deleted_at.is_(None))
    ).all():
        central_uuid = latest.get(local.username)
        if not central_uuid or central_uuid == local.uuid:
            continue
        if conn.execute(select(users.c.uuid).where(users.c.uuid == central_uuid)).first():
            continue
        _rekey_account(conn, local.uuid, central_uuid)
        linked += 1
    return linked


def _rekey_account(conn: Connection, old: str, new: str) -> None:
    # Les sessions locales référencent le compte : la contrainte n'est vérifiée
    # qu'à la validation de la transaction, une fois les deux tables à jour.
    conn.exec_driver_sql("PRAGMA defer_foreign_keys = ON")
    conn.execute(update(schema.users).where(schema.users.c.uuid == old).values(uuid=new))
    conn.execute(
        update(schema.user_sessions)
        .where(schema.user_sessions.c.user_uuid == old)
        .values(user_uuid=new)
    )
    outbox = schema.sync_outbox
    for row in conn.execute(
        select(outbox.c.id, outbox.c.entity_uuid, outbox.c.payload_json).where(
            outbox.c.status.in_(_UNSENT)
        )
    ).all():
        if old not in row.payload_json and row.entity_uuid != old:
            continue
        conn.execute(
            update(outbox)
            .where(outbox.c.id == row.id)
            .values(
                payload_json=row.payload_json.replace(old, new),
                entity_uuid=new if row.entity_uuid == old else row.entity_uuid,
            )
        )


def switch_current_user(context: AppContext, central_uuid: str) -> None:
    """La session en cours continue sous l'identifiant central."""
    if context.user is None or context.user.uuid == central_uuid:
        return
    context.user = replace(context.user, uuid=central_uuid)
    context.write.with_user(central_uuid)


def adopt_central_password(conn: Connection, user_uuid: str, password: str) -> None:
    """Aligne le mot de passe local sur celui que le central vient d'accepter.

    Pas d'écriture en file : le central a déjà ce mot de passe.
    """
    from cscom.core.security.passwords import hash_password

    conn.execute(
        update(schema.users)
        .where(schema.users.c.uuid == user_uuid)
        .values(
            password_hash=hash_password(password),
            failed_attempts=0,
            locked_until=None,
        )
    )

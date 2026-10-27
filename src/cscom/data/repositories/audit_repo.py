"""Journal des actions.

Table en ajout seul : on n'y modifie ni n'y supprime jamais rien depuis
l'application (seule la purge du compte développeur y touche, et elle est
elle-même journalisée). Les libellés y sont figés au moment de l'écriture —
``username_snapshot``, ``entity_label`` — pour que le journal reste lisible dans
trois ans, même si le compte a été supprimé ou l'employé renommé.

Les messages sont rédigés en français courant : ce journal est consulté par
l'administration du centre, pas par un développeur.
"""

from __future__ import annotations

import json
from contextlib import suppress
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from sqlalchemy import Select, desc, insert, select
from sqlalchemy.engine import Connection, Row

from cscom.constants import APP_VERSION
from cscom.core.clock import utc_iso
from cscom.core.enums import AuditCategory, Severity
from cscom.data.repositories.base_repo import WriteContext, new_uuid
from cscom.data.schema import audit_logs


@dataclass(slots=True)
class AuditEntry:
    """Une action à journaliser."""

    category: AuditCategory
    action: str
    message: str
    severity: Severity = Severity.INFO
    entity_type: str | None = None
    entity_uuid: str | None = None
    entity_label: str | None = None
    details: dict[str, Any] | None = None
    justification: str | None = None


class AuditRepository:
    def __init__(self, context: WriteContext) -> None:
        self.ctx = context

    def write(
        self,
        conn: Connection,
        entry: AuditEntry,
        *,
        username: str | None = None,
        role: str | None = None,
        device_name: str | None = None,
    ) -> str:
        now = utc_iso()
        uuid = new_uuid()
        conn.execute(
            insert(audit_logs),
            {
                "uuid": uuid,
                "occurred_at": now,
                "category": entry.category.value,
                "action": entry.action,
                "severity": entry.severity.value,
                "user_uuid": self.ctx.user_uuid,
                "username_snapshot": username,
                "role_snapshot": role,
                "device_uuid": self.ctx.device_uuid,
                "device_name": device_name,
                "entity_type": entry.entity_type,
                "entity_uuid": entry.entity_uuid,
                "entity_label": entry.entity_label,
                "message": entry.message,
                "details_json": (
                    json.dumps(entry.details, ensure_ascii=False, default=str)
                    if entry.details
                    else None
                ),
                "justification": entry.justification,
                "app_version": APP_VERSION,
                "created_at": now,
                "updated_at": now,
                "rev": 1,
                "origin_device": self.ctx.device_uuid,
                "deleted_at": None,
            },
        )

        self._notify(conn, uuid, entry, username, device_name, now)
        return uuid

    def _notify(
        self,
        conn: Connection,
        uuid: str,
        entry: AuditEntry,
        username: str | None,
        device_name: str | None,
        occurred_at: str,
    ) -> None:
        """Met le message Discord en file, dans la même transaction.

        Écrire le journal et la file d'un seul geste garantit qu'un événement
        journalisé finira par être annoncé : il ne peut pas y avoir de trace
        locale sans notification correspondante.

        Les pointages ordinaires sont volontairement écartés : à raison de deux
        cents par jour, ils rendraient le salon illisible et dépasseraient les
        limites de Discord. Ils sont regroupés toutes les trente minutes par le
        fil de synchronisation (décision W2). Un pointage anormal, lui, part
        immédiatement.
        """
        from cscom.logging_.discord_notifier import (
            DiscordQueue,
            channel_for,
            embed_from_audit,
            is_routine_punch,
        )

        if is_routine_punch(entry.category, entry.action, entry.severity):
            return

        row = SimpleNamespace(
            occurred_at=occurred_at,
            category=entry.category.value,
            severity=entry.severity.value,
            action=entry.action,
            message=entry.message,
            entity_label=entry.entity_label,
            username_snapshot=username,
            device_name=device_name,
            justification=entry.justification,
            details_json=(
                json.dumps(entry.details, ensure_ascii=False, default=str)
                if entry.details
                else None
            ),
        )

        # Une notification impossible à mettre en file ne doit jamais faire
        # échouer l'action métier qui vient d'être journalisée.
        with suppress(Exception):
            DiscordQueue().enqueue(
                conn,
                embed_from_audit(row),
                channel=channel_for(entry.category, entry.severity),
                audit_uuid=uuid,
            )

    # --- Consultation --------------------------------------------------------

    def search(
        self,
        conn: Connection,
        *,
        categories: list[AuditCategory] | None = None,
        severities: list[Severity] | None = None,
        user_uuid: str | None = None,
        entity_uuid: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        text_query: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[Row]:
        stmt: Select = select(audit_logs)
        if categories:
            stmt = stmt.where(audit_logs.c.category.in_([c.value for c in categories]))
        if severities:
            stmt = stmt.where(audit_logs.c.severity.in_([s.value for s in severities]))
        if user_uuid:
            stmt = stmt.where(audit_logs.c.user_uuid == user_uuid)
        if entity_uuid:
            stmt = stmt.where(audit_logs.c.entity_uuid == entity_uuid)
        if date_from:
            stmt = stmt.where(audit_logs.c.occurred_at >= date_from)
        if date_to:
            # Borne haute inclusive : l'utilisateur choisit une date, pas un instant.
            stmt = stmt.where(audit_logs.c.occurred_at <= f"{date_to}T23:59:59.999Z")
        if text_query:
            pattern = f"%{text_query}%"
            stmt = stmt.where(
                audit_logs.c.message.like(pattern) | audit_logs.c.entity_label.like(pattern)
            )
        stmt = stmt.order_by(desc(audit_logs.c.occurred_at)).limit(limit).offset(offset)
        return list(conn.execute(stmt).all())

    def history_for(self, conn: Connection, entity_uuid: str, limit: int = 100) -> list[Row]:
        """Historique complet d'une fiche : qui l'a touchée, quand, pourquoi."""
        return list(
            conn.execute(
                select(audit_logs)
                .where(audit_logs.c.entity_uuid == entity_uuid)
                .order_by(desc(audit_logs.c.occurred_at))
                .limit(limit)
            ).all()
        )

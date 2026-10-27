"""Dépôt de base : CRUD, colonnes de synchronisation, alimentation de l'outbox.

Toute écriture passe par ici. C'est volontaire : la file de synchronisation est
remplie par le dépôt lui-même, dans la même transaction que la donnée. Si un
développeur écrit un jour directement en SQL en contournant cette classe, la
donnée existera localement mais ne partira jamais vers les autres postes — c'est
exactement le genre de bogue invisible qu'on veut rendre impossible.

Les suppressions sont des marquages (``deleted_at``), jamais des ``DELETE``.
Un enregistrement effacé physiquement sur un poste réapparaîtrait au prochain
pull depuis un poste qui l'a encore.
"""

from __future__ import annotations

import json
import uuid as uuid_module
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Table, delete, insert, select, update
from sqlalchemy.engine import Connection, Row

from cscom.core.clock import HybridClock, utc_iso
from cscom.data.schema import LOCAL_ONLY_TABLES, sync_outbox


class RecordNotFoundError(LookupError):
    """L'enregistrement demandé n'existe pas, ou a été supprimé."""


@dataclass(slots=True)
class WriteContext:
    """Qui écrit, depuis quel poste, avec quelle horloge logique.

    Instancié une fois au démarrage et transmis aux dépôts. Le ``user_uuid`` est
    mis à jour à chaque connexion : c'est lui qui apparaît dans ``updated_by`` et
    dans le journal d'audit.
    """

    device_uuid: str
    clock: HybridClock
    user_uuid: str | None = None
    _extra: dict[str, Any] = field(default_factory=dict)

    def with_user(self, user_uuid: str | None) -> WriteContext:
        self.user_uuid = user_uuid
        return self


def new_uuid() -> str:
    return str(uuid_module.uuid4())


class BaseRepository:
    """Opérations communes à toutes les tables synchronisées."""

    table: Table

    def __init__(self, context: WriteContext) -> None:
        self.ctx = context

    # --- Lecture -------------------------------------------------------------

    def _live(self):
        """Sélection limitée aux enregistrements non supprimés."""
        stmt = select(self.table)
        if "deleted_at" in self.table.c:
            stmt = stmt.where(self.table.c.deleted_at.is_(None))
        return stmt

    def get(self, conn: Connection, uuid: str) -> Row | None:
        return conn.execute(self._live().where(self.table.c.uuid == uuid)).one_or_none()

    def require(self, conn: Connection, uuid: str) -> Row:
        row = self.get(conn, uuid)
        if row is None:
            raise RecordNotFoundError(
                f"Enregistrement introuvable dans « {self.table.name} » : {uuid}"
            )
        return row

    def list_all(self, conn: Connection) -> list[Row]:
        return list(conn.execute(self._live()).all())

    def exists(self, conn: Connection, uuid: str) -> bool:
        return self.get(conn, uuid) is not None

    # --- Écriture ------------------------------------------------------------

    def create(self, conn: Connection, values: dict[str, Any]) -> str:
        """Insère un enregistrement et le met en file de synchronisation."""
        now = utc_iso()
        record = dict(values)
        record.setdefault("uuid", new_uuid())
        record.update(
            created_at=now,
            updated_at=now,
            rev=1,
            origin_device=self.ctx.device_uuid,
            deleted_at=None,
        )
        if "updated_by" in self.table.c:
            record["updated_by"] = self.ctx.user_uuid

        conn.execute(insert(self.table), record)
        self._enqueue(conn, record["uuid"], "UPSERT", record, base_rev=1)
        return record["uuid"]

    def update(self, conn: Connection, uuid: str, values: dict[str, Any]) -> None:
        """Modifie un enregistrement en incrémentant sa révision."""
        current = self.require(conn, uuid)
        record = dict(values)
        new_rev = int(current.rev) + 1
        record.update(updated_at=utc_iso(), rev=new_rev, origin_device=self.ctx.device_uuid)
        if "updated_by" in self.table.c:
            record["updated_by"] = self.ctx.user_uuid

        conn.execute(update(self.table).where(self.table.c.uuid == uuid).values(**record))

        merged = {**current._mapping, **record}
        self._enqueue(conn, uuid, "UPSERT", merged, base_rev=new_rev)

    def soft_delete(self, conn: Connection, uuid: str) -> None:
        """Marque l'enregistrement comme supprimé, sans effacer les données."""
        current = self.require(conn, uuid)
        now = utc_iso()
        new_rev = int(current.rev) + 1
        values: dict[str, Any] = {
            "deleted_at": now,
            "updated_at": now,
            "rev": new_rev,
            "origin_device": self.ctx.device_uuid,
        }
        if "updated_by" in self.table.c:
            values["updated_by"] = self.ctx.user_uuid

        conn.execute(update(self.table).where(self.table.c.uuid == uuid).values(**values))
        self._enqueue(conn, uuid, "DELETE", {**current._mapping, **values}, base_rev=new_rev)

    def hard_delete(self, conn: Connection, uuid: str) -> None:
        """Suppression physique. Réservée au compte développeur (``data.purge``).

        L'appelant doit avoir vérifié la permission : ce niveau ne connaît pas
        les rôles.
        """
        conn.execute(delete(self.table).where(self.table.c.uuid == uuid))
        self._enqueue(conn, uuid, "DELETE", {"uuid": uuid}, base_rev=0)

    # --- File de synchronisation --------------------------------------------

    def _enqueue(
        self,
        conn: Connection,
        uuid: str,
        operation: str,
        payload: dict[str, Any],
        *,
        base_rev: int,
    ) -> None:
        if self.table.name in LOCAL_ONLY_TABLES:
            return
        conn.execute(
            insert(sync_outbox),
            {
                "entity_table": self.table.name,
                "entity_uuid": uuid,
                "operation": operation,
                "payload_json": json.dumps(
                    _serialisable(payload), ensure_ascii=False, separators=(",", ":")
                ),
                "base_rev": base_rev,
                "hlc": str(self.ctx.clock.now()),
                "status": "PENDING",
                "attempts": 0,
                "created_at": utc_iso(),
            },
        )


def _serialisable(payload: dict[str, Any]) -> dict[str, Any]:
    """Rend un enregistrement transportable en JSON.

    Les colonnes BLOB (encodages faciaux chiffrés) sont converties en base64 ;
    elles restent chiffrées, la conversion ne fait que les rendre transmissibles.
    """
    import base64

    result: dict[str, Any] = {}
    for key, value in payload.items():
        if isinstance(value, bytes):
            result[key] = {"__b64__": base64.b64encode(value).decode("ascii")}
        else:
            result[key] = value
    return result

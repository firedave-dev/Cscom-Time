"""Contrat de synchronisation et backend MongoDB réservé au serveur API.

Le client de bureau utilise ``ApiBackend``. Le serveur seul instancie
``MongoBackend`` ; le moteur de synchronisation dépend du contrat ``SyncBackend``.

Convention : ``_id`` du document = ``uuid`` local. Un enregistrement porte donc
le même identifiant partout, ce qui rend les doublons structurellement
impossibles et les envois rejouables sans risque.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from cscom.core.security.activation import secret_digest

ORG_DOCUMENT_ID = "cscom-socoura"

# Ordre imposé par les clés étrangères : un employé ne peut pas arriver avant
# son service. Le tirage suit cet ordre, l'envoi aussi.
SYNC_ORDER: tuple[str, ...] = (
    "devices",
    "users",
    "services",
    "positions",
    "work_schedules",
    "work_schedule_days",
    "employees",
    "employee_badges",
    "face_encodings",
    "employee_schedules",
    "holidays",
    "leave_types",
    "shift_types",
    "leave_requests",
    "leave_ledger",
    "absences",
    "shift_assignments",
    "shift_swap_requests",
    "attendance_events",
    "incidents",
    "alerts",
    "attachments",
    "audit_logs",
)

# Tables en ajout seul : aucun conflit possible, insertion idempotente.
APPEND_ONLY: frozenset[str] = frozenset(
    {
        "attendance_events",
        "leave_ledger",
        "audit_logs",
        "face_encodings",
        "attachments",
        "employee_schedules",
    }
)

# Entités dont une divergence a des conséquences métier : arbitrage humain.
MANUAL_RESOLUTION: frozenset[str] = frozenset(
    {"users", "leave_requests", "shift_assignments"}
)


@dataclass(frozen=True, slots=True)
class RemoteDocument:
    """Un document tel que lu sur la base centrale."""

    table: str
    uuid: str
    data: dict[str, Any]
    hlc: str
    server_updated_at: str
    deleted: bool = False


@dataclass(frozen=True, slots=True)
class PushResult:
    applied: bool
    conflict: bool = False
    remote: RemoteDocument | None = None
    error: str | None = None


class SyncBackend(ABC):
    """Ce que le moteur attend de la base centrale."""

    @abstractmethod
    def ping(self) -> bool:
        """La base répond-elle ?"""

    @abstractmethod
    def org_config(self) -> dict[str, Any] | None:
        """Document de configuration de l'organisation."""

    @abstractmethod
    def device_status(self, device_uuid: str) -> str | None:
        """PENDING, APPROVED, REVOKED, ou ``None`` si le poste est inconnu."""

    @abstractmethod
    def claim_activation(self, code: str, device: dict[str, Any]) -> dict[str, Any] | None:
        """Consomme un code d'activation et rattache le poste."""

    @abstractmethod
    def pull(self, table: str, cursor: str | None, limit: int) -> list[RemoteDocument]:
        """Documents modifiés depuis ``cursor``, triés par date serveur."""

    @abstractmethod
    def push(self, table: str, uuid: str, payload: dict[str, Any], hlc: str) -> PushResult:
        """Écrit un document si le HLC local est plus récent que le distant."""

    @abstractmethod
    def insert_many(self, table: str, documents: list[dict[str, Any]]) -> int:
        """Insertion en masse, idempotente, pour les tables en ajout seul."""

    def close(self) -> None:  # noqa: B027 - facultatif : tous les backends n'ont pas de ressource à libérer
        """Libère les ressources. Implémentation facultative."""


class MongoBackend(SyncBackend):
    """Implémentation MongoDB utilisée exclusivement par le service API.

    Les postes clients ne reçoivent jamais l'URI ni d'identifiants MongoDB.
    """

    def __init__(
        self, uri: str, database: str = "cscom_socoura", *, timeout_ms: int = 4000
    ) -> None:
        from pymongo import MongoClient

        self._client = MongoClient(
            uri,
            serverSelectionTimeoutMS=timeout_ms,
            connectTimeoutMS=timeout_ms,
            socketTimeoutMS=timeout_ms * 3,
            retryWrites=True,
            appname="CSCOM Socoura",
        )
        self._db = self._client[database]

    # --- État ----------------------------------------------------------------

    def ping(self) -> bool:
        try:
            self._client.admin.command("ping")
            return True
        except Exception:
            return False

    def org_config(self) -> dict[str, Any] | None:
        try:
            return self._db["org_config"].find_one({"_id": ORG_DOCUMENT_ID})
        except Exception:
            return None

    def device_status(self, device_uuid: str) -> str | None:
        document = self._db["devices"].find_one({"_id": device_uuid}, {"status": 1})
        return document.get("status") if document else None

    def claim_activation(self, code: str, device: dict[str, Any]) -> dict[str, Any] | None:
        """Un code d'activation ne sert qu'une fois.

        La condition ``status: PENDING`` dans le filtre rend l'opération
        atomique : deux postes qui saisiraient le même code au même instant ne
        peuvent pas être approuvés tous les deux.
        """
        from datetime import UTC, datetime

        from pymongo import ReturnDocument

        normalized = code.strip().upper()
        query: dict[str, Any] = {
            "status": "PENDING",
            "$or": [
                {"activationCodeHash": secret_digest(normalized)},
                {"activationCode": normalized},
            ],
        }
        expected_id = device.get("expectedDeviceId")
        if expected_id:
            query["_id"] = expected_id

        now = datetime.now(UTC)
        updates = {
            "status": "APPROVED",
            "tokenHash": device["tokenHash"],
            "activatedAt": now,
            "lastSeenAt": now,
            "hostname": device.get("hostname"),
            "appVersion": device.get("appVersion"),
        }
        return self._db["devices"].find_one_and_update(
            query,
            {
                "$set": updates,
                "$push": {
                    "adminHistory": {
                        "action": "ACTIVATED",
                        "occurred_at": now.isoformat(),
                        "actor_uuid": None,
                        "actor_username": None,
                        "actor_role": None,
                    }
                },
                "$unset": {"activationCode": "", "activationCodeHash": ""},
            },
            return_document=ReturnDocument.AFTER,
        )

    # --- Lecture -------------------------------------------------------------

    def pull(self, table: str, cursor: str | None, limit: int) -> list[RemoteDocument]:
        query: dict[str, Any] = {}
        if cursor:
            from datetime import datetime

            try:
                cursor_value = datetime.fromisoformat(cursor.replace("Z", "+00:00"))
            except ValueError:
                cursor_value = cursor
            query["serverUpdatedAt"] = {"$gt": cursor_value}

        documents = (
            self._db[table]
            .find(query)
            .sort("serverUpdatedAt", 1)
            .limit(limit)
        )
        return [
            RemoteDocument(
                table=table,
                uuid=str(document["_id"]),
                data=document,
                hlc=document.get("hlc", ""),
                server_updated_at=str(document.get("serverUpdatedAt", "")),
                deleted=document.get("deletedAt") is not None,
            )
            for document in documents
        ]

    # --- Écriture ------------------------------------------------------------

    def push(self, table: str, uuid: str, payload: dict[str, Any], hlc: str) -> PushResult:
        """Écriture conditionnelle : on n'écrase que ce qui est plus ancien.

        Si aucun document ne correspond au filtre alors qu'il en existe un, sa
        version distante est plus récente : c'est un conflit, pas une erreur.
        """
        document = {**payload, "_id": uuid, "hlc": hlc}
        document.pop("uuid", None)

        try:
            result = self._db[table].update_one(
                {"_id": uuid, "$or": [{"hlc": {"$lt": hlc}}, {"hlc": {"$exists": False}}]},
                {
                    "$set": document,
                    "$currentDate": {"serverUpdatedAt": True},
                },
                upsert=True,
            )
        except Exception as exc:
            from pymongo.errors import DuplicateKeyError

            if isinstance(exc, DuplicateKeyError):
                remote = self._fetch(table, uuid)
                return PushResult(applied=False, conflict=True, remote=remote)
            return PushResult(applied=False, error=str(exc))

        if result.matched_count or result.upserted_id is not None:
            return PushResult(applied=True)

        return PushResult(applied=False, conflict=True, remote=self._fetch(table, uuid))

    def insert_many(self, table: str, documents: list[dict[str, Any]]) -> int:
        """Insertion en masse tolérante aux doublons.

        ``ordered=False`` laisse les insertions valides passer même si certaines
        existent déjà — c'est exactement ce qu'il faut pour rejouer une file
        après plusieurs jours hors ligne.
        """
        if not documents:
            return 0

        from pymongo.errors import BulkWriteError

        try:
            result = self._db[table].insert_many(documents, ordered=False)
            return len(result.inserted_ids)
        except BulkWriteError as exc:
            written = exc.details.get("nInserted", 0)
            duplicates = [
                error
                for error in exc.details.get("writeErrors", [])
                if error.get("code") != 11000
            ]
            if duplicates:
                raise
            return written

    def _fetch(self, table: str, uuid: str) -> RemoteDocument | None:
        try:
            document = self._db[table].find_one({"_id": uuid})
        except Exception:
            return None
        if document is None:
            return None
        return RemoteDocument(
            table=table,
            uuid=uuid,
            data=document,
            hlc=document.get("hlc", ""),
            server_updated_at=str(document.get("serverUpdatedAt", "")),
            deleted=document.get("deletedAt") is not None,
        )

    def close(self) -> None:
        self._client.close()

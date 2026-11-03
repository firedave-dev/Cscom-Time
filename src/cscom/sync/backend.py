"""Contrat de synchronisation et backend MongoDB réservé au serveur API.

Le client de bureau utilise ``ApiBackend``. Le serveur seul instancie
``MongoBackend`` ; le moteur de synchronisation dépend du contrat ``SyncBackend``.

Convention : ``_id`` du document = ``uuid`` local. Un enregistrement porte donc
le même identifiant partout, ce qui rend les doublons structurellement
impossibles et les envois rejouables sans risque.
"""

from __future__ import annotations

import base64
import binascii
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from cscom.core.security.activation import secret_digest

ORG_DOCUMENT_ID = "cscom-socoura"

# Parents before dependants. Deferred documents are retried after every pull
# pass, which also resolves nullable employee-manager cycles.
SYNC_ORDER: tuple[str, ...] = (
    "devices",
    "services",
    "positions",
    "work_schedules",
    "work_schedule_days",
    "leave_types",
    "shift_types",
    "employees",
    "users",
    "employee_badges",
    "face_encodings",
    "employee_schedules",
    "holidays",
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
        """Documents after an opaque, deterministic server cursor."""

    @abstractmethod
    def fetch_document(self, table: str, uuid: str) -> RemoteDocument | None:
        """Fetch one source document for an explicitly requested replay."""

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
        sort: list[tuple[str, int]] = [("serverUpdatedAt", 1), ("_id", 1)]
        if cursor:
            decoded = decode_pull_cursor(cursor)
            if decoded is None:
                # Legacy cursors only stored a timestamp. Inclusive retrieval
                # recovers documents sharing that timestamp during upgrade.
                cursor_value = _parse_server_timestamp(cursor)
                query["serverUpdatedAt"] = {"$gte": cursor_value}
            else:
                timestamp, uuid = decoded
                if timestamp:
                    cursor_value = _parse_server_timestamp(timestamp)
                    query["$or"] = [
                        {"serverUpdatedAt": {"$gt": cursor_value}},
                        {"serverUpdatedAt": cursor_value, "_id": {"$gt": uuid}},
                    ]
                else:
                    query["$or"] = [
                        {"serverUpdatedAt": None, "_id": {"$gt": uuid}},
                        {"serverUpdatedAt": {"$gt": None}},
                    ]

        documents = (
            self._db[table]
            .find(query)
            .sort(sort)
            .limit(limit)
        )
        return [
            RemoteDocument(
                table=table,
                uuid=str(document["_id"]),
                data=document,
                hlc=document.get("hlc", ""),
                server_updated_at=_server_timestamp(document.get("serverUpdatedAt")),
                deleted=document.get("deletedAt") is not None,
            )
            for document in documents
        ]

    def fetch_document(self, table: str, uuid: str) -> RemoteDocument | None:
        return self._fetch(table, uuid)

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
        document = self._db[table].find_one({"_id": uuid})
        if document is None:
            return None
        return RemoteDocument(
            table=table,
            uuid=uuid,
            data=document,
            hlc=document.get("hlc", ""),
            server_updated_at=_server_timestamp(document.get("serverUpdatedAt")),
            deleted=document.get("deletedAt") is not None,
        )

    def close(self) -> None:
        self._client.close()


_CURSOR_PREFIX = "v2:"


def encode_pull_cursor(server_updated_at: str, uuid: str) -> str:
    payload = json.dumps([server_updated_at, uuid], separators=(",", ":")).encode("utf-8")
    return _CURSOR_PREFIX + base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_pull_cursor(cursor: str) -> tuple[str, str] | None:
    if not cursor.startswith(_CURSOR_PREFIX):
        return None
    encoded = cursor[len(_CURSOR_PREFIX) :]
    try:
        raw = base64.b64decode(
            encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True
        )
        value = json.loads(raw)
    except (ValueError, binascii.Error) as error:
        raise ValueError("Curseur de synchronisation invalide.") from error
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not isinstance(value[0], str)
        or not isinstance(value[1], str)
        or not value[1]
    ):
        raise ValueError("Curseur de synchronisation invalide.")
    return value[0], value[1]


def _server_timestamp(value: Any) -> str:
    return "" if value is None else str(value)


def _parse_server_timestamp(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("Horodatage de curseur invalide.") from error

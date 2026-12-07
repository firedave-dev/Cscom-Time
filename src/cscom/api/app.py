"""Central HTTPS API for activation and synchronization.

The MongoDB URI is read only by this service. Desktop clients use per-device
bearer tokens and never receive database credentials.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from pydantic import BaseModel, Field, SecretStr

from cscom.constants import LOCKOUT_MINUTES, MAX_LOGIN_ATTEMPTS
from cscom.core.enums import Role
from cscom.core.security.activation import activation_code, secret_digest
from cscom.core.security.passwords import verify_password
from cscom.core.security.permissions import has_permission
from cscom.sync.backend import APPEND_ONLY, SYNC_ORDER, MongoBackend

_DEVICE_PUSH_FIELDS = frozenset(
    {
        "hostname",
        "os_info",
        "app_version",
        "last_seen_at",
        "last_sync_at",
        "updated_at",
        "rev",
        "origin_device",
        "updated_by",
        "deleted_at",
    }
)


class ActivationRequest(BaseModel):
    code: str = Field(min_length=1, max_length=40)
    device_uuid: str | None = Field(default=None, max_length=64)
    hostname: str | None = Field(default=None, max_length=120)
    app_version: str | None = Field(default=None, max_length=20)


class ProvisionRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    device_type: str


class SyncPushRequest(BaseModel):
    payload: dict[str, Any]
    hlc: str = Field(max_length=100)


class BulkInsertRequest(BaseModel):
    documents: list[dict[str, Any]]


class UserSessionRequest(BaseModel):
    username: str = Field(min_length=1, max_length=60)
    password: SecretStr


_HEX_KEY = r"^[0-9a-fA-F]{64}$"


class KeyExchangeRequest(BaseModel):
    """Clés connues d'un poste, en hexadécimal : la principale en tête."""

    org_keys: list[Annotated[str, Field(pattern=_HEX_KEY)]] = Field(
        min_length=1, max_length=32
    )
    badge_keys: list[Annotated[str, Field(pattern=_HEX_KEY)]] = Field(
        min_length=1, max_length=32
    )


_KEYRING_ID = "keyring"


_USER_SESSION_SECONDS = 12 * 60 * 60
_USER_SESSION_RENEW_SECONDS = 6 * 60 * 60
_TABLE_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "users": ("user.create", "user.update", "user.delete", "user.reset_password"),
    "services": ("employee.create", "employee.update"),
    "positions": ("employee.create", "employee.update"),
    "work_schedules": ("employee.create", "employee.update"),
    "work_schedule_days": ("employee.create", "employee.update"),
    "employees": ("employee.create", "employee.update", "employee.deactivate"),
    "employee_badges": ("badge.issue", "badge.revoke"),
    "face_encodings": ("face.enroll", "face.delete"),
    "employee_schedules": ("shift.plan",),
    "holidays": ("settings.edit", "shift.plan"),
    "leave_types": ("settings.edit",),
    "shift_types": ("settings.edit",),
    "leave_requests": ("leave.request", "leave.approve", "leave.reject", "leave.cancel"),
    "leave_ledger": ("leave.adjust_balance",),
    "absences": ("absence.justify",),
    "shift_assignments": ("shift.plan", "shift.publish"),
    "shift_swap_requests": ("shift.plan", "shift.swap_approve"),
    "incidents": ("incident.report", "incident.resolve"),
    "alerts": ("punch.execute", "alert.acknowledge"),
    "attachments": ("incident.report", "attendance.correct"),
    "audit_logs": (),
    "devices": ("sync.view_status",),
}


def create_app(backend: MongoBackend | None = None) -> FastAPI:
    app = FastAPI(
        title="CSCOM Socoura Central API",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.backend = backend

    def central(request: Request) -> MongoBackend:
        current = request.app.state.backend
        if current is not None:
            return current
        uri = os.environ.get("CSCOM_MONGO_URI", "").strip()
        if not uri:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="La base centrale n'est pas configurée.",
            )
        try:
            current = MongoBackend(uri)
        except Exception as error:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="La base centrale est indisponible.",
            ) from error
        request.app.state.backend = current
        return current

    def device_token(
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> tuple[MongoBackend, dict[str, Any]]:
        backend = central(request)
        token = _bearer(authorization)
        if token is None:
            raise HTTPException(status_code=401, detail="Authentification du poste requise.")
        try:
            device = backend._db["devices"].find_one(
                {"tokenHash": secret_digest(token)}
            )
        except Exception as error:
            raise HTTPException(
                status_code=503, detail="Vérification du poste impossible."
            ) from error
        if device is None:
            raise HTTPException(status_code=401, detail="Jeton du poste invalide.")
        if device.get("status") != "APPROVED":
            raise HTTPException(status_code=403, detail="Ce poste n'est plus approuvé.")
        now = datetime.now(UTC)
        last_seen = _parse_datetime(device.get("lastSeenAt"))
        if last_seen is None or now - last_seen >= timedelta(minutes=1):
            try:
                updated = backend._db["devices"].update_one(
                    {"_id": device["_id"], "status": "APPROVED"},
                    {"$set": {"lastSeenAt": now}},
                )
            except Exception as error:
                raise HTTPException(
                    status_code=503, detail="Activité du poste indisponible."
                ) from error
            if not updated.matched_count:
                raise HTTPException(status_code=403, detail="Ce poste n'est plus approuvé.")
        return backend, device

    def authenticated_user(
        auth: tuple[MongoBackend, dict[str, Any]], token: str | None
    ) -> tuple[MongoBackend, dict[str, Any], Role]:
        backend, device = auth
        if not token:
            raise HTTPException(status_code=401, detail="Session utilisateur requise.")
        try:
            session = backend._db["api_user_sessions"].find_one(
                {"tokenHash": secret_digest(token)}
            )
        except Exception as error:
            raise HTTPException(
                status_code=503, detail="Vérification de la session impossible."
            ) from error
        if session is None or session.get("revokedAt") is not None:
            raise HTTPException(status_code=401, detail="Session utilisateur invalide.")
        if str(session.get("deviceId")) != str(device["_id"]):
            raise HTTPException(status_code=403, detail="Session liée à un autre poste.")

        now = datetime.now(UTC)
        expires_at = _parse_datetime(session.get("expiresAt"))
        if expires_at is None or expires_at <= now:
            raise HTTPException(status_code=401, detail="Session utilisateur expirée.")

        try:
            user = backend._db["users"].find_one({"_id": session.get("userId")})
            attempts = (
                backend._db["api_login_attempts"].find_one({"_id": user["_id"]})
                if user is not None
                else None
            )
        except Exception as error:
            raise HTTPException(
                status_code=503, detail="Vérification du compte impossible."
            ) from error
        if (
            user is None
            or not user.get("is_active", False)
            or user.get("deleted_at") is not None
            or secret_digest(str(user.get("password_hash", "")))
            != session.get("passwordHashDigest")
        ):
            raise HTTPException(status_code=401, detail="Session utilisateur invalide.")
        locked_until = _parse_datetime(attempts.get("lockedUntil")) if attempts else None
        if locked_until and locked_until > now:
            raise HTTPException(status_code=403, detail="Compte temporairement bloqué.")
        try:
            role = Role(user["role"])
        except (KeyError, ValueError) as error:
            raise HTTPException(status_code=403, detail="Rôle utilisateur invalide.") from error
        if expires_at - now <= timedelta(seconds=_USER_SESSION_RENEW_SECONDS):
            try:
                backend._db["api_user_sessions"].update_one(
                    {"_id": session["_id"], "revokedAt": None},
                    {
                        "$set": {
                            "expiresAt": now + timedelta(seconds=_USER_SESSION_SECONDS)
                        }
                    },
                )
            except Exception as error:
                raise HTTPException(
                    status_code=503, detail="Renouvellement de session impossible."
                ) from error
        return backend, user, role

    def developer_session(
        auth: tuple[MongoBackend, dict[str, Any]] = Depends(device_token),
        user_token: str | None = Header(default=None, alias="X-CSCOM-User-Token"),
    ) -> tuple[MongoBackend, dict[str, Any], Role]:
        backend, user, role = authenticated_user(auth, user_token)
        if not has_permission(role, "settings.critical"):
            raise HTTPException(
                status_code=403,
                detail="La gestion des postes est réservée au compte développeur.",
            )
        return backend, user, role

    @app.get("/v1/health")
    def health(backend: MongoBackend = Depends(central)) -> dict[str, str]:  # noqa: B008
        try:
            if not backend.ping():
                raise HTTPException(status_code=503, detail="Base centrale indisponible.")
        except HTTPException:
            raise
        except Exception as error:
            raise HTTPException(
                status_code=503, detail="Base centrale indisponible."
            ) from error
        return {"status": "ok"}

    @app.post("/v1/devices/activate")
    def activate(
        data: ActivationRequest,
        backend: MongoBackend = Depends(central),  # noqa: B008
    ) -> dict[str, str]:
        token = secrets.token_urlsafe(32)
        try:
            claimed = backend.claim_activation(
                data.code,
                {
                    "expectedDeviceId": data.device_uuid,
                    "hostname": data.hostname,
                    "appVersion": data.app_version,
                    "tokenHash": secret_digest(token),
                },
            )
        except Exception as error:
            raise HTTPException(
                status_code=503, detail="Activation centrale indisponible."
            ) from error
        if claimed is None:
            raise HTTPException(
                status_code=401, detail="Code invalide, déjà utilisé ou non destiné à ce poste."
            )
        device_type = claimed.get("deviceType", claimed.get("device_type"))
        if device_type not in {"ADMIN", "KIOSK"}:
            raise HTTPException(
                status_code=409, detail="Le rôle du poste provisionné est invalide."
            )
        return {
            "device_uuid": str(claimed["_id"]),
            "name": str(claimed["name"]),
            "device_type": device_type,
            "status": "APPROVED",
            "token": token,
        }

    @app.get("/v1/device/status")
    def status_for_device(
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> dict[str, str]:
        backend = central(request)
        token = _bearer(authorization)
        if token is None:
            raise HTTPException(status_code=401, detail="Authentification du poste requise.")
        try:
            device = backend._db["devices"].find_one(
                {"tokenHash": secret_digest(token)}, {"status": 1}
            )
        except Exception as error:
            raise HTTPException(status_code=503, detail="État du poste indisponible.") from error
        if device is None:
            raise HTTPException(status_code=401, detail="Jeton du poste invalide.")
        return {"status": str(device.get("status", "REVOKED"))}

    @app.post("/v1/device/session")
    def create_user_session(
        data: UserSessionRequest,
        auth: tuple[MongoBackend, dict[str, Any]] = Depends(device_token),
    ) -> dict[str, Any]:
        backend, device = auth
        username = data.username.strip()
        query = {"username": {"$regex": f"^{re.escape(username)}$", "$options": "i"}}
        try:
            user = backend._db["users"].find_one(query)
            attempts = (
                backend._db["api_login_attempts"].find_one({"_id": user["_id"]})
                if user is not None
                else None
            )
        except Exception as error:
            raise HTTPException(status_code=503, detail="Connexion centrale impossible.") from error

        now = datetime.now(UTC)
        locked_until = _parse_datetime(attempts.get("lockedUntil")) if attempts else None
        active = (
            user is not None
            and user.get("is_active", False)
            and user.get("deleted_at") is None
        )
        locked = locked_until is not None and locked_until > now
        password_ok = bool(
            active
            and not locked
            and verify_password(
                data.password.get_secret_value(), str(user.get("password_hash", ""))
            )
        )
        if not password_ok:
            if active and not locked:
                try:
                    backend._db["api_login_attempts"].update_one(
                        {"_id": user["_id"]},
                        {"$inc": {"failedAttempts": 1}},
                        upsert=True,
                    )
                    updated_user = backend._db["api_login_attempts"].find_one(
                        {"_id": user["_id"]}
                    )
                    if updated_user is None:
                        raise HTTPException(
                            status_code=503, detail="Compte central indisponible."
                        )
                except Exception as error:
                    if isinstance(error, HTTPException):
                        raise
                    raise HTTPException(
                        status_code=503, detail="Enregistrement de la tentative impossible."
                    ) from error
                failure_count = int(updated_user.get("failedAttempts", 0))
                if failure_count >= MAX_LOGIN_ATTEMPTS:
                    lock = now + timedelta(minutes=LOCKOUT_MINUTES)
                    try:
                        backend._db["api_login_attempts"].update_one(
                            {"_id": user["_id"]},
                            {"$set": {"lockedUntil": lock.isoformat()}},
                        )
                    except Exception as error:
                        raise HTTPException(
                            status_code=503, detail="Verrouillage du compte impossible."
                        ) from error
            raise HTTPException(status_code=401, detail="Identifiant ou mot de passe incorrect.")

        try:
            role = Role(user["role"])
        except (KeyError, ValueError) as error:
            raise HTTPException(status_code=403, detail="Rôle utilisateur invalide.") from error

        user_token = secrets.token_urlsafe(32)
        expires_at = now + timedelta(seconds=_USER_SESSION_SECONDS)
        user_id = str(user["_id"])
        try:
            backend._db["api_login_attempts"].update_one(
                {"_id": user["_id"]},
                {"$set": {"failedAttempts": 0, "lockedUntil": None}},
            )
            backend._db["api_user_sessions"].insert_one(
                {
                    "_id": str(uuid4()),
                    "tokenHash": secret_digest(user_token),
                    "userId": user_id,
                    "deviceId": str(device["_id"]),
                    "passwordHashDigest": secret_digest(str(user["password_hash"])),
                    "createdAt": now,
                    "expiresAt": expires_at,
                    "revokedAt": None,
                }
            )
        except Exception as error:
            raise HTTPException(
                status_code=503, detail="Création de session impossible."
            ) from error
        return {
            "token": user_token,
            "user_uuid": user_id,
            "role": role.value,
            "full_name": str(user.get("full_name", username)),
            "must_change_password": bool(user.get("must_change_password", False)),
            "expires_at": expires_at.isoformat(),
        }

    @app.post("/v1/device/session/revoke")
    def revoke_user_session(
        auth: tuple[MongoBackend, dict[str, Any]] = Depends(device_token),
        user_token: str | None = Header(default=None, alias="X-CSCOM-User-Token"),
    ) -> dict[str, Any]:
        backend, user, _role = authenticated_user(auth, user_token)
        try:
            backend._db["api_user_sessions"].update_one(
                {
                    "tokenHash": secret_digest(user_token or ""),
                    "userId": str(user["_id"]),
                    "deviceId": str(auth[1]["_id"]),
                },
                {"$set": {"revokedAt": datetime.now(UTC)}},
            )
        except Exception as error:
            raise HTTPException(
                status_code=503, detail="Révocation de session impossible."
            ) from error
        return {"revoked": True, "user_uuid": str(user["_id"])}

    @app.get("/v1/org-config")
    def org_config(
        auth: tuple[MongoBackend, dict[str, Any]] = Depends(device_token),
    ) -> dict[str, Any]:
        backend, _device = auth
        try:
            document = backend.org_config()
        except Exception as error:
            raise HTTPException(
                status_code=503, detail="Configuration centrale indisponible."
            ) from error
        return {"config": _wire(document)}

    @app.post("/v1/device/keys")
    def exchange_keys(
        data: KeyExchangeRequest,
        auth: tuple[MongoBackend, dict[str, Any]] = Depends(device_token),
    ) -> dict[str, Any]:
        """Met en commun les clés des visages et des badges.

        Chaque poste envoie celles qu'il connaît et reçoit le trousseau complet.
        Le premier poste à publier fixe les clés principales ; les autres
        restent dans le trousseau pour relire visages et badges déjà produits.
        Seul un poste approuvé y a accès (jeton du poste).
        """
        backend, device = auth
        org_keys = [key.lower() for key in data.org_keys]
        badge_keys = [key.lower() for key in data.badge_keys]
        collection = backend._db["org_keyring"]
        try:
            collection.update_one(
                {"_id": _KEYRING_ID},
                {
                    "$setOnInsert": {
                        "primaryOrg": org_keys[0],
                        "primaryBadge": badge_keys[0],
                        "createdAt": datetime.now(UTC),
                        "createdByDevice": str(device["_id"]),
                    },
                    "$addToSet": {
                        "orgKeys": {"$each": org_keys},
                        "badgeKeys": {"$each": badge_keys},
                    },
                },
                upsert=True,
            )
            ring = collection.find_one({"_id": _KEYRING_ID})
        except Exception as error:
            raise HTTPException(
                status_code=503, detail="Trousseau central indisponible."
            ) from error
        if ring is None:
            raise HTTPException(status_code=503, detail="Trousseau central indisponible.")
        return {
            "primary_org": ring.get("primaryOrg"),
            "primary_badge": ring.get("primaryBadge"),
            "org_keys": list(ring.get("orgKeys", [])),
            "badge_keys": list(ring.get("badgeKeys", [])),
        }

    @app.get("/v1/sync/{table}")
    def pull(
        table: str,
        cursor: str | None = None,
        limit: int = 400,
        auth: tuple[MongoBackend, dict[str, Any]] = Depends(device_token),
    ) -> dict[str, list[dict[str, Any]]]:
        backend, _device = auth
        _validate_table(table)
        if not 1 <= limit <= 400:
            raise HTTPException(status_code=422, detail="Taille de lot invalide.")
        try:
            documents = backend.pull(table, cursor, limit)
        except Exception as error:
            raise HTTPException(status_code=503, detail="Lecture centrale impossible.") from error
        return {
            "documents": [
                {
                    "table": item.table,
                    "uuid": item.uuid,
                    "data": _public_data(table, item.data),
                    "hlc": item.hlc,
                    "server_updated_at": item.server_updated_at,
                    "deleted": item.deleted,
                }
                for item in documents
            ]
        }

    @app.get("/v1/sync/{table}/{entity_uuid}")
    def fetch_sync_document(
        table: str,
        entity_uuid: str,
        auth: tuple[MongoBackend, dict[str, Any]] = Depends(device_token),
    ) -> dict[str, dict[str, Any] | None]:
        backend, _device = auth
        _validate_table(table)
        try:
            item = backend.fetch_document(table, entity_uuid)
        except Exception as error:
            raise HTTPException(
                status_code=503, detail="Lecture centrale impossible."
            ) from error
        if item is None:
            return {"document": None}
        return {
            "document": {
                "table": item.table,
                "uuid": item.uuid,
                "data": _public_data(table, item.data),
                "hlc": item.hlc,
                "server_updated_at": item.server_updated_at,
                "deleted": item.deleted,
            }
        }

    @app.post("/v1/sync/{table}/bulk")
    def insert_many(
        table: str,
        data: BulkInsertRequest,
        auth: tuple[MongoBackend, dict[str, Any]] = Depends(device_token),
        user_token: str | None = Header(default=None, alias="X-CSCOM-User-Token"),
    ) -> dict[str, int]:
        backend, user, role = authenticated_user(auth, user_token)
        _validate_table(table)
        if table not in APPEND_ONLY:
            raise HTTPException(status_code=403, detail="Insertion en lot non autorisée.")
        documents = [_unwire(item) for item in data.documents]
        for document in documents:
            if not isinstance(document, dict):
                raise HTTPException(status_code=422, detail="Document de synchronisation invalide.")
            _authorize_actor(user, document)
            _authorize_write(table, document, role)
        try:
            inserted = backend.insert_many(table, documents)
        except Exception as error:
            raise HTTPException(status_code=503, detail="Insertion centrale impossible.") from error
        return {"inserted": inserted}

    @app.post("/v1/sync/{table}/{entity_uuid}")
    def push(
        table: str,
        entity_uuid: str,
        data: SyncPushRequest,
        auth: tuple[MongoBackend, dict[str, Any]] = Depends(device_token),
        user_token: str | None = Header(default=None, alias="X-CSCOM-User-Token"),
    ) -> dict[str, Any]:
        backend, user, role = authenticated_user(auth, user_token)
        _validate_table(table)
        payload = _unwire(data.payload)
        existing = None
        if any(payload.get(key) for key in _CREATOR_KEYS):
            try:
                current = backend.fetch_document(table, entity_uuid)
            except Exception as error:
                raise HTTPException(
                    status_code=503, detail="Lecture centrale impossible."
                ) from error
            existing = current.data if current is not None else None
        _authorize_actor(user, payload, existing=existing)
        _authorize_write(table, payload, role)
        if table == "devices":
            device = auth[1]
            if entity_uuid != str(device["_id"]):
                raise HTTPException(
                    status_code=403, detail="Un poste ne peut modifier que sa fiche."
                )
            payload = {
                key: value for key, value in payload.items() if key in _DEVICE_PUSH_FIELDS
            }
        try:
            result = backend.push(table, entity_uuid, payload, data.hlc)
        except Exception as error:
            raise HTTPException(
                status_code=503, detail="Écriture centrale impossible."
            ) from error
        remote = result.remote
        return {
            "applied": result.applied,
            "conflict": result.conflict,
            "error": result.error,
            "remote": (
                {
                    "table": remote.table,
                    "uuid": remote.uuid,
                    "data": _public_data(table, remote.data),
                    "hlc": remote.hlc,
                    "server_updated_at": remote.server_updated_at,
                    "deleted": remote.deleted,
                }
                if remote
                else None
            ),
        }

    @app.get("/v1/admin/devices")
    def list_devices(
        access: tuple[MongoBackend, dict[str, Any], Role] = Depends(developer_session),
    ) -> dict[str, list[dict]]:
        backend, _, _ = access
        try:
            documents = backend._db["devices"].find(
                {},
                {
                    "activationCode": 0,
                    "activationCodeHash": 0,
                    "tokenHash": 0,
                    "adminHistory": 0,
                },
            ).sort("createdAt", 1)
            rows = [
                {
                    "device_id": str(row["_id"]),
                    "name": row.get("name", ""),
                    "device_type": row.get("deviceType", row.get("device_type", "")),
                    "status": row.get("status", "UNKNOWN"),
                    "hostname": row.get("hostname"),
                    "created_at": _wire(row.get("createdAt")),
                    "activated_at": _wire(row.get("activatedAt")),
                    "last_seen_at": _wire(
                        row.get("lastSeenAt", row.get("last_seen_at"))
                    ),
                    "app_version": row.get("appVersion", row.get("app_version")),
                    "active_sessions": backend._db["api_user_sessions"].count_documents(
                        {
                            "deviceId": str(row["_id"]),
                            "revokedAt": None,
                            "expiresAt": {"$gt": datetime.now(UTC)},
                        }
                    ),
                }
                for row in documents
            ]
        except Exception as error:
            raise HTTPException(status_code=503, detail="Liste des postes indisponible.") from error
        return {"devices": rows}

    @app.get("/v1/admin/devices/{device_id}")
    def device_details(
        device_id: str,
        access: tuple[MongoBackend, dict[str, Any], Role] = Depends(developer_session),
    ) -> dict[str, Any]:
        backend, _, _ = access
        try:
            device = backend._db["devices"].find_one(
                {"_id": device_id},
                {
                    "activationCode": 0,
                    "activationCodeHash": 0,
                    "tokenHash": 0,
                },
            )
        except Exception as error:
            raise HTTPException(status_code=503, detail="Fiche du poste indisponible.") from error
        if device is None:
            raise HTTPException(status_code=404, detail="Poste introuvable.")
        try:
            active_sessions = backend._db["api_user_sessions"].count_documents(
                {
                    "deviceId": str(device["_id"]),
                    "revokedAt": None,
                    "expiresAt": {"$gt": datetime.now(UTC)},
                }
            )
        except Exception as error:
            raise HTTPException(
                status_code=503, detail="Sessions du poste indisponibles."
            ) from error
        history = device.get("adminHistory") or []
        return {
            "device": {
                "device_id": str(device["_id"]),
                "name": device.get("name", ""),
                "device_type": device.get("deviceType", device.get("device_type", "")),
                "status": device.get("status", "UNKNOWN"),
                "hostname": device.get("hostname"),
                "created_at": _wire(device.get("createdAt")),
                "activated_at": _wire(device.get("activatedAt")),
                "last_seen_at": _wire(
                    device.get("lastSeenAt", device.get("last_seen_at"))
                ),
                "app_version": device.get("appVersion", device.get("app_version")),
                "active_sessions": active_sessions,
                "history": _wire(history),
            }
        }

    @app.post("/v1/admin/devices")
    def provision_device(
        data: ProvisionRequest,
        access: tuple[MongoBackend, dict[str, Any], Role] = Depends(developer_session),
    ) -> dict[str, str]:
        backend, actor, role = access
        name = data.name.strip()
        device_type = data.device_type.strip().upper()
        if not name or device_type not in {"ADMIN", "KIOSK"}:
            raise HTTPException(status_code=422, detail="Nom ou type de poste invalide.")
        code = activation_code()
        now = datetime.now(UTC)
        device_id = str(uuid4())
        event = _device_admin_event("PROVISIONED", actor, role, now)
        document = {
            "_id": device_id,
            "name": name,
            "deviceType": device_type,
            "device_type": device_type,
            "status": "PENDING",
            "activationCodeHash": secret_digest(code),
            "is_active": True,
            "createdAt": now,
            "serverUpdatedAt": now,
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
            "rev": 1,
            "origin_device": "provisioning",
            "deleted_at": None,
            "adminHistory": [event],
        }
        try:
            backend._db["devices"].insert_one(document)
        except Exception as error:
            raise HTTPException(status_code=503, detail="Création du poste impossible.") from error
        return {"device_id": device_id, "name": name, "device_type": device_type, "code": code}

    @app.post("/v1/admin/devices/{device_id}/revoke")
    def revoke_device(
        device_id: str,
        access: tuple[MongoBackend, dict[str, Any], Role] = Depends(developer_session),
    ) -> dict[str, str]:
        backend, actor, role = access
        now = datetime.now(UTC)
        try:
            result = backend._db["devices"].update_one(
                {"_id": device_id, "status": {"$ne": "REVOKED"}},
                {
                    "$set": {"status": "REVOKED", "serverUpdatedAt": now},
                    "$unset": {"activationCode": "", "activationCodeHash": ""},
                    "$push": {
                        "adminHistory": _device_admin_event(
                            "REVOKED", actor, role, now
                        )
                    },
                },
            )
        except Exception as error:
            raise HTTPException(status_code=503, detail="Révocation impossible.") from error
        if not result.matched_count:
            try:
                exists = backend._db["devices"].find_one({"_id": device_id})
            except Exception as error:
                raise HTTPException(
                    status_code=503, detail="État du poste indisponible."
                ) from error
            if exists is None:
                raise HTTPException(status_code=404, detail="Poste introuvable.")
        try:
            sessions = backend._db["api_user_sessions"].update_many(
                {"deviceId": device_id, "revokedAt": None},
                {"$set": {"revokedAt": now}},
            )
        except Exception as error:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Le poste est révoqué et bloqué côté API, mais ses sessions "
                    "n'ont pas pu être nettoyées. Réessayez l'opération."
                ),
            ) from error
        return {
            "status": "REVOKED",
            "sessions_revoked": str(sessions.modified_count),
        }

    @app.post("/v1/admin/devices/{device_id}/reactivate")
    def reactivate_device(
        device_id: str,
        access: tuple[MongoBackend, dict[str, Any], Role] = Depends(developer_session),
    ) -> dict[str, str]:
        backend, actor, role = access
        try:
            current = backend._db["devices"].find_one({"_id": device_id}, {"status": 1})
        except Exception as error:
            raise HTTPException(status_code=503, detail="État du poste indisponible.") from error
        if current is None:
            raise HTTPException(status_code=404, detail="Poste introuvable.")
        if current.get("status") not in {"PENDING", "REVOKED"}:
            raise HTTPException(
                status_code=409,
                detail="Révoquez d'abord le poste avant de le remplacer.",
            )

        code = activation_code()
        now = datetime.now(UTC)
        try:
            result = backend._db["devices"].update_one(
                {"_id": device_id, "status": current["status"]},
                {
                    "$set": {
                        "status": "PENDING",
                        "activationCodeHash": secret_digest(code),
                        "serverUpdatedAt": now,
                    },
                    "$unset": {"activationCode": "", "tokenHash": ""},
                    "$push": {
                        "adminHistory": _device_admin_event(
                            "ACTIVATION_REISSUED", actor, role, now
                        )
                    },
                },
            )
        except Exception as error:
            raise HTTPException(status_code=503, detail="Réactivation impossible.") from error
        if not result.matched_count:
            raise HTTPException(status_code=409, detail="Le poste a changé d'état.")
        return {"device_id": device_id, "code": code}

    return app


def _bearer(value: str | None) -> str | None:
    if not value:
        return None
    scheme, separator, credentials = value.partition(" ")
    if not separator or scheme.lower() != "bearer" or not credentials.strip():
        return None
    return credentials.strip()


def _device_admin_event(
    action: str,
    actor: dict[str, Any],
    role: Role,
    occurred_at: datetime,
) -> dict[str, str]:
    return {
        "action": action,
        "occurred_at": occurred_at.isoformat(),
        "actor_uuid": str(actor["_id"]),
        "actor_username": str(actor.get("username", "")),
        "actor_role": role.value,
    }


def _parse_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as error:
            raise HTTPException(
                status_code=503, detail="Date de session centrale invalide."
            ) from error
    else:
        raise HTTPException(status_code=503, detail="Date de session centrale invalide.")
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _authorize_write(table: str, payload: dict[str, Any], role: Role) -> None:
    if table == "attendance_events":
        if not has_permission(role, "punch.execute"):
            raise HTTPException(status_code=403, detail="Permission de pointage refusée.")
        is_correction = (
            payload.get("method") in {"MANUAL", "IMPORT"}
            or payload.get("status") in {"SUPERSEDED", "CANCELLED"}
            or payload.get("supersedes_uuid") is not None
            or payload.get("correction_reason") is not None
        )
        if is_correction and not has_permission(role, "attendance.correct"):
            raise HTTPException(status_code=403, detail="Correction de pointage refusée.")
        return

    if table == "incidents":
        permission = (
            "incident.resolve"
            if payload.get("status") not in (None, "OPEN")
            else "incident.report"
        )
        if not has_permission(role, permission):
            raise HTTPException(status_code=403, detail="Permission de gestion d'incident refusée.")
        return

    if table == "face_encodings" and (
        payload.get("is_active") is False or payload.get("deleted_at") is not None
    ):
        required = ("face.delete",)
    elif table == "employees" and payload.get("deleted_at") is not None:
        required = ("employee.delete",)
    elif table == "users" and payload.get("deleted_at") is not None:
        required = ("user.delete",)
    else:
        required = _TABLE_PERMISSIONS.get(table)

    if required is None:
        raise HTTPException(status_code=403, detail="Écriture non autorisée pour cette collection.")
    if required and not any(has_permission(role, permission) for permission in required):
        raise HTTPException(status_code=403, detail="Permission utilisateur insuffisante.")


_AUTHOR_KEYS = ("updated_by", "user_uuid")
_CREATOR_KEYS = ("created_by", "reported_by")


def _authorize_actor(
    user: dict[str, Any], payload: dict[str, Any], *, existing: dict[str, Any] | None = None
) -> None:
    """L'auteur d'une écriture est l'utilisateur de la session.

    Le créateur d'un enregistrement (``created_by``, ``reported_by``) n'est
    contrôlé qu'à sa création : un administrateur qui clôture le signalement
    d'un agent ne s'en déclare pas l'auteur. Sur une modification, ces champs
    doivent rester ceux du document central.
    """
    me = str(user["_id"])
    for key in _AUTHOR_KEYS:
        actor_uuid = payload.get(key)
        if actor_uuid and str(actor_uuid) != me:
            raise HTTPException(
                status_code=403,
                detail="La session ne correspond pas à l'auteur de cette écriture.",
            )
    for key in _CREATOR_KEYS:
        actor_uuid = payload.get(key)
        if not actor_uuid or str(actor_uuid) == me:
            continue
        if existing is not None and str(existing.get(key) or "") == str(actor_uuid):
            continue
        raise HTTPException(
            status_code=403,
            detail="La session ne correspond pas à l'auteur de cette écriture.",
        )


def _validate_table(table: str) -> None:
    if table not in SYNC_ORDER:
        raise HTTPException(status_code=404, detail="Collection inconnue.")


def _public_data(table: str, data: dict[str, Any]) -> dict[str, Any]:
    result = dict(data)
    if table == "devices":
        result["device_type"] = result.get("device_type") or result.get("deviceType")
        result["activation_code"] = None
        result.setdefault("is_active", result.get("status") != "REVOKED")
        result.setdefault("hostname", None)
        result.setdefault("os_info", None)
        result.setdefault("app_version", None)
        result.setdefault("activated_at", _wire(result.get("activatedAt")))
        result.setdefault("last_seen_at", None)
        result.setdefault("last_sync_at", None)
        for key in ("activationCode", "activationCodeHash", "tokenHash", "adminHistory"):
            result.pop(key, None)
    return _wire(result)


def _wire(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"__b64__": base64.b64encode(value).decode("ascii")}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _wire(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_wire(item) for item in value]
    return value


def _unwire(value: Any) -> Any:
    if isinstance(value, dict):
        if set(value) == {"__b64__"} and isinstance(value["__b64__"], str):
            try:
                return base64.b64decode(value["__b64__"], validate=True)
            except (ValueError, binascii.Error) as error:
                raise HTTPException(status_code=422, detail="Donnée binaire invalide.") from error
        return {key: _unwire(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_unwire(item) for item in value]
    return value


app = create_app()

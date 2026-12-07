"""HTTPS client for the central API synchronization backend."""

from __future__ import annotations

import base64
import binascii
from typing import Any
from urllib.parse import quote, urlparse

import requests

from cscom.sync.backend import PushResult, RemoteDocument, SyncBackend


class ApiError(ConnectionError):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class ApiBackend(SyncBackend):
    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        *,
        user_token: str | None = None,
        user_tokens: dict[str, str] | None = None,
        timeout_seconds: float = 4.0,
        session: requests.Session | None = None,
    ) -> None:
        parsed = urlparse(base_url.strip())
        local_http = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local_http):
            raise ValueError("L'API doit utiliser HTTPS, sauf sur la machine locale.")
        if (
            not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("L'adresse de l'API est invalide.")

        self.base_url = base_url.strip().rstrip("/")
        self.token = token
        self.user_token = user_token
        self.user_tokens = dict(user_tokens or {})
        # Vrai dès que l'API refuse la session utilisateur (expirée, invalide) :
        # le fil de synchronisation la rouvre alors.
        self.session_rejected = False
        self.timeout_seconds = timeout_seconds
        self._session = session or requests.Session()

    def ping(self) -> bool:
        try:
            self._request("GET", "/v1/health", authenticated=False)
        except (ApiError, requests.RequestException):
            return False
        return True

    def org_config(self) -> dict | None:
        return self._request("GET", "/v1/org-config").get("config")

    def exchange_keys(self, org_keys: list[str], badge_keys: list[str]) -> dict[str, Any]:
        """Envoie les clés de ce poste et reçoit le trousseau commun."""
        return self._request(
            "POST",
            "/v1/device/keys",
            json={"org_keys": org_keys, "badge_keys": badge_keys},
        )

    def device_status(self, _device_uuid: str) -> str | None:
        if not self.token:
            return None
        try:
            result = self._request("GET", "/v1/device/status")
        except ApiError as error:
            if error.status_code in (401, 403):
                return "REVOKED"
            raise
        return result.get("status")

    def claim_activation(self, code: str, device: dict) -> dict | None:
        result = self._request(
            "POST",
            "/v1/devices/activate",
            authenticated=False,
            json={
                "code": code,
                "device_uuid": device.get("expectedDeviceId", device.get("_id")),
                "hostname": device.get("hostname"),
                "app_version": device.get("appVersion"),
            },
        )
        self.token = result["token"]
        return {
            "_id": result["device_uuid"],
            "name": result["name"],
            "deviceType": result["device_type"],
            "status": result["status"],
        }

    def authenticate_user(self, username: str, password: str) -> dict:
        result = self._request(
            "POST",
            "/v1/device/session",
            json={"username": username, "password": password},
        )
        self.user_token = result["token"]
        if result.get("user_uuid"):
            self.user_tokens[str(result["user_uuid"])] = self.user_token
        return result

    def revoke_user_session(self) -> None:
        result = self._request(
            "POST", "/v1/device/session/revoke", user_authenticated=True
        )
        user_uuid = result.get("user_uuid")
        if user_uuid:
            self.user_tokens.pop(str(user_uuid), None)
            from cscom.config.secrets import get_store

            get_store().set_api_user_token(self.base_url, str(user_uuid), None)
        self.user_token = None

    def admin_list_devices(self) -> list[dict[str, Any]]:
        return self._request(
            "GET", "/v1/admin/devices", user_authenticated=True
        )["devices"]

    def admin_device_details(self, device_id: str) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/v1/admin/devices/{quote(device_id, safe='')}",
            user_authenticated=True,
        )["device"]

    def admin_provision_device(
        self, name: str, device_type: str
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/admin/devices",
            user_authenticated=True,
            json={"name": name, "device_type": device_type},
        )

    def admin_revoke_device(self, device_id: str) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/admin/devices/{quote(device_id, safe='')}/revoke",
            user_authenticated=True,
        )

    def admin_reactivate_device(self, device_id: str) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/admin/devices/{quote(device_id, safe='')}/reactivate",
            user_authenticated=True,
        )

    def pull(self, table: str, cursor: str | None, limit: int) -> list[RemoteDocument]:
        result = self._request(
            "GET",
            f"/v1/sync/{table}",
            params={"cursor": cursor, "limit": limit},
        )
        return [
            RemoteDocument(
                table=row["table"],
                uuid=row["uuid"],
                data=_decode_wire(row["data"]),
                hlc=row["hlc"],
                server_updated_at=row["server_updated_at"],
                deleted=bool(row.get("deleted", False)),
            )
            for row in result["documents"]
        ]

    def fetch_document(self, table: str, uuid: str) -> RemoteDocument | None:
        result = self._request("GET", f"/v1/sync/{table}/{quote(uuid, safe='')}")
        row = result.get("document")
        if row is None:
            return None
        return RemoteDocument(
            table=row["table"],
            uuid=row["uuid"],
            data=_decode_wire(row["data"]),
            hlc=row["hlc"],
            server_updated_at=row["server_updated_at"],
            deleted=bool(row.get("deleted", False)),
        )

    def push(self, table: str, uuid: str, payload: dict, hlc: str) -> PushResult:
        try:
            result = self._request(
                "POST",
                f"/v1/sync/{table}/{uuid}",
                json={"payload": payload, "hlc": hlc},
                user_authenticated=True,
                user_session_token=self._token_for(payload),
            )
        except ApiError as error:
            if error.status_code == 401:
                self.session_rejected = True
            if error.status_code in (401, 403):
                return PushResult(applied=False, error=str(error))
            raise
        remote_data = result.get("remote")
        remote = (
            RemoteDocument(
                table=remote_data["table"],
                uuid=remote_data["uuid"],
                data=_decode_wire(remote_data["data"]),
                hlc=remote_data["hlc"],
                server_updated_at=remote_data["server_updated_at"],
                deleted=bool(remote_data.get("deleted", False)),
            )
            if remote_data
            else None
        )
        return PushResult(
            applied=bool(result["applied"]),
            conflict=bool(result.get("conflict", False)),
            remote=remote,
            error=result.get("error"),
        )

    def insert_many(self, table: str, documents: list[dict]) -> int:
        inserted = 0
        batches: dict[str, list[dict]] = {}
        for document in documents:
            token = self._token_for(document)
            if not token:
                raise ApiError(401, "Aucune session utilisateur centrale n'est active.")
            batches.setdefault(token, []).append(document)
        for token, batch in batches.items():
            result = self._request(
                "POST",
                f"/v1/sync/{table}/bulk",
                json={"documents": batch},
                user_authenticated=True,
                user_session_token=token,
            )
            inserted += int(result["inserted"])
        return inserted

    def close(self) -> None:
        self._session.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        authenticated: bool = True,
        user_authenticated: bool = False,
        user_session_token: str | None = None,
        **kwargs,
    ) -> dict[str, Any]:
        headers = dict(kwargs.pop("headers", {}))
        if authenticated:
            if not self.token:
                raise ApiError(401, "Ce poste n'est pas activé.")
            headers["Authorization"] = f"Bearer {self.token}"
        if user_authenticated:
            session_token = user_session_token or self.user_token
            if not session_token:
                raise ApiError(401, "Aucune session utilisateur centrale n'est active.")
            headers["X-CSCOM-User-Token"] = session_token
        response = self._session.request(
            method,
            f"{self.base_url}{path}",
            headers=headers,
            timeout=self.timeout_seconds,
            **kwargs,
        )
        if not response.ok:
            message = "L'API centrale a refusé la requête."
            try:
                detail = response.json().get("detail")
                if isinstance(detail, str):
                    message = detail[:240]
            except (ValueError, AttributeError):
                pass
            raise ApiError(response.status_code, message)
        try:
            payload = response.json()
        except ValueError as error:
            raise ApiError(response.status_code, "Réponse API illisible.") from error
        if not isinstance(payload, dict):
            raise ApiError(response.status_code, "Format de réponse API invalide.")
        return payload

    def _token_for(self, payload: dict) -> str | None:
        for key in ("updated_by", "created_by", "user_uuid", "reported_by"):
            actor_uuid = payload.get(key)
            if actor_uuid:
                return self.user_tokens.get(str(actor_uuid), self.user_token)
        return self.user_token


def _decode_wire(value):
    if isinstance(value, dict):
        if set(value) == {"__b64__"} and isinstance(value["__b64__"], str):
            try:
                return base64.b64decode(value["__b64__"], validate=True)
            except (ValueError, binascii.Error) as error:
                raise ApiError(502, "Donnée binaire invalide reçue de l'API.") from error
        return {key: _decode_wire(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode_wire(item) for item in value]
    return value

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from cscom.api.app import create_app
from cscom.core.security.activation import secret_digest
from cscom.core.security.passwords import hash_password
from cscom.sync.backend import PushResult


class _Devices:
    def __init__(self) -> None:
        self.document: dict | None = None

    def find_one(self, query: dict, _projection: dict | None = None) -> dict | None:
        if self.document is None:
            return None
        if self.document.get("tokenHash") != query.get("tokenHash"):
            return None
        return self.document


class _Collection:
    def __init__(self) -> None:
        self.documents: list[dict] = []

    def find_one(self, query: dict, _projection: dict | None = None) -> dict | None:
        if "tokenHash" in query:
            return next(
                (
                    row
                    for row in self.documents
                    if all(row.get(key) == value for key, value in query.items())
                ),
                None,
            )
        if "_id" in query:
            return next(
                (
                    row
                    for row in self.documents
                    if all(row.get(key) == value for key, value in query.items())
                ),
                None,
            )
        if "username" in query:
            pattern = query["username"]["$regex"]
            return next(
                (
                    row
                    for row in self.documents
                    if re.match(pattern, row["username"], re.IGNORECASE)
                ),
                None,
            )
        return None

    def insert_one(self, document: dict) -> None:
        self.documents.append(document)

    def update_one(self, query: dict, update: dict, *, upsert: bool = False) -> None:
        document = self.find_one(query)
        if document is None and upsert:
            document = {"_id": query["_id"]}
            self.documents.append(document)
        if document is not None:
            document.update(update.get("$set", {}))
            for key, amount in update.get("$inc", {}).items():
                document[key] = int(document.get(key, 0)) + amount


class _Backend:
    def __init__(self) -> None:
        self.devices = _Devices()
        self.users = _Collection()
        self.user_sessions = _Collection()
        self.login_attempts = _Collection()
        self._db = {
            "devices": self.devices,
            "users": self.users,
            "api_user_sessions": self.user_sessions,
            "api_login_attempts": self.login_attempts,
        }

    def claim_activation(self, code: str, device: dict) -> dict | None:
        if code != "ACTIVATION-CODE":
            return None
        self.devices.document = {
            "_id": "server-device-id",
            "name": "Poste RH",
            "deviceType": "ADMIN",
            "status": "APPROVED",
            "tokenHash": device["tokenHash"],
        }
        return self.devices.document

    def insert_many(self, _table: str, documents: list[dict]) -> int:
        return len(documents)

    def push(self, _table: str, _uuid: str, _payload: dict, _hlc: str) -> PushResult:
        return PushResult(applied=True)


def _activate(client: TestClient) -> dict[str, str]:
    activation = client.post(
        "/v1/devices/activate",
        json={"code": "ACTIVATION-CODE"},
    ).json()
    return {"Authorization": f"Bearer {activation['token']}"}


def _create_user_session(
    backend: _Backend, client: TestClient, device_headers: dict[str, str], role: str
) -> str:
    username = f"user-{role.lower()}"
    backend.users.documents.append(
        {
            "_id": username,
            "username": username,
            "password_hash": hash_password("test-password"),
            "full_name": "Compte de test",
            "role": role,
            "is_active": True,
            "must_change_password": False,
            "failed_attempts": 0,
            "locked_until": None,
        }
    )
    response = client.post(
        "/v1/device/session",
        headers=device_headers,
        json={"username": username, "password": "test-password"},
    )
    assert response.status_code == 200
    return response.json()["token"]


def test_activation_returns_a_token_and_stores_only_its_digest() -> None:
    backend = _Backend()
    client = TestClient(create_app(backend=backend))

    response = client.post(
        "/v1/devices/activate",
        json={"code": "ACTIVATION-CODE", "device_uuid": None},
    )

    assert response.status_code == 200
    token = response.json()["token"]
    assert backend.devices.document["tokenHash"] == secret_digest(token)
    assert backend.devices.document["tokenHash"] != token


def test_device_status_requires_the_issued_bearer_token() -> None:
    backend = _Backend()
    client = TestClient(create_app(backend=backend))
    device_headers = _activate(client)

    response = client.get("/v1/device/status", headers=device_headers)

    assert response.status_code == 200
    assert response.json() == {"status": "APPROVED"}


def test_admin_device_management_requires_the_separate_admin_token() -> None:
    client = TestClient(create_app(backend=_Backend(), admin_token="admin-test-token"))

    response = client.get("/v1/admin/devices")

    assert response.status_code == 401


def test_invalid_api_password_is_rejected_and_counted() -> None:
    backend = _Backend()
    client = TestClient(create_app(backend=backend))
    device_headers = _activate(client)
    backend.users.documents.append(
        {
            "_id": "user-admin",
            "username": "administration",
            "password_hash": hash_password("correct-password"),
            "role": "ADMIN",
            "is_active": True,
            "failed_attempts": 0,
            "locked_until": None,
        }
    )

    response = client.post(
        "/v1/device/session",
        headers=device_headers,
        json={"username": "ADMINISTRATION", "password": "wrong-password"},
    )

    assert response.status_code == 401
    assert backend.login_attempts.documents[0]["failedAttempts"] == 1
    assert not backend.user_sessions.documents


def test_bulk_sync_route_accepts_append_only_events_with_user_session() -> None:
    backend = _Backend()
    client = TestClient(create_app(backend=backend))
    device_headers = _activate(client)
    user_token = _create_user_session(backend, client, device_headers, "POINTAGE")

    response = client.post(
        "/v1/sync/attendance_events/bulk",
        headers={**device_headers, "X-CSCOM-User-Token": user_token},
        json={
            "documents": [
                {"method": "QR_FACE", "event_type": "IN", "status": "VALID"},
                {"method": "QR_ONLY", "event_type": "OUT", "status": "VALID"},
            ]
        },
    )

    assert response.status_code == 200
    assert response.json() == {"inserted": 2}


def test_sync_push_requires_an_active_user_session_and_checks_current_role() -> None:
    backend = _Backend()
    client = TestClient(create_app(backend=backend))
    device_headers = _activate(client)
    payload = {"method": "QR_FACE", "event_type": "IN", "status": "VALID"}

    unauthenticated = client.post(
        "/v1/sync/attendance_events/event-1",
        headers=device_headers,
        json={"payload": payload, "hlc": "1"},
    )
    assert unauthenticated.status_code == 401

    user_token = _create_user_session(backend, client, device_headers, "POINTAGE")
    headers = {**device_headers, "X-CSCOM-User-Token": user_token}
    allowed = client.post(
        "/v1/sync/attendance_events/event-1",
        headers=headers,
        json={"payload": payload, "hlc": "1"},
    )
    denied = client.post(
        "/v1/sync/employees/employee-1",
        headers=headers,
        json={"payload": {}, "hlc": "1"},
    )
    assert allowed.status_code == 200
    assert denied.status_code == 403

    backend.users.documents[0]["role"] = "ADMIN"
    promoted = client.post(
        "/v1/sync/employees/employee-1",
        headers=headers,
        json={"payload": {}, "hlc": "1"},
    )
    assert promoted.status_code == 200


def test_pointage_role_cannot_sync_manual_attendance_corrections() -> None:
    backend = _Backend()
    client = TestClient(create_app(backend=backend))
    device_headers = _activate(client)
    user_token = _create_user_session(backend, client, device_headers, "POINTAGE")

    response = client.post(
        "/v1/sync/attendance_events/event-1",
        headers={**device_headers, "X-CSCOM-User-Token": user_token},
        json={
            "payload": {
                "method": "MANUAL",
                "status": "VALID",
                "correction_reason": "Correction administrative justifiée",
            },
            "hlc": "1",
        },
    )

    assert response.status_code == 403


def test_admin_can_correct_attendance_but_only_dev_can_sync_accounts() -> None:
    backend = _Backend()
    client = TestClient(create_app(backend=backend))
    device_headers = _activate(client)
    admin_token = _create_user_session(backend, client, device_headers, "ADMIN")
    admin_headers = {**device_headers, "X-CSCOM-User-Token": admin_token}

    correction = client.post(
        "/v1/sync/attendance_events/event-1",
        headers=admin_headers,
        json={
            "payload": {
                "method": "MANUAL",
                "status": "VALID",
                "correction_reason": "Correction administrative justifiée",
                "created_by": "user-admin",
            },
            "hlc": "1",
        },
    )
    admin_account_write = client.post(
        "/v1/sync/users/user-admin",
        headers=admin_headers,
        json={"payload": {"updated_by": "user-admin"}, "hlc": "1"},
    )

    assert correction.status_code == 200
    assert admin_account_write.status_code == 403

    dev_token = _create_user_session(backend, client, device_headers, "DEV")
    dev_write = client.post(
        "/v1/sync/users/user-dev",
        headers={**device_headers, "X-CSCOM-User-Token": dev_token},
        json={"payload": {"updated_by": "user-dev"}, "hlc": "1"},
    )
    assert dev_write.status_code == 200


def test_session_authentication_hashes_tokens_and_supports_revocation() -> None:
    backend = _Backend()
    client = TestClient(create_app(backend=backend))
    device_headers = _activate(client)
    user_token = _create_user_session(backend, client, device_headers, "ADMIN")
    session = backend.user_sessions.documents[0]
    assert session["tokenHash"] == secret_digest(user_token)
    assert session["tokenHash"] != user_token

    revoked = client.post(
        "/v1/device/session/revoke",
        headers={**device_headers, "X-CSCOM-User-Token": user_token},
    )
    rejected = client.post(
        "/v1/sync/employees/employee-1",
        headers={**device_headers, "X-CSCOM-User-Token": user_token},
        json={"payload": {}, "hlc": "1"},
    )

    assert revoked.status_code == 200
    assert revoked.json()["revoked"] is True
    assert rejected.status_code == 401


def test_session_cannot_write_for_another_user() -> None:
    backend = _Backend()
    client = TestClient(create_app(backend=backend))
    device_headers = _activate(client)
    user_token = _create_user_session(backend, client, device_headers, "POINTAGE")

    response = client.post(
        "/v1/sync/attendance_events/event-1",
        headers={**device_headers, "X-CSCOM-User-Token": user_token},
        json={
            "payload": {
                "method": "QR_FACE",
                "status": "VALID",
                "created_by": "another-user",
            },
            "hlc": "1",
        },
    )

    assert response.status_code == 403


def test_user_session_expires_and_is_bound_to_its_device() -> None:
    backend = _Backend()
    client = TestClient(create_app(backend=backend))
    device_headers = _activate(client)
    user_token = _create_user_session(backend, client, device_headers, "ADMIN")
    user_headers = {**device_headers, "X-CSCOM-User-Token": user_token}
    session = backend.user_sessions.documents[0]

    session["deviceId"] = "another-device"
    wrong_device = client.post(
        "/v1/sync/employees/employee-1",
        headers=user_headers,
        json={"payload": {}, "hlc": "1"},
    )
    assert wrong_device.status_code == 403

    session["deviceId"] = "server-device-id"
    session["expiresAt"] = datetime.now(UTC) - timedelta(seconds=1)
    expired = client.post(
        "/v1/sync/employees/employee-1",
        headers=user_headers,
        json={"payload": {}, "hlc": "1"},
    )
    assert expired.status_code == 401

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from cscom.api.app import _public_data, create_app
from cscom.core.security.activation import secret_digest
from cscom.core.security.passwords import hash_password
from cscom.sync.backend import PushResult, RemoteDocument


class _Devices:
    def __init__(self) -> None:
        self.documents: list[dict] = []

    @property
    def document(self) -> dict | None:
        return self.documents[0] if self.documents else None

    @document.setter
    def document(self, value: dict | None) -> None:
        self.documents = [] if value is None else [value]

    def find_one(self, query: dict, _projection: dict | None = None) -> dict | None:
        return next((row for row in self.documents if _matches(row, query)), None)

    def find(self, query: dict, _projection: dict | None = None):
        return _Cursor(row for row in self.documents if _matches(row, query))

    def insert_one(self, document: dict) -> None:
        self.documents.append(document)

    def update_one(self, query: dict, update: dict):
        document = self.find_one(query)
        if document is None:
            return _UpdateResult(0, 0)
        _apply_update(document, update)
        return _UpdateResult(1, 1)


class _Collection:
    def __init__(self) -> None:
        self.documents: list[dict] = []

    def find_one(self, query: dict, _projection: dict | None = None) -> dict | None:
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
        return next((row for row in self.documents if _matches(row, query)), None)

    def count_documents(self, query: dict) -> int:
        return sum(_matches(row, query) for row in self.documents)

    def insert_one(self, document: dict) -> None:
        self.documents.append(document)

    def update_one(self, query: dict, update: dict, *, upsert: bool = False):
        document = self.find_one(query)
        if document is None and upsert:
            document = {"_id": query["_id"], **update.get("$setOnInsert", {})}
            self.documents.append(document)
        if document is not None:
            _apply_update(document, update)
            return _UpdateResult(1, 1)
        return _UpdateResult(0, 0)

    def update_many(self, query: dict, update: dict):
        documents = [row for row in self.documents if _matches(row, query)]
        for document in documents:
            _apply_update(document, update)
        return _UpdateResult(len(documents), len(documents))


class _Cursor(list):
    def sort(self, key: str, direction: int):
        super().sort(
            key=lambda row: (row.get(key) is not None, row.get(key) or ""),
            reverse=direction < 0,
        )
        return self


class _UpdateResult:
    def __init__(self, matched_count: int, modified_count: int) -> None:
        self.matched_count = matched_count
        self.modified_count = modified_count


def _matches(document: dict, query: dict) -> bool:
    for key, value in query.items():
        actual = document.get(key)
        if isinstance(value, dict):
            if "$ne" in value and actual == value["$ne"]:
                return False
            if "$gt" in value and not (actual is not None and actual > value["$gt"]):
                return False
        elif actual != value:
            return False
    return True


def _apply_update(document: dict, update: dict) -> None:
    document.update(update.get("$set", {}))
    for key in update.get("$unset", {}):
        document.pop(key, None)
    for key, value in update.get("$push", {}).items():
        document.setdefault(key, []).append(value)
    for key, amount in update.get("$inc", {}).items():
        document[key] = int(document.get(key, 0)) + amount
    for key, value in update.get("$addToSet", {}).items():
        values = document.setdefault(key, [])
        for item in value.get("$each", [value]) if isinstance(value, dict) else [value]:
            if item not in values:
                values.append(item)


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
            "org_keyring": _Collection(),
        }

    def claim_activation(self, code: str, device: dict) -> dict | None:
        document = self.devices.find_one(
            {"activationCodeHash": secret_digest(code.strip().upper())}
        )
        if document is None and code == "ACTIVATION-CODE":
            document = {
                "_id": "server-device-id",
                "name": "Poste RH",
                "deviceType": "ADMIN",
                "status": "PENDING",
            }
            self.devices.insert_one(document)
        if document is None:
            return None
        from datetime import UTC, datetime

        now = datetime.now(UTC)
        document.update(
            status="APPROVED",
            tokenHash=device["tokenHash"],
            activatedAt=now,
            lastSeenAt=now,
            hostname=device.get("hostname"),
            appVersion=device.get("appVersion"),
        )
        document.setdefault("adminHistory", []).append(
            {
                "action": "ACTIVATED",
                "occurred_at": now.isoformat(),
                "actor_uuid": None,
                "actor_username": None,
                "actor_role": None,
            }
        )
        return document

    def insert_many(self, _table: str, documents: list[dict]) -> int:
        return len(documents)

    def push(self, _table: str, _uuid: str, _payload: dict, _hlc: str) -> PushResult:
        return PushResult(applied=True)

    def fetch_document(self, table: str, uuid: str) -> RemoteDocument | None:
        collection = self._db.get(table)
        document = collection.find_one({"_id": uuid}) if collection else None
        if document is None:
            return None
        return RemoteDocument(
            table=table,
            uuid=uuid,
            data=document,
            hlc=document.get("hlc", ""),
            server_updated_at=document.get("serverUpdatedAt", ""),
            deleted=document.get("deletedAt") is not None,
        )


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


def test_admin_device_management_requires_a_developer_session() -> None:
    client = TestClient(create_app(backend=_Backend()))

    response = client.get(
        "/v1/admin/devices",
        headers={"Authorization": "Bearer admin-test-token"},
    )

    assert response.status_code == 401


def test_device_sync_payload_does_not_expose_admin_history_or_secrets() -> None:
    result = _public_data(
        "devices",
        {
            "_id": "device-1",
            "status": "APPROVED",
            "activationCodeHash": "activation-digest",
            "tokenHash": "device-digest",
            "adminHistory": [{"action": "REVOKED", "actor_username": "dev"}],
        },
    )

    assert "activationCodeHash" not in result
    assert "tokenHash" not in result
    assert "adminHistory" not in result


def test_admin_device_management_rejects_an_admin_user() -> None:
    backend = _Backend()
    client = TestClient(create_app(backend=backend))
    device_headers = _activate(client)
    user_token = _create_user_session(backend, client, device_headers, "ADMIN")

    response = client.get(
        "/v1/admin/devices",
        headers={**device_headers, "X-CSCOM-User-Token": user_token},
    )

    assert response.status_code == 403


def test_developer_can_manage_ten_devices_and_revoke_their_sessions() -> None:
    backend = _Backend()
    client = TestClient(create_app(backend=backend))
    device_headers = _activate(client)
    user_token = _create_user_session(backend, client, device_headers, "DEV")
    headers = {**device_headers, "X-CSCOM-User-Token": user_token}
    created = []

    for index in range(10):
        response = client.post(
            "/v1/admin/devices",
            headers=headers,
            json={
                "name": f"Poste de test {index}",
                "device_type": "ADMIN" if index % 2 == 0 else "KIOSK",
            },
        )
        assert response.status_code == 200
        created.append(response.json())

    listed = client.get("/v1/admin/devices", headers=headers)
    assert listed.status_code == 200, listed.text
    rows = listed.json()["devices"]
    assert len(rows) == 11
    assert sum(row["device_type"] == "ADMIN" for row in rows) == 6
    assert sum(row["device_type"] == "KIOSK" for row in rows) == 5
    assert "activationCodeHash" not in str(rows)
    assert "tokenHash" not in str(rows)

    target = created[0]
    new_device = next(row for row in backend.devices.documents if row["_id"] == target["device_id"])
    assert new_device["activationCodeHash"] == secret_digest(target["code"])
    assert target["code"] not in str(new_device)

    activation = client.post(
        "/v1/devices/activate",
        json={"code": target["code"], "device_uuid": target["device_id"]},
    )
    assert activation.status_code == 200
    target_headers = {"Authorization": f"Bearer {activation.json()['token']}"}
    target_user_token = _create_user_session(
        backend, client, target_headers, "DEV"
    )
    target_headers["X-CSCOM-User-Token"] = target_user_token
    assert [event["action"] for event in new_device["adminHistory"]] == [
        "PROVISIONED",
        "ACTIVATED",
    ]
    details = client.get(
        f"/v1/admin/devices/{target['device_id']}",
        headers=headers,
    )
    assert details.status_code == 200
    assert details.json()["device"]["active_sessions"] == 1
    assert len(details.json()["device"]["history"]) == 2

    active_session = backend.user_sessions.documents[-1]
    revoke = client.post(
        f"/v1/admin/devices/{target['device_id']}/revoke",
        headers=target_headers,
    )
    assert revoke.status_code == 200
    assert revoke.json()["sessions_revoked"] == "1"
    assert active_session["revokedAt"] is not None
    assert new_device["status"] == "REVOKED"
    assert client.get("/v1/device/status", headers=target_headers).json() == {
        "status": "REVOKED"
    }
    assert client.get("/v1/admin/devices", headers=target_headers).status_code == 403

    again = client.post(
        f"/v1/admin/devices/{target['device_id']}/revoke",
        headers=headers,
    )
    assert again.status_code == 200
    assert len(new_device["adminHistory"]) == 3

    replacement = client.post(
        f"/v1/admin/devices/{target['device_id']}/reactivate",
        headers=headers,
    )
    assert replacement.status_code == 200
    assert new_device["status"] == "PENDING"
    assert new_device["activationCodeHash"] == secret_digest(replacement.json()["code"])
    assert (
        client.get("/v1/device/status", headers=target_headers).status_code == 401
    )
    assert [event["action"] for event in new_device["adminHistory"]] == [
        "PROVISIONED",
        "ACTIVATED",
        "REVOKED",
        "ACTIVATION_REISSUED",
    ]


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


def test_targeted_sync_read_requires_device_auth_and_returns_one_document() -> None:
    backend = _Backend()
    backend._db["employees"] = _Collection()
    backend._db["employees"].insert_one(
        {
            "_id": "employee-1",
            "last_name": "Diarra",
            "hlc": "0001",
            "serverUpdatedAt": "2026-01-01T00:00:00Z",
        }
    )
    client = TestClient(create_app(backend=backend))
    headers = _activate(client)

    denied = client.get("/v1/sync/employees/employee-1")
    response = client.get("/v1/sync/employees/employee-1", headers=headers)

    assert denied.status_code == 401
    assert response.status_code == 200
    assert response.json()["document"]["uuid"] == "employee-1"
    assert response.json()["document"]["data"]["last_name"] == "Diarra"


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


def test_admin_closes_an_incident_reported_by_the_kiosk_account() -> None:
    """Le créateur d'un signalement reste le sien ; le clôturer n'usurpe rien."""
    backend = _Backend()
    incidents = _Collection()
    incidents.documents.append({"_id": "incident-1", "reported_by": "user-pointage"})
    backend._db["incidents"] = incidents
    client = TestClient(create_app(backend=backend))
    device_headers = _activate(client)
    admin_headers = {
        **device_headers,
        "X-CSCOM-User-Token": _create_user_session(backend, client, device_headers, "ADMIN"),
    }

    closed = client.post(
        "/v1/sync/incidents/incident-1",
        headers=admin_headers,
        json={
            "payload": {
                "status": "RESOLVED",
                "reported_by": "user-pointage",
                "updated_by": "user-admin",
            },
            "hlc": "2",
        },
    )
    forged = client.post(
        "/v1/sync/incidents/incident-2",
        headers=admin_headers,
        json={"payload": {"status": "OPEN", "reported_by": "user-pointage"}, "hlc": "1"},
    )
    rewritten = client.post(
        "/v1/sync/incidents/incident-1",
        headers=admin_headers,
        json={
            "payload": {"status": "RESOLVED", "reported_by": "someone-else"},
            "hlc": "3",
        },
    )

    assert closed.status_code == 200
    assert forged.status_code == 403
    assert rewritten.status_code == 403


def test_stations_share_their_keys_through_the_api() -> None:
    """Le premier poste fixe les clés principales ; aucun n'en perd."""
    backend = _Backend()
    client = TestClient(create_app(backend=backend))
    headers = _activate(client)
    first = {"org_keys": ["a" * 64], "badge_keys": ["b" * 64]}
    second = {"org_keys": ["c" * 64], "badge_keys": ["d" * 64]}

    assert client.post("/v1/device/keys", json=first, headers=headers).status_code == 200
    ring = client.post("/v1/device/keys", json=second, headers=headers).json()

    assert ring["primary_org"] == "a" * 64
    assert ring["primary_badge"] == "b" * 64
    assert ring["org_keys"] == ["a" * 64, "c" * 64]
    assert ring["badge_keys"] == ["b" * 64, "d" * 64]


def test_key_exchange_requires_an_approved_station_and_real_keys() -> None:
    client = TestClient(create_app(backend=_Backend()))
    payload = {"org_keys": ["a" * 64], "badge_keys": ["b" * 64]}
    assert client.post("/v1/device/keys", json=payload).status_code == 401

    headers = _activate(client)
    bad = {"org_keys": ["pas-une-cle"], "badge_keys": ["b" * 64]}
    assert client.post("/v1/device/keys", json=bad, headers=headers).status_code == 422

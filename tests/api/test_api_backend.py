from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import requests

from cscom.sync.api_backend import ApiBackend
from cscom.sync.backend import MongoBackend, encode_pull_cursor


class _Response:
    ok = True

    def __init__(self, payload: dict[str, Any] | None = None) -> None:
        self.payload = payload or {"config": "ok"}

    def json(self) -> dict[str, Any]:
        return self.payload


class _Session:
    def __init__(self, responses: list[dict[str, Any]] | None = None) -> None:
        self.headers: dict[str, str] | None = None
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.responses = list(responses or [])

    def request(self, method: str, url: str, *, headers, **kwargs) -> _Response:
        self.headers = headers
        self.calls.append((method, url, {"headers": headers, **kwargs}))
        return _Response(self.responses.pop(0) if self.responses else None)

    def close(self) -> None:
        pass


def test_authenticated_api_requests_send_the_device_bearer_token() -> None:
    session = _Session()
    backend = ApiBackend(
        "https://api.centre.example",
        "test-device-token",
        session=cast(requests.Session, session),
    )

    assert backend.org_config() == "ok"
    assert session.headers == {"Authorization": "Bearer test-device-token"}


def test_user_authenticated_api_requests_send_the_separate_session_header() -> None:
    session = _Session()
    backend = ApiBackend(
        "https://api.centre.example",
        "test-device-token",
        user_token="test-user-session",
        session=cast(requests.Session, session),
    )

    backend._request("POST", "/v1/sync/employees/employee-1", user_authenticated=True)

    assert session.headers == {
        "Authorization": "Bearer test-device-token",
        "X-CSCOM-User-Token": "test-user-session",
    }


def test_targeted_document_read_uses_existing_device_authentication() -> None:
    session = _Session(
        [
            {
                "document": {
                    "table": "employees",
                    "uuid": "employee/1",
                    "data": {"last_name": "Diarra"},
                    "hlc": "0001",
                    "server_updated_at": "2026-01-01T00:00:00Z",
                    "deleted": False,
                }
            }
        ]
    )
    backend = ApiBackend(
        "https://api.centre.example",
        "test-device-token",
        session=cast(requests.Session, session),
    )

    document = backend.fetch_document("employees", "employee/1")

    assert document is not None
    assert document.uuid == "employee/1"
    assert document.data["last_name"] == "Diarra"
    assert session.calls[0][0:2] == (
        "GET",
        "https://api.centre.example/v1/sync/employees/employee%2F1",
    )
    assert session.calls[0][2]["headers"] == session.headers


def test_mongo_pull_uses_timestamp_and_uuid_as_stable_cursor() -> None:
    class _Cursor:
        def sort(self, fields):
            self.fields = fields
            return self

        def limit(self, _limit):
            return self

        def __iter__(self):
            return iter(())

    class _Collection:
        query = None
        cursor = _Cursor()

        def find(self, query):
            self.query = query
            return self.cursor

    collection = _Collection()
    backend = object.__new__(MongoBackend)
    backend._db = {"employees": collection}

    backend.pull(
        "employees",
        encode_pull_cursor("2026-01-01T00:00:00+00:00", "employee-1"),
        25,
    )

    assert collection.query == {
        "$or": [
            {"serverUpdatedAt": {"$gt": datetime(2026, 1, 1, tzinfo=UTC)}},
            {
                "serverUpdatedAt": datetime(2026, 1, 1, tzinfo=UTC),
                "_id": {"$gt": "employee-1"},
            },
        ]
    }
    assert collection.cursor.fields == [("serverUpdatedAt", 1), ("_id", 1)]

    backend.pull("employees", "2026-01-01T00:00:00+00:00", 25)
    assert collection.query == {
        "serverUpdatedAt": {"$gte": datetime(2026, 1, 1, tzinfo=UTC)}
    }

    backend.pull("employees", encode_pull_cursor("", "employee-1"), 25)
    assert collection.query == {
        "$or": [
            {"serverUpdatedAt": None, "_id": {"$gt": "employee-1"}},
            {"serverUpdatedAt": {"$gt": None}},
        ]
    }


def test_outbox_author_uses_the_matching_user_session() -> None:
    backend = ApiBackend(
        "https://api.centre.example",
        "test-device-token",
        user_token="active-user-session",
        user_tokens={"user-admin": "admin-user-session"},
    )

    assert backend._token_for({"updated_by": "user-admin"}) == "admin-user-session"
    assert backend._token_for({"updated_by": "user-pointage"}) == "active-user-session"


def test_device_management_requests_use_the_user_session_and_expected_routes() -> None:
    session = _Session(
        [
            {"devices": []},
            {"device": {"device_id": "device/1"}},
            {"device_id": "device/1", "code": "ONE-TIME"},
            {"status": "REVOKED", "sessions_revoked": "2"},
            {"device_id": "device/1", "code": "REISSUED"},
        ]
    )
    backend = ApiBackend(
        "https://api.centre.example",
        "device-secret",
        user_token="developer-session",
        session=cast(requests.Session, session),
    )

    assert backend.admin_list_devices() == []
    assert backend.admin_device_details("device/1") == {"device_id": "device/1"}
    assert backend.admin_provision_device("Accueil", "KIOSK")["code"] == "ONE-TIME"
    assert backend.admin_revoke_device("device/1")["status"] == "REVOKED"
    assert backend.admin_reactivate_device("device/1")["code"] == "REISSUED"

    assert [call[:2] for call in session.calls] == [
        ("GET", "https://api.centre.example/v1/admin/devices"),
        ("GET", "https://api.centre.example/v1/admin/devices/device%2F1"),
        ("POST", "https://api.centre.example/v1/admin/devices"),
        (
            "POST",
            "https://api.centre.example/v1/admin/devices/device%2F1/revoke",
        ),
        (
            "POST",
            "https://api.centre.example/v1/admin/devices/device%2F1/reactivate",
        ),
    ]
    assert session.calls[2][2]["json"] == {
        "name": "Accueil",
        "device_type": "KIOSK",
    }
    assert all(
        call[2]["headers"] == {
            "Authorization": f"Bearer {backend.token}",
            "X-CSCOM-User-Token": "developer-session",
        }
        for call in session.calls
    )

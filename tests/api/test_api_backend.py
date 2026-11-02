from __future__ import annotations

from typing import Any, cast

import requests

from cscom.sync.api_backend import ApiBackend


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

from __future__ import annotations

from typing import cast

import requests

from cscom.sync.api_backend import ApiBackend


class _Response:
    ok = True

    def json(self) -> dict[str, str]:
        return {"config": "ok"}


class _Session:
    def __init__(self) -> None:
        self.headers: dict[str, str] | None = None

    def request(self, _method: str, _url: str, *, headers, **_kwargs) -> _Response:
        self.headers = headers
        return _Response()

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

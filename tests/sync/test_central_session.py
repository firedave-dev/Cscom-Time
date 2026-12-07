"""Réouverture automatique de la session centrale par le fil de synchronisation."""

from __future__ import annotations

import pytest
import requests

from cscom.core.enums import Role
from cscom.services.context import AppContext, CurrentUser
from cscom.sync import central_session, manager
from cscom.sync.api_backend import ApiError
from cscom.sync.engine import SyncReport


class _Store:
    def __init__(self) -> None:
        self.tokens: dict[str, str | None] = {}

    def api_url(self) -> str:
        return "https://api.centre.test"

    def device_token(self) -> str:
        return "device-token"

    def set_api_user_token(self, api_url: str, user_uuid: str, token: str | None) -> None:
        self.tokens[user_uuid] = token


def _signed_in(context: AppContext) -> AppContext:
    context.sign_in(
        CurrentUser(
            uuid="user-pointage",
            username="pointage",
            full_name="Pointage",
            role=Role.POINTAGE,
            must_change_password=False,
        ),
        "session-1",
    )
    context.central_credentials = ("pointage", "Socoura2026")
    return context


def _fake_api(monkeypatch, outcome) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    class FakeBackend:
        def __init__(self, *args, **kwargs) -> None:
            self.user_token = None

        def authenticate_user(self, username: str, password: str) -> dict:
            calls.append((username, password))
            if isinstance(outcome, Exception):
                raise outcome
            self.user_token = "fresh-token"
            return {"user_uuid": outcome}

        def close(self) -> None:
            pass

    monkeypatch.setattr(central_session, "ApiBackend", FakeBackend)
    return calls


@pytest.fixture
def store(monkeypatch) -> _Store:
    fake = _Store()
    monkeypatch.setattr(central_session, "get_store", lambda: fake)
    return fake


def test_session_is_reopened_with_the_in_memory_credentials(
    context: AppContext, store: _Store, monkeypatch
) -> None:
    ctx = _signed_in(context)
    calls = _fake_api(monkeypatch, "user-pointage")

    assert central_session.reauthenticate(ctx) == "fresh-token"
    assert calls == [("pointage", "Socoura2026")]
    assert ctx.api_user_token == "fresh-token"
    assert store.tokens["user-pointage"] == "fresh-token"


def test_a_refused_password_is_forgotten_to_avoid_locking_the_account(
    context: AppContext, store: _Store, monkeypatch
) -> None:
    ctx = _signed_in(context)
    _fake_api(monkeypatch, ApiError(401, "Identifiant ou mot de passe incorrect."))

    assert central_session.reauthenticate(ctx) is None
    assert ctx.central_credentials is None


def test_no_network_keeps_the_credentials_for_later(
    context: AppContext, store: _Store, monkeypatch
) -> None:
    ctx = _signed_in(context)
    _fake_api(monkeypatch, requests.ConnectionError("hors ligne"))

    assert central_session.reauthenticate(ctx) is None
    assert ctx.central_credentials == ("pointage", "Socoura2026")


def test_credentials_are_dropped_at_sign_out(context: AppContext) -> None:
    ctx = _signed_in(context)
    ctx.sign_out()
    assert ctx.central_credentials is None


# --- Fil de synchronisation ----------------------------------------------------


class _Backend:
    def __init__(self) -> None:
        self.session_rejected = False


def _manager(context: AppContext, monkeypatch, *, token, relogin, pending=1):
    sync = manager.SyncManager(context.write, user_token=token, relogin=relogin)
    backend = _Backend()
    pushes: list[str | None] = []

    class FakeEngine:
        def __init__(self, *args) -> None:
            pass

        def push_only(self, conn) -> SyncReport:
            pushes.append(sync._user_token)
            return SyncReport()

        run_cycle = push_only

    monkeypatch.setattr(manager, "SyncEngine", FakeEngine)
    monkeypatch.setattr(sync, "_counts", lambda: (pending, 0))
    monkeypatch.setattr(sync, "_api_settings", lambda: ("https://api.centre.test", "dev"))
    monkeypatch.setattr(sync, "_connect", lambda *args: backend)
    monkeypatch.setattr(sync, "_check_device", lambda _backend: True)
    monkeypatch.setattr(sync, "_flush_discord", lambda: None)
    return sync, backend, pushes


def test_pending_writes_reopen_a_missing_session_then_push(
    context: AppContext, monkeypatch
) -> None:
    """Connexion faite hors ligne : la session s'ouvre dès que l'API répond."""
    relogins: list[int] = []

    def relogin() -> str:
        relogins.append(1)
        return "fresh-token"

    sync, _, pushes = _manager(context, monkeypatch, token=None, relogin=relogin)
    sync._tick(force_push=True)

    assert relogins == [1]
    assert pushes == ["fresh-token"]


def test_an_expired_session_is_reopened_after_a_refused_push(
    context: AppContext, monkeypatch
) -> None:
    """Kiosque allumé toute la nuit : l'API refuse la session, elle est rouverte."""
    sync, backend, pushes = _manager(
        context, monkeypatch, token="expired-token", relogin=lambda: "fresh-token"
    )

    def refused(conn) -> SyncReport:
        backend.session_rejected = True
        pushes.append(sync._user_token)
        return SyncReport(failures=1)

    monkeypatch.setattr(manager.SyncEngine, "push_only", lambda self, conn: refused(conn))
    sync._tick(force_push=True)

    assert sync._user_token == "fresh-token"
    assert backend.session_rejected is False


def test_failed_reopening_is_not_retried_more_than_once_a_minute(
    context: AppContext, monkeypatch
) -> None:
    attempts: list[int] = []

    def relogin() -> None:
        attempts.append(1)
        return None

    sync, _, pushes = _manager(context, monkeypatch, token=None, relogin=relogin)
    sync._tick(force_push=True)
    sync._tick(force_push=True)

    assert attempts == [1]
    assert pushes == []  # sans session, rien ne part : tout reste en file

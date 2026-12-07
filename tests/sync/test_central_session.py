"""Réouverture automatique de la session centrale par le fil de synchronisation."""

from __future__ import annotations

import json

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


# --- Comptes recréés au central -------------------------------------------------


def _station_with_local_accounts(context: AppContext) -> tuple[AppContext, dict[str, str]]:
    """Poste dont les comptes ont été créés avant la remise à zéro du central."""
    from sqlalchemy import select

    from cscom.core.enums import DeviceType
    from cscom.data import schema
    from cscom.data.database import transaction
    from cscom.services.auth_service import AuthService
    from cscom.services.bootstrap_service import BootstrapService

    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Poste", device_type=DeviceType.ADMIN
        )
    passwords = {a.role.value: a.temporary_password for a in result.accounts}
    with transaction() as conn:
        assert AuthService(context).sign_in(conn, "dev", passwords["DEV"]).ok
        uuids = {
            row.username: row.uuid
            for row in conn.execute(select(schema.users.c.username, schema.users.c.uuid))
        }
        # Réinitialisation faite sur ce poste, encore en file.
        AuthService(context).reset_password(conn, uuids["administration"], "Socoura2026")
        # Versions centrales reçues, refusées comme doublons de nom.
        for index, username in enumerate(("pointage", "administration", "dev")):
            conn.execute(
                schema.sync_inbox.insert(),
                {
                    "collection": "users",
                    "entity_uuid": f"central-{username}",
                    "server_updated_at": f"2026-12-03 13:3{index}:00",
                    "hlc": f"179631250723{index}:00000:seed",
                    "payload_json": json.dumps(
                        {"data": {"username": username, "role": "X"}, "deleted": False}
                    ),
                    "status": "REJECTED",
                    "attempts": 1,
                    "first_seen_at": "2026-12-03T13:30:00Z",
                    "updated_at": "2026-12-03T13:30:00Z",
                },
            )
    return context, uuids


def test_local_accounts_adopt_their_central_identity(context: AppContext) -> None:
    from sqlalchemy import select

    from cscom.data import schema
    from cscom.data.database import connection, transaction

    ctx, old = _station_with_local_accounts(context)
    with transaction() as conn:
        assert central_session.adopt_central_identity(conn, ctx, old["dev"], "central-dev")
    central_session.switch_current_user(ctx, "central-dev")

    with connection() as conn:
        uuids = {
            row.username: row.uuid
            for row in conn.execute(select(schema.users.c.username, schema.users.c.uuid))
        }
        pending = conn.execute(
            select(schema.sync_outbox).where(schema.sync_outbox.c.status == "PENDING")
        ).all()
        broken = conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()

    assert uuids == {
        "pointage": "central-pointage",
        "administration": "central-administration",
        "dev": "central-dev",
    }
    assert not broken
    assert ctx.user.uuid == "central-dev" and ctx.write.user_uuid == "central-dev"
    accounts = {row.entity_uuid for row in pending if row.entity_table == "users"}
    assert "central-administration" in accounts
    assert accounts <= set(uuids.values())
    for row in pending:
        assert old["dev"] not in row.payload_json, "écriture encore signée par l'ancien compte"
        assert old["administration"] not in row.payload_json


def test_reopening_the_session_adopts_the_central_identity(
    context: AppContext, store: _Store, monkeypatch
) -> None:
    ctx, old = _station_with_local_accounts(context)
    ctx.central_credentials = ("dev", "Socoura2026")
    _fake_api(monkeypatch, "central-dev")

    assert central_session.reauthenticate(ctx) == "fresh-token"
    assert ctx.user.uuid == "central-dev"
    assert store.tokens["central-dev"] == "fresh-token"


def test_a_central_identity_already_taken_here_is_refused(context: AppContext) -> None:
    from cscom.data.database import transaction

    ctx, old = _station_with_local_accounts(context)
    with transaction() as conn:
        assert not central_session.adopt_central_identity(
            conn, ctx, old["dev"], old["administration"]
        )

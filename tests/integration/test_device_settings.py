"""Réglages propres à un poste.

Le point qui compte : ces valeurs ne doivent **jamais** partir vers les autres
postes. Le kiosque de l'entrée et le bureau de l'administration n'ont pas la
même caméra, et l'un ne doit pas écraser le réglage de l'autre.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from cscom.core.enums import DeviceType
from cscom.data import schema
from cscom.data.database import connection, transaction
from cscom.services.auth_service import AuthService
from cscom.services.bootstrap_service import BootstrapService
from cscom.services.context import AppContext
from cscom.services.device_settings import (
    AUDIO_DISCREET,
    AUDIO_ENABLED,
    AUDIO_VOICE,
    AUDIO_VOLUME,
    CAMERA_INDEX,
    audio_preferences,
    audio_settings,
    camera_index,
    camera_label,
    face_threshold,
    set_camera_index,
    set_value,
)
from cscom.sync.backend import SYNC_ORDER


@pytest.fixture
def poste(context: AppContext) -> AppContext:
    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Kiosque", device_type=DeviceType.KIOSK
        )
    passwords = {a.role.value: a.temporary_password for a in result.accounts}
    with transaction() as conn:
        AuthService(context).sign_in(conn, "dev", passwords["DEV"])
    return context


def test_camera_defaults_to_automatic_detection(poste: AppContext) -> None:
    with connection() as conn:
        assert camera_index(conn) is None


def test_choosing_a_camera_is_remembered(poste: AppContext) -> None:
    with transaction() as conn:
        set_camera_index(conn, 1, label="Caméra 1 · 1280×720 · externe (USB)")

    with connection() as conn:
        assert camera_index(conn) == 1
        assert "externe" in camera_label(conn)


def test_going_back_to_automatic(poste: AppContext) -> None:
    with transaction() as conn:
        set_camera_index(conn, 2, label="Caméra 2")
    with transaction() as conn:
        set_camera_index(conn, None)

    with connection() as conn:
        assert camera_index(conn) is None


def test_a_corrupt_value_falls_back_to_automatic(poste: AppContext) -> None:
    """Un réglage abîmé ne doit pas empêcher la caméra de démarrer."""
    with transaction() as conn:
        set_value(conn, CAMERA_INDEX, "n'importe quoi")

    with connection() as conn:
        assert camera_index(conn) is None


def test_device_settings_never_reach_other_stations(poste: AppContext) -> None:
    """Le cœur du sujet : ce réglage est local, point.

    Deux protections se cumulent — la table n'est pas dans l'ordre de
    synchronisation, et l'entrée porte ``is_synced = 0``.
    """
    with transaction() as conn:
        set_camera_index(conn, 1, label="Webcam USB")

    assert "app_settings" not in SYNC_ORDER

    with connection() as conn:
        queued = conn.execute(select(schema.sync_outbox.c.entity_table)).scalars().all()
        row = conn.execute(
            select(schema.app_settings).where(schema.app_settings.c.key == CAMERA_INDEX)
        ).one()

    assert "app_settings" not in queued
    assert not row.is_synced


def test_threshold_is_read_back(poste: AppContext) -> None:
    from cscom.services.device_settings import FACE_THRESHOLD

    with connection() as conn:
        assert face_threshold(conn) == 0.60

    with transaction() as conn:
        set_value(conn, FACE_THRESHOLD, "0.55")

    with connection() as conn:
        assert face_threshold(conn) == 0.55


def test_audio_settings_are_local_and_clamped(poste: AppContext) -> None:
    with connection() as conn:
        assert audio_settings(conn) == (True, 80)
        assert audio_preferences(conn) == (True, 80, True, None)

    with transaction() as conn:
        set_value(conn, AUDIO_ENABLED, "false")
        set_value(conn, AUDIO_VOLUME, "120")
        set_value(conn, AUDIO_DISCREET, "false")
        set_value(conn, AUDIO_VOICE, "voice-id")

    with connection() as conn:
        assert audio_settings(conn) == (False, 100)
        assert audio_preferences(conn) == (False, 100, False, "voice-id")
        settings = conn.execute(select(schema.app_settings)).all()
    audio_keys = (AUDIO_ENABLED, AUDIO_VOLUME, AUDIO_DISCREET, AUDIO_VOICE)
    audio_rows = {row.key: row for row in settings if row.key in audio_keys}
    assert len(audio_rows) == len(audio_keys)
    assert all(not row.is_synced for row in audio_rows.values())


def test_resolve_camera_index_without_a_connection(poste: AppContext) -> None:
    """La vue caméra appelle ce raccourci au démarrage du fil de capture."""
    from cscom.services.device_settings import resolve_camera_index

    with transaction() as conn:
        set_camera_index(conn, 1, label="Webcam USB")

    assert resolve_camera_index() == 1


# --- Comptes définitifs -------------------------------------------------------

def test_accounts_have_no_temporary_password(poste: AppContext) -> None:
    """Les identifiants sont définis une fois pour toutes, à la préparation de
    la base centrale : rien à changer à la première connexion."""
    from sqlalchemy import select as sql_select

    with connection() as conn:
        rows = conn.execute(sql_select(schema.users)).all()

    assert rows
    assert not any(row.must_change_password for row in rows)


def test_signing_in_does_not_ask_for_a_change(context: AppContext) -> None:
    from cscom.core.enums import DeviceType as DT
    from cscom.services.auth_service import AuthService
    from cscom.services.bootstrap_service import BootstrapService

    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Poste", device_type=DT.ADMIN
        )
    passwords = {a.role.value: a.temporary_password for a in result.accounts}

    with transaction() as conn:
        outcome = AuthService(context).sign_in(conn, "dev", passwords["DEV"])

    assert outcome.ok
    assert not outcome.must_change_password


def test_the_dev_account_can_still_reset_a_password(context: AppContext) -> None:
    """Seul recours si un mot de passe fuite : sans lui, il n'y en aurait aucun."""
    from cscom.core.enums import DeviceType as DT
    from cscom.data.repositories.user_repo import UserRepository
    from cscom.services.auth_service import AuthService
    from cscom.services.bootstrap_service import BootstrapService

    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Poste", device_type=DT.ADMIN
        )
    passwords = {a.role.value: a.temporary_password for a in result.accounts}
    with transaction() as conn:
        AuthService(context).sign_in(conn, "dev", passwords["DEV"])
        target = UserRepository(context.write).by_username(conn, "administration")

    with transaction() as conn:
        fresh = AuthService(context).reset_password_generated(conn, target.uuid)

    assert fresh and fresh != passwords["ADMIN"]
    with transaction() as conn:
        assert AuthService(context).sign_in(conn, "administration", fresh).ok


def test_the_dev_account_cannot_reset_its_own_password(context: AppContext) -> None:
    """Le développeur gère les deux autres comptes, pas le sien."""
    from cscom.core.enums import DeviceType as DT
    from cscom.data.repositories.user_repo import UserRepository
    from cscom.services.auth_service import AuthService
    from cscom.services.bootstrap_service import BootstrapService

    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Poste", device_type=DT.ADMIN
        )
    passwords = {a.role.value: a.temporary_password for a in result.accounts}
    with transaction() as conn:
        AuthService(context).sign_in(conn, "dev", passwords["DEV"])
        own = UserRepository(context.write).by_username(conn, "dev")

    with transaction() as conn:
        ok, _ = AuthService(context).reset_password(conn, own.uuid, "Xy7!kLm2#Qw9")

    assert not ok
    with transaction() as conn:
        assert AuthService(context).sign_in(conn, "dev", passwords["DEV"]).ok


def test_a_password_reset_is_queued_for_the_central_api(context: AppContext) -> None:
    """Les autres postes se connectent via l'API : le nouveau condensat doit partir."""
    from sqlalchemy import select

    from cscom.core.enums import DeviceType as DT
    from cscom.data import schema
    from cscom.data.repositories.user_repo import UserRepository
    from cscom.services.auth_service import AuthService
    from cscom.services.bootstrap_service import BootstrapService
    from cscom.sync import pulse

    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Poste", device_type=DT.ADMIN
        )
    passwords = {a.role.value: a.temporary_password for a in result.accounts}
    with transaction() as conn:
        AuthService(context).sign_in(conn, "dev", passwords["DEV"])
        target = UserRepository(context.write).by_username(conn, "pointage")

    pulse.clear()
    with transaction() as conn:
        AuthService(context).reset_password_generated(conn, target.uuid)
        queued = conn.execute(
            select(schema.sync_outbox.c.id).where(
                schema.sync_outbox.c.entity_table == "users",
                schema.sync_outbox.c.entity_uuid == target.uuid,
                schema.sync_outbox.c.status == "PENDING",
            )
        ).first()

    assert queued is not None
    assert pulse.wait(0)

"""Clés mises en commun : visages et badges produits par un autre poste.

Cas réel : les visages avaient été enregistrés au poste de la directrice
technique, avec la clé de ce poste. Le poste du kiosque, qui en avait tiré une
autre, ne pouvait pas les lire et répondait « visage non enregistré » alors que
la liste du personnel affichait « Enregistré ».
"""

from __future__ import annotations

import secrets as pysecrets

import pytest

from cscom.config.secrets import get_store
from cscom.core.clock import utc_iso
from cscom.core.enums import DeviceType
from cscom.core.security.crypto import KEY_ID_ORG, encrypt_embedding
from cscom.data.database import connection, transaction
from cscom.data.repositories.base_repo import new_uuid
from cscom.data.repositories.employee_repo import FaceEncodingRepository
from cscom.services.attendance_service import AttendanceService
from cscom.services.auth_service import AuthService
from cscom.services.bootstrap_service import BootstrapService
from cscom.services.context import AppContext
from cscom.services.employee_service import EmployeeForm, EmployeeService
from cscom.services.punch_service import PunchService, face_status


@pytest.fixture
def admin(context: AppContext):
    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Kiosque", device_type=DeviceType.KIOSK
        )
    passwords = {a.role.value: a.temporary_password for a in result.accounts}
    with transaction() as conn:
        AuthService(context).sign_in(conn, "administration", passwords["ADMIN"])
    with transaction() as conn:
        uuid, _badge = EmployeeService(context).create(
            conn,
            EmployeeForm(last_name="Coulibaly", first_name="Awa", hire_date="2024-03-01"),
        )
    return context, uuid


def _enroll_with(context: AppContext, employee_uuid: str, key: bytes) -> None:
    sealed = encrypt_embedding([0.1] * 128, key, KEY_ID_ORG, employee_uuid)
    with transaction() as conn:
        FaceEncodingRepository(context.write).create(
            conn,
            {
                "uuid": new_uuid(),
                "employee_uuid": employee_uuid,
                "engine": "test",
                "model_version": "1",
                "dimensions": 128,
                "encoding_cipher": sealed.cipher,
                "encoding_nonce": sealed.nonce,
                "encoding_tag": sealed.tag,
                "key_id": KEY_ID_ORG,
                "quality_score": None,
                "captured_at": utc_iso(),
                "captured_by": context.write.user_uuid,
                "is_active": True,
            },
        )


def _share(other_org: bytes, other_badge: bytes) -> bool:
    """Ce que fait le fil de synchronisation quand l'API renvoie le trousseau."""
    store = get_store()
    return store.merge_keyring(
        org_keys=[other_org.hex(), store.org_key().hex()],
        badge_keys=[other_badge.hex(), store.badge_key().hex()],
        primary_org=other_org.hex(),
        primary_badge=other_badge.hex(),
    )


def test_a_face_from_another_station_is_flagged_then_read_once_keys_are_shared(
    admin,
) -> None:
    context, uuid = admin
    other_station = pysecrets.token_bytes(32)
    _enroll_with(context, uuid, other_station)

    service = PunchService(context)
    with connection() as conn:
        assert service.face_references(conn, uuid) == []
        assert service.has_enrolled_face(conn, uuid)
        assert face_status(conn, FaceEncodingRepository(context.write)) == ({uuid}, set())
        missing = AttendanceService(context).employees_without_face(conn)
    assert uuid in {row.uuid for row in missing}

    assert _share(other_station, pysecrets.token_bytes(32))

    with connection() as conn:
        assert len(service.face_references(conn, uuid)) == 1
        assert face_status(conn, FaceEncodingRepository(context.write)) == ({uuid}, {uuid})
        missing = AttendanceService(context).employees_without_face(conn)
    assert uuid not in {row.uuid for row in missing}


def test_local_faces_stay_readable_after_adopting_the_shared_key(admin) -> None:
    context, uuid = admin
    _enroll_with(context, uuid, get_store().org_key())

    _share(pysecrets.token_bytes(32), pysecrets.token_bytes(32))

    with connection() as conn:
        assert len(PunchService(context).face_references(conn, uuid)) == 1


def test_badges_signed_before_and_after_sharing_are_both_accepted(admin) -> None:
    context, uuid = admin
    with transaction() as conn:
        before = EmployeeService(context).issue_badge(conn, uuid).badge_code

    other_badge = pysecrets.token_bytes(32)
    _share(pysecrets.token_bytes(32), other_badge)
    assert get_store().badge_key() == other_badge

    # Le badge imprimé avant la mise en commun reste valable.
    with connection() as conn:
        resolution = PunchService(context).resolve_badge(conn, before)
    assert resolution.ok and resolution.employee.uuid == uuid

    # Le suivant est signé avec la clé commune, et accepté aussi.
    with transaction() as conn:
        after = EmployeeService(context).issue_badge(conn, uuid).badge_code
    with connection() as conn:
        resolution = PunchService(context).resolve_badge(conn, after)
    assert resolution.ok and resolution.employee.uuid == uuid


def test_merging_the_same_ring_twice_changes_nothing() -> None:
    org, badge = pysecrets.token_bytes(32), pysecrets.token_bytes(32)
    assert _share(org, badge)
    assert not _share(org, badge)
    store = get_store()
    assert store.org_keys()[0] == org
    assert len(store.org_keys()) == 2

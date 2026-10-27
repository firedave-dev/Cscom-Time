"""Le journal d'audit alimente la file Discord.

Deux exigences se rencontrent ici : rien ne doit se perdre hors ligne, et le
salon ne doit pas être noyé par deux cents pointages par jour.
"""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta

import pytest
from sqlalchemy import select

from cscom.core.clock import local_today
from cscom.core.enums import AuditCategory, DeviceType, Severity
from cscom.data import schema
from cscom.data.database import connection, transaction
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.logging_.discord_notifier import DiscordQueue, is_routine_punch
from cscom.services.auth_service import AuthService
from cscom.services.bootstrap_service import BootstrapService
from cscom.services.context import AppContext
from cscom.services.employee_service import EmployeeForm, EmployeeService
from cscom.services.punch_service import PunchService


@pytest.fixture
def centre(context: AppContext):
    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Kiosque", device_type=DeviceType.KIOSK
        )
    passwords = {a.role.value: a.temporary_password for a in result.accounts}
    with transaction() as conn:
        AuthService(context).sign_in(conn, "administration", passwords["ADMIN"])
    with transaction() as conn:
        uuid, badge = EmployeeService(context).create(
            conn,
            EmployeeForm(last_name="Diarra", first_name="Aminata", hire_date="2023-01-10"),
        )
    return context, uuid, badge.badge_code


def _queued(conn) -> list:
    return list(conn.execute(select(schema.discord_outbox)).all())


# --- Classement ---------------------------------------------------------------

def test_ordinary_punches_are_not_announced_one_by_one() -> None:
    """W2 — deux cents messages par jour rendraient le salon illisible."""
    assert is_routine_punch(AuditCategory.PUNCH, "punch.in", Severity.INFO)
    assert is_routine_punch(AuditCategory.PUNCH, "punch.out", Severity.INFO)


def test_an_abnormal_punch_is_announced_immediately() -> None:
    assert not is_routine_punch(AuditCategory.PUNCH, "punch.in", Severity.WARNING)
    assert not is_routine_punch(
        AuditCategory.PUNCH, "punch.rejected.face_mismatch", Severity.CRITICAL
    )


def test_other_categories_are_never_grouped() -> None:
    for category in (AuditCategory.LEAVE, AuditCategory.SECURITY, AuditCategory.AUTH):
        assert not is_routine_punch(category, "quelconque", Severity.INFO)


# --- File ---------------------------------------------------------------------

def test_a_leave_decision_is_queued(centre) -> None:
    context, _, _ = centre
    with transaction() as conn:
        AuditRepository(context.write).write(
            conn,
            AuditEntry(
                category=AuditCategory.LEAVE,
                action="leave.approve",
                message="Congé CG-2026-0001 validé pour DIARRA Aminata.",
                severity=Severity.INFO,
                entity_label="DIARRA Aminata",
            ),
            username="administration",
        )

    with connection() as conn:
        rows = [row for row in _queued(conn) if row.webhook_target == "change"]

    assert rows
    payload = json.loads(rows[-1].payload_json)
    assert "DIARRA Aminata" in payload["embeds"][0]["description"]


def test_a_security_event_goes_to_the_security_channel(centre) -> None:
    context, _, _ = centre
    with transaction() as conn:
        AuditRepository(context.write).write(
            conn,
            AuditEntry(
                category=AuditCategory.SECURITY,
                action="punch.rejected.face_mismatch",
                message="Pointage refusé — le visage ne correspond pas au badge.",
                severity=Severity.CRITICAL,
            ),
        )

    with connection() as conn:
        rows = [row for row in _queued(conn) if row.webhook_target == "security"]

    assert rows
    payload = json.loads(rows[-1].payload_json)
    # W4 : mention @here réservée aux événements critiques.
    assert payload.get("content") == "@here"


def test_a_normal_punch_leaves_the_queue_empty(centre) -> None:
    context, _, code = centre
    moment = datetime.combine(local_today() - timedelta(days=1), time(7, 52))

    with transaction() as conn:
        PunchService(context).execute(conn, code, face_score=0.9, moment=moment)

    with connection() as conn:
        punch_rows = [
            row
            for row in _queued(conn)
            if json.loads(row.payload_json)["embeds"][0]["title"].endswith("Arrivée")
        ]
    assert not punch_rows


def test_a_late_punch_is_queued(centre) -> None:
    """Un retard mérite une notification immédiate."""
    context, _, code = centre
    moment = datetime.combine(local_today() - timedelta(days=1), time(8, 40))

    with transaction() as conn:
        PunchService(context).execute(conn, code, face_score=0.9, moment=moment)

    with connection() as conn:
        rows = _queued(conn)
    assert any("retard" in row.payload_json.lower() for row in rows)


def test_queue_survives_being_offline(centre) -> None:
    """Rien n'est envoyé sans webhook, mais rien n'est perdu non plus."""
    context, _, _ = centre
    queue = DiscordQueue()

    for index in range(3):
        with transaction() as conn:
            AuditRepository(context.write).write(
                conn,
                AuditEntry(
                    category=AuditCategory.EMPLOYEE,
                    action="employee.update",
                    message=f"Fiche modifiée {index}.",
                ),
            )

    with connection() as conn:
        assert queue.count_pending(conn) >= 3


def test_a_failed_send_is_retried_later(centre) -> None:
    context, _, _ = centre
    queue = DiscordQueue()

    with transaction() as conn:
        AuditRepository(context.write).write(
            conn,
            AuditEntry(
                category=AuditCategory.EMPLOYEE,
                action="employee.create",
                message="Fiche créée.",
            ),
        )
    with connection() as conn:
        entry = _queued(conn)[-1]

    with transaction() as conn:
        queue.mark_failed(conn, entry.id, 0, "Discord injoignable")

    with connection() as conn:
        row = conn.execute(
            select(schema.discord_outbox).where(schema.discord_outbox.c.id == entry.id)
        ).one()

    assert row.status == "FAILED"
    assert row.attempts == 1
    assert row.next_retry_at is not None


def test_a_queue_failure_never_breaks_the_business_action(centre, monkeypatch) -> None:
    """Le journal doit s'écrire même si la notification est impossible."""
    context, _, _ = centre

    import cscom.logging_.discord_notifier as notifier

    def broken(*_args, **_kwargs):
        raise RuntimeError("file indisponible")

    monkeypatch.setattr(notifier.DiscordQueue, "enqueue", broken)

    with transaction() as conn:
        uuid = AuditRepository(context.write).write(
            conn,
            AuditEntry(
                category=AuditCategory.EMPLOYEE,
                action="employee.update",
                message="Fiche modifiée malgré la panne de notification.",
            ),
        )

    with connection() as conn:
        row = conn.execute(
            select(schema.audit_logs).where(schema.audit_logs.c.uuid == uuid)
        ).one()
    assert row.message.startswith("Fiche modifiée")

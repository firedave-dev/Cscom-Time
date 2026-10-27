"""Alertes et corrections de pointage."""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest
from sqlalchemy import select

from cscom.core.clock import local_today
from cscom.core.enums import DayStatus, DeviceType, PunchStatus, PunchType, Severity
from cscom.data import schema
from cscom.data.database import connection, transaction
from cscom.services.alert_service import AlertService
from cscom.services.attendance_service import AttendanceService
from cscom.services.auth_service import AuthService
from cscom.services.bootstrap_service import BootstrapService
from cscom.services.context import AppContext, PermissionDenied
from cscom.services.employee_service import EmployeeForm, EmployeeService
from cscom.services.punch_service import PunchService


@pytest.fixture
def centre(context: AppContext):
    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Poste RH", device_type=DeviceType.ADMIN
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


def _mark_day(context: AppContext, employee_uuid: str, day, status: DayStatus, late: int = 0):
    """Écrit directement un bilan de journée, pour poser une situation."""
    from cscom.data.repositories.attendance_repo import AttendanceDayRepository

    with transaction() as conn:
        AttendanceDayRepository(context.device.uuid).upsert(
            conn,
            employee_uuid,
            day.isoformat(),
            {
                "expected_minutes": 420,
                "worked_minutes": 0,
                "break_minutes": 0,
                "late_minutes": late,
                "early_leave_min": 0,
                "overtime_minutes": 0,
                "day_status": status.value,
                "has_anomaly": status is DayStatus.INCOMPLETE,
                "anomaly_summary": "Départ non pointé"
                if status is DayStatus.INCOMPLETE
                else None,
            },
        )


# --- Alertes ------------------------------------------------------------------

def test_three_late_days_raise_an_alert(centre) -> None:
    """A1 — trois retards sur trente jours glissants."""
    context, employee, _ = centre
    for offset in (2, 5, 9):
        _mark_day(context, employee, local_today() - timedelta(days=offset), DayStatus.LATE, 25)

    with transaction() as conn:
        created = AlertService(context).evaluate(conn)

    assert created >= 1
    with connection() as conn:
        alerts = AlertService(context).alerts.open_alerts(conn)
    late_alerts = [row for row in alerts if row.rule_code == "REPEATED_LATE"]
    assert late_alerts
    assert "DIARRA Aminata" in late_alerts[0].message


def test_two_late_days_do_not_raise_an_alert(centre) -> None:
    """Le seuil est à trois : deux retards restent ordinaires."""
    context, employee, _ = centre
    for offset in (2, 5):
        _mark_day(context, employee, local_today() - timedelta(days=offset), DayStatus.LATE, 20)

    with transaction() as conn:
        AlertService(context).evaluate(conn)

    with connection() as conn:
        alerts = AlertService(context).alerts.open_alerts(conn)
    assert not [row for row in alerts if row.rule_code == "REPEATED_LATE"]


def test_unjustified_absences_are_critical(centre) -> None:
    """A2 — deux absences non justifiées."""
    context, employee, _ = centre
    for offset in (3, 6):
        _mark_day(
            context, employee, local_today() - timedelta(days=offset),
            DayStatus.ABSENT_UNJUSTIFIED,
        )

    with transaction() as conn:
        AlertService(context).evaluate(conn)

    with connection() as conn:
        alerts = AlertService(context).alerts.open_alerts(conn)
    absence = [row for row in alerts if row.rule_code == "UNJUSTIFIED_ABSENCE"]
    assert absence
    assert absence[0].severity == Severity.CRITICAL.value


def test_evaluating_twice_does_not_duplicate_alerts(centre) -> None:
    """Réévaluer dix fois par jour ne doit pas noyer l'administration."""
    context, employee, _ = centre
    for offset in (2, 5, 9):
        _mark_day(context, employee, local_today() - timedelta(days=offset), DayStatus.LATE, 25)

    with transaction() as conn:
        AlertService(context).evaluate(conn)
    with transaction() as conn:
        second = AlertService(context).evaluate(conn)

    assert second == 0
    with connection() as conn:
        alerts = AlertService(context).alerts.open_alerts(conn)
    assert len([row for row in alerts if row.rule_code == "REPEATED_LATE"]) == 1


def test_closing_an_alert_requires_a_note_and_is_journalised(centre) -> None:
    context, employee, _ = centre
    for offset in (2, 5, 9):
        _mark_day(context, employee, local_today() - timedelta(days=offset), DayStatus.LATE, 25)

    service = AlertService(context)
    with transaction() as conn:
        service.evaluate(conn)
    with connection() as conn:
        alert = service.alerts.open_alerts(conn)[0]

    with pytest.raises(ValueError), transaction() as conn:
        service.close(conn, alert.uuid, "ok")

    with transaction() as conn:
        service.close(conn, alert.uuid, "Convocation remise à l'agent le 26/08.")

    with connection() as conn:
        entry = conn.execute(
            select(schema.audit_logs).where(
                schema.audit_logs.c.action == "alert.actioned"
            )
        ).one()
        remaining = service.alerts.open_alerts(conn)

    assert entry.justification == "Convocation remise à l'agent le 26/08."
    assert not [row for row in remaining if row.uuid == alert.uuid]


# --- Corrections --------------------------------------------------------------

def test_correcting_a_punch_keeps_the_original(centre) -> None:
    """Le cœur de la traçabilité : rien n'est écrasé."""
    context, employee, code = centre
    day = local_today() - timedelta(days=1)
    moment = datetime.combine(day, time(8, 30))

    with transaction() as conn:
        PunchService(context).execute(conn, code, face_score=0.9, moment=moment)
    with connection() as conn:
        original = AttendanceService(context).events_of(conn, employee, day.isoformat())[0]

    with transaction() as conn:
        AttendanceService(context).correct(
            conn,
            event_uuid=original.uuid,
            new_time=datetime.combine(day, time(7, 55)),
            justification="Erreur de manipulation, heure confirmée par le registre.",
        )

    with connection() as conn:
        events = AttendanceService(context).events_of(conn, employee, day.isoformat())

    assert len(events) == 2, "l'original doit rester en base"
    superseded = [e for e in events if e.status == PunchStatus.SUPERSEDED.value]
    replacement = [e for e in events if e.uuid != original.uuid]
    assert len(superseded) == 1
    assert replacement[0].supersedes_uuid == original.uuid
    assert replacement[0].correction_reason.startswith("Erreur de manipulation")


def test_correction_without_justification_is_refused(centre) -> None:
    context, employee, code = centre
    day = local_today() - timedelta(days=1)
    with transaction() as conn:
        PunchService(context).execute(
            conn, code, face_score=0.9, moment=datetime.combine(day, time(8, 30))
        )
    with connection() as conn:
        original = AttendanceService(context).events_of(conn, employee, day.isoformat())[0]

    with pytest.raises(ValueError, match="justification"), transaction() as conn:
        AttendanceService(context).correct(
            conn,
            event_uuid=original.uuid,
            new_time=datetime.combine(day, time(7, 55)),
            justification="oups",
        )


def test_correction_recomputes_the_day(centre) -> None:
    context, employee, code = centre
    day = local_today() - timedelta(days=1)

    with transaction() as conn:
        PunchService(context).execute(
            conn, code, face_score=0.9, moment=datetime.combine(day, time(8, 40))
        )
    with connection() as conn:
        before = conn.execute(
            select(schema.attendance_days).where(
                schema.attendance_days.c.employee_uuid == employee
            )
        ).one()
        original = AttendanceService(context).events_of(conn, employee, day.isoformat())[0]
    assert before.late_minutes == 40

    with transaction() as conn:
        AttendanceService(context).correct(
            conn,
            event_uuid=original.uuid,
            new_time=datetime.combine(day, time(7, 55)),
            justification="Heure réelle constatée par le chef de service.",
        )

    with connection() as conn:
        after = conn.execute(
            select(schema.attendance_days).where(
                schema.attendance_days.c.employee_uuid == employee
            )
        ).one()
    assert after.late_minutes == 0


def test_adding_a_missing_punch(centre) -> None:
    """H12 — l'application n'invente rien, mais l'admin peut régulariser."""
    context, employee, code = centre
    day = local_today() - timedelta(days=1)

    with transaction() as conn:
        PunchService(context).execute(
            conn, code, face_score=0.9, moment=datetime.combine(day, time(7, 55))
        )

    with transaction() as conn:
        AttendanceService(context).add_missing(
            conn,
            employee_uuid=employee,
            work_date=day.isoformat(),
            event_type=PunchType.OUT,
            moment=datetime.combine(day, time(16, 5)),
            justification="Départ constaté, badge non présenté à la sortie.",
        )

    with connection() as conn:
        summary = conn.execute(
            select(schema.attendance_days).where(
                schema.attendance_days.c.employee_uuid == employee
            )
        ).one()

    assert summary.day_status == DayStatus.PRESENT.value
    assert summary.last_out == "16:05"


def test_cancelling_a_punch_removes_it_from_the_computation(centre) -> None:
    context, employee, code = centre
    day = local_today() - timedelta(days=1)

    with transaction() as conn:
        PunchService(context).execute(
            conn, code, face_score=0.9, moment=datetime.combine(day, time(7, 55))
        )
    with connection() as conn:
        event = AttendanceService(context).events_of(conn, employee, day.isoformat())[0]

    with transaction() as conn:
        AttendanceService(context).cancel(
            conn, event.uuid, "Pointage d'un autre agent par erreur."
        )

    with connection() as conn:
        summary = conn.execute(
            select(schema.attendance_days).where(
                schema.attendance_days.c.employee_uuid == employee
            )
        ).one()
    assert summary.first_in is None
    assert summary.day_status == DayStatus.ABSENT_UNJUSTIFIED.value


def test_pointage_account_cannot_correct(centre) -> None:
    context, employee, code = centre
    day = local_today() - timedelta(days=1)
    with transaction() as conn:
        PunchService(context).execute(
            conn, code, face_score=0.9, moment=datetime.combine(day, time(8, 30))
        )
    with connection() as conn:
        event = AttendanceService(context).events_of(conn, employee, day.isoformat())[0]

    from cscom.core.enums import Role
    from cscom.services.context import CurrentUser

    context.sign_in(
        CurrentUser(
            uuid="u-pointage",
            username="pointage",
            full_name="Chargé de pointage",
            role=Role.POINTAGE,
            must_change_password=False,
        ),
        "session",
    )
    with pytest.raises(PermissionDenied), transaction() as conn:
        AttendanceService(context).correct(
            conn,
            event_uuid=event.uuid,
            new_time=datetime.combine(day, time(7, 55)),
            justification="Tentative sans autorisation suffisante.",
        )


def test_day_view_lists_everyone_expected(centre) -> None:
    """On vient ici pour trouver qui manque : les absents doivent apparaître."""
    context, employee, _ = centre
    rows = None
    with connection() as conn:
        rows = AttendanceService(context).day_view(conn, local_today())

    assert len(rows) == 1
    assert rows[0].employee_name == "DIARRA Aminata"


def test_employees_without_face_are_listed(centre) -> None:
    context, employee, _ = centre
    with connection() as conn:
        missing = AttendanceService(context).employees_without_face(conn)
    assert len(missing) == 1
    assert missing[0].uuid == employee

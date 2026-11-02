"""Parcours de pointage complet, sans caméra.

Le service reçoit le texte du badge et un score facial : la caméra est le
problème de l'interface, pas du service. C'est ce découpage qui rend ces
scénarios vérifiables automatiquement.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, update

from cscom.config import paths
from cscom.core.enums import (
    AnomalyCode,
    BadgeRevokeReason,
    DayStatus,
    DeviceType,
    PunchType,
)
from cscom.data import schema
from cscom.data.database import connection, get_engine, transaction
from cscom.data.migrator import upgrade_to_head
from cscom.data.repositories.attendance_repo import work_date_for
from cscom.services.auth_service import AuthService
from cscom.services.bootstrap_service import BootstrapService
from cscom.services.context import AppContext
from cscom.services.employee_service import EmployeeForm, EmployeeService
from cscom.services.punch_service import PunchService

# Un lundi ordinaire, horaire administratif 08h00-16h00.
MONDAY = "2026-08-24"


def at(hour: int, minute: int = 0) -> datetime:
    return datetime.combine(datetime.fromisoformat(MONDAY).date(), time(hour, minute))


@pytest.fixture
def kiosk(context: AppContext):
    """Poste installé, session administrative ouverte, un employé badgé."""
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
            EmployeeForm(
                last_name="Diarra", first_name="Aminata", hire_date="2024-03-01"
            ),
        )
    return context, uuid, badge.badge_code


# --- Le badge -----------------------------------------------------------------

def test_valid_badge_identifies_the_employee(kiosk) -> None:
    context, uuid, code = kiosk
    with connection() as conn:
        resolution = PunchService(context).resolve_badge(conn, code)

    assert resolution.ok
    assert resolution.employee.uuid == uuid
    assert resolution.display_name == "DIARRA Aminata"


def test_unknown_qr_code_is_refused_with_a_plain_message(kiosk) -> None:
    context, _, _ = kiosk
    with connection() as conn:
        resolution = PunchService(context).resolve_badge(conn, "https://exemple.org")

    assert not resolution.ok
    assert resolution.anomaly is AnomalyCode.UNKNOWN_BADGE
    assert "administration" in resolution.detail.lower() or "centre" in resolution.detail.lower()


def test_revoked_badge_is_refused(kiosk) -> None:
    """Le geste qui rend un badge perdu inoffensif."""
    context, uuid, code = kiosk
    with transaction() as conn:
        EmployeeService(context).revoke_badge(
            conn, uuid, reason=BadgeRevokeReason.LOST, note="Perdu au marché"
        )

    with connection() as conn:
        resolution = PunchService(context).resolve_badge(conn, code)

    assert not resolution.ok
    assert resolution.anomaly is AnomalyCode.BADGE_REVOKED


def test_departed_employee_cannot_punch(kiosk) -> None:
    context, uuid, code = kiosk
    with transaction() as conn:
        EmployeeService(context).deactivate(
            conn, uuid, departure_date="2026-08-20", reason="Fin de contrat"
        )

    with connection() as conn:
        resolution = PunchService(context).resolve_badge(conn, code)

    assert not resolution.ok


# --- Le pointage --------------------------------------------------------------

def test_first_punch_of_the_day_is_an_arrival(kiosk) -> None:
    context, _, code = kiosk
    with transaction() as conn:
        outcome = PunchService(context).execute(
            conn, code, face_score=0.91, face_threshold=0.60, moment=at(7, 52)
        )

    assert outcome.recorded
    assert outcome.event_type is PunchType.IN
    assert outcome.late_minutes == 0
    assert outcome.employee_name == "DIARRA Aminata"


def test_second_punch_is_a_departure(kiosk) -> None:
    context, _, code = kiosk
    service = PunchService(context)
    with transaction() as conn:
        service.execute(conn, code, face_score=0.9, moment=at(7, 52))
    with transaction() as conn:
        outcome = service.execute(
            conn,
            code,
            face_score=0.9,
            moment=at(16, 4),
            requested_type=PunchType.OUT,
        )

    assert outcome.recorded
    assert outcome.event_type is PunchType.OUT


def test_late_arrival_is_recorded_and_announced(kiosk) -> None:
    context, _, code = kiosk
    with transaction() as conn:
        outcome = PunchService(context).execute(
            conn, code, face_score=0.9, moment=at(8, 25)
        )

    assert outcome.recorded
    assert outcome.late_minutes == 25
    assert "25 min" in outcome.detail


def test_double_scan_is_shown_but_not_recorded(kiosk) -> None:
    """H10 — le second scan ne doit créer aucune ligne."""
    context, uuid, code = kiosk
    service = PunchService(context)
    with transaction() as conn:
        service.execute(conn, code, face_score=0.9, moment=at(7, 52))
    with transaction() as conn:
        outcome = service.execute(conn, code, face_score=0.9, moment=at(7, 53))

    assert not outcome.recorded
    assert outcome.anomaly is AnomalyCode.DUPLICATE

    with connection() as conn:
        events = PunchService(context).events.events_for_day(conn, uuid, MONDAY)
    assert len(events) == 1


def test_punch_before_the_old_opening_window_is_accepted(kiosk) -> None:
    context, _, code = kiosk
    with transaction() as conn:
        outcome = PunchService(context).execute(
            conn, code, face_score=0.9, moment=at(3, 30)
        )

    assert outcome.recorded
    assert outcome.event_type is PunchType.IN


# --- Traçabilité --------------------------------------------------------------

def test_punch_is_journalised_with_the_face_score(kiosk) -> None:
    context, _, code = kiosk
    with transaction() as conn:
        PunchService(context).execute(
            conn, code, face_score=0.912, face_threshold=0.60, moment=at(7, 52)
        )

    with connection() as conn:
        entry = conn.execute(
            select(schema.audit_logs).where(schema.audit_logs.c.action == "punch.in")
        ).one()

    assert "DIARRA Aminata" in entry.message
    assert "07:52" in entry.message
    assert '"face_score": 0.912' in entry.details_json


def test_rejected_scan_leaves_a_trace(kiosk) -> None:
    """L'administration doit voir qu'un agent n'arrive pas à pointer."""
    context, _, _ = kiosk
    with transaction() as conn:
        PunchService(context).execute(conn, "PAS-UN-BADGE", moment=at(8, 0))

    with connection() as conn:
        entries = conn.execute(
            select(schema.audit_logs).where(
                schema.audit_logs.c.action.like("punch.rejected%")
            )
        ).all()
    assert len(entries) == 1
    assert entries[0].severity == "WARNING"


def test_duplicate_scan_is_not_logged_as_a_rejection(kiosk) -> None:
    """Un double scan est une maladresse banale, pas un incident à remonter."""
    context, _, code = kiosk
    service = PunchService(context)
    with transaction() as conn:
        service.execute(conn, code, face_score=0.9, moment=at(7, 52))
    with transaction() as conn:
        service.execute(conn, code, face_score=0.9, moment=at(7, 53))

    with connection() as conn:
        entries = conn.execute(
            select(schema.audit_logs).where(
                schema.audit_logs.c.action.like("punch.rejected%")
            )
        ).all()
    assert entries == []


def test_face_mismatch_is_logged_as_a_security_event(kiosk) -> None:
    context, _, code = kiosk
    service = PunchService(context)
    with connection() as conn:
        resolution = service.resolve_badge(conn, code)
    with transaction() as conn:
        service.record_rejection(
            conn,
            resolution=resolution,
            anomaly=AnomalyCode.FACE_MISMATCH,
            detail="Score 0.21 sous le seuil 0.60",
            face_score=0.21,
        )

    with connection() as conn:
        entry = conn.execute(
            select(schema.audit_logs).where(schema.audit_logs.c.category == "SECURITY")
        ).all()[-1]

    assert entry.severity == "CRITICAL"
    assert "DIARRA Aminata" in entry.message


# --- Bilan de journée ---------------------------------------------------------

def test_day_summary_is_recomputed_after_each_punch(kiosk) -> None:
    context, uuid, code = kiosk
    service = PunchService(context)
    with transaction() as conn:
        service.execute(conn, code, face_score=0.9, moment=at(7, 55))
    with transaction() as conn:
        service.execute(
            conn,
            code,
            face_score=0.9,
            moment=at(16, 5),
            requested_type=PunchType.OUT,
        )

    with connection() as conn:
        day = conn.execute(
            select(schema.attendance_days).where(
                schema.attendance_days.c.employee_uuid == uuid
            )
        ).one()

    assert day.day_status == DayStatus.PRESENT.value
    assert day.first_in == "07:55"
    assert day.last_out == "16:05"
    assert day.worked_minutes == 430  # pause d'une heure déduite
    assert day.expected_minutes == 420


def test_normal_day_scans_require_an_explicit_movement_choice(kiosk) -> None:
    context, uuid, code = kiosk
    service = PunchService(context)
    with transaction() as conn:
        service.execute(conn, code, face_score=0.9, moment=at(8, 0))
    with transaction() as conn:
        premature = service.execute(conn, code, face_score=0.9, moment=at(8, 5))
    assert not premature.recorded
    assert not premature.available_types

    with transaction() as conn:
        options = service.execute(conn, code, face_score=0.9, moment=at(12, 0))
    assert options.available_types == (
        PunchType.BREAK_OUT,
        PunchType.TEMP_OUT,
        PunchType.OUT,
    )

    with transaction() as conn:
        service.execute(
            conn,
            code,
            face_score=0.9,
            moment=at(12, 0),
            requested_type=PunchType.BREAK_OUT,
            confirmation=True,
        )
    with transaction() as conn:
        service.execute(
            conn,
            code,
            face_score=0.9,
            moment=at(13, 0),
            requested_type=PunchType.BREAK_IN,
            confirmation=True,
        )
    with transaction() as conn:
        service.execute(
            conn,
            code,
            face_score=0.9,
            moment=at(16, 0),
            requested_type=PunchType.OUT,
            confirmation=True,
        )

    with connection() as conn:
        events = service.events.events_for_day(conn, uuid, MONDAY)
        day = conn.execute(
            select(schema.attendance_days).where(
                schema.attendance_days.c.employee_uuid == uuid
            )
        ).one()
    assert [PunchType(event.event_type) for event in events] == [
        PunchType.IN,
        PunchType.BREAK_OUT,
        PunchType.BREAK_IN,
        PunchType.OUT,
    ]
    assert day.worked_minutes == 420


def test_temporary_exit_is_excluded_from_confirmed_presence(kiosk) -> None:
    context, uuid, code = kiosk
    service = PunchService(context)
    for moment, event_type in (
        (at(8, 0), PunchType.IN),
        (at(10, 0), PunchType.TEMP_OUT),
        (at(11, 0), PunchType.RETURN),
        (at(16, 0), PunchType.OUT),
    ):
        with transaction() as conn:
            service.execute(
                conn,
                code,
                face_score=0.9,
                moment=moment,
                requested_type=None if event_type is PunchType.IN else event_type,
                confirmation=True,
            )

    with connection() as conn:
        day = conn.execute(
            select(schema.attendance_days).where(
                schema.attendance_days.c.employee_uuid == uuid
            )
        ).one()
    assert day.worked_minutes == 360


def test_night_shift_departure_next_morning_uses_start_date(kiosk) -> None:
    context, uuid, code = kiosk
    with transaction() as conn:
        schedule_uuid = conn.execute(
            select(schema.work_schedules.c.uuid).where(
                schema.work_schedules.c.is_default.is_(True)
            )
        ).scalar_one()
        conn.execute(
            update(schema.work_schedule_days)
            .where(
                schema.work_schedule_days.c.schedule_uuid == schedule_uuid,
                schema.work_schedule_days.c.weekday == 1,
            )
            .values(
                start_time="20:00",
                end_time="08:00",
                crosses_midnight=True,
                break_start=None,
                break_end=None,
            )
        )

    service = PunchService(context)
    for moment, event_type in (
        (at(20, 0), PunchType.IN),
        (at(23, 0), PunchType.TEMP_OUT),
        (at(23, 30), PunchType.RETURN),
        (datetime(2026, 8, 25, 6, 0), PunchType.OUT),
    ):
        with transaction() as conn:
            service.execute(
                conn,
                code,
                face_score=0.9,
                moment=moment,
                requested_type=None if event_type is PunchType.IN else event_type,
                confirmation=True,
            )

    with connection() as conn:
        day = conn.execute(
            select(schema.attendance_days).where(
                schema.attendance_days.c.employee_uuid == uuid,
                schema.attendance_days.c.work_date == MONDAY,
            )
        ).one()
        events = service.events.events_for_day(conn, uuid, MONDAY)
    assert day.last_out == "06:00"
    assert day.worked_minutes == 570
    assert day.early_leave_min == 120
    assert [PunchType(event.event_type) for event in events] == [
        PunchType.IN,
        PunchType.TEMP_OUT,
        PunchType.RETURN,
        PunchType.OUT,
    ]


def test_late_night_departure_stays_on_start_date_until_next_shift(kiosk) -> None:
    context, uuid, code = kiosk
    with transaction() as conn:
        schedule_uuid = conn.execute(
            select(schema.work_schedules.c.uuid).where(
                schema.work_schedules.c.is_default.is_(True)
            )
        ).scalar_one()
        conn.execute(
            update(schema.work_schedule_days)
            .where(
                schema.work_schedule_days.c.schedule_uuid == schedule_uuid,
                schema.work_schedule_days.c.weekday.in_((1, 2)),
            )
            .values(
                start_time="20:00",
                end_time="08:00",
                crosses_midnight=True,
                break_start=None,
                break_end=None,
            )
        )

    service = PunchService(context)
    with transaction() as conn:
        service.execute(conn, code, face_score=0.9, moment=at(20, 0))

    next_day = datetime.fromisoformat(MONDAY) + timedelta(days=1)
    late_departure = next_day.replace(hour=9)
    with connection() as conn:
        decision, work_date, _ = service.evaluate(conn, uuid, late_departure)
    assert work_date == MONDAY
    assert decision.available_types == (
        PunchType.BREAK_OUT,
        PunchType.TEMP_OUT,
        PunchType.OUT,
    )

    next_shift = next_day.replace(hour=20)
    with connection() as conn:
        decision, work_date, _ = service.evaluate(conn, uuid, next_shift)
    assert work_date == next_day.date().isoformat()
    assert decision.event_type is PunchType.IN

    with transaction() as conn:
        outcome = service.execute(
            conn,
            code,
            face_score=0.9,
            moment=late_departure,
            requested_type=PunchType.OUT,
        )
    assert outcome.recorded
    assert outcome.event_type is PunchType.OUT

    with connection() as conn:
        decision, work_date, _ = service.evaluate(conn, uuid, next_shift)
    assert work_date == next_day.date().isoformat()
    assert decision.event_type is PunchType.IN


def test_open_night_shift_survives_a_rest_day_until_next_planned_start(kiosk) -> None:
    context, uuid, code = kiosk
    with transaction() as conn:
        schedule_uuid = conn.execute(
            select(schema.work_schedules.c.uuid).where(
                schema.work_schedules.c.is_default.is_(True)
            )
        ).scalar_one()
        conn.execute(
            update(schema.work_schedule_days)
            .where(
                schema.work_schedule_days.c.schedule_uuid == schedule_uuid,
                schema.work_schedule_days.c.weekday == 1,
            )
            .values(
                start_time="20:00",
                end_time="08:00",
                crosses_midnight=True,
                break_start=None,
                break_end=None,
            )
        )
        conn.execute(
            update(schema.work_schedule_days)
            .where(
                schema.work_schedule_days.c.schedule_uuid == schedule_uuid,
                schema.work_schedule_days.c.weekday == 2,
            )
            .values(is_working_day=False)
        )
        conn.execute(
            update(schema.work_schedule_days)
            .where(
                schema.work_schedule_days.c.schedule_uuid == schedule_uuid,
                schema.work_schedule_days.c.weekday == 3,
            )
            .values(
                start_time="20:00",
                end_time="08:00",
                crosses_midnight=True,
                break_start=None,
                break_end=None,
            )
        )

    service = PunchService(context)
    with transaction() as conn:
        service.execute(conn, code, face_score=0.9, moment=at(20, 0))

    next_day = datetime.fromisoformat(MONDAY) + timedelta(days=1)
    with connection() as conn:
        decision, work_date, _ = service.evaluate(
            conn, uuid, next_day.replace(hour=9)
        )
    assert work_date == MONDAY
    assert not decision.accepted
    assert PunchType.OUT in decision.available_types


def test_new_movement_migration_preserves_existing_events(kiosk) -> None:
    context, uuid, code = kiosk
    with transaction() as conn:
        PunchService(context).execute(conn, code, face_score=0.9, moment=at(8, 0))

    engine = get_engine()
    config = Config()
    config.set_main_option("script_location", str(paths.migrations_dir()))
    config.set_main_option("sqlalchemy.url", str(engine.url))
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.downgrade(config, "0001_socle_initial")

    with connection() as conn:
        before = PunchService(context).events.events_for_day(conn, uuid, MONDAY)
    assert len(before) == 1

    upgrade_to_head(engine)
    with transaction() as conn:
        outcome = PunchService(context).execute(
            conn,
            code,
            face_score=0.9,
            moment=at(10, 0),
            requested_type=PunchType.TEMP_OUT,
            confirmation=True,
        )
    assert outcome.recorded
    assert outcome.event_type is PunchType.TEMP_OUT

    with connection() as conn:
        after = PunchService(context).events.events_for_day(conn, uuid, MONDAY)
    assert [PunchType(event.event_type) for event in after] == [
        PunchType.IN,
        PunchType.TEMP_OUT,
    ]

    with pytest.raises(RuntimeError, match="TEMP_OUT or RETURN"), engine.begin() as conn:
        config.attributes["connection"] = conn
        command.downgrade(config, "0001_socle_initial")

    with connection() as conn:
        retained = PunchService(context).events.events_for_day(conn, uuid, MONDAY)
    assert len(retained) == 2


def test_day_in_progress_is_not_flagged_incomplete(kiosk) -> None:
    """Une arrivée sans départ le jour même est normale.

    L'heure est fixée à 09h00 plutôt que prise sur l'horloge : le pointage est
    refusé hors de la fenêtre 05h00-23h59, et un test lancé à 3 h du matin
    échouerait sans que rien ne soit cassé.
    """
    context, uuid, code = kiosk
    from cscom.core.clock import local_today

    moment = datetime.combine(local_today(), time(9, 0))
    with transaction() as conn:
        PunchService(context).execute(conn, code, face_score=0.9, moment=moment)

    with connection() as conn:
        day = conn.execute(
            select(schema.attendance_days).where(
                schema.attendance_days.c.employee_uuid == uuid
            )
        ).one()
    assert day.day_status == DayStatus.PARTIAL.value


def test_events_are_queued_for_synchronisation(kiosk) -> None:
    context, _, code = kiosk
    with transaction() as conn:
        PunchService(context).execute(conn, code, face_score=0.9, moment=at(7, 52))

    with connection() as conn:
        queued = conn.execute(select(schema.sync_outbox.c.entity_table)).scalars().all()

    assert "attendance_events" in queued
    # Le bilan est recalculable : il n'a rien à faire dans la file.
    assert "attendance_days" not in queued


def test_work_date_of_a_night_shift_is_the_starting_day() -> None:
    """G3 — une garde du 24 au 25 est rattachée au 24."""
    assert work_date_for(datetime(2026, 8, 25, 2, 0), shift_crosses_midnight=True) == "2026-08-24"
    assert work_date_for(datetime(2026, 8, 25, 2, 0)) == "2026-08-25"
    assert work_date_for(datetime(2026, 8, 24, 20, 0), shift_crosses_midnight=True) == "2026-08-24"


# --- Régression : fuseaux horaires --------------------------------------------

def test_two_consecutive_scans_through_the_real_clock(kiosk) -> None:
    """Reproduit le plantage du kiosque : deux scans sans heure injectée.

    ``execute()`` sans ``moment`` prend ``local_now()``, qui porte un fuseau,
    alors que le pointage relu en base n'en portait pas. Le premier scan
    passait — il n'y a rien à comparer — et le second levait une TypeError.
    Tous les autres tests injectent une heure naïve et ne franchissaient donc
    jamais cette frontière.
    """
    context, _, code = kiosk
    service = PunchService(context)

    with transaction() as conn:
        first = service.execute(conn, code, face_score=0.9)

    with transaction() as conn:
        second = service.execute(conn, code, face_score=0.9)

    # Selon l'heure réelle, les deux scans sont acceptés ou refusés (fenêtre
    # de pointage, doublon). Ce qui compte est qu'aucun ne lève d'exception.
    assert first.title
    assert second.title


def test_stored_punches_are_comparable_to_the_current_time(kiosk) -> None:
    """Une heure relue doit pouvoir être soustraite de l'heure courante."""
    from cscom.core.clock import local_now

    context, employee, code = kiosk
    with transaction() as conn:
        PunchService(context).execute(conn, code, face_score=0.9, moment=at(7, 52))

    with connection() as conn:
        events = PunchService(context).events.rule_events_for_day(
            conn, employee, MONDAY
        )

    assert events
    for event in events:
        assert event.local_time.tzinfo is not None, "l'heure relue doit porter un fuseau"
        # L'opération qui plantait auparavant.
        (local_now() - event.local_time).total_seconds()


def test_naive_and_aware_moments_are_both_accepted(kiosk) -> None:
    """Le service normalise ce qu'on lui donne, quel qu'en soit le fuseau."""
    from datetime import UTC

    context, _, code = kiosk
    service = PunchService(context)

    naive = datetime.combine(datetime.fromisoformat(MONDAY).date(), time(7, 52))
    aware = naive.replace(tzinfo=UTC)

    with transaction() as conn:
        assert service.execute(conn, code, face_score=0.9, moment=naive).recorded

    with transaction() as conn:
        outcome = service.execute(
            conn,
            code,
            face_score=0.9,
            moment=aware.replace(hour=16),
            requested_type=PunchType.OUT,
        )
    assert outcome.recorded

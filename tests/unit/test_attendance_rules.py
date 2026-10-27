"""Tests des règles de pointage.

Ces tests sont la traduction exécutable des décisions H1 à H13. Si l'un d'eux
change, c'est qu'une règle du centre a changé — et docs/05-decisions.md doit
être mis à jour en même temps.
"""

from __future__ import annotations

from datetime import date, datetime, time

from cscom.core.enums import AnomalyCode, DayStatus, PunchType
from cscom.core.rules.attendance_rules import (
    DaySchedule,
    PunchEvent,
    decide_punch,
    early_leave_minutes,
    format_duration,
    late_minutes,
    summarise_day,
)

# Horaire administratif du centre : 08h00-16h00, pause 12h30-13h30 (H1).
ADMIN = DaySchedule(
    is_working_day=True,
    start=time(8, 0),
    end=time(16, 0),
    break_start=time(12, 30),
    break_end=time(13, 30),
)
SATURDAY = DaySchedule(is_working_day=True, start=time(8, 0), end=time(12, 0))
SUNDAY = DaySchedule(is_working_day=False)

DAY = date(2026, 8, 24)  # un lundi


def at(hour: int, minute: int = 0) -> datetime:
    return datetime.combine(DAY, time(hour, minute))


def arrival(hour: int, minute: int = 0) -> PunchEvent:
    return PunchEvent(PunchType.IN, at(hour, minute))


def departure(hour: int, minute: int = 0) -> PunchEvent:
    return PunchEvent(PunchType.OUT, at(hour, minute))


# --- Retard (H4, H5) ----------------------------------------------------------

def test_on_time_arrival_has_no_late_minutes() -> None:
    assert late_minutes(at(7, 52), ADMIN) == 0
    assert late_minutes(at(8, 0), ADMIN) == 0


def test_arrival_within_tolerance_is_not_counted() -> None:
    """15 minutes de tolérance : 08h15 passe encore."""
    assert late_minutes(at(8, 14), ADMIN) == 0
    assert late_minutes(at(8, 15), ADMIN) == 0


def test_late_is_counted_from_the_theoretical_time_not_the_tolerance() -> None:
    """H5 — le point le plus facile à se tromper.

    Arrivée à 08h20 pour un horaire de 08h00 : 20 minutes de retard, pas 5.
    La tolérance décide *si* le retard compte, pas *à partir de quand*.
    """
    assert late_minutes(at(8, 16), ADMIN) == 16
    assert late_minutes(at(8, 20), ADMIN) == 20
    assert late_minutes(at(9, 0), ADMIN) == 60


def test_no_late_on_a_non_working_day() -> None:
    assert late_minutes(at(10, 0), SUNDAY) == 0


# --- Départ anticipé (H7) -----------------------------------------------------

def test_leaving_on_time_or_late_costs_nothing() -> None:
    assert early_leave_minutes(at(16, 0), ADMIN) == 0
    assert early_leave_minutes(at(17, 30), ADMIN) == 0


def test_early_leave_tolerance_is_ten_minutes() -> None:
    assert early_leave_minutes(at(15, 50), ADMIN) == 0
    assert early_leave_minutes(at(15, 49), ADMIN) == 11
    assert early_leave_minutes(at(15, 0), ADMIN) == 60


# --- Sens du pointage ---------------------------------------------------------

def test_first_scan_of_the_day_is_an_arrival() -> None:
    decision = decide_punch(at(7, 52), ADMIN, [])
    assert decision.accepted
    assert decision.event_type is PunchType.IN
    assert decision.late_minutes == 0
    assert decision.detail == "À l'heure."


def test_scan_after_an_arrival_is_a_departure() -> None:
    decision = decide_punch(at(16, 5), ADMIN, [arrival(7, 55)])
    assert decision.accepted
    assert decision.event_type is PunchType.OUT


def test_returning_after_leaving_records_a_new_arrival() -> None:
    """Sortir puis revenir doit rester possible."""
    events = [arrival(7, 55), departure(12, 0)]
    decision = decide_punch(at(14, 0), ADMIN, events)
    assert decision.accepted
    assert decision.event_type is PunchType.IN


def test_double_scan_within_three_minutes_is_ignored(  # H10
) -> None:
    decision = decide_punch(at(7, 57), ADMIN, [arrival(7, 55)])
    assert not decision.accepted
    assert decision.anomaly is AnomalyCode.DUPLICATE
    assert "07:55" in decision.detail


def test_scan_just_after_the_duplicate_window_is_accepted() -> None:
    decision = decide_punch(at(7, 59), ADMIN, [arrival(7, 55)])
    assert decision.accepted
    assert decision.event_type is PunchType.OUT


def test_punch_outside_opening_hours_is_refused(  # H11
) -> None:
    decision = decide_punch(at(4, 30), ADMIN, [])
    assert not decision.accepted
    assert decision.anomaly is AnomalyCode.OUT_OF_RANGE
    assert "05h00" in decision.detail


def test_late_arrival_is_accepted_and_announced() -> None:
    decision = decide_punch(at(8, 20), ADMIN, [])
    assert decision.accepted
    assert decision.late_minutes == 20
    assert decision.is_late
    assert "20 min" in decision.detail


def test_very_late_arrival_is_still_recorded() -> None:
    """Le fait est réel : on l'enregistre. C'est le statut du jour qui bascule."""
    decision = decide_punch(at(13, 0), ADMIN, [])
    assert decision.accepted
    assert decision.late_minutes == 300
    assert "administration" in decision.detail


def test_departure_shortly_after_arrival_is_flagged() -> None:
    """Presque toujours une erreur de manipulation : enregistré, mais signalé."""
    decision = decide_punch(at(8, 30), ADMIN, [arrival(8, 0)])
    assert decision.accepted
    assert decision.event_type is PunchType.OUT
    assert decision.anomaly is AnomalyCode.SHORT_DAY


def test_invalidated_events_are_ignored_when_deciding() -> None:
    """Un pointage corrigé ne doit plus peser sur le suivant."""
    cancelled = PunchEvent(PunchType.IN, at(7, 55), is_valid=False)
    decision = decide_punch(at(8, 5), ADMIN, [cancelled])
    assert decision.event_type is PunchType.IN


# --- Bilan de journée ---------------------------------------------------------

def test_normal_day_deducts_the_lunch_break() -> None:
    """07h55 → 16h05, moins une heure de pause = 7 h 10."""
    summary = summarise_day(DAY, ADMIN, [arrival(7, 55), departure(16, 5)])
    assert summary.status is DayStatus.PRESENT
    assert summary.worked_minutes == 430
    assert summary.expected_minutes == 420
    assert summary.late_minutes == 0
    assert summary.overtime_minutes == 10


def test_break_is_not_deducted_from_someone_who_left_before_it() -> None:
    """Retirer la pause à quelqu'un parti à midi lui compterait un temps de
    repos qu'il n'a pas pris."""
    summary = summarise_day(DAY, ADMIN, [arrival(8, 0), departure(12, 0)])
    assert summary.worked_minutes == 240


def test_partial_break_overlap_is_deducted_proportionally() -> None:
    """Départ à 13h00 : seule la demi-heure de pause écoulée est retirée."""
    summary = summarise_day(DAY, ADMIN, [arrival(8, 0), departure(13, 0)])
    assert summary.worked_minutes == 270  # 5 h moins 30 min


def test_late_day_is_marked_late() -> None:
    summary = summarise_day(DAY, ADMIN, [arrival(8, 30), departure(16, 0)])
    assert summary.status is DayStatus.LATE
    assert summary.late_minutes == 30


def test_arrival_beyond_four_hours_late_becomes_an_absence(  # H6
) -> None:
    summary = summarise_day(DAY, ADMIN, [arrival(12, 30), departure(16, 0)])
    assert summary.status is DayStatus.ABSENT_UNJUSTIFIED


def test_missing_departure_leaves_the_day_incomplete(  # H12
) -> None:
    """Aucune heure de départ n'est inventée."""
    summary = summarise_day(DAY, ADMIN, [arrival(7, 55)])
    assert summary.status is DayStatus.INCOMPLETE
    assert summary.last_out is None
    assert summary.worked_minutes == 0
    assert summary.anomaly == "Départ non pointé"


def test_day_in_progress_is_not_reported_as_incomplete() -> None:
    """À 10 h du matin, une arrivée sans départ est normale."""
    summary = summarise_day(DAY, ADMIN, [arrival(7, 55)], day_is_over=False)
    assert summary.status is DayStatus.PARTIAL
    assert summary.anomaly is None


def test_missing_arrival_is_also_incomplete() -> None:
    summary = summarise_day(DAY, ADMIN, [departure(16, 0)])
    assert summary.status is DayStatus.INCOMPLETE
    assert summary.anomaly == "Arrivée non pointée"


def test_no_punch_at_all_on_a_closed_working_day_is_an_absence(  # H13
) -> None:
    summary = summarise_day(DAY, ADMIN, [])
    assert summary.status is DayStatus.ABSENT_UNJUSTIFIED


def test_sunday_without_punch_is_a_rest_day() -> None:
    summary = summarise_day(DAY, SUNDAY, [])
    assert summary.status is DayStatus.REST_DAY
    assert summary.expected_minutes == 0


def test_approved_leave_takes_precedence_over_absence() -> None:
    summary = summarise_day(DAY, ADMIN, [], on_leave=True)
    assert summary.status is DayStatus.ON_LEAVE


def test_public_holiday_takes_precedence_over_leave() -> None:
    summary = summarise_day(DAY, ADMIN, [], on_leave=True, is_holiday=True)
    assert summary.status is DayStatus.HOLIDAY


def test_saturday_morning_expects_four_hours(  # H2
) -> None:
    summary = summarise_day(DAY, SATURDAY, [arrival(8, 0), departure(12, 0)])
    assert summary.expected_minutes == 240
    assert summary.worked_minutes == 240
    assert summary.status is DayStatus.PRESENT


def test_shift_worker_on_a_rest_day_is_counted_as_on_duty() -> None:
    summary = summarise_day(
        DAY, SUNDAY, [arrival(8, 0), departure(20, 0)], on_shift=True
    )
    assert summary.status is DayStatus.SHIFT


def test_admin_schedule_expects_seven_hours() -> None:
    """08h00-16h00 moins une heure de pause."""
    assert ADMIN.expected_minutes == 420


# --- Présentation -------------------------------------------------------------

def test_durations_are_written_for_humans() -> None:
    assert format_duration(0) == "0 min"
    assert format_duration(45) == "45 min"
    assert format_duration(60) == "1 h"
    assert format_duration(90) == "1 h 30"
    assert format_duration(605) == "10 h 05"

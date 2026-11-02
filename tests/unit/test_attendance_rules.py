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


def event(kind: PunchType, hour: int, minute: int = 0) -> PunchEvent:
    return PunchEvent(kind, at(hour, minute))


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
    decision = decide_punch(
        at(16, 5), ADMIN, [arrival(7, 55)], requested_type=PunchType.OUT
    )
    assert decision.accepted
    assert decision.event_type is PunchType.OUT


def test_returning_after_leaving_records_a_new_arrival() -> None:
    """Sortir puis revenir doit rester possible."""
    events = [arrival(7, 55), departure(12, 0)]
    decision = decide_punch(at(14, 0), ADMIN, events, requested_type=PunchType.IN)
    assert decision.accepted
    assert decision.event_type is PunchType.IN


def test_first_followup_scan_before_fifteen_minutes_does_not_change_state() -> None:
    decision = decide_punch(at(8, 5), ADMIN, [arrival(8, 0)])
    assert not decision.accepted
    assert decision.anomaly is None
    assert "min" in decision.detail


def test_first_followup_scan_is_available_after_fifteen_minutes() -> None:
    decision = decide_punch(at(8, 10), ADMIN, [arrival(7, 55)])
    assert not decision.accepted
    assert decision.available_types == (
        PunchType.BREAK_OUT,
        PunchType.TEMP_OUT,
        PunchType.OUT,
    )

    departure_decision = decide_punch(
        at(8, 10), ADMIN, [arrival(7, 55)], requested_type=PunchType.OUT
    )
    assert departure_decision.accepted
    assert departure_decision.event_type is PunchType.OUT


def test_urgent_exit_cannot_override_the_fifteen_minute_minimum() -> None:
    decision = decide_punch(
        at(8, 2),
        ADMIN,
        [arrival(8, 0)],
        requested_type=PunchType.OUT,
        confirmation=True,
    )
    assert not decision.accepted
    assert decision.anomaly is None
    assert decision.event_type is PunchType.OUT


def test_later_movements_keep_the_three_minute_confirmation_rule() -> None:
    events = [arrival(8, 0), event(PunchType.BREAK_OUT, 12, 0)]
    decision = decide_punch(
        at(12, 2), ADMIN, events, requested_type=PunchType.BREAK_IN
    )
    assert not decision.accepted
    assert decision.requires_confirmation
    confirmed = decide_punch(
        at(12, 2),
        ADMIN,
        events,
        requested_type=PunchType.BREAK_IN,
        confirmation=True,
    )
    assert confirmed.accepted
    assert confirmed.event_type is PunchType.BREAK_IN


def test_later_movements_between_three_and_fifteen_minutes_require_confirmation() -> None:
    events = [arrival(8, 0), event(PunchType.TEMP_OUT, 10, 0)]
    decision = decide_punch(
        at(10, 10), ADMIN, events, requested_type=PunchType.RETURN
    )
    assert not decision.accepted
    assert decision.requires_confirmation
    confirmed = decide_punch(
        at(10, 10),
        ADMIN,
        events,
        requested_type=PunchType.RETURN,
        confirmation=True,
    )
    assert confirmed.accepted


def test_urgent_exit_after_twenty_minutes_is_an_explicit_allowed_transition() -> None:
    decision = decide_punch(
        at(8, 20), ADMIN, [arrival(8, 0)], requested_type=PunchType.OUT
    )
    assert decision.accepted
    assert decision.event_type is PunchType.OUT


def test_scan_outside_the_old_window_is_still_accepted() -> None:
    decision = decide_punch(at(4, 30), ADMIN, [])
    assert decision.accepted
    assert decision.event_type is PunchType.IN


def test_arrival_at_five_thirty_is_accepted() -> None:
    decision = decide_punch(at(5, 30), ADMIN, [])
    assert decision.accepted
    assert decision.event_type is PunchType.IN


def test_arrival_at_seven_is_accepted() -> None:
    decision = decide_punch(at(7, 0), ADMIN, [])
    assert decision.accepted
    assert decision.event_type is PunchType.IN


def test_late_afternoon_arrival_is_accepted_even_when_absent_by_schedule() -> None:
    decision = decide_punch(at(13, 45), ADMIN, [])
    assert decision.accepted
    assert decision.event_type is PunchType.IN
    assert decision.late_minutes == 345


def test_unselected_followup_scan_returns_only_legal_movements() -> None:
    events = [arrival(8, 0), event(PunchType.TEMP_OUT, 10, 0)]
    decision = decide_punch(at(10, 45), ADMIN, events)
    assert not decision.accepted
    assert decision.available_types == (PunchType.RETURN,)


def test_scan_just_after_the_duplicate_window_is_accepted() -> None:
    decision = decide_punch(
        at(8, 10), ADMIN, [arrival(7, 55)], requested_type=PunchType.OUT
    )
    assert decision.accepted
    assert decision.event_type is PunchType.OUT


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
    decision = decide_punch(
        at(8, 45), ADMIN, [arrival(8, 0)], requested_type=PunchType.OUT
    )
    assert decision.accepted
    assert decision.event_type is PunchType.OUT
    assert decision.anomaly is AnomalyCode.SHORT_DAY


def test_short_day_uses_confirmed_time_not_time_away_from_the_centre() -> None:
    events = [
        arrival(8, 0),
        event(PunchType.TEMP_OUT, 8, 20),
        event(PunchType.RETURN, 8, 30),
    ]
    decision = decide_punch(
        at(9, 0), ADMIN, events, requested_type=PunchType.OUT
    )
    assert decision.accepted
    assert decision.anomaly is AnomalyCode.SHORT_DAY
    assert "50 min" in decision.detail


def test_explicit_urgent_exit_under_fifteen_minutes_is_always_refused() -> None:
    decision = decide_punch(
        at(8, 2),
        ADMIN,
        [arrival(8, 0)],
        requested_type=PunchType.OUT,
    )
    assert not decision.accepted
    assert decision.event_type is PunchType.OUT
    assert not decision.requires_confirmation
    assert decision.anomaly is None

    confirmed = decide_punch(
        at(8, 2),
        ADMIN,
        [arrival(8, 0)],
        requested_type=PunchType.OUT,
        confirmation=True,
    )
    assert not confirmed.accepted


def test_explicit_movement_before_fifteen_minutes_cannot_be_confirmed() -> None:
    decision = decide_punch(
        at(8, 10),
        ADMIN,
        [arrival(8, 0)],
        requested_type=PunchType.TEMP_OUT,
    )
    assert not decision.accepted
    assert not decision.requires_confirmation

    confirmed = decide_punch(
        at(8, 10),
        ADMIN,
        [arrival(8, 0)],
        requested_type=PunchType.TEMP_OUT,
        confirmation=True,
    )
    assert not confirmed.accepted


def test_same_movement_remains_a_duplicate_even_when_explicit() -> None:
    decision = decide_punch(
        at(8, 1),
        ADMIN,
        [arrival(8, 0)],
        requested_type=PunchType.IN,
    )
    assert not decision.accepted
    assert decision.anomaly is AnomalyCode.DUPLICATE


def test_allowed_movements_follow_the_explicit_state_machine() -> None:
    from cscom.core.rules.attendance_rules import allowed_next_types

    assert allowed_next_types([]) == (PunchType.IN,)
    assert allowed_next_types([arrival(8, 0)]) == (
        PunchType.BREAK_OUT,
        PunchType.TEMP_OUT,
        PunchType.OUT,
    )
    assert allowed_next_types(
        [arrival(8, 0), event(PunchType.BREAK_OUT, 10, 0)]
    ) == (PunchType.BREAK_IN,)
    assert allowed_next_types(
        [arrival(8, 0), departure(12, 0)]
    ) == (PunchType.IN,)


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


def test_multiple_recorded_breaks_are_not_deducted_again_as_planned_break() -> None:
    events = [
        arrival(7, 45),
        event(PunchType.BREAK_OUT, 10, 0),
        event(PunchType.BREAK_IN, 10, 30),
        event(PunchType.TEMP_OUT, 12, 0),
        event(PunchType.RETURN, 13, 0),
        departure(16, 15),
    ]
    summary = summarise_day(DAY, ADMIN, events)
    assert summary.worked_minutes == 420
    assert summary.incomplete_periods == 0


def test_temporary_exit_counts_only_present_time_when_no_planned_break_exists() -> None:
    no_break = DaySchedule(is_working_day=True, start=time(8, 0), end=time(16, 0))
    summary = summarise_day(
        DAY,
        no_break,
        [
            arrival(8, 0),
            event(PunchType.TEMP_OUT, 10, 0),
            event(PunchType.RETURN, 11, 0),
            departure(16, 0),
        ],
    )
    assert summary.worked_minutes == 420


def test_completed_period_remains_counted_when_later_period_is_incomplete() -> None:
    events = [
        arrival(7, 45),
        departure(10, 0),
        arrival(13, 0),
    ]
    summary = summarise_day(DAY, ADMIN, events)
    assert summary.worked_minutes == 135
    assert summary.incomplete_periods == 1
    assert summary.status is DayStatus.INCOMPLETE
    assert summary.anomaly == "Période de présence incomplète"


def test_reentry_after_final_departure_preserves_both_completed_periods() -> None:
    events = [
        arrival(7, 45),
        departure(10, 0),
        arrival(13, 0),
        departure(16, 0),
    ]
    summary = summarise_day(DAY, ADMIN, events)
    # 135 min avant le départ, puis 180 min moins les 30 min de pause
    # théorique qui chevauchent la seconde période.
    assert summary.worked_minutes == 285
    assert summary.incomplete_periods == 0
    assert summary.status is DayStatus.PRESENT


def test_explicit_break_events_replace_the_scheduled_break_deduction() -> None:
    events = [
        arrival(8, 0),
        event(PunchType.BREAK_OUT, 12, 0),
        event(PunchType.BREAK_IN, 12, 30),
        departure(16, 0),
    ]
    summary = summarise_day(DAY, ADMIN, events)
    assert summary.worked_minutes == 450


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

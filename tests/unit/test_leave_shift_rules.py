"""Tests des règles de congés et de gardes."""

from __future__ import annotations

from datetime import date, time

from cscom.core.rules.leave_rules import (
    Balance,
    LeavePeriod,
    LeaveTypeRules,
    accrued_days,
    carry_over_allowed,
    count_leave_days,
    expired_carry_over,
    find_overlaps,
    validate_request,
)
from cscom.core.rules.shift_rules import (
    ShiftSlot,
    ShiftTypeRules,
    coverage_gaps,
    rest_violation,
    slots_overlap,
    validate_assignment,
    week_days,
    week_label,
    week_start,
)

ANNUAL = LeaveTypeRules(
    code="ANNUAL", label="Congé annuel", working_days_only=True, min_notice_days=7
)
SICK = LeaveTypeRules(
    code="SICK",
    label="Congé maladie",
    working_days_only=False,
    deducts_balance=False,
    requires_document=True,
)
MATERNITY = LeaveTypeRules(
    code="MATERNITY",
    label="Congé maternité",
    working_days_only=False,
    deducts_balance=False,
    requires_document=True,
    allows_half_day=False,
)

# 2026 : le 1er juin est un lundi.
HOLIDAYS = {date(2026, 6, 3)}


# --- Décompte -----------------------------------------------------------------

def test_working_days_exclude_sundays() -> None:
    """Du lundi 1er au samedi 6 juin : six jours ouvrables, dimanche exclu."""
    period = LeavePeriod(date(2026, 6, 1), date(2026, 6, 6))
    assert count_leave_days(period, working_days_only=True) == 6.0


def test_a_full_week_counts_six_working_days() -> None:
    period = LeavePeriod(date(2026, 6, 1), date(2026, 6, 7))
    assert count_leave_days(period, working_days_only=True) == 6.0
    assert count_leave_days(period, working_days_only=False) == 7.0


def test_holidays_are_not_counted() -> None:
    period = LeavePeriod(date(2026, 6, 1), date(2026, 6, 6))
    assert count_leave_days(period, working_days_only=True, holidays=HOLIDAYS) == 5.0


def test_calendar_days_ignore_sundays_and_holidays() -> None:
    """Maternité et maladie se comptent en jours calendaires (C2)."""
    period = LeavePeriod(date(2026, 6, 1), date(2026, 6, 14))
    assert count_leave_days(period, working_days_only=False, holidays=HOLIDAYS) == 14.0


def test_half_days_are_deducted_at_the_edges() -> None:
    period = LeavePeriod(
        date(2026, 6, 1), date(2026, 6, 5), start_half_day=True, end_half_day=True
    )
    assert count_leave_days(period, working_days_only=True) == 4.0


def test_a_single_half_day_costs_half_a_day() -> None:
    period = LeavePeriod(date(2026, 6, 2), date(2026, 6, 2), start_half_day=True)
    assert count_leave_days(period, working_days_only=True) == 0.5


def test_half_day_on_a_sunday_does_not_reduce_a_working_day_count() -> None:
    """La borne n'est pas décomptée : elle ne peut pas retirer une demi-journée."""
    period = LeavePeriod(date(2026, 6, 7), date(2026, 6, 12), start_half_day=True)
    assert count_leave_days(period, working_days_only=True) == 5.0


def test_reversed_period_counts_nothing() -> None:
    period = LeavePeriod(date(2026, 6, 10), date(2026, 6, 1))
    assert count_leave_days(period, working_days_only=True) == 0.0


# --- Acquisition et report ----------------------------------------------------

def test_full_year_accrues_thirty_days() -> None:
    """2,5 jours par mois sur douze mois (C5)."""
    assert accrued_days(date(2020, 1, 1), 2026, as_of=date(2026, 12, 31)) == 30.0


def test_accrual_is_prorated_during_the_year() -> None:
    assert accrued_days(date(2020, 1, 1), 2026, as_of=date(2026, 6, 15)) == 15.0


def test_a_started_month_is_fully_accrued() -> None:
    """Embauché le 20 mars, le mois de mars est acquis."""
    assert accrued_days(date(2026, 3, 20), 2026, as_of=date(2026, 12, 31)) == 25.0


def test_no_accrual_before_hiring() -> None:
    assert accrued_days(date(2027, 1, 1), 2026, as_of=date(2026, 12, 31)) == 0.0


def test_carry_over_is_capped_at_ten_days() -> None:
    assert carry_over_allowed(4.5) == 4.5
    assert carry_over_allowed(18.0) == 10.0
    assert carry_over_allowed(-2.0) == 0.0


def test_carry_over_expires_after_the_thirty_first_of_march() -> None:
    balance = Balance(entitled=0, carried_over=6.0, taken=2.0, pending=0)
    assert expired_carry_over(balance, 2026, date(2026, 3, 15)) == 0.0
    assert expired_carry_over(balance, 2026, date(2026, 4, 1)) == 4.0


# --- Solde --------------------------------------------------------------------

def test_balance_arithmetic() -> None:
    balance = Balance(entitled=15.0, carried_over=5.0, taken=8.0, pending=2.0)
    assert balance.credited == 20.0
    assert balance.remaining == 10.0
    assert balance.available_now == 12.0


# --- Validation ---------------------------------------------------------------

def _annual(start: date, end: date) -> LeavePeriod:
    return LeavePeriod(start, end)


def test_valid_request_passes() -> None:
    result = validate_request(
        _annual(date(2026, 7, 6), date(2026, 7, 11)),
        ANNUAL,
        days=6.0,
        balance=Balance(entitled=30, carried_over=0, taken=0, pending=0),
        submitted_on=date(2026, 6, 20),
    )
    assert result.ok
    assert result.errors == {}


def test_insufficient_balance_is_refused() -> None:
    result = validate_request(
        _annual(date(2026, 7, 6), date(2026, 7, 18)),
        ANNUAL,
        days=12.0,
        balance=Balance(entitled=8.0, carried_over=0, taken=0, pending=0),
        submitted_on=date(2026, 6, 1),
    )
    assert not result.ok
    assert "days_count" in result.errors
    assert "insuffisant" in result.errors["days_count"].lower()


def test_short_notice_is_refused_but_can_be_overridden() -> None:
    """C7 — l'administration doit pouvoir passer outre."""
    period = _annual(date(2026, 7, 6), date(2026, 7, 8))
    balance = Balance(entitled=30, carried_over=0, taken=0, pending=0)

    refused = validate_request(
        period, ANNUAL, days=3.0, balance=balance, submitted_on=date(2026, 7, 3)
    )
    assert not refused.ok

    accepted = validate_request(
        period,
        ANNUAL,
        days=3.0,
        balance=balance,
        submitted_on=date(2026, 7, 3),
        override_notice=True,
    )
    assert accepted.ok


def test_sick_leave_requires_a_document() -> None:
    result = validate_request(
        LeavePeriod(date(2026, 7, 6), date(2026, 7, 8)),
        SICK,
        days=3.0,
        balance=None,
        submitted_on=date(2026, 7, 6),
    )
    assert not result.ok
    assert "document" in result.errors


def test_maternity_refuses_half_days() -> None:
    result = validate_request(
        LeavePeriod(date(2026, 7, 6), date(2026, 10, 12), start_half_day=True),
        MATERNITY,
        days=98.0,
        balance=None,
        submitted_on=date(2026, 6, 1),
        has_document=True,
    )
    assert not result.ok
    assert "start_half_day" in result.errors


def test_overlapping_leave_is_refused() -> None:
    existing = [LeavePeriod(date(2026, 7, 6), date(2026, 7, 10))]
    result = validate_request(
        _annual(date(2026, 7, 9), date(2026, 7, 15)),
        ANNUAL,
        days=6.0,
        balance=Balance(entitled=30, carried_over=0, taken=0, pending=0),
        existing=existing,
        submitted_on=date(2026, 6, 1),
    )
    assert not result.ok
    assert "start_date" in result.errors


def test_interns_cannot_take_paid_leave() -> None:
    """D6 — un stagiaire n'a pas de solde."""
    result = validate_request(
        _annual(date(2026, 7, 6), date(2026, 7, 8)),
        ANNUAL,
        days=3.0,
        balance=Balance(entitled=0, carried_over=0, taken=0, pending=0),
        submitted_on=date(2026, 6, 1),
        contract_accrues_leave=False,
    )
    assert not result.ok
    assert "leave_type" in result.errors


def test_low_remaining_balance_only_warns() -> None:
    result = validate_request(
        _annual(date(2026, 7, 6), date(2026, 7, 11)),
        ANNUAL,
        days=6.0,
        balance=Balance(entitled=8.0, carried_over=0, taken=0, pending=0),
        submitted_on=date(2026, 6, 1),
    )
    assert result.ok
    assert result.warnings


def test_understaffed_service_only_warns() -> None:
    """C10 — bloquer serait ingérable dans un petit centre."""
    result = validate_request(
        _annual(date(2026, 7, 6), date(2026, 7, 11)),
        ANNUAL,
        days=6.0,
        balance=Balance(entitled=30, carried_over=0, taken=0, pending=0),
        submitted_on=date(2026, 6, 1),
        service_absence_ratio=0.45,
    )
    assert result.ok
    assert "45" in result.warnings[0]


def test_overlap_detection() -> None:
    candidate = LeavePeriod(date(2026, 7, 9), date(2026, 7, 15))
    existing = [
        LeavePeriod(date(2026, 7, 1), date(2026, 7, 5)),
        LeavePeriod(date(2026, 7, 10), date(2026, 7, 12)),
    ]
    assert len(find_overlaps(candidate, existing)) == 1


# =============================================================================
# Gardes
# =============================================================================

DAY = ShiftTypeRules("J", "Jour", time(8, 0), time(20, 0))
NIGHT = ShiftTypeRules(
    "N", "Nuit", time(20, 0), time(8, 0), crosses_midnight=True,
    min_rest_after_min=12 * 60,
)
FULL = ShiftTypeRules(
    "G24", "Garde 24 h", time(8, 0), time(8, 0), crosses_midnight=True,
    min_rest_after_min=24 * 60,
)
ONCALL = ShiftTypeRules(
    "ASTR", "Astreinte", time(8, 0), time(8, 0), crosses_midnight=True,
    is_on_call=True, requires_punch=False,
)

MONDAY_DATE = date(2026, 8, 24)


def test_shift_durations() -> None:
    assert DAY.duration_minutes == 720
    assert NIGHT.duration_minutes == 720
    assert FULL.duration_minutes == 1440


def test_night_shift_ends_the_next_morning() -> None:
    begins, ends = NIGHT.window(MONDAY_DATE)
    assert begins.day == 24
    assert ends.day == 25
    assert ends.hour == 8


def test_week_runs_monday_to_sunday() -> None:
    days = week_days(date(2026, 8, 26))  # un mercredi
    assert days[0] == date(2026, 8, 24)
    assert days[-1] == date(2026, 8, 30)
    assert len(days) == 7
    assert week_start(date(2026, 8, 24)) == date(2026, 8, 24)
    assert "24/08/2026" in week_label(date(2026, 8, 26))


def test_night_shift_ends_where_the_next_day_shift_begins() -> None:
    """Elles s'enchaînent sans se chevaucher : 20h-08h puis 08h-20h.

    Pas de conflit horaire, donc — mais 24 heures d'affilée. C'est le repos
    de sécurité qui doit le signaler, pas la détection de chevauchement.
    """
    night = ShiftSlot("agent-1", MONDAY_DATE, NIGHT)
    next_day = ShiftSlot("agent-1", date(2026, 8, 25), DAY)

    assert not slots_overlap(night, next_day)
    assert rest_violation(night, next_day) == 12 * 60

    result = validate_assignment(next_day, [night], employee_name="DIARRA Aminata")
    assert result.ok, "enchaîner reste possible : un petit centre en a parfois besoin"
    assert result.warnings, "mais l'enchaînement doit être signalé"


def test_consecutive_day_shifts_do_not_conflict() -> None:
    first = ShiftSlot("agent-1", MONDAY_DATE, DAY)
    second = ShiftSlot("agent-1", date(2026, 8, 25), DAY)
    assert not slots_overlap(first, second)


def test_duplicate_assignment_is_an_error() -> None:
    existing = [ShiftSlot("agent-1", MONDAY_DATE, DAY)]
    result = validate_assignment(
        ShiftSlot("agent-1", MONDAY_DATE, DAY), existing, employee_name="DIARRA Aminata"
    )
    assert not result.ok
    assert "déjà cette garde" in result.errors[0]


def test_assignment_during_approved_leave_is_an_error() -> None:
    result = validate_assignment(
        ShiftSlot("agent-1", MONDAY_DATE, DAY),
        [],
        on_leave_days={MONDAY_DATE},
        employee_name="DIARRA Aminata",
    )
    assert not result.ok
    assert "congé" in result.errors[0]


def test_missing_safety_rest_only_warns() -> None:
    """G4 — un petit centre doit parfois pouvoir passer outre."""
    # Garde de 24 h le 24, terminée le 25 à 08h00 : reprendre le 25 ne laisse
    # aucun repos alors que 24 h sont requises.
    existing = [ShiftSlot("agent-1", MONDAY_DATE, FULL)]
    result = validate_assignment(
        ShiftSlot("agent-1", date(2026, 8, 25), DAY), existing
    )
    assert result.ok
    assert result.warnings
    assert "Repos de sécurité" in result.warnings[0]


def test_rest_is_satisfied_after_a_full_day_off() -> None:
    previous = ShiftSlot("agent-1", MONDAY_DATE, FULL)  # finit le 25 à 08h00
    following = ShiftSlot("agent-1", date(2026, 8, 26), DAY)  # débute le 26 à 08h00
    assert rest_violation(previous, following) == 0


def test_coverage_gaps_are_listed() -> None:
    days = week_days(MONDAY_DATE)
    slots = [ShiftSlot("agent-1", day, NIGHT) for day in days[:5]]
    gaps = coverage_gaps(days, slots, ("N",))
    assert len(gaps) == 2
    assert gaps[0][0] == date(2026, 8, 29)


def test_on_call_shift_needs_no_punch() -> None:
    assert not ONCALL.requires_punch
    assert ONCALL.is_on_call

"""Règles de gardes : créneaux, chevauchements, repos de sécurité, couverture.

Module **pur**, comme les autres règles.

Décisions appliquées (docs/05-decisions.md) :
  G1 Jour 08:00–20:00, Nuit 20:00–08:00, Garde 24 h, Astreinte
  G3 une garde à cheval sur minuit est rattachée au **jour de début**
  G4 repos de sécurité de 24 h après une garde de 24 h — avertissement
  G9 tableau hebdomadaire du lundi au dimanche
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

MONDAY = 1
SUNDAY = 7
WEEK_LENGTH = 7


@dataclass(frozen=True, slots=True)
class ShiftTypeRules:
    """Définition d'un type de garde."""

    code: str
    label: str
    start: time
    end: time
    crosses_midnight: bool = False
    is_on_call: bool = False
    requires_punch: bool = True
    min_rest_after_min: int = 0
    colour: str = "#F59E0B"

    @property
    def duration_minutes(self) -> int:
        start_minutes = self.start.hour * 60 + self.start.minute
        end_minutes = self.end.hour * 60 + self.end.minute
        minutes = end_minutes - start_minutes
        if self.crosses_midnight or minutes <= 0:
            minutes += 24 * 60
        return minutes

    def window(self, day: date) -> tuple[datetime, datetime]:
        """Début et fin réels d'une garde placée ce jour-là."""
        begins = datetime.combine(day, self.start)
        ends = datetime.combine(day, self.end)
        if self.crosses_midnight or ends <= begins:
            ends += timedelta(days=1)
        return begins, ends


@dataclass(frozen=True, slots=True)
class ShiftSlot:
    """Une garde attribuée à quelqu'un."""

    employee_uuid: str
    day: date
    rules: ShiftTypeRules

    @property
    def window(self) -> tuple[datetime, datetime]:
        return self.rules.window(self.day)


@dataclass(slots=True)
class ShiftValidation:
    ok: bool = True
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def add_error(self, message: str) -> None:
        self.errors.append(message)
        self.ok = False

    def warn(self, message: str) -> None:
        self.warnings.append(message)


# --- Semaine ------------------------------------------------------------------

def week_start(day: date) -> date:
    """Lundi de la semaine contenant ``day``."""
    return day - timedelta(days=day.isoweekday() - MONDAY)


def week_days(day: date) -> list[date]:
    """Les sept jours de la semaine, du lundi au dimanche (G9)."""
    start = week_start(day)
    return [start + timedelta(days=offset) for offset in range(WEEK_LENGTH)]


def week_label(day: date) -> str:
    days = week_days(day)
    return f"du {days[0]:%d/%m/%Y} au {days[-1]:%d/%m/%Y}"


def month_days(year: int, month: int) -> list[date]:
    first = date(year, month, 1)
    next_month = date(year + (month == 12), (month % 12) + 1, 1)
    return [
        first + timedelta(days=offset) for offset in range((next_month - first).days)
    ]


# --- Contrôles ----------------------------------------------------------------

def slots_overlap(first: ShiftSlot, second: ShiftSlot) -> bool:
    """Deux gardes se chevauchent-elles dans le temps réel ?

    Le test porte sur les fenêtres horaires, pas sur les dates : une garde de
    nuit du lundi finit le mardi matin et entre donc en conflit avec une garde
    de jour placée le mardi.
    """
    first_start, first_end = first.window
    second_start, second_end = second.window
    return first_start < second_end and second_start < first_end


def rest_violation(previous: ShiftSlot, following: ShiftSlot) -> int:
    """Minutes de repos manquantes entre deux gardes. 0 si le repos est respecté."""
    required = previous.rules.min_rest_after_min
    if required <= 0:
        return 0

    _, previous_end = previous.window
    following_start, _ = following.window
    if following_start <= previous_end:
        return required

    actual = int((following_start - previous_end).total_seconds() // 60)
    return max(0, required - actual)


def validate_assignment(
    candidate: ShiftSlot,
    existing: list[ShiftSlot],
    *,
    on_leave_days: set[date] | None = None,
    employee_name: str = "",
) -> ShiftValidation:
    """Contrôle une attribution de garde.

    Les conflits durs (chevauchement, employé en congé) sont des erreurs ; le
    repos de sécurité est un avertissement (G4), parce qu'un petit centre doit
    parfois pouvoir passer outre.
    """
    result = ShiftValidation()
    who = employee_name or "Cet agent"
    mine = [slot for slot in existing if slot.employee_uuid == candidate.employee_uuid]

    for slot in mine:
        if slot.day == candidate.day and slot.rules.code == candidate.rules.code:
            result.add_error(f"{who} a déjà cette garde ce jour-là.")
            continue
        if slots_overlap(candidate, slot):
            result.add_error(
                f"{who} est déjà de garde « {slot.rules.label} » "
                f"le {slot.day:%d/%m} sur le même créneau."
            )

    if on_leave_days and candidate.day in on_leave_days:
        result.add_error(f"{who} est en congé validé le {candidate.day:%d/%m/%Y}.")

    for slot in mine:
        previous_start, _ = slot.window
        candidate_start, _ = candidate.window
        if previous_start < candidate_start:
            missing = rest_violation(slot, candidate)
            if missing:
                result.warn(
                    f"Repos de sécurité insuffisant après la garde du "
                    f"{slot.day:%d/%m} : il manque {missing // 60} h."
                )

    return result


def coverage_gaps(
    days: list[date],
    slots: list[ShiftSlot],
    required_codes: tuple[str, ...],
) -> list[tuple[date, str]]:
    """Créneaux non couverts sur une période.

    C'est le contrôle qui compte vraiment pour un centre de santé : une nuit
    sans personne de garde est un problème, pas une ligne vide dans un tableau.
    """
    filled = {(slot.day, slot.rules.code) for slot in slots}
    return [
        (day, code)
        for day in days
        for code in required_codes
        if (day, code) not in filled
    ]


def workload_by_employee(slots: list[ShiftSlot]) -> dict[str, int]:
    """Nombre de gardes par agent, pour repérer les répartitions déséquilibrées."""
    counts: dict[str, int] = {}
    for slot in slots:
        counts[slot.employee_uuid] = counts.get(slot.employee_uuid, 0) + 1
    return counts


def night_hours(slots: list[ShiftSlot]) -> dict[str, int]:
    """Minutes de nuit par agent (gardes traversant minuit)."""
    counts: dict[str, int] = {}
    for slot in slots:
        if slot.rules.crosses_midnight:
            counts[slot.employee_uuid] = (
                counts.get(slot.employee_uuid, 0) + slot.rules.duration_minutes
            )
    return counts

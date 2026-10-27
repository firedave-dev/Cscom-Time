"""Règles de congés : décompte, soldes, chevauchements.

Module **pur**. Il ne sait ni lire la base ni afficher quoi que ce soit : on lui
donne des dates et un calendrier, il rend des nombres de jours.

Décisions appliquées (docs/05-decisions.md) :
  C1  six types de congés, droit du travail malien
  C2  congé annuel en jours **ouvrables**, maternité et maladie en **calendaires**
  C3  année de référence civile
  C4  report plafonné à 10 jours, à consommer avant le 31 mars
  C5  acquisition au fil des mois : 2,5 jours ouvrables par mois
  C6  demi-journées autorisées
  C7  préavis de 7 jours, contournable par l'administration
  C10 avertissement au-delà de 30 % d'un service absent

**Jours ouvrables** au sens du droit malien : tous les jours sauf le dimanche
et les jours fériés. Le samedi est ouvrable, même s'il n'est travaillé que le
matin — c'est ce qui fait 6 jours par semaine, 26 par mois, 30 par an à raison
de 2,5 par mois.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

# Acquisition mensuelle (C5).
MONTHLY_ACCRUAL_DAYS = 2.5

# Report maximal d'une année sur l'autre, et date limite d'utilisation (C4).
MAX_CARRY_OVER_DAYS = 10.0
CARRY_OVER_DEADLINE_MONTH = 3
CARRY_OVER_DEADLINE_DAY = 31

# Préavis par défaut pour un congé annuel (C7).
DEFAULT_NOTICE_DAYS = 7

# Seuil d'alerte d'effectif absent dans un même service (C10).
SERVICE_ABSENCE_WARNING_RATIO = 0.30

SUNDAY = 7


@dataclass(frozen=True, slots=True)
class LeaveTypeRules:
    """Ce que le moteur a besoin de savoir d'un type de congé."""

    code: str
    label: str
    working_days_only: bool = True
    deducts_balance: bool = True
    requires_document: bool = False
    allows_half_day: bool = True
    max_days_per_year: float | None = None
    min_notice_days: int = 0


@dataclass(frozen=True, slots=True)
class LeavePeriod:
    """Une demande de congé, réduite à ce qui sert au calcul."""

    start: date
    end: date
    start_half_day: bool = False  # commence l'après-midi
    end_half_day: bool = False  # se termine le matin


@dataclass(slots=True)
class LeaveValidation:
    ok: bool = True
    errors: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def add_error(self, field_name: str, message: str) -> None:
        self.errors[field_name] = message
        self.ok = False

    def warn(self, message: str) -> None:
        self.warnings.append(message)


@dataclass(frozen=True, slots=True)
class Balance:
    """Solde d'un employé pour un type de congé et une année."""

    entitled: float  # acquis sur l'année
    carried_over: float  # reporté de l'année précédente
    taken: float  # déjà pris
    pending: float  # demandé, pas encore validé
    adjustments: float = 0.0

    @property
    def credited(self) -> float:
        return round(self.entitled + self.carried_over + self.adjustments, 2)

    @property
    def remaining(self) -> float:
        """Ce qui reste réellement disponible, demandes en cours déduites."""
        return round(self.credited - self.taken - self.pending, 2)

    @property
    def available_now(self) -> float:
        """Ce qui reste sans compter les demandes en attente."""
        return round(self.credited - self.taken, 2)


# --- Décompte des jours -------------------------------------------------------

def is_working_day(day: date, holidays: set[date]) -> bool:
    """Jour ouvrable : ni dimanche, ni férié."""
    return day.isoweekday() != SUNDAY and day not in holidays


def count_leave_days(
    period: LeavePeriod,
    *,
    working_days_only: bool,
    holidays: set[date] | None = None,
) -> float:
    """Nombre de jours décomptés pour une demande.

    Les demi-journées ne s'appliquent qu'aux bornes, et seulement si la borne
    concernée est un jour décompté : commencer l'après-midi d'un dimanche ne
    retire pas une demi-journée à un congé en jours ouvrables.
    """
    if period.end < period.start:
        return 0.0

    holidays = holidays or set()
    total = 0.0
    cursor = period.start
    while cursor <= period.end:
        if not working_days_only or is_working_day(cursor, holidays):
            total += 1.0
        cursor += timedelta(days=1)

    if total == 0:
        return 0.0

    # Une demande d'une seule journée ne peut retirer qu'une demi-journée, pas deux.
    if period.start == period.end:
        if period.start_half_day or period.end_half_day:
            return max(0.5, total - 0.5)
        return total

    if period.start_half_day and (
        not working_days_only or is_working_day(period.start, holidays)
    ):
        total -= 0.5
    if period.end_half_day and (
        not working_days_only or is_working_day(period.end, holidays)
    ):
        total -= 0.5

    return round(max(0.0, total), 2)


def accrued_days(
    hire_date: date, year: int, *, as_of: date, monthly: float = MONTHLY_ACCRUAL_DAYS
) -> float:
    """Congés annuels acquis dans l'année, au prorata des mois travaillés (C5).

    Un mois est acquis dès qu'il est entamé : quelqu'un embauché le 20 mars
    a droit au mois de mars. C'est la lecture favorable à l'employé, et la plus
    simple à expliquer.
    """
    start_month = hire_date.month if hire_date.year == year else 1
    if hire_date.year > year:
        return 0.0

    end_month = as_of.month if as_of.year == year else 12
    if as_of.year < year:
        return 0.0

    months = max(0, end_month - start_month + 1)
    return round(months * monthly, 2)


def carry_over_allowed(
    remaining_last_year: float, *, cap: float = MAX_CARRY_OVER_DAYS
) -> float:
    """Report autorisé sur l'année suivante (C4)."""
    return round(min(max(0.0, remaining_last_year), cap), 2)


def carry_over_deadline(year: int) -> date:
    """Date limite d'utilisation du report : 31 mars de l'année en cours."""
    return date(year, CARRY_OVER_DEADLINE_MONTH, CARRY_OVER_DEADLINE_DAY)


def expired_carry_over(balance: Balance, year: int, as_of: date) -> float:
    """Jours reportés perdus faute d'avoir été pris avant le 31 mars."""
    if as_of <= carry_over_deadline(year):
        return 0.0
    unused = balance.carried_over - balance.taken
    return round(max(0.0, unused), 2)


# --- Chevauchements -----------------------------------------------------------

def periods_overlap(first: LeavePeriod, second: LeavePeriod) -> bool:
    return first.start <= second.end and second.start <= first.end


def find_overlaps(
    candidate: LeavePeriod, existing: list[LeavePeriod]
) -> list[LeavePeriod]:
    return [period for period in existing if periods_overlap(candidate, period)]


# --- Validation d'une demande -------------------------------------------------

def validate_request(
    period: LeavePeriod,
    rules: LeaveTypeRules,
    *,
    days: float,
    balance: Balance | None,
    existing: list[LeavePeriod] | None = None,
    submitted_on: date | None = None,
    has_document: bool = False,
    override_notice: bool = False,
    service_absence_ratio: float | None = None,
    contract_accrues_leave: bool = True,
) -> LeaveValidation:
    """Contrôle complet d'une demande, erreurs bloquantes et avertissements."""
    result = LeaveValidation()
    submitted_on = submitted_on or date.today()

    if period.end < period.start:
        result.add_error("end_date", "La date de fin précède la date de début.")
        return result

    if days <= 0:
        result.add_error(
            "start_date",
            "Cette période ne contient aucun jour décompté "
            "(dimanches et jours fériés exclus).",
        )
        return result

    if not rules.allows_half_day and (period.start_half_day or period.end_half_day):
        result.add_error(
            "start_half_day", f"Le {rules.label.lower()} ne se prend pas en demi-journées."
        )

    if rules.requires_document and not has_document:
        result.add_error(
            "document",
            f"Un justificatif est obligatoire pour un {rules.label.lower()}.",
        )

    if rules.max_days_per_year is not None and days > rules.max_days_per_year:
        result.add_error(
            "days_count",
            f"Le {rules.label.lower()} est limité à "
            f"{_pretty(rules.max_days_per_year)} jours par an.",
        )

    if not contract_accrues_leave and rules.deducts_balance:
        result.add_error(
            "leave_type",
            "Ce contrat n'ouvre pas de droit à congés. "
            "Utilisez un congé sans solde.",
        )

    notice_required = rules.min_notice_days or 0
    if notice_required and not override_notice:
        notice_given = (period.start - submitted_on).days
        if notice_given < notice_required:
            result.add_error(
                "start_date",
                f"Ce congé demande un préavis de {notice_required} jours "
                f"({notice_given} jour(s) seulement).",
            )

    for overlap in find_overlaps(period, existing or []):
        result.add_error(
            "start_date",
            f"Un congé est déjà enregistré du {overlap.start:%d/%m/%Y} "
            f"au {overlap.end:%d/%m/%Y}.",
        )
        break

    if rules.deducts_balance and balance is not None:
        if days > balance.remaining:
            result.add_error(
                "days_count",
                f"Solde insuffisant : {_pretty(days)} jour(s) demandés pour "
                f"{_pretty(balance.remaining)} disponible(s).",
            )
        elif balance.remaining - days <= 3:
            result.warn(
                f"Il ne restera que {_pretty(balance.remaining - days)} jour(s) "
                "de congé après cette demande."
            )

    if (
        service_absence_ratio is not None
        and service_absence_ratio > SERVICE_ABSENCE_WARNING_RATIO
    ):
        result.warn(
            f"{service_absence_ratio:.0%} du service serait absent sur cette "
            "période. Vérifiez la continuité du service."
        )

    return result


def _pretty(value: float) -> str:
    """0,5 plutôt que 0.5 ; 3 plutôt que 3.0."""
    if value == int(value):
        return str(int(value))
    return f"{value:.1f}".replace(".", ",")

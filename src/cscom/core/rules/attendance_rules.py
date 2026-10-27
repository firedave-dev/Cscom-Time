"""Règles de pointage : sens du pointage, retard, anomalies, statut de journée.

Module **pur** : aucune base de données, aucune caméra, aucun Qt. On lui donne
des horaires et des événements, il rend un verdict. C'est ce qui permet de
vérifier par des tests que « arrivée à 08h20 = 20 minutes de retard » sans avoir
à monter un poste de pointage complet.

Décisions appliquées (docs/05-decisions.md) :
  H3  deux pointages par jour, la pause n'est pas pointée
  H4  tolérance de retard : 15 minutes
  H5  retard compté depuis l'heure théorique, non comptabilisé sous la tolérance
  H6  retard supérieur à 4 h : la journée bascule en absence
  H7  tolérance de départ anticipé : 10 minutes
  H10 deux scans du même badge à moins de 3 minutes : le second est ignoré
  H11 pointage accepté de 05h00 à 23h59, hors plage = anomalie
  H12 arrivée sans départ : journée incomplète, aucune heure inventée
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from cscom.core.enums import AnomalyCode, DayStatus, PunchType

# --- Valeurs par défaut, surchargeables par horaire ---------------------------

DEFAULT_LATE_TOLERANCE_MIN = 15
DEFAULT_EARLY_LEAVE_TOLERANCE_MIN = 10
DEFAULT_ABSENCE_THRESHOLD_MIN = 240
DEFAULT_DUPLICATE_WINDOW_MIN = 3
PUNCH_WINDOW_START = time(5, 0)
PUNCH_WINDOW_END = time(23, 59)

# En deçà, un départ juste après une arrivée est enregistré mais signalé :
# c'est presque toujours une erreur de manipulation, jamais une journée réelle.
SHORT_DAY_THRESHOLD_MIN = 60


@dataclass(frozen=True, slots=True)
class DaySchedule:
    """Horaire théorique d'un employé pour une journée donnée."""

    is_working_day: bool
    start: time | None = None
    end: time | None = None
    break_start: time | None = None
    break_end: time | None = None
    late_tolerance_min: int = DEFAULT_LATE_TOLERANCE_MIN
    early_leave_tolerance_min: int = DEFAULT_EARLY_LEAVE_TOLERANCE_MIN
    absence_threshold_min: int = DEFAULT_ABSENCE_THRESHOLD_MIN
    crosses_midnight: bool = False

    @property
    def expected_minutes(self) -> int:
        """Durée de travail attendue, pause déduite."""
        if not self.is_working_day or self.start is None or self.end is None:
            return 0
        total = _minutes_between(self.start, self.end, self.crosses_midnight)
        if self.break_start is not None and self.break_end is not None:
            total -= _minutes_between(self.break_start, self.break_end, False)
        return max(0, total)


@dataclass(frozen=True, slots=True)
class PunchEvent:
    """Un pointage déjà enregistré, tel que relu depuis la base."""

    event_type: PunchType
    local_time: datetime
    is_valid: bool = True


@dataclass(frozen=True, slots=True)
class PunchDecision:
    """Ce que le poste de pointage doit faire d'un scan."""

    accepted: bool
    event_type: PunchType | None
    anomaly: AnomalyCode | None = None
    late_minutes: int = 0
    early_leave_minutes: int = 0
    message: str = ""
    detail: str = ""

    @property
    def is_late(self) -> bool:
        return self.late_minutes > 0


@dataclass(frozen=True, slots=True)
class DaySummary:
    """Bilan d'une journée, recalculé à partir des événements."""

    status: DayStatus
    first_in: datetime | None
    last_out: datetime | None
    worked_minutes: int
    late_minutes: int
    early_leave_minutes: int
    overtime_minutes: int
    expected_minutes: int
    anomaly: str | None = None


# --- Sens du pointage ---------------------------------------------------------

def decide_punch(
    now: datetime,
    schedule: DaySchedule,
    today_events: list[PunchEvent],
    *,
    duplicate_window_min: int = DEFAULT_DUPLICATE_WINDOW_MIN,
) -> PunchDecision:
    """Détermine si un scan est une arrivée, un départ, ou doit être refusé.

    L'ordre des contrôles compte : on écarte d'abord ce qui ne doit jamais être
    enregistré (hors plage, doublon), puis seulement on qualifie le pointage.
    """
    if not _within_punch_window(now.time()):
        return PunchDecision(
            accepted=False,
            event_type=None,
            anomaly=AnomalyCode.OUT_OF_RANGE,
            message="Pointage impossible à cette heure.",
            detail="Le pointage est ouvert de 05h00 à 23h59.",
        )

    valid = [event for event in today_events if event.is_valid]
    valid.sort(key=lambda event: event.local_time)

    if valid:
        last = valid[-1]
        elapsed = (now - last.local_time).total_seconds() / 60
        if elapsed < duplicate_window_min:
            return PunchDecision(
                accepted=False,
                event_type=None,
                anomaly=AnomalyCode.DUPLICATE,
                message=f"{last.event_type.label} déjà enregistrée.",
                detail=f"Enregistrée à {last.local_time:%H:%M}.",
            )

    # Pas encore de pointage, ou dernier pointage un départ : c'est une arrivée.
    # Deux pointages par jour sont la règle, mais un agent qui ressort puis
    # revient doit pouvoir le faire — la journée retient alors la première
    # arrivée et le dernier départ.
    last_type = valid[-1].event_type if valid else None
    if last_type is None or last_type is PunchType.OUT:
        return _arrival(now, schedule)
    return _departure(now, schedule, valid)


def _arrival(now: datetime, schedule: DaySchedule) -> PunchDecision:
    late = late_minutes(now, schedule)

    if late > schedule.absence_threshold_min:
        # Le pointage est enregistré : le fait est réel, il ne se discute pas.
        # C'est le statut de la journée qui basculera en absence.
        return PunchDecision(
            accepted=True,
            event_type=PunchType.IN,
            late_minutes=late,
            message="Arrivée enregistrée.",
            detail=(
                f"Retard de {format_duration(late)} — l'administration sera "
                "informée."
            ),
        )

    if late > 0:
        return PunchDecision(
            accepted=True,
            event_type=PunchType.IN,
            late_minutes=late,
            message="Arrivée enregistrée.",
            detail=f"Retard de {format_duration(late)}.",
        )

    return PunchDecision(
        accepted=True,
        event_type=PunchType.IN,
        message="Arrivée enregistrée.",
        detail="À l'heure.",
    )


def _departure(
    now: datetime, schedule: DaySchedule, valid: list[PunchEvent]
) -> PunchDecision:
    early = early_leave_minutes(now, schedule)
    first_in = next((e.local_time for e in valid if e.event_type is PunchType.IN), None)

    anomaly = None
    detail = (
        "Bonne fin de journée."
        if early == 0
        else f"Départ anticipé de {format_duration(early)}."
    )

    if first_in is not None:
        worked = (now - first_in).total_seconds() / 60
        if worked < SHORT_DAY_THRESHOLD_MIN:
            anomaly = AnomalyCode.SHORT_DAY
            detail = (
                f"Départ enregistré après seulement {format_duration(int(worked))} "
                "de présence."
            )

    return PunchDecision(
        accepted=True,
        event_type=PunchType.OUT,
        anomaly=anomaly,
        early_leave_minutes=early,
        message="Départ enregistré.",
        detail=detail,
    )


# --- Calculs de retard --------------------------------------------------------

def late_minutes(arrival: datetime, schedule: DaySchedule) -> int:
    """Retard en minutes, compté depuis l'heure théorique (H5).

    La tolérance ne décale pas l'heure de référence : elle décide seulement si
    le retard est comptabilisé. Une arrivée à 08h20 pour un horaire de 08h00
    donne 20 minutes, pas 5.
    """
    if not schedule.is_working_day or schedule.start is None:
        return 0

    expected = datetime.combine(arrival.date(), schedule.start, tzinfo=arrival.tzinfo)
    delta = int((arrival - expected).total_seconds() // 60)
    if delta <= schedule.late_tolerance_min:
        return 0
    return delta


def early_leave_minutes(departure: datetime, schedule: DaySchedule) -> int:
    """Minutes manquantes en fin de journée, tolérance appliquée de la même façon."""
    if not schedule.is_working_day or schedule.end is None:
        return 0

    expected = datetime.combine(departure.date(), schedule.end, tzinfo=departure.tzinfo)
    if schedule.crosses_midnight:
        expected += timedelta(days=1)

    delta = int((expected - departure).total_seconds() // 60)
    if delta <= schedule.early_leave_tolerance_min:
        return 0
    return delta


# --- Bilan de journée ---------------------------------------------------------

def summarise_day(
    day: date,
    schedule: DaySchedule,
    events: list[PunchEvent],
    *,
    on_leave: bool = False,
    is_holiday: bool = False,
    on_shift: bool = False,
    day_is_over: bool = True,
) -> DaySummary:
    """Recalcule le bilan d'une journée à partir de ses pointages.

    ``day_is_over`` distingue une journée en cours d'une journée close : tant
    que la journée n'est pas finie, une arrivée sans départ est normale et ne
    doit pas être signalée comme incomplète.
    """
    valid = sorted(
        (event for event in events if event.is_valid), key=lambda e: e.local_time
    )
    expected = schedule.expected_minutes

    first_in = next((e.local_time for e in valid if e.event_type is PunchType.IN), None)
    last_out = next(
        (e.local_time for e in reversed(valid) if e.event_type is PunchType.OUT), None
    )

    if is_holiday:
        return _empty_summary(DayStatus.HOLIDAY, expected, first_in, last_out)
    if on_leave:
        return _empty_summary(DayStatus.ON_LEAVE, expected, first_in, last_out)
    if not schedule.is_working_day and not on_shift:
        return _empty_summary(DayStatus.REST_DAY, 0, first_in, last_out)

    if not valid:
        # H13 : aucun pointage sur une journée travaillée close = absence à
        # justifier. Tant que la journée court, on ne préjuge de rien.
        status = DayStatus.ABSENT_UNJUSTIFIED if day_is_over else DayStatus.PARTIAL
        return _empty_summary(status, expected, None, None)

    late = late_minutes(first_in, schedule) if first_in else 0

    if first_in is not None and last_out is None:
        # H12 : on n'invente aucune heure de départ.
        status = DayStatus.INCOMPLETE if day_is_over else DayStatus.PARTIAL
        return DaySummary(
            status=status,
            first_in=first_in,
            last_out=None,
            worked_minutes=0,
            late_minutes=late,
            early_leave_minutes=0,
            overtime_minutes=0,
            expected_minutes=expected,
            anomaly="Départ non pointé" if day_is_over else None,
        )

    if first_in is None and last_out is not None:
        status = DayStatus.INCOMPLETE if day_is_over else DayStatus.PARTIAL
        return DaySummary(
            status=status,
            first_in=None,
            last_out=last_out,
            worked_minutes=0,
            late_minutes=0,
            early_leave_minutes=0,
            overtime_minutes=0,
            expected_minutes=expected,
            anomaly="Arrivée non pointée" if day_is_over else None,
        )

    worked = int((last_out - first_in).total_seconds() // 60)
    worked -= _break_minutes(schedule, first_in, last_out)
    worked = max(0, worked)

    early = early_leave_minutes(last_out, schedule)
    overtime = max(0, worked - expected) if expected else 0

    if late > schedule.absence_threshold_min:
        status = DayStatus.ABSENT_UNJUSTIFIED
    elif on_shift:
        status = DayStatus.SHIFT
    elif late > 0:
        status = DayStatus.LATE
    else:
        status = DayStatus.PRESENT

    return DaySummary(
        status=status,
        first_in=first_in,
        last_out=last_out,
        worked_minutes=worked,
        late_minutes=late,
        early_leave_minutes=early,
        overtime_minutes=overtime,
        expected_minutes=expected,
        anomaly=None,
    )


def _empty_summary(
    status: DayStatus,
    expected: int,
    first_in: datetime | None,
    last_out: datetime | None,
) -> DaySummary:
    return DaySummary(
        status=status,
        first_in=first_in,
        last_out=last_out,
        worked_minutes=0,
        late_minutes=0,
        early_leave_minutes=0,
        overtime_minutes=0,
        expected_minutes=expected,
    )


def _break_minutes(schedule: DaySchedule, first_in: datetime, last_out: datetime) -> int:
    """Pause déduite seulement si l'agent a effectivement couvert le créneau.

    La pause n'est pas pointée (H3) : on la déduit d'office, mais uniquement
    pour quelqu'un présent de part et d'autre. Retirer une heure à un agent
    parti à midi lui compterait une pause qu'il n'a pas prise.
    """
    if schedule.break_start is None or schedule.break_end is None:
        return 0

    break_start = datetime.combine(first_in.date(), schedule.break_start, tzinfo=first_in.tzinfo)
    break_end = datetime.combine(first_in.date(), schedule.break_end, tzinfo=first_in.tzinfo)

    overlap_start = max(first_in, break_start)
    overlap_end = min(last_out, break_end)
    if overlap_end <= overlap_start:
        return 0
    return int((overlap_end - overlap_start).total_seconds() // 60)


# --- Utilitaires --------------------------------------------------------------

def _within_punch_window(moment: time) -> bool:
    return PUNCH_WINDOW_START <= moment <= PUNCH_WINDOW_END


def _minutes_between(start: time, end: time, crosses_midnight: bool) -> int:
    minutes = (end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)
    if crosses_midnight or minutes < 0:
        minutes += 24 * 60
    return minutes


def format_duration(minutes: int) -> str:
    """Durée en français, lisible par quelqu'un qui n'aime pas les chiffres."""
    minutes = max(0, int(minutes))
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    if rest == 0:
        return f"{hours} h"
    return f"{hours} h {rest:02d}"

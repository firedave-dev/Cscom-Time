"""Règles de pointage : sens du pointage, retard, anomalies, statut de journée.

Module **pur** : aucune base de données, aucune caméra, aucun Qt. On lui donne
des horaires et des événements, il rend un verdict. C'est ce qui permet de
vérifier par des tests que « arrivée à 08h20 = 20 minutes de retard » sans avoir
à monter un poste de pointage complet.

Décisions appliquées (docs/05-decisions.md) :
  H3  la pause théorique n'est déduite que si elle est couverte
  H4  tolérance de retard : 15 minutes
  H5  retard compté depuis l'heure théorique, non comptabilisé sous la tolérance
  H6  retard supérieur à 4 h : la journée bascule en absence
  H7  tolérance de départ anticipé : 10 minutes
  H10 deux scans du même badge à moins de 3 minutes : le second est ignoré
  H12 arrivée sans départ : journée incomplète, aucune heure inventée

Les nouveaux mouvements explicites sont traités ici avant leur persistance
(migration prévue au lot 2). Les durées confirmées ne dépendent jamais d'une
période ouverte ou d'un événement qui ne peut pas être apparié.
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
MIN_FIRST_FOLLOWUP_MIN = 15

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
    requires_confirmation: bool = False
    available_types: tuple[PunchType, ...] = ()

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
    incomplete_periods: int = 0
    unmatched_events: int = 0


# --- Sens du pointage ---------------------------------------------------------

def decide_punch(
    now: datetime,
    schedule: DaySchedule,
    today_events: list[PunchEvent],
    *,
    duplicate_window_min: int = DEFAULT_DUPLICATE_WINDOW_MIN,
    requested_type: PunchType | None = None,
    confirmation: bool = False,
) -> PunchDecision:
    """Valide un mouvement explicite et signale les confirmations nécessaires.

    Une arrivée est automatique ; les mouvements suivants demandent un choix
    explicite. Le premier scan après l'arrivée est bloqué pendant 15 minutes.
    Les scans ultérieurs gardent l'anti-doublon de 3 minutes.
    """
    valid = [event for event in today_events if event.is_valid]
    valid.sort(key=lambda event: event.local_time)

    elapsed: float | None = None
    if valid:
        last = valid[-1]
        elapsed = (now - last.local_time).total_seconds() / 60
        if elapsed < 0:
            return PunchDecision(
                accepted=False,
                event_type=None,
                anomaly=AnomalyCode.OUT_OF_RANGE,
                message="L'heure du poste semble incorrecte.",
                detail="L'heure du nouveau scan précède le dernier pointage enregistré.",
            )

        if elapsed < duplicate_window_min and (
            requested_type is None or requested_type is last.event_type
        ):
            return PunchDecision(
                accepted=False,
                event_type=None,
                anomaly=AnomalyCode.DUPLICATE,
                message=f"{last.event_type.label} déjà enregistrée.",
                detail=f"Enregistrée à {last.local_time:%H:%M}.",
            )

        # Le délai de 15 minutes ne concerne que le premier mouvement après
        # l'arrivée. Il ne peut pas être contourné par une confirmation.
        if last.event_type is PunchType.IN and elapsed < MIN_FIRST_FOLLOWUP_MIN:
            remaining = max(1, MIN_FIRST_FOLLOWUP_MIN - int(elapsed))
            return PunchDecision(
                accepted=False,
                event_type=requested_type,
                message="Votre arrivée est enregistrée.",
                detail=f"Vous pourrez pointer un mouvement dans {remaining} min.",
            )

        if (
            last.event_type is not PunchType.IN
            and elapsed < MIN_FIRST_FOLLOWUP_MIN
            and requested_type is not None
            and requested_type is not last.event_type
            and not confirmation
        ):
            return PunchDecision(
                accepted=False,
                event_type=requested_type,
                message="Confirmez ce mouvement rapproché.",
                detail=(
                    f"Dernier pointage à {last.local_time:%H:%M}. "
                    "Choisissez à nouveau le mouvement pour le confirmer."
                ),
                requires_confirmation=True,
            )

    allowed = allowed_next_types(valid)
    if requested_type is None:
        if not valid:
            requested_type = PunchType.IN
        else:
            return PunchDecision(
                accepted=False,
                event_type=None,
                message="Choisissez votre mouvement.",
                detail=_state_detail(valid),
                available_types=allowed,
            )

    if requested_type not in allowed:
        return PunchDecision(
            accepted=False,
            event_type=requested_type,
            anomaly=AnomalyCode.MISSING_PAIR,
            message="Mouvement impossible dans l'état actuel.",
            detail=_state_detail(valid),
        )

    explicit_request = bool(valid)
    is_exit = requested_type in (
        PunchType.OUT,
        PunchType.BREAK_OUT,
        PunchType.TEMP_OUT,
    )
    if (
        explicit_request
        and elapsed is not None
        and elapsed < 15
        and not confirmation
    ):
        return PunchDecision(
            accepted=False,
            event_type=requested_type,
            message=(
                "Confirmez cette sortie urgente."
                if elapsed < duplicate_window_min and is_exit
                else "Confirmez le mouvement."
            ),
            detail=(
                f"Dernier pointage à {valid[-1].local_time:%H:%M}. "
                "Le scan sera enregistré après confirmation."
            ),
            requires_confirmation=True,
        )

    anomaly = (
        AnomalyCode.URGENT_EXIT
        if explicit_request and confirmation and elapsed is not None
        and elapsed < duplicate_window_min and is_exit
        else None
    )
    if requested_type is PunchType.IN:
        decision = _arrival(now, schedule)
        return PunchDecision(
            accepted=decision.accepted,
            event_type=requested_type,
            anomaly=anomaly,
            late_minutes=decision.late_minutes,
            message=decision.message,
            detail=decision.detail,
        )

    return _movement_decision(
        now, schedule, requested_type, valid, anomaly=anomaly
    )


def allowed_next_types(events: list[PunchEvent]) -> tuple[PunchType, ...]:
    """Mouvements valides à partir du dernier état cohérent de la journée."""
    valid = sorted(
        (event for event in events if event.is_valid), key=lambda event: event.local_time
    )
    state = "CLOSED"
    for event in valid:
        if event.event_type is PunchType.IN and state == "CLOSED":
            state = "PRESENT"
        elif event.event_type is PunchType.BREAK_OUT and state == "PRESENT":
            state = "BREAK"
        elif event.event_type is PunchType.BREAK_IN and state == "BREAK":
            state = "PRESENT"
        elif event.event_type is PunchType.TEMP_OUT and state == "PRESENT":
            state = "TEMPORARY"
        elif event.event_type is PunchType.RETURN and state == "TEMPORARY":
            state = "PRESENT"
        elif event.event_type is PunchType.OUT and state == "PRESENT":
            state = "CLOSED"

    return {
        "CLOSED": (PunchType.IN,),
        "PRESENT": (PunchType.BREAK_OUT, PunchType.TEMP_OUT, PunchType.OUT),
        "BREAK": (PunchType.BREAK_IN,),
        "TEMPORARY": (PunchType.RETURN,),
    }[state]


def _state_detail(events: list[PunchEvent]) -> str:
    choices = ", ".join(event.label.lower() for event in allowed_next_types(events))
    return f"Mouvement(s) possible(s) : {choices}."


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
        closed_segments, _, _ = _presence_segments(valid)
        current_start = next(
            event.local_time
            for event in reversed(valid)
            if event.event_type in (PunchType.IN, PunchType.BREAK_IN, PunchType.RETURN)
        )
        worked = sum(
            int((end - start).total_seconds() // 60)
            for start, end in closed_segments
        ) + int((now - current_start).total_seconds() // 60)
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


def _movement_decision(
    now: datetime,
    schedule: DaySchedule,
    event_type: PunchType,
    valid: list[PunchEvent],
    *,
    anomaly: AnomalyCode | None = None,
) -> PunchDecision:
    if event_type is PunchType.OUT:
        decision = _departure(now, schedule, valid)
        return PunchDecision(
            accepted=True,
            event_type=event_type,
            anomaly=anomaly or decision.anomaly,
            early_leave_minutes=decision.early_leave_minutes,
            message=decision.message,
            detail=decision.detail,
        )
    return PunchDecision(
        accepted=True,
        event_type=event_type,
        anomaly=anomaly,
        message=f"{event_type.label} enregistré.",
        detail=(
            "La présence reprend."
            if event_type in (PunchType.BREAK_IN, PunchType.RETURN)
            else "La période de présence est suspendue."
        ),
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


def early_leave_minutes(
    departure: datetime, schedule: DaySchedule, *, work_date: date | None = None
) -> int:
    """Minutes manquantes en fin de journée, tolérance appliquée de la même façon."""
    if not schedule.is_working_day or schedule.end is None:
        return 0

    expected_date = work_date or departure.date()
    expected = datetime.combine(expected_date, schedule.end, tzinfo=departure.tzinfo)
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
    segments, incomplete_periods, unmatched_events = _presence_segments(valid)
    actual_break_events = any(
        event.event_type in (PunchType.BREAK_OUT, PunchType.BREAK_IN)
        for event in valid
    )
    worked = sum(
        int((end - start).total_seconds() // 60) for start, end in segments
    )
    if not actual_break_events:
        worked -= sum(
            _break_minutes(schedule, start, end) for start, end in segments
        )
    worked = max(0, worked)

    incomplete = incomplete_periods > 0 or unmatched_events > 0
    if incomplete:
        status = (
            DayStatus.INCOMPLETE if day_is_over
            else DayStatus.PARTIAL
        )
        anomaly = None
        if day_is_over:
            if len(valid) == 1 and valid[0].event_type is PunchType.IN:
                anomaly = "Départ non pointé"
            elif len(valid) == 1 and valid[0].event_type is PunchType.OUT:
                anomaly = "Arrivée non pointée"
            else:
                anomaly = "Période de présence incomplète"
        return DaySummary(
            status=status,
            first_in=first_in,
            last_out=last_out,
            worked_minutes=worked,
            late_minutes=late,
            early_leave_minutes=0,
            overtime_minutes=max(0, worked - expected) if expected else 0,
            expected_minutes=expected,
            anomaly=anomaly,
            incomplete_periods=incomplete_periods,
            unmatched_events=unmatched_events,
        )

    if first_in is None:
        status = DayStatus.ABSENT_UNJUSTIFIED if day_is_over else DayStatus.PARTIAL
        return _empty_summary(status, expected, None, last_out)

    early = (
        early_leave_minutes(last_out, schedule, work_date=first_in.date())
        if last_out and first_in
        else 0
    )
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


def _presence_segments(
    events: list[PunchEvent],
) -> tuple[list[tuple[datetime, datetime]], int, int]:
    """Retourne les périodes fermées, les périodes ouvertes et événements orphelins."""
    segments: list[tuple[datetime, datetime]] = []
    state = "CLOSED"
    started: datetime | None = None
    incomplete = 0
    unmatched = 0

    for event in events:
        kind = event.event_type
        if kind is PunchType.IN and state == "CLOSED":
            state, started = "PRESENT", event.local_time
        elif (
            kind in (PunchType.BREAK_OUT, PunchType.TEMP_OUT, PunchType.OUT)
            and state == "PRESENT"
        ):
            assert started is not None
            segments.append((started, event.local_time))
            started = None
            state = {
                PunchType.BREAK_OUT: "BREAK",
                PunchType.TEMP_OUT: "TEMPORARY",
                PunchType.OUT: "CLOSED",
            }[kind]
        elif (
            (kind is PunchType.BREAK_IN and state == "BREAK")
            or (kind is PunchType.RETURN and state == "TEMPORARY")
        ):
            state, started = "PRESENT", event.local_time
        else:
            unmatched += 1

    if state in ("PRESENT", "BREAK", "TEMPORARY"):
        incomplete += 1
    return segments, incomplete, unmatched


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
    if schedule.crosses_midnight and schedule.start is not None:
        if schedule.break_start < schedule.start:
            break_start += timedelta(days=1)
        if schedule.break_end < schedule.start:
            break_end += timedelta(days=1)
    if break_end < break_start:
        break_end += timedelta(days=1)

    overlap_start = max(first_in, break_start)
    overlap_end = min(last_out, break_end)
    if overlap_end <= overlap_start:
        return 0
    return int((overlap_end - overlap_start).total_seconds() // 60)


# --- Utilitaires --------------------------------------------------------------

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

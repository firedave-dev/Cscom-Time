"""Orchestration du pointage : badge, visage, décision, enregistrement.

Le service est découpé en étapes appelables séparément, pour deux raisons :
l'interface du kiosque a besoin d'afficher un retour entre chaque étape (« badge
reconnu, regardez la caméra »), et les tests ont besoin de vérifier les règles
sans caméra.

    resolve_badge()   le QR lu désigne-t-il un employé autorisé à pointer ?
    face_references() quels visages de référence comparer ?
    evaluate()        arrivée ou départ ? retard ? doublon ?
    commit()          écriture du pointage, du bilan du jour et du journal

``execute()`` enchaîne les quatre pour les appelants qui n'ont pas besoin de ce
détail.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, tzinfo

import numpy as np
from sqlalchemy.engine import Connection, Row

from cscom.config.secrets import get_store
from cscom.core.clock import ensure_local, local_now, parse_hhmm
from cscom.core.enums import (
    AnomalyCode,
    AuditCategory,
    EmployeeStatus,
    PunchMethod,
    PunchType,
    Severity,
)
from cscom.core.rules.attendance_rules import (
    DaySchedule,
    PunchDecision,
    allowed_next_types,
    format_duration,
    summarise_day,
)
from cscom.core.security.badge_token import BadgeTokenError, parse_badge_code
from cscom.core.security.crypto import Ciphertext, DecryptionError, decrypt_embedding
from cscom.data.repositories.attendance_repo import (
    AttendanceDayRepository,
    AttendanceRepository,
    IncidentRepository,
    work_date_for,
)
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.data.repositories.employee_repo import (
    BadgeRepository,
    EmployeeRepository,
    EmployeeScheduleRepository,
    FaceEncodingRepository,
    ScheduleRepository,
)
from cscom.services.context import AppContext
from cscom.sync import pulse


@dataclass(frozen=True, slots=True)
class BadgeResolution:
    """Ce que vaut le QR code présenté."""

    ok: bool
    employee: Row | None = None
    badge: Row | None = None
    anomaly: AnomalyCode | None = None
    message: str = ""
    detail: str = ""

    @property
    def display_name(self) -> str:
        if self.employee is None:
            return ""
        return f"{self.employee.last_name.upper()} {self.employee.first_name}"


@dataclass(frozen=True, slots=True)
class PunchOutcome:
    """Résultat d'un pointage effectivement traité."""

    recorded: bool
    event_uuid: str | None
    employee_name: str
    event_type: PunchType | None
    moment: datetime
    late_minutes: int = 0
    anomaly: AnomalyCode | None = None
    title: str = ""
    detail: str = ""
    available_types: tuple[PunchType, ...] = ()

    @property
    def greeting(self) -> str:
        """Salutation adaptée à l'heure, parce qu'un kiosque poli est mieux accepté."""
        hour = self.moment.hour
        if hour < 12:
            return "Bonjour"
        if hour < 18:
            return "Bonjour"
        return "Bonsoir"


class PunchService:
    def __init__(self, context: AppContext) -> None:
        self.ctx = context
        self.employees = EmployeeRepository(context.write)
        self.badges = BadgeRepository(context.write)
        self.faces = FaceEncodingRepository(context.write)
        self.events = AttendanceRepository(context.write)
        self.days = AttendanceDayRepository(context.device.uuid)
        self.schedules = ScheduleRepository(context.write)
        self.assignments = EmployeeScheduleRepository(context.write)
        self.incidents = IncidentRepository(context.write)
        self.audit = AuditRepository(context.write)

    # --- 1. Badge ------------------------------------------------------------

    def resolve_badge(self, conn: Connection, scanned_text: str) -> BadgeResolution:
        """Traduit un QR code en employé, ou explique pourquoi c'est impossible.

        Chaque refus porte un message destiné à l'agent, jamais un code
        technique : la personne devant la caméra doit comprendre seule ce
        qu'elle doit faire.
        """
        token = None
        # Toutes les clés du trousseau : un badge imprimé par un autre poste,
        # ou avant la mise en commun des clés, reste valable.
        for key in get_store().badge_keys():
            try:
                token = parse_badge_code(scanned_text, key)
                break
            except BadgeTokenError:
                continue
        if token is None:
            return BadgeResolution(
                ok=False,
                anomaly=AnomalyCode.UNKNOWN_BADGE,
                message="Badge non reconnu",
                detail="Ce code ne correspond à aucun badge du centre.",
            )

        badge = self.badges.by_code(conn, scanned_text.strip().upper())
        if badge is None:
            return BadgeResolution(
                ok=False,
                anomaly=AnomalyCode.UNKNOWN_BADGE,
                message="Badge inconnu",
                detail="Présentez-vous à l'administration.",
            )

        if not badge.is_active:
            return BadgeResolution(
                ok=False,
                badge=badge,
                anomaly=AnomalyCode.BADGE_REVOKED,
                message="Badge désactivé",
                detail="Ce badge a été remplacé. Voyez l'administration.",
            )

        employee = self.employees.detail(conn, token.employee_uuid)
        if employee is None:
            return BadgeResolution(
                ok=False,
                badge=badge,
                anomaly=AnomalyCode.UNKNOWN_BADGE,
                message="Employé introuvable",
                detail="Présentez-vous à l'administration.",
            )

        if employee.status == EmployeeStatus.LEFT.value:
            return BadgeResolution(
                ok=False,
                employee=employee,
                badge=badge,
                anomaly=AnomalyCode.BADGE_REVOKED,
                message="Badge non valide",
                detail="Cet employé ne fait plus partie des effectifs.",
            )

        if employee.status == EmployeeStatus.SUSPENDED.value:
            return BadgeResolution(
                ok=False,
                employee=employee,
                badge=badge,
                anomaly=AnomalyCode.BADGE_REVOKED,
                message="Pointage suspendu",
                detail="Voyez l'administration.",
            )

        return BadgeResolution(ok=True, employee=employee, badge=badge)

    # --- 2. Visage -----------------------------------------------------------

    def face_references(self, conn: Connection, employee_uuid: str) -> list[np.ndarray]:
        """Encodages de référence, déchiffrés en mémoire uniquement.

        Un encodage illisible (clé changée, enregistrement abîmé) est ignoré
        plutôt que de faire échouer tout le pointage : s'il en reste un bon,
        l'employé peut pointer.
        """
        keys = get_store().org_keys()
        references: list[np.ndarray] = []
        for row in self.faces.active_for(conn, employee_uuid):
            vector = _decrypt_with_any(row, keys, employee_uuid)
            if vector is not None:
                references.append(np.asarray(vector, dtype=np.float32))
        return references

    def has_enrolled_face(self, conn: Connection, employee_uuid: str) -> bool:
        return bool(self.faces.active_for(conn, employee_uuid))

    def unreadable_faces(self, conn: Connection) -> set[str]:
        enrolled, readable = face_status(conn, self.faces)
        return enrolled - readable

    # --- 3. Décision ---------------------------------------------------------

    def schedule_for(
        self, conn: Connection, employee_uuid: str, day: date
    ) -> DaySchedule:
        """Horaire théorique applicable à cet employé ce jour-là."""
        assignment = self.assignments.current_for(conn, employee_uuid, day.isoformat())
        schedule_uuid = assignment.schedule_uuid if assignment else None

        schedule = None
        if schedule_uuid:
            schedule = self.schedules.get(conn, schedule_uuid)
        if schedule is None:
            schedule = self.schedules.default_schedule(conn)
        if schedule is None:
            # Aucun horaire configuré : on ne peut rien reprocher à personne.
            return DaySchedule(is_working_day=False)

        weekday = day.isoweekday()
        day_row = next(
            (
                row
                for row in self.schedules.days_for(conn, schedule.uuid)
                if int(row.weekday) == weekday
            ),
            None,
        )
        if day_row is None or not day_row.is_working_day:
            return DaySchedule(
                is_working_day=False,
                late_tolerance_min=int(schedule.late_tolerance_min),
                early_leave_tolerance_min=int(schedule.early_leave_tolerance_min),
                absence_threshold_min=int(schedule.absence_threshold_min),
            )

        return DaySchedule(
            is_working_day=True,
            start=_maybe_time(day_row.start_time),
            end=_maybe_time(day_row.end_time),
            break_start=_maybe_time(day_row.break_start),
            break_end=_maybe_time(day_row.break_end),
            late_tolerance_min=int(schedule.late_tolerance_min),
            early_leave_tolerance_min=int(schedule.early_leave_tolerance_min),
            absence_threshold_min=int(schedule.absence_threshold_min),
            crosses_midnight=bool(day_row.crosses_midnight),
        )

    def evaluate(
        self,
        conn: Connection,
        employee_uuid: str,
        moment: datetime | None = None,
        *,
        requested_type: PunchType | None = None,
        confirmation: bool = False,
    ) -> tuple[PunchDecision, str, DaySchedule]:
        """Applique les règles. Rend la décision, la journée visée et l'horaire."""
        from cscom.core.rules.attendance_rules import decide_punch

        now = ensure_local(moment) if moment else local_now()
        work_date = self._work_date_for_employee(conn, employee_uuid, now)
        schedule = self.schedule_for(conn, employee_uuid, date.fromisoformat(work_date))
        events = self.events.rule_events_for_day(conn, employee_uuid, work_date)
        return (
            decide_punch(
                now,
                schedule,
                events,
                requested_type=requested_type,
                confirmation=confirmation,
            ),
            work_date,
            schedule,
        )

    def _work_date_for_employee(
        self, conn: Connection, employee_uuid: str, moment: datetime
    ) -> str:
        """Keep an open night shift on its start date until the next shift."""
        today = moment.date()
        for days_back in range(1, 8):
            shift_date = date.fromordinal(today.toordinal() - days_back)
            shift_date_text = shift_date.isoformat()
            shift_events = self.events.rule_events_for_day(
                conn, employee_uuid, shift_date_text
            )
            if not shift_events or allowed_next_types(shift_events) == (PunchType.IN,):
                continue

            shift_schedule = self.schedule_for(conn, employee_uuid, shift_date)
            if not shift_schedule.crosses_midnight or shift_schedule.end is None:
                continue

            next_start = self._next_scheduled_start(
                conn, employee_uuid, shift_date, moment.tzinfo
            )
            if next_start is not None and moment < next_start:
                return shift_date_text
        return work_date_for(moment)

    def _next_scheduled_start(
        self,
        conn: Connection,
        employee_uuid: str,
        shift_date: date,
        tz: tzinfo | None,
    ) -> datetime | None:
        for days_ahead in range(1, 8):
            next_date = date.fromordinal(shift_date.toordinal() + days_ahead)
            schedule = self.schedule_for(conn, employee_uuid, next_date)
            if schedule.is_working_day and schedule.start is not None:
                return datetime.combine(next_date, schedule.start, tzinfo=tz)
        return None

    # --- 4. Enregistrement ---------------------------------------------------

    def commit(
        self,
        conn: Connection,
        *,
        resolution: BadgeResolution,
        decision: PunchDecision,
        work_date: str,
        schedule: DaySchedule,
        moment: datetime,
        face_score: float | None,
        face_threshold: float | None,
        liveness_passed: bool | None = None,
        method: PunchMethod = PunchMethod.QR_FACE,
    ) -> PunchOutcome:
        """Écrit le pointage, recalcule la journée, journalise. Tout ou rien."""
        employee = resolution.employee
        assert employee is not None  # garanti par resolve_badge
        assert decision.event_type is not None  # seul un mouvement accepté est écrit

        event_uuid = self.events.record(
            conn,
            employee_uuid=employee.uuid,
            event_type=decision.event_type,
            moment=moment,
            work_date=work_date,
            method=method,
            badge_uuid=resolution.badge.uuid if resolution.badge else None,
            face_score=face_score,
            face_threshold=face_threshold,
            liveness_passed=liveness_passed,
            anomaly=decision.anomaly,
            anomaly_note=decision.detail if decision.anomaly else None,
        )

        self.recompute_day(conn, employee.uuid, work_date)

        severity = Severity.WARNING if decision.anomaly or decision.is_late else Severity.INFO
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.PUNCH,
                action=f"punch.{decision.event_type.value.lower()}",
                message=(
                    f"{decision.event_type.label} de {resolution.display_name} "
                    f"à {moment:%H:%M}"
                    + (
                        f" — retard de {format_duration(decision.late_minutes)}"
                        if decision.is_late
                        else ""
                    )
                    + "."
                ),
                severity=severity,
                entity_type="attendance_events",
                entity_uuid=event_uuid,
                entity_label=f"{resolution.display_name} ({employee.matricule})",
                details={
                    "employee_uuid": employee.uuid,
                    "work_date": work_date,
                    "late_minutes": decision.late_minutes,
                    "face_score": round(face_score, 3) if face_score is not None else None,
                    "anomaly": decision.anomaly.value if decision.anomaly else None,
                },
            ),
        )

        # Le pointage doit partir tout de suite, pas au prochain tour d'horloge.
        pulse.request_push()

        return PunchOutcome(
            recorded=True,
            event_uuid=event_uuid,
            employee_name=resolution.display_name,
            event_type=decision.event_type,
            moment=moment,
            late_minutes=decision.late_minutes,
            anomaly=decision.anomaly,
            title=decision.message,
            detail=decision.detail,
        )

    def recompute_day(self, conn: Connection, employee_uuid: str, work_date: str) -> None:
        """Recalcule le bilan d'une journée à partir de ses pointages.

        Appelé après chaque écriture et après chaque correction : le bilan
        n'est qu'un cache, il doit toujours pouvoir être reconstruit.
        """
        day = date.fromisoformat(work_date)
        schedule = self.schedule_for(conn, employee_uuid, day)
        events = self.events.rule_events_for_day(conn, employee_uuid, work_date)

        summary = summarise_day(
            day,
            schedule,
            events,
            day_is_over=day < local_now().date(),
        )

        self.days.upsert(
            conn,
            employee_uuid,
            work_date,
            {
                "expected_start": schedule.start.strftime("%H:%M") if schedule.start else None,
                "expected_end": schedule.end.strftime("%H:%M") if schedule.end else None,
                "expected_minutes": summary.expected_minutes,
                "first_in": summary.first_in.strftime("%H:%M") if summary.first_in else None,
                "last_out": summary.last_out.strftime("%H:%M") if summary.last_out else None,
                "worked_minutes": summary.worked_minutes,
                "break_minutes": 0,
                "late_minutes": summary.late_minutes,
                "early_leave_min": summary.early_leave_minutes,
                "overtime_minutes": summary.overtime_minutes,
                "day_status": summary.status.value,
                "has_anomaly": bool(summary.anomaly),
                "anomaly_summary": summary.anomaly,
            },
        )

    # --- Refus journalisés ---------------------------------------------------

    def record_rejection(
        self,
        conn: Connection,
        *,
        resolution: BadgeResolution,
        anomaly: AnomalyCode,
        detail: str,
        face_score: float | None = None,
    ) -> None:
        """Journalise une tentative refusée.

        Un refus doit laisser une trace au moins aussi lisible qu'un succès :
        c'est là-dessus que l'administration verra qu'un agent n'arrive pas à
        pointer, ou qu'un badge circule sans son porteur.
        """
        severity = (
            Severity.CRITICAL
            if anomaly is AnomalyCode.FACE_MISMATCH
            else Severity.WARNING
        )
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.SECURITY
                if anomaly is AnomalyCode.FACE_MISMATCH
                else AuditCategory.PUNCH,
                action=f"punch.rejected.{anomaly.value.lower()}",
                message=(
                    f"Pointage refusé — {anomaly.message}"
                    + (f" ({resolution.display_name})" if resolution.employee is not None else "")
                ),
                severity=severity,
                entity_type="employees",
                entity_uuid=resolution.employee.uuid if resolution.employee else None,
                entity_label=resolution.display_name or None,
                details={
                    "anomaly": anomaly.value,
                    "detail": detail,
                    "face_score": round(face_score, 3) if face_score is not None else None,
                },
            ),
        )

    # --- Enchaînement complet ------------------------------------------------

    def execute(
        self,
        conn: Connection,
        scanned_text: str,
        *,
        face_score: float | None = None,
        face_threshold: float | None = None,
        moment: datetime | None = None,
        method: PunchMethod = PunchMethod.QR_FACE,
        requested_type: PunchType | None = None,
        confirmation: bool = False,
    ) -> PunchOutcome:
        """Chaîne complète, du texte scanné au pointage écrit.

        Le score facial est fourni par l'appelant : c'est l'interface du kiosque
        qui pilote la caméra, pas le service.
        """
        now = ensure_local(moment) if moment else local_now()
        resolution = self.resolve_badge(conn, scanned_text)

        if not resolution.ok:
            self.record_rejection(
                conn,
                resolution=resolution,
                anomaly=resolution.anomaly or AnomalyCode.UNKNOWN_BADGE,
                detail=resolution.detail,
            )
            return PunchOutcome(
                recorded=False,
                event_uuid=None,
                employee_name=resolution.display_name,
                event_type=None,
                moment=now,
                anomaly=resolution.anomaly,
                title=resolution.message,
                detail=resolution.detail,
            )

        decision, work_date, schedule = self.evaluate(
            conn,
            resolution.employee.uuid,
            now,
            requested_type=requested_type,
            confirmation=confirmation,
        )

        if not decision.accepted:
            # Un doublon n'est pas un incident : on l'affiche, on ne l'écrit pas.
            if decision.anomaly not in (None, AnomalyCode.DUPLICATE):
                self.record_rejection(
                    conn,
                    resolution=resolution,
                    anomaly=decision.anomaly or AnomalyCode.OUT_OF_RANGE,
                    detail=decision.detail,
                )
            return PunchOutcome(
                recorded=False,
                event_uuid=None,
                employee_name=resolution.display_name,
                event_type=None,
                moment=now,
                anomaly=decision.anomaly,
                title=decision.message,
                detail=decision.detail,
                available_types=decision.available_types,
            )

        return self.commit(
            conn,
            resolution=resolution,
            decision=decision,
            work_date=work_date,
            schedule=schedule,
            moment=now,
            face_score=face_score,
            face_threshold=face_threshold,
            method=method,
        )


def _maybe_time(value: str | None) -> time | None:
    if not value:
        return None
    try:
        return parse_hhmm(value)
    except ValueError:
        return None


def _decrypt_with_any(row, keys: list[bytes], employee_uuid: str) -> list[float] | None:
    """Essaie chaque clé du trousseau ; ``None`` si aucune ne convient."""
    payload = Ciphertext(
        cipher=row.encoding_cipher,
        nonce=row.encoding_nonce,
        tag=row.encoding_tag,
        key_id=row.key_id,
    )
    for key in keys:
        try:
            return decrypt_embedding(payload, key, employee_uuid)
        except DecryptionError:
            continue
    return None


def face_status(conn: Connection, faces: FaceEncodingRepository) -> tuple[set[str], set[str]]:
    """(employés ayant un visage, employés dont un visage est lisible ici).

    Un visage enregistré par un poste dont la clé n'a pas encore été mise en
    commun existe en base mais reste inutilisable au kiosque. La liste du
    personnel doit le dire, au lieu d'afficher « Enregistré ».
    """
    keys = get_store().org_keys()
    enrolled: set[str] = set()
    readable: set[str] = set()
    for row in faces.all_active(conn):
        enrolled.add(row.employee_uuid)
        if row.employee_uuid not in readable and _decrypt_with_any(
            row, keys, row.employee_uuid
        ) is not None:
            readable.add(row.employee_uuid)
    return enrolled, readable

"""Consultation et correction des pointages.

Une correction n'écrase jamais rien. Elle ajoute un événement qui **remplace**
le précédent (``supersedes_uuid``), l'ancien passant en `SUPERSEDED`. La
justification est obligatoire, contrôlée jusque dans le schéma SQL, et se
retrouve au journal d'audit.

C'est ce qui permet de répondre, deux ans plus tard, à « pourquoi cette journée
a-t-elle été modifiée, par qui, et sur quelle base ».
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import and_, select
from sqlalchemy.engine import Connection, Row

from cscom.constants import MIN_JUSTIFICATION_LENGTH
from cscom.core.clock import ensure_local, local_today
from cscom.core.enums import (
    AuditCategory,
    DayStatus,
    PunchMethod,
    PunchStatus,
    PunchType,
    Severity,
)
from cscom.data import schema
from cscom.data.repositories.attendance_repo import (
    AttendanceDayRepository,
    AttendanceRepository,
)
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.data.repositories.employee_repo import EmployeeRepository
from cscom.services.context import AppContext
from cscom.services.punch_service import PunchService


@dataclass(frozen=True, slots=True)
class DayRow:
    """Une ligne du tableau des pointages."""

    employee_uuid: str
    employee_name: str
    matricule: str
    service: str
    work_date: str
    first_in: str | None
    last_out: str | None
    worked_minutes: int
    late_minutes: int
    status: DayStatus
    anomaly: str | None
    has_face: bool = True


class AttendanceService:
    def __init__(self, context: AppContext) -> None:
        self.ctx = context
        self.events = AttendanceRepository(context.write)
        self.days = AttendanceDayRepository(context.device.uuid)
        self.employees = EmployeeRepository(context.write)
        self.audit = AuditRepository(context.write)
        self.punches = PunchService(context)

    # --- Lecture -------------------------------------------------------------

    def day_view(
        self, conn: Connection, work_date: date, *, service_uuid: str | None = None
    ) -> list[DayRow]:
        """Toutes les journées d'une date, y compris celles sans aucun pointage.

        Les agents sans pointage doivent apparaître : c'est précisément eux
        qu'on cherche quand on ouvre cet écran.
        """
        from cscom.core.enums import EmployeeStatus

        employees = self.employees.search(
            conn,
            service_uuid=service_uuid,
            statuses=[EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE],
        )
        computed = {
            row.employee_uuid: row
            for row in self.days.for_day(conn, work_date.isoformat())
        }

        rows: list[DayRow] = []
        for employee in employees:
            if employee.exempt_from_punch:
                continue
            day = computed.get(employee.uuid)
            rows.append(
                DayRow(
                    employee_uuid=employee.uuid,
                    employee_name=f"{employee.last_name.upper()} {employee.first_name}",
                    matricule=employee.matricule,
                    service=getattr(employee, "service_name", "") or "",
                    work_date=work_date.isoformat(),
                    first_in=day.first_in if day else None,
                    last_out=day.last_out if day else None,
                    worked_minutes=int(day.worked_minutes) if day else 0,
                    late_minutes=int(day.late_minutes) if day else 0,
                    status=DayStatus(day.day_status) if day else DayStatus.PARTIAL,
                    anomaly=day.anomaly_summary if day else None,
                )
            )

        rows.sort(key=lambda row: row.employee_name)
        return rows

    def events_of(self, conn: Connection, employee_uuid: str, work_date: str) -> list[Row]:
        return self.events.events_for_day(conn, employee_uuid, work_date)

    def recent_anomalies(self, conn: Connection, limit: int = 100) -> list[Row]:
        return self.events.anomalies(conn, limit=limit)

    # --- Correction ----------------------------------------------------------

    def correct(
        self,
        conn: Connection,
        *,
        event_uuid: str,
        new_time: datetime,
        justification: str,
    ) -> str:
        """Corrige l'heure d'un pointage existant.

        L'événement d'origine reste en base, marqué remplacé. Le nouveau porte
        la justification et l'auteur.
        """
        self.ctx.require("attendance.correct")
        self._check_justification(justification)

        original = self.events.require(conn, event_uuid)
        employee = self.employees.detail(conn, original.employee_uuid)
        new_time = ensure_local(new_time)

        replacement = self.events.record(
            conn,
            employee_uuid=original.employee_uuid,
            event_type=PunchType(original.event_type),
            moment=new_time,
            work_date=original.work_date,
            method=PunchMethod.MANUAL,
            badge_uuid=original.badge_uuid,
            supersedes_uuid=event_uuid,
            correction_reason=justification.strip(),
        )
        self.events.mark_superseded(conn, event_uuid)
        self.punches.recompute_day(conn, original.employee_uuid, original.work_date)

        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.CORRECTION,
                action="attendance.correct",
                message=(
                    f"{PunchType(original.event_type).label} de {_name(employee)} "
                    f"corrigée : {_hhmm(original.local_time)} → {new_time:%H:%M} "
                    f"le {_fr(original.work_date)}."
                ),
                severity=Severity.WARNING,
                entity_type="attendance_events",
                entity_uuid=replacement,
                entity_label=_name(employee),
                justification=justification.strip(),
                details={
                    "before": _hhmm(original.local_time),
                    "after": new_time.strftime("%H:%M"),
                    "supersedes": event_uuid,
                    "work_date": original.work_date,
                },
            ),
        )
        return replacement

    def add_missing(
        self,
        conn: Connection,
        *,
        employee_uuid: str,
        work_date: str,
        event_type: PunchType,
        moment: datetime,
        justification: str,
    ) -> str:
        """Ajoute un pointage oublié (H12 : jamais inventé automatiquement)."""
        self.ctx.require("attendance.correct")
        self._check_justification(justification)

        employee = self.employees.detail(conn, employee_uuid)
        moment = ensure_local(moment)
        event_uuid = self.events.record(
            conn,
            employee_uuid=employee_uuid,
            event_type=event_type,
            moment=moment,
            work_date=work_date,
            method=PunchMethod.MANUAL,
            correction_reason=justification.strip(),
        )
        self.punches.recompute_day(conn, employee_uuid, work_date)

        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.CORRECTION,
                action="attendance.add_missing",
                message=(
                    f"{event_type.label} ajoutée manuellement pour {_name(employee)} "
                    f"à {moment:%H:%M} le {_fr(work_date)}."
                ),
                severity=Severity.WARNING,
                entity_type="attendance_events",
                entity_uuid=event_uuid,
                entity_label=_name(employee),
                justification=justification.strip(),
                details={"work_date": work_date, "type": event_type.value},
            ),
        )
        return event_uuid

    def cancel(self, conn: Connection, event_uuid: str, justification: str) -> None:
        """Annule un pointage erroné sans l'effacer."""
        self.ctx.require("attendance.correct")
        self._check_justification(justification)

        original = self.events.require(conn, event_uuid)
        employee = self.employees.detail(conn, original.employee_uuid)

        self.events.update(
            conn,
            event_uuid,
            {
                "status": PunchStatus.CANCELLED.value,
                "correction_reason": justification.strip(),
            },
        )
        self.punches.recompute_day(conn, original.employee_uuid, original.work_date)

        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.CORRECTION,
                action="attendance.cancel",
                message=(
                    f"{PunchType(original.event_type).label} de {_name(employee)} "
                    f"annulée ({_hhmm(original.local_time)}, {_fr(original.work_date)})."
                ),
                severity=Severity.WARNING,
                entity_type="attendance_events",
                entity_uuid=event_uuid,
                entity_label=_name(employee),
                justification=justification.strip(),
            ),
        )

    def recompute_range(
        self, conn: Connection, start: date, end: date, *, employee_uuid: str | None = None
    ) -> int:
        """Recalcule les bilans d'une période.

        Utile après un changement d'horaire ou une validation de congé
        rétroactive : le bilan n'est qu'un cache, il doit pouvoir être refait.
        """
        from datetime import timedelta

        employees = (
            [employee_uuid]
            if employee_uuid
            else [row.uuid for row in self.employees.search(conn)]
        )
        count = 0
        cursor = start
        while cursor <= end:
            for uuid in employees:
                self.punches.recompute_day(conn, uuid, cursor.isoformat())
                count += 1
            cursor += timedelta(days=1)
        return count

    # --- Divers --------------------------------------------------------------

    @staticmethod
    def _check_justification(text: str) -> None:
        if len(text.strip()) < MIN_JUSTIFICATION_LENGTH:
            raise ValueError(
                "La justification est obligatoire et doit être explicite "
                f"({MIN_JUSTIFICATION_LENGTH} caractères minimum)."
            )

    def employees_without_face(self, conn: Connection) -> list[Row]:
        """Agents qui ne peuvent pas encore pointer, faute de visage enregistré."""
        from cscom.core.enums import EmployeeStatus
        from cscom.data.repositories.employee_repo import FaceEncodingRepository
        from cscom.services.punch_service import face_status

        _, enrolled = face_status(conn, FaceEncodingRepository(self.ctx.write))
        return [
            employee
            for employee in self.employees.search(
                conn, statuses=[EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE]
            )
            if employee.uuid not in enrolled and not employee.exempt_from_punch
        ]

    def missing_punch_count(self, conn: Connection) -> int:
        """Journées closes restées incomplètes, toutes dates confondues."""
        from sqlalchemy import func

        return conn.execute(
            select(func.count())
            .select_from(schema.attendance_days)
            .where(
                and_(
                    schema.attendance_days.c.day_status == DayStatus.INCOMPLETE.value,
                    schema.attendance_days.c.work_date < local_today().isoformat(),
                )
            )
        ).scalar_one()


def _name(employee: Row | None) -> str:
    if employee is None:
        return "Agent inconnu"
    return f"{employee.last_name.upper()} {employee.first_name}"


def _hhmm(local_time: str | None) -> str:
    if not local_time:
        return "—"
    try:
        return datetime.fromisoformat(local_time).strftime("%H:%M")
    except ValueError:
        return str(local_time)


def _fr(iso: str) -> str:
    try:
        return date.fromisoformat(iso).strftime("%d/%m/%Y")
    except (ValueError, TypeError):
        return str(iso)

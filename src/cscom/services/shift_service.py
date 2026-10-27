"""Plannings de garde : attribution, semaine, mois, duplication, contrôles.

Le service travaille en objets du domaine (``ShiftSlot``) et laisse les règles
pures décider. La duplication d'une semaine sur l'autre est le geste le plus
utilisé d'un centre : le planning change peu d'une semaine à l'autre, et
resaisir cinquante cases chaque lundi ferait abandonner l'outil.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time, timedelta

from sqlalchemy import and_
from sqlalchemy.engine import Connection, Row

from cscom.core.clock import parse_hhmm, utc_iso
from cscom.core.enums import AuditCategory, Severity, ShiftStatus
from cscom.core.rules.shift_rules import (
    ShiftSlot,
    ShiftTypeRules,
    ShiftValidation,
    coverage_gaps,
    month_days,
    week_days,
    week_label,
    workload_by_employee,
)
from cscom.data import schema
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.data.repositories.base_repo import BaseRepository, new_uuid
from cscom.data.repositories.employee_repo import EmployeeRepository
from cscom.data.repositories.leave_repo import LeaveRequestRepository
from cscom.services.context import AppContext


class ShiftTypeRepository(BaseRepository):
    table = schema.shift_types

    def list_active(self, conn: Connection) -> list[Row]:
        stmt = self._live().where(self.table.c.is_active.is_(True))
        return list(conn.execute(stmt.order_by(self.table.c.code)).all())

    def by_code(self, conn: Connection, code: str) -> Row | None:
        return conn.execute(self._live().where(self.table.c.code == code)).one_or_none()


class ShiftAssignmentRepository(BaseRepository):
    table = schema.shift_assignments

    def between(
        self,
        conn: Connection,
        start: date,
        end: date,
        *,
        service_uuid: str | None = None,
    ) -> list[Row]:
        stmt = self._live().where(
            and_(
                self.table.c.shift_date >= start.isoformat(),
                self.table.c.shift_date <= end.isoformat(),
                self.table.c.status != ShiftStatus.CANCELLED.value,
            )
        )
        if service_uuid:
            stmt = stmt.where(self.table.c.service_uuid == service_uuid)
        return list(conn.execute(stmt.order_by(self.table.c.shift_date)).all())

    def on_day(
        self, conn: Connection, employee_uuid: str, day: date, shift_type_uuid: str
    ) -> Row | None:
        stmt = self._live().where(
            and_(
                self.table.c.employee_uuid == employee_uuid,
                self.table.c.shift_date == day.isoformat(),
                self.table.c.shift_type_uuid == shift_type_uuid,
                self.table.c.status != ShiftStatus.CANCELLED.value,
            )
        )
        return conn.execute(stmt).one_or_none()

    def for_employee_day(self, conn: Connection, employee_uuid: str, day: str) -> list[Row]:
        stmt = self._live().where(
            and_(
                self.table.c.employee_uuid == employee_uuid,
                self.table.c.shift_date == day,
                self.table.c.status != ShiftStatus.CANCELLED.value,
            )
        )
        return list(conn.execute(stmt).all())


@dataclass(frozen=True, slots=True)
class WeekGrid:
    """Tableau hebdomadaire prêt à afficher ou à imprimer (G9)."""

    days: list[date]
    employees: list[Row]
    #: (employee_uuid, jour) -> code de garde
    cells: dict[tuple[str, date], str]
    label: str
    gaps: list[tuple[date, str]]
    workload: dict[str, int]

    def code_for(self, employee_uuid: str, day: date) -> str:
        return self.cells.get((employee_uuid, day), "")


class ShiftService:
    def __init__(self, context: AppContext) -> None:
        self.ctx = context
        self.types = ShiftTypeRepository(context.write)
        self.assignments = ShiftAssignmentRepository(context.write)
        self.employees = EmployeeRepository(context.write)
        self.leaves = LeaveRequestRepository(context.write)
        self.audit = AuditRepository(context.write)

    # --- Conversion ----------------------------------------------------------

    def rules_for(self, row: Row) -> ShiftTypeRules:
        return ShiftTypeRules(
            code=row.code,
            label=row.label,
            start=_time(row.start_time),
            end=_time(row.end_time),
            crosses_midnight=bool(row.crosses_midnight),
            is_on_call=bool(row.is_on_call),
            requires_punch=bool(row.requires_punch),
            min_rest_after_min=int(row.min_rest_after_min or 0),
            colour=row.color or "#F59E0B",
        )

    def _slots(self, conn: Connection, rows: list[Row]) -> list[ShiftSlot]:
        cache: dict[str, ShiftTypeRules] = {}
        slots: list[ShiftSlot] = []
        for row in rows:
            rules = cache.get(row.shift_type_uuid)
            if rules is None:
                type_row = self.types.get(conn, row.shift_type_uuid)
                if type_row is None:
                    continue
                rules = self.rules_for(type_row)
                cache[row.shift_type_uuid] = rules
            slots.append(
                ShiftSlot(
                    employee_uuid=row.employee_uuid,
                    day=date.fromisoformat(row.shift_date),
                    rules=rules,
                )
            )
        return slots

    # --- Lecture -------------------------------------------------------------

    def week_grid(
        self,
        conn: Connection,
        any_day: date,
        *,
        service_uuid: str | None = None,
        required_codes: tuple[str, ...] = ("J", "N"),
    ) -> WeekGrid:
        """Construit le tableau de la semaine contenant ``any_day``."""
        days = week_days(any_day)
        rows = self.assignments.between(
            conn, days[0], days[-1], service_uuid=service_uuid
        )

        employees = self.employees.search(conn, service_uuid=service_uuid)
        # Ne garder que les agents soumis aux gardes, plus ceux déjà planifiés
        # (un remplacement ponctuel doit rester visible).
        planned = {row.employee_uuid for row in rows}
        employees = [
            employee
            for employee in employees
            if employee.is_shift_worker or employee.uuid in planned
        ]

        type_codes = {
            row.uuid: row.code for row in self.types.list_active(conn)
        }
        cells = {
            (row.employee_uuid, date.fromisoformat(row.shift_date)): type_codes.get(
                row.shift_type_uuid, "?"
            )
            for row in rows
        }

        slots = self._slots(conn, rows)
        return WeekGrid(
            days=days,
            employees=employees,
            cells=cells,
            label=week_label(any_day),
            gaps=coverage_gaps(days, slots, required_codes),
            workload=workload_by_employee(slots),
        )

    def month_rows(
        self, conn: Connection, year: int, month: int, *, service_uuid: str | None = None
    ) -> list[Row]:
        days = month_days(year, month)
        return self.assignments.between(
            conn, days[0], days[-1], service_uuid=service_uuid
        )

    # --- Écriture ------------------------------------------------------------

    def check(
        self, conn: Connection, employee_uuid: str, day: date, shift_type_uuid: str
    ) -> ShiftValidation:
        """Contrôle une attribution sans l'écrire."""
        from cscom.core.rules.shift_rules import validate_assignment

        type_row = self.types.get(conn, shift_type_uuid)
        if type_row is None:
            result = ShiftValidation()
            result.add_error("Type de garde inconnu.")
            return result

        rules = self.rules_for(type_row)
        window = day - timedelta(days=2), day + timedelta(days=2)
        existing = self._slots(
            conn, self.assignments.between(conn, window[0], window[1])
        )
        existing = [
            slot
            for slot in existing
            if slot.employee_uuid == employee_uuid
            and not (slot.day == day and slot.rules.code == rules.code)
        ]

        leave_days = self.leaves.approved_days_for(
            conn, employee_uuid, window[0].isoformat(), window[1].isoformat()
        )
        employee = self.employees.detail(conn, employee_uuid)

        return validate_assignment(
            ShiftSlot(employee_uuid, day, rules),
            existing,
            on_leave_days=leave_days,
            employee_name=_name(employee),
        )

    def assign(
        self,
        conn: Connection,
        employee_uuid: str,
        day: date,
        shift_type_uuid: str,
        *,
        service_uuid: str | None = None,
        force: bool = False,
    ) -> str:
        """Place une garde. ``force`` passe outre les avertissements, pas les erreurs."""
        self.ctx.require("shift.plan")

        validation = self.check(conn, employee_uuid, day, shift_type_uuid)
        if not validation.ok:
            raise ValueError(" ".join(validation.errors))
        if validation.warnings and not force:
            raise ShiftWarning(validation.warnings)

        existing = self.assignments.on_day(conn, employee_uuid, day, shift_type_uuid)
        if existing is not None:
            return existing.uuid

        type_row = self.types.require(conn, shift_type_uuid)
        rules = self.rules_for(type_row)
        begins, ends = rules.window(day)

        uuid = new_uuid()
        self.assignments.create(
            conn,
            {
                "uuid": uuid,
                "employee_uuid": employee_uuid,
                "shift_type_uuid": shift_type_uuid,
                "service_uuid": service_uuid,
                "shift_date": day.isoformat(),
                "start_at": utc_iso(begins),
                "end_at": utc_iso(ends),
                "status": ShiftStatus.PLANNED.value,
                "created_by": self.ctx.write.user_uuid,
            },
        )
        return uuid

    def unassign(
        self, conn: Connection, employee_uuid: str, day: date, shift_type_uuid: str
    ) -> bool:
        self.ctx.require("shift.plan")
        existing = self.assignments.on_day(conn, employee_uuid, day, shift_type_uuid)
        if existing is None:
            return False
        if existing.published_at:
            self.assignments.update(
                conn, existing.uuid, {"status": ShiftStatus.CANCELLED.value}
            )
        else:
            self.assignments.soft_delete(conn, existing.uuid)
        return True

    def duplicate_week(
        self,
        conn: Connection,
        source_day: date,
        target_day: date,
        *,
        service_uuid: str | None = None,
    ) -> int:
        """Recopie une semaine sur une autre. Les conflits sont ignorés en silence.

        C'est voulu : l'agent en congé la semaine suivante ne doit simplement pas
        être recopié, sans que la duplication échoue pour autant.
        """
        self.ctx.require("shift.plan")

        source_days = week_days(source_day)
        target_days = week_days(target_day)
        rows = self.assignments.between(
            conn, source_days[0], source_days[-1], service_uuid=service_uuid
        )

        copied = 0
        for row in rows:
            offset = (date.fromisoformat(row.shift_date) - source_days[0]).days
            if not 0 <= offset < len(target_days):
                continue
            new_day = target_days[offset]
            try:
                self.assign(
                    conn,
                    row.employee_uuid,
                    new_day,
                    row.shift_type_uuid,
                    service_uuid=row.service_uuid,
                    force=True,
                )
                copied += 1
            except (ValueError, ShiftWarning):
                continue

        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.SHIFT,
                action="shift.duplicate_week",
                message=(
                    f"Semaine de garde dupliquée vers {week_label(target_day)} "
                    f"({copied} garde(s))."
                ),
                severity=Severity.INFO,
                details={"copied": copied},
            ),
        )
        return copied

    def publish_week(self, conn: Connection, any_day: date) -> int:
        """Fige le planning d'une semaine : il devient opposable."""
        self.ctx.require("shift.publish")
        days = week_days(any_day)
        rows = self.assignments.between(conn, days[0], days[-1])
        stamp = utc_iso()
        for row in rows:
            if not row.published_at:
                self.assignments.update(
                    conn,
                    row.uuid,
                    {"published_at": stamp, "status": ShiftStatus.CONFIRMED.value},
                )
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.SHIFT,
                action="shift.publish",
                message=f"Planning de garde publié pour la semaine {week_label(any_day)}.",
                severity=Severity.INFO,
                details={"shifts": len(rows)},
            ),
        )
        return len(rows)

    def is_on_shift(self, conn: Connection, employee_uuid: str, day: str) -> bool:
        return bool(self.assignments.for_employee_day(conn, employee_uuid, day))


class ShiftWarning(Exception):
    """Attribution possible, mais qui mérite une confirmation humaine."""

    def __init__(self, warnings: list[str]) -> None:
        super().__init__(" ".join(warnings))
        self.warnings = warnings


def _time(value: str | None) -> time:
    if not value:
        return time(0, 0)
    try:
        return parse_hhmm(value)
    except ValueError:
        return time(0, 0)


def _name(employee: Row | None) -> str:
    if employee is None:
        return "Cet agent"
    return f"{employee.last_name.upper()} {employee.first_name}"

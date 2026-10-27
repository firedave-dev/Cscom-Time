"""Statistiques de présence, par employé et pour le centre.

Toutes les périodes demandées (journalière à annuelle) passent par la même
fonction : on lui donne deux dates, elle rend un bilan. Les « vues
hebdomadaire, mensuelle, trimestrielle » ne sont que des bornes différentes —
les multiplier en code aurait multiplié les occasions de diverger.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import StrEnum

from sqlalchemy import and_, func, select
from sqlalchemy.engine import Connection, Row

from cscom.core.clock import local_today
from cscom.core.enums import DayStatus, EmployeeStatus, LeaveStatus
from cscom.data import schema
from cscom.data.repositories.attendance_repo import AttendanceDayRepository
from cscom.data.repositories.employee_repo import EmployeeRepository
from cscom.services.context import AppContext


class Period(StrEnum):
    DAY = "DAY"
    WEEK = "WEEK"
    MONTH = "MONTH"
    QUARTER = "QUARTER"
    SEMESTER = "SEMESTER"
    YEAR = "YEAR"

    @property
    def label(self) -> str:
        return {
            Period.DAY: "Journée",
            Period.WEEK: "Semaine",
            Period.MONTH: "Mois",
            Period.QUARTER: "Trimestre",
            Period.SEMESTER: "Semestre",
            Period.YEAR: "Année",
        }[self]

    def bounds(self, reference: date | None = None) -> tuple[date, date]:
        """Bornes de la période contenant ``reference``."""
        day = reference or local_today()

        if self is Period.DAY:
            return day, day
        if self is Period.WEEK:
            start = day - timedelta(days=day.isoweekday() - 1)
            return start, start + timedelta(days=6)
        if self is Period.MONTH:
            start = day.replace(day=1)
            end = (start.replace(year=start.year + (start.month == 12),
                                 month=(start.month % 12) + 1, day=1)
                   - timedelta(days=1))
            return start, end
        if self is Period.QUARTER:
            first_month = 3 * ((day.month - 1) // 3) + 1
            start = date(day.year, first_month, 1)
            end_month = first_month + 2
            end = (date(day.year + (end_month == 12), (end_month % 12) + 1, 1)
                   - timedelta(days=1))
            return start, end
        if self is Period.SEMESTER:
            first_month = 1 if day.month <= 6 else 7
            start = date(day.year, first_month, 1)
            end = date(day.year, 6, 30) if first_month == 1 else date(day.year, 12, 31)
            return start, end
        return date(day.year, 1, 1), date(day.year, 12, 31)

    def label_for(self, reference: date | None = None) -> str:
        start, end = self.bounds(reference)
        if self is Period.DAY:
            return f"{start:%d/%m/%Y}"
        if self is Period.YEAR:
            return f"Année {start.year}"
        return f"du {start:%d/%m/%Y} au {end:%d/%m/%Y}"


@dataclass(slots=True)
class EmployeeStats:
    """Bilan d'un employé sur une période."""

    employee_uuid: str
    name: str
    matricule: str
    service: str = ""
    position: str = ""
    expected_days: int = 0
    present_days: int = 0
    late_days: int = 0
    absent_justified: int = 0
    absent_unjustified: int = 0
    leave_days: int = 0
    shift_days: int = 0
    incomplete_days: int = 0
    late_minutes: int = 0
    worked_minutes: int = 0
    overtime_minutes: int = 0

    @property
    def attendance_rate(self) -> float:
        """Taux de présence : jours présents sur jours attendus."""
        if self.expected_days <= 0:
            return 0.0
        return round(100.0 * self.present_days / self.expected_days, 1)

    @property
    def punctuality_rate(self) -> float:
        """Part des journées présentes sans retard."""
        if self.present_days <= 0:
            return 0.0
        on_time = self.present_days - self.late_days
        return round(100.0 * on_time / self.present_days, 1)

    @property
    def worked_hours(self) -> float:
        return round(self.worked_minutes / 60, 1)


@dataclass(slots=True)
class CentreStats:
    """Bilan global du centre sur une période."""

    start: date
    end: date
    headcount: int = 0
    employees: list[EmployeeStats] = field(default_factory=list)
    by_service: dict[str, dict[str, float]] = field(default_factory=dict)
    pending_leaves: int = 0
    open_incidents: int = 0

    @property
    def attendance_rate(self) -> float:
        expected = sum(stat.expected_days for stat in self.employees)
        present = sum(stat.present_days for stat in self.employees)
        return round(100.0 * present / expected, 1) if expected else 0.0

    @property
    def total_late_minutes(self) -> int:
        return sum(stat.late_minutes for stat in self.employees)

    @property
    def total_unjustified(self) -> int:
        return sum(stat.absent_unjustified for stat in self.employees)

    @property
    def total_leave_days(self) -> int:
        return sum(stat.leave_days for stat in self.employees)

    def most_late(self, limit: int = 5) -> list[EmployeeStats]:
        return sorted(
            (stat for stat in self.employees if stat.late_minutes),
            key=lambda stat: stat.late_minutes,
            reverse=True,
        )[:limit]

    def most_absent(self, limit: int = 5) -> list[EmployeeStats]:
        return sorted(
            (stat for stat in self.employees if stat.absent_unjustified),
            key=lambda stat: stat.absent_unjustified,
            reverse=True,
        )[:limit]


class StatsService:
    def __init__(self, context: AppContext) -> None:
        self.ctx = context
        self.employees = EmployeeRepository(context.write)
        self.days = AttendanceDayRepository(context.device.uuid)

    # --- Par employé ---------------------------------------------------------

    def for_employee(
        self, conn: Connection, employee: Row, start: date, end: date
    ) -> EmployeeStats:
        rows = self.days.for_employee(
            conn, employee.uuid, start.isoformat(), end.isoformat()
        )
        stats = EmployeeStats(
            employee_uuid=employee.uuid,
            name=f"{employee.last_name.upper()} {employee.first_name}",
            matricule=employee.matricule,
            service=getattr(employee, "service_name", "") or "",
            position=getattr(employee, "position_title", "") or "",
        )

        for row in rows:
            status = DayStatus(row.day_status)
            stats.late_minutes += int(row.late_minutes or 0)
            stats.worked_minutes += int(row.worked_minutes or 0)
            stats.overtime_minutes += int(row.overtime_minutes or 0)

            # Repos et fériés ne sont pas des jours attendus : les compter
            # ferait chuter artificiellement tous les taux de présence.
            if status in (DayStatus.REST_DAY, DayStatus.HOLIDAY):
                continue

            stats.expected_days += 1
            if status.counts_as_present:
                stats.present_days += 1
            if status is DayStatus.LATE:
                stats.late_days += 1
            elif status is DayStatus.ABSENT_JUSTIFIED:
                stats.absent_justified += 1
            elif status is DayStatus.ABSENT_UNJUSTIFIED:
                stats.absent_unjustified += 1
            elif status is DayStatus.ON_LEAVE:
                stats.leave_days += 1
            elif status is DayStatus.SHIFT:
                stats.shift_days += 1
            elif status is DayStatus.INCOMPLETE:
                stats.incomplete_days += 1

        return stats

    # --- Centre --------------------------------------------------------------

    def for_centre(
        self,
        conn: Connection,
        start: date,
        end: date,
        *,
        service_uuid: str | None = None,
    ) -> CentreStats:
        employees = self.employees.search(
            conn,
            service_uuid=service_uuid,
            statuses=[EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE],
        )
        result = CentreStats(start=start, end=end, headcount=len(employees))
        result.employees = [
            self.for_employee(conn, employee, start, end) for employee in employees
        ]

        for stat in result.employees:
            bucket = result.by_service.setdefault(
                stat.service or "Sans service",
                {"expected": 0.0, "present": 0.0, "late": 0.0, "headcount": 0.0},
            )
            bucket["expected"] += stat.expected_days
            bucket["present"] += stat.present_days
            bucket["late"] += stat.late_minutes
            bucket["headcount"] += 1

        result.pending_leaves = conn.execute(
            select(func.count())
            .select_from(schema.leave_requests)
            .where(
                and_(
                    schema.leave_requests.c.deleted_at.is_(None),
                    schema.leave_requests.c.status == LeaveStatus.PENDING.value,
                )
            )
        ).scalar_one()

        result.open_incidents = conn.execute(
            select(func.count())
            .select_from(schema.incidents)
            .where(
                and_(
                    schema.incidents.c.deleted_at.is_(None),
                    schema.incidents.c.status == "OPEN",
                )
            )
        ).scalar_one()

        return result

    # --- Séries pour les graphiques ------------------------------------------

    def daily_series(
        self, conn: Connection, start: date, end: date
    ) -> list[tuple[date, int, int, int]]:
        """(jour, présents, retards, absents) pour tracer une tendance."""
        stmt = (
            select(
                schema.attendance_days.c.work_date,
                schema.attendance_days.c.day_status,
                func.count(),
            )
            .where(
                and_(
                    schema.attendance_days.c.work_date >= start.isoformat(),
                    schema.attendance_days.c.work_date <= end.isoformat(),
                )
            )
            .group_by(
                schema.attendance_days.c.work_date, schema.attendance_days.c.day_status
            )
        )

        buckets: dict[date, list[int]] = {}
        for work_date, status, count in conn.execute(stmt).all():
            day = date.fromisoformat(work_date)
            slot = buckets.setdefault(day, [0, 0, 0])
            if status in (DayStatus.PRESENT.value, DayStatus.SHIFT.value):
                slot[0] += count
            elif status == DayStatus.LATE.value:
                slot[0] += count
                slot[1] += count
            elif status in (
                DayStatus.ABSENT_UNJUSTIFIED.value,
                DayStatus.ABSENT_JUSTIFIED.value,
            ):
                slot[2] += count

        return [
            (day, values[0], values[1], values[2])
            for day, values in sorted(buckets.items())
        ]

    def today_snapshot(self, conn: Connection) -> dict[str, int]:
        """Chiffres du jour pour le tableau de bord."""
        today = local_today().isoformat()
        rows = self.days.for_day(conn, today)
        snapshot = {
            "present": 0,
            "late": 0,
            "absent": 0,
            "leave": 0,
            "incomplete": 0,
            "expected": 0,
        }
        for row in rows:
            status = DayStatus(row.day_status)
            if status in (DayStatus.REST_DAY, DayStatus.HOLIDAY):
                continue
            snapshot["expected"] += 1
            if status.counts_as_present:
                snapshot["present"] += 1
            if status is DayStatus.LATE:
                snapshot["late"] += 1
            elif status in (
                DayStatus.ABSENT_UNJUSTIFIED,
                DayStatus.ABSENT_JUSTIFIED,
            ):
                snapshot["absent"] += 1
            elif status is DayStatus.ON_LEAVE:
                snapshot["leave"] += 1
            elif status is DayStatus.INCOMPLETE:
                snapshot["incomplete"] += 1
        return snapshot

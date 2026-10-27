"""Dépôts des congés : types, demandes, journal des soldes, absences, fériés.

``leave_ledger`` est en **ajout seul** : le solde n'est jamais un nombre stocké
qu'on modifie, mais la somme d'un journal. Un « dernier qui écrit gagne » lors
d'une synchronisation ne peut donc pas faire disparaître des jours de congé.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import and_, func, select
from sqlalchemy.engine import Connection, Row

from cscom.constants import LEAVE_REF_FORMAT
from cscom.core.enums import LeaveLedgerEntry, LeaveStatus
from cscom.data import schema
from cscom.data.repositories.base_repo import BaseRepository, new_uuid


class LeaveTypeRepository(BaseRepository):
    table = schema.leave_types

    def list_active(self, conn: Connection) -> list[Row]:
        stmt = self._live().where(self.table.c.is_active.is_(True))
        return list(conn.execute(stmt.order_by(self.table.c.display_order)).all())

    def by_code(self, conn: Connection, code: str) -> Row | None:
        return conn.execute(self._live().where(self.table.c.code == code)).one_or_none()


class LeaveRequestRepository(BaseRepository):
    table = schema.leave_requests

    def next_reference(self, conn: Connection, year: int) -> str:
        prefix = LEAVE_REF_FORMAT.format(year=year, seq=0)[:-4]
        count = conn.execute(
            select(func.count())
            .select_from(self.table)
            .where(self.table.c.reference.like(f"{prefix}%"))
        ).scalar_one()
        return LEAVE_REF_FORMAT.format(year=year, seq=count + 1)

    def for_employee(
        self, conn: Connection, employee_uuid: str, *, year: int | None = None
    ) -> list[Row]:
        stmt = self._live().where(self.table.c.employee_uuid == employee_uuid)
        if year:
            stmt = stmt.where(self.table.c.start_date.between(f"{year}-01-01", f"{year}-12-31"))
        return list(conn.execute(stmt.order_by(self.table.c.start_date.desc())).all())

    def blocking_for_employee(self, conn: Connection, employee_uuid: str) -> list[Row]:
        """Demandes qui empêchent d'en poser une nouvelle sur les mêmes dates."""
        stmt = self._live().where(
            and_(
                self.table.c.employee_uuid == employee_uuid,
                self.table.c.status.in_(
                    (LeaveStatus.PENDING.value, LeaveStatus.APPROVED.value, LeaveStatus.TAKEN.value)
                ),
            )
        )
        return list(conn.execute(stmt).all())

    def pending(self, conn: Connection) -> list[Row]:
        stmt = self._live().where(self.table.c.status == LeaveStatus.PENDING.value)
        return list(conn.execute(stmt.order_by(self.table.c.start_date)).all())

    def count_pending(self, conn: Connection) -> int:
        return conn.execute(
            select(func.count())
            .select_from(self.table)
            .where(
                and_(
                    self.table.c.deleted_at.is_(None),
                    self.table.c.status == LeaveStatus.PENDING.value,
                )
            )
        ).scalar_one()

    def overlapping_period(
        self, conn: Connection, start: str, end: str, *, approved_only: bool = True
    ) -> list[Row]:
        statuses = (
            (LeaveStatus.APPROVED.value, LeaveStatus.TAKEN.value)
            if approved_only
            else (
                LeaveStatus.APPROVED.value,
                LeaveStatus.TAKEN.value,
                LeaveStatus.PENDING.value,
            )
        )
        stmt = self._live().where(
            and_(
                self.table.c.status.in_(statuses),
                self.table.c.start_date <= end,
                self.table.c.end_date >= start,
            )
        )
        return list(conn.execute(stmt).all())

    def approved_days_for(
        self, conn: Connection, employee_uuid: str, start: str, end: str
    ) -> set[date]:
        """Jours effectivement couverts par un congé validé, pour le calendrier."""
        from datetime import timedelta

        covered: set[date] = set()
        stmt = self._live().where(
            and_(
                self.table.c.employee_uuid == employee_uuid,
                self.table.c.status.in_(
                    (LeaveStatus.APPROVED.value, LeaveStatus.TAKEN.value)
                ),
                self.table.c.start_date <= end,
                self.table.c.end_date >= start,
            )
        )
        for row in conn.execute(stmt).all():
            cursor = date.fromisoformat(row.start_date)
            last = date.fromisoformat(row.end_date)
            while cursor <= last:
                covered.add(cursor)
                cursor += timedelta(days=1)
        return covered


class LeaveLedgerRepository(BaseRepository):
    """Journal des mouvements de solde. Aucune ligne n'est jamais modifiée."""

    table = schema.leave_ledger

    def add(
        self,
        conn: Connection,
        *,
        employee_uuid: str,
        leave_type_uuid: str,
        year: int,
        entry_type: LeaveLedgerEntry,
        days: float,
        effective_date: str,
        note: str | None = None,
        leave_request_uuid: str | None = None,
    ) -> str:
        uuid = new_uuid()
        self.create(
            conn,
            {
                "uuid": uuid,
                "employee_uuid": employee_uuid,
                "leave_type_uuid": leave_type_uuid,
                "period_year": year,
                "entry_type": entry_type.value,
                "days_delta": days,
                "effective_date": effective_date,
                "leave_request_uuid": leave_request_uuid,
                "note": note,
                "created_by": self.ctx.user_uuid,
            },
        )
        return uuid

    def entries(
        self, conn: Connection, employee_uuid: str, leave_type_uuid: str, year: int
    ) -> list[Row]:
        stmt = self._live().where(
            and_(
                self.table.c.employee_uuid == employee_uuid,
                self.table.c.leave_type_uuid == leave_type_uuid,
                self.table.c.period_year == year,
            )
        )
        return list(conn.execute(stmt.order_by(self.table.c.effective_date)).all())

    def totals(
        self, conn: Connection, employee_uuid: str, leave_type_uuid: str, year: int
    ) -> dict[str, float]:
        """Somme des mouvements par nature. C'est *la* définition du solde."""
        stmt = (
            select(self.table.c.entry_type, func.sum(self.table.c.days_delta))
            .where(
                and_(
                    self.table.c.employee_uuid == employee_uuid,
                    self.table.c.leave_type_uuid == leave_type_uuid,
                    self.table.c.period_year == year,
                    self.table.c.deleted_at.is_(None),
                )
            )
            .group_by(self.table.c.entry_type)
        )
        return {row[0]: float(row[1] or 0.0) for row in conn.execute(stmt).all()}

    def has_accrual_for(
        self, conn: Connection, employee_uuid: str, leave_type_uuid: str, year: int
    ) -> bool:
        stmt = select(func.count()).select_from(self.table).where(
            and_(
                self.table.c.employee_uuid == employee_uuid,
                self.table.c.leave_type_uuid == leave_type_uuid,
                self.table.c.period_year == year,
                self.table.c.entry_type == LeaveLedgerEntry.ACCRUAL.value,
                self.table.c.deleted_at.is_(None),
            )
        )
        return conn.execute(stmt).scalar_one() > 0


class AbsenceRepository(BaseRepository):
    table = schema.absences

    def for_employee(self, conn: Connection, employee_uuid: str) -> list[Row]:
        stmt = self._live().where(self.table.c.employee_uuid == employee_uuid)
        return list(conn.execute(stmt.order_by(self.table.c.absence_date.desc())).all())

    def unjustified(self, conn: Connection, *, since: str | None = None) -> list[Row]:
        stmt = self._live().where(self.table.c.is_justified.is_(False))
        if since:
            stmt = stmt.where(self.table.c.absence_date >= since)
        return list(conn.execute(stmt.order_by(self.table.c.absence_date.desc())).all())

    def on_date(self, conn: Connection, employee_uuid: str, day: str) -> Row | None:
        stmt = self._live().where(
            and_(
                self.table.c.employee_uuid == employee_uuid,
                self.table.c.absence_date == day,
            )
        )
        return conn.execute(stmt).one_or_none()


class HolidayRepository(BaseRepository):
    table = schema.holidays

    def for_year(self, conn: Connection, year: int) -> set[date]:
        """Jours fériés de l'année, récurrents compris."""
        days: set[date] = set()
        for row in conn.execute(self._live()).all():
            try:
                original = date.fromisoformat(row.holiday_date)
            except ValueError:
                continue
            if row.is_recurring:
                try:
                    days.add(date(year, original.month, original.day))
                except ValueError:  # 29 février d'une année non bissextile
                    continue
            elif original.year == year:
                days.add(original)
        return days

    def list_all_sorted(self, conn: Connection) -> list[Row]:
        return list(conn.execute(self._live().order_by(self.table.c.holiday_date)).all())

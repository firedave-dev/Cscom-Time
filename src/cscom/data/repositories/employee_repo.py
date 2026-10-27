"""Dépôt des employés, services, fonctions et badges."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import Select, and_, func, insert, or_, select, update
from sqlalchemy.engine import Connection, Row

from cscom.constants import MATRICULE_FORMAT, MATRICULE_PREFIX
from cscom.core.clock import utc_iso
from cscom.core.enums import EmployeeStatus
from cscom.data import schema
from cscom.data.repositories.base_repo import BaseRepository, WriteContext

_MATRICULE_RE = re.compile(rf"^{MATRICULE_PREFIX}-(\d{{4}})-(\d{{3,}})$")


class ServiceRepository(BaseRepository):
    table = schema.services

    def list_active(self, conn: Connection) -> list[Row]:
        return list(
            conn.execute(
                self._live()
                .where(self.table.c.is_active.is_(True))
                .order_by(self.table.c.display_order, self.table.c.name)
            ).all()
        )

    def by_code(self, conn: Connection, code: str) -> Row | None:
        return conn.execute(self._live().where(self.table.c.code == code)).one_or_none()

    def next_code(self, conn: Connection, name: str) -> str:
        """Code court dérivé du nom, pour un service saisi via « Autre »."""
        base = re.sub(r"[^A-Z]", "", name.upper())[:5] or "SRV"
        existing = {row.code for row in self.list_all(conn)}
        if base not in existing:
            return base
        suffix = 2
        while f"{base}{suffix}" in existing:
            suffix += 1
        return f"{base}{suffix}"


class PositionRepository(BaseRepository):
    table = schema.positions

    def list_active(self, conn: Connection) -> list[Row]:
        return list(
            conn.execute(
                self._live()
                .where(self.table.c.is_active.is_(True))
                .order_by(self.table.c.category, self.table.c.title)
            ).all()
        )

    def by_code(self, conn: Connection, code: str) -> Row | None:
        return conn.execute(self._live().where(self.table.c.code == code)).one_or_none()

    def next_code(self, conn: Connection, title: str) -> str:
        base = re.sub(r"[^A-Z]", "", title.upper())[:7] or "POSTE"
        existing = {row.code for row in self.list_all(conn)}
        if base not in existing:
            return base
        suffix = 2
        while f"{base}{suffix}" in existing:
            suffix += 1
        return f"{base}{suffix}"


class EmployeeRepository(BaseRepository):
    table = schema.employees

    # --- Matricule -----------------------------------------------------------

    def next_matricule(self, conn: Connection, year: int) -> str:
        """Prochain matricule libre pour l'année (décision D3).

        Le compteur repart de 1 chaque année. On balaie les matricules existants
        plutôt que de tenir un compteur en base : un compteur se désynchronise
        dès que deux postes créent un employé hors ligne, alors que le balayage
        reflète toujours ce que ce poste connaît.

        Cela ne suffit pas pour autant : deux postes hors ligne au même moment
        attribueront tous deux le premier numéro libre *de leur base*. La
        collision est rattrapée à la réception, dans
        ``SyncEngine._resolve_matricule_clash`` — sans quoi l'employé du second
        poste serait rejeté par la contrainte d'unicité, donc perdu.
        """
        rows = conn.execute(select(self.table.c.matricule)).scalars().all()
        highest = 0
        for value in rows:
            match = _MATRICULE_RE.match(value or "")
            if match and int(match.group(1)) == year:
                highest = max(highest, int(match.group(2)))
        return MATRICULE_FORMAT.format(prefix=MATRICULE_PREFIX, year=year, seq=highest + 1)

    def matricule_taken(
        self, conn: Connection, matricule: str, *, ignore_uuid: str | None = None
    ) -> bool:
        stmt = self._live().where(self.table.c.matricule == matricule)
        if ignore_uuid:
            stmt = stmt.where(self.table.c.uuid != ignore_uuid)
        return conn.execute(stmt).first() is not None

    # --- Recherche -----------------------------------------------------------

    def search(
        self,
        conn: Connection,
        *,
        text_query: str | None = None,
        service_uuid: str | None = None,
        position_uuid: str | None = None,
        statuses: list[EmployeeStatus] | None = None,
        shift_workers_only: bool = False,
        limit: int | None = None,
    ) -> list[Row]:
        """Recherche pour la liste du personnel, avec service et fonction joints."""
        stmt: Select = (
            select(
                self.table,
                schema.services.c.name.label("service_name"),
                schema.services.c.code.label("service_code"),
                schema.positions.c.title.label("position_title"),
                schema.employee_badges.c.badge_code.label("badge_code"),
                schema.employee_badges.c.serial.label("badge_serial"),
                func.count(schema.face_encodings.c.uuid).label("face_count"),
            )
            .select_from(self.table)
            .outerjoin(schema.services, schema.services.c.uuid == self.table.c.service_uuid)
            .outerjoin(schema.positions, schema.positions.c.uuid == self.table.c.position_uuid)
            .outerjoin(
                schema.employee_badges,
                (schema.employee_badges.c.employee_uuid == self.table.c.uuid)
                & (schema.employee_badges.c.is_active.is_(True)),
            )
            .outerjoin(
                schema.face_encodings,
                (schema.face_encodings.c.employee_uuid == self.table.c.uuid)
                & (schema.face_encodings.c.is_active.is_(True))
                & (schema.face_encodings.c.deleted_at.is_(None)),
            )
            .where(self.table.c.deleted_at.is_(None))
            .group_by(self.table.c.uuid)
        )

        if text_query:
            pattern = f"%{text_query.strip()}%"
            stmt = stmt.where(
                or_(
                    self.table.c.last_name.like(pattern),
                    self.table.c.first_name.like(pattern),
                    self.table.c.matricule.like(pattern),
                    self.table.c.phone.like(pattern),
                )
            )
        if service_uuid:
            stmt = stmt.where(self.table.c.service_uuid == service_uuid)
        if position_uuid:
            stmt = stmt.where(self.table.c.position_uuid == position_uuid)
        if statuses:
            stmt = stmt.where(self.table.c.status.in_([s.value for s in statuses]))
        if shift_workers_only:
            stmt = stmt.where(self.table.c.is_shift_worker.is_(True))

        stmt = stmt.order_by(self.table.c.last_name, self.table.c.first_name)
        if limit:
            stmt = stmt.limit(limit)
        return list(conn.execute(stmt).all())

    def detail(self, conn: Connection, uuid: str) -> Row | None:
        rows = self.search(conn, limit=None)
        for row in rows:
            if row.uuid == uuid:
                return row
        return None

    def count_by_status(self, conn: Connection) -> dict[str, int]:
        rows = conn.execute(
            select(self.table.c.status, func.count())
            .where(self.table.c.deleted_at.is_(None))
            .group_by(self.table.c.status)
        ).all()
        return {status: count for status, count in rows}

    def count_by_service(self, conn: Connection) -> list[Row]:
        return list(
            conn.execute(
                select(
                    schema.services.c.uuid,
                    schema.services.c.name,
                    func.count(self.table.c.uuid).label("headcount"),
                )
                .select_from(schema.services)
                .outerjoin(
                    self.table,
                    (self.table.c.service_uuid == schema.services.c.uuid)
                    & (self.table.c.deleted_at.is_(None))
                    & (self.table.c.status == EmployeeStatus.ACTIVE.value),
                )
                .where(schema.services.c.deleted_at.is_(None))
                .group_by(schema.services.c.uuid)
                .order_by(schema.services.c.display_order)
            ).all()
        )


class BadgeRepository(BaseRepository):
    table = schema.employee_badges

    def active_for(self, conn: Connection, employee_uuid: str) -> Row | None:
        return conn.execute(
            self._live().where(
                (self.table.c.employee_uuid == employee_uuid)
                & (self.table.c.is_active.is_(True))
            )
        ).one_or_none()

    def by_code(self, conn: Connection, badge_code: str) -> Row | None:
        """Recherche d'un badge scanné. Inclut les badges révoqués.

        On veut distinguer « badge inconnu » (jamais émis, donc suspect) de
        « badge révoqué » (l'employé présente son ancien badge) : les deux cas
        n'appellent ni le même message ni le même niveau d'alerte.
        """
        return conn.execute(
            select(self.table).where(self.table.c.badge_code == badge_code)
        ).one_or_none()

    def history_for(self, conn: Connection, employee_uuid: str) -> list[Row]:
        return list(
            conn.execute(
                select(self.table)
                .where(self.table.c.employee_uuid == employee_uuid)
                .order_by(self.table.c.serial.desc())
            ).all()
        )

    def next_serial(self, conn: Connection, employee_uuid: str) -> int:
        highest = conn.execute(
            select(func.max(self.table.c.serial)).where(
                self.table.c.employee_uuid == employee_uuid
            )
        ).scalar()
        return int(highest or 0) + 1

    def revoke_active(
        self,
        conn: Connection,
        employee_uuid: str,
        *,
        reason: str,
        note: str | None,
    ) -> str | None:
        """Révoque le badge en cours. À faire avant d'en émettre un nouveau."""
        current = self.active_for(conn, employee_uuid)
        if current is None:
            return None
        self.update(
            conn,
            current.uuid,
            {
                "is_active": False,
                "revoked_at": utc_iso(),
                "revoked_by": self.ctx.user_uuid,
                "revoke_reason": reason,
                "revoke_note": note,
            },
        )
        return current.uuid

    def mark_printed(self, conn: Connection, badge_uuid: str) -> None:
        conn.execute(
            update(self.table)
            .where(self.table.c.uuid == badge_uuid)
            .values(printed_count=self.table.c.printed_count + 1, updated_at=utc_iso())
        )


class FaceEncodingRepository(BaseRepository):
    table = schema.face_encodings

    def active_for(self, conn: Connection, employee_uuid: str) -> list[Row]:
        return list(
            conn.execute(
                self._live().where(
                    (self.table.c.employee_uuid == employee_uuid)
                    & (self.table.c.is_active.is_(True))
                )
            ).all()
        )

    def all_active(self, conn: Connection) -> list[Row]:
        """Tous les encodages actifs, pour le chargement en mémoire du kiosque."""
        return list(conn.execute(self._live().where(self.table.c.is_active.is_(True))).all())

    def employees_with_face(self, conn: Connection) -> set[str]:
        """Employés disposant d'au moins un visage de référence.

        Sert à signaler dans la liste du personnel ceux qui ne pourront pas
        pointer tant qu'on ne les aura pas enregistrés.
        """
        stmt = select(self.table.c.employee_uuid).where(
            and_(self.table.c.is_active.is_(True), self.table.c.deleted_at.is_(None))
        )
        return set(conn.execute(stmt).scalars().all())

    def deactivate_all_for(self, conn: Connection, employee_uuid: str) -> int:
        rows = self.active_for(conn, employee_uuid)
        for row in rows:
            self.update(conn, row.uuid, {"is_active": False})
        return len(rows)


class EmployeeScheduleRepository(BaseRepository):
    table = schema.employee_schedules

    def current_for(self, conn: Connection, employee_uuid: str, on_date: str) -> Row | None:
        return conn.execute(
            self._live()
            .where(
                (self.table.c.employee_uuid == employee_uuid)
                & (self.table.c.valid_from <= on_date)
                & (
                    self.table.c.valid_to.is_(None)
                    | (self.table.c.valid_to >= on_date)
                )
            )
            .order_by(self.table.c.valid_from.desc())
        ).first()

    def assign(
        self,
        conn: Connection,
        employee_uuid: str,
        schedule_uuid: str,
        valid_from: str,
        reason: str | None = None,
    ) -> str:
        """Affecte un horaire en clôturant le précédent.

        L'historique est conservé : un rapport portant sur un mois passé doit
        être recalculé avec l'horaire qui s'appliquait à l'époque, pas avec
        l'horaire actuel.
        """
        previous = conn.execute(
            self._live()
            .where(
                (self.table.c.employee_uuid == employee_uuid)
                & (self.table.c.valid_to.is_(None))
            )
            .order_by(self.table.c.valid_from.desc())
        ).first()
        if previous is not None:
            self.update(conn, previous.uuid, {"valid_to": valid_from})

        return self.create(
            conn,
            {
                "employee_uuid": employee_uuid,
                "schedule_uuid": schedule_uuid,
                "valid_from": valid_from,
                "valid_to": None,
                "reason": reason,
            },
        )


class ScheduleRepository(BaseRepository):
    table = schema.work_schedules

    def default_schedule(self, conn: Connection) -> Row | None:
        return conn.execute(
            self._live().where(self.table.c.is_default.is_(True))
        ).first()

    def days_for(self, conn: Connection, schedule_uuid: str) -> list[Row]:
        return list(
            conn.execute(
                select(schema.work_schedule_days)
                .where(
                    (schema.work_schedule_days.c.schedule_uuid == schedule_uuid)
                    & (schema.work_schedule_days.c.deleted_at.is_(None))
                )
                .order_by(schema.work_schedule_days.c.weekday)
            ).all()
        )

    def create_with_days(
        self, conn: Connection, values: dict[str, Any], days: list[dict[str, Any]]
    ) -> str:
        schedule_uuid = self.create(conn, values)
        day_repo = BaseRepository(self.ctx)
        day_repo.table = schema.work_schedule_days
        for day in days:
            day_repo.create(conn, {**day, "schedule_uuid": schedule_uuid})
        return schedule_uuid


def insert_holiday(conn: Connection, ctx: WriteContext, values: dict[str, Any]) -> str:
    repo = BaseRepository(ctx)
    repo.table = schema.holidays
    return repo.create(conn, values)


def list_holidays(conn: Connection, year: int) -> list[Row]:
    return list(
        conn.execute(
            select(schema.holidays)
            .where(
                schema.holidays.c.deleted_at.is_(None)
                & schema.holidays.c.holiday_date.like(f"{year}-%")
            )
            .order_by(schema.holidays.c.holiday_date)
        ).all()
    )


def ensure_service(conn: Connection, ctx: WriteContext, name: str) -> str:
    """Renvoie l'uuid d'un service, en le créant s'il n'existe pas.

    Sert à l'option « Autre » des formulaires : l'utilisateur tape un nom, le
    service est créé au passage sans écran supplémentaire.
    """
    repo = ServiceRepository(ctx)
    cleaned = name.strip()
    for row in repo.list_all(conn):
        if row.name.casefold() == cleaned.casefold():
            return row.uuid
    return repo.create(
        conn,
        {
            "code": repo.next_code(conn, cleaned),
            "name": cleaned,
            "has_night_shift": False,
            "display_order": 99,
            "is_active": True,
        },
    )


def ensure_position(conn: Connection, ctx: WriteContext, title: str) -> str:
    repo = PositionRepository(ctx)
    cleaned = title.strip()
    for row in repo.list_all(conn):
        if row.title.casefold() == cleaned.casefold():
            return row.uuid
    return repo.create(
        conn,
        {
            "code": repo.next_code(conn, cleaned),
            "title": cleaned,
            "category": None,
            "is_active": True,
        },
    )


__all__ = [
    "BadgeRepository",
    "EmployeeRepository",
    "EmployeeScheduleRepository",
    "FaceEncodingRepository",
    "PositionRepository",
    "ScheduleRepository",
    "ServiceRepository",
    "ensure_position",
    "ensure_service",
    "insert",
    "insert_holiday",
    "list_holidays",
]

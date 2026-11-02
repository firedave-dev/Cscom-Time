"""Dépôts du pointage : événements, journées calculées, incidents, visages.

``attendance_events`` est en **ajout seul**. On n'y modifie jamais une ligne :
corriger un pointage consiste à en insérer un nouveau qui remplace le précédent
(``supersedes_uuid``), l'ancien passant en ``SUPERSEDED``. C'est ce qui rend la
synchronisation sans conflit et l'historique inattaquable.
"""

from __future__ import annotations

from datetime import date, datetime, time

from sqlalchemy import and_, func, insert, select, update
from sqlalchemy.engine import Connection, Row

from cscom.core.clock import ensure_local, local_now, utc_iso
from cscom.core.enums import (
    AnomalyCode,
    IncidentStatus,
    PunchMethod,
    PunchStatus,
    PunchType,
)
from cscom.core.rules.attendance_rules import PunchEvent
from cscom.data import schema
from cscom.data.repositories.base_repo import BaseRepository, new_uuid


class AttendanceRepository(BaseRepository):
    table = schema.attendance_events

    # --- Lecture -------------------------------------------------------------

    def events_for_day(
        self, conn: Connection, employee_uuid: str, work_date: str
    ) -> list[Row]:
        stmt = (
            self._live()
            .where(
                and_(
                    self.table.c.employee_uuid == employee_uuid,
                    self.table.c.work_date == work_date,
                )
            )
            .order_by(self.table.c.event_time)
        )
        return list(conn.execute(stmt).all())

    def rule_events_for_day(
        self, conn: Connection, employee_uuid: str, work_date: str
    ) -> list[PunchEvent]:
        """Événements convertis pour le moteur de règles, qui ignore la base."""
        events: list[PunchEvent] = []
        for row in self.events_for_day(conn, employee_uuid, work_date):
            moment = _parse_local(row.local_time)
            if moment is None:
                continue
            events.append(
                PunchEvent(
                    event_type=PunchType(row.event_type),
                    local_time=moment,
                    is_valid=row.status == PunchStatus.VALID.value,
                )
            )
        return events

    def last_event(self, conn: Connection, employee_uuid: str) -> Row | None:
        stmt = (
            self._live()
            .where(
                and_(
                    self.table.c.employee_uuid == employee_uuid,
                    self.table.c.status == PunchStatus.VALID.value,
                )
            )
            .order_by(self.table.c.event_time.desc())
            .limit(1)
        )
        return conn.execute(stmt).one_or_none()

    def day_range(
        self, conn: Connection, start: str, end: str, *, employee_uuid: str | None = None
    ) -> list[Row]:
        stmt = self._live().where(
            and_(self.table.c.work_date >= start, self.table.c.work_date <= end)
        )
        if employee_uuid:
            stmt = stmt.where(self.table.c.employee_uuid == employee_uuid)
        return list(conn.execute(stmt.order_by(self.table.c.event_time)).all())

    def anomalies(self, conn: Connection, *, limit: int = 200) -> list[Row]:
        stmt = (
            self._live()
            .where(self.table.c.anomaly_code.is_not(None))
            .order_by(self.table.c.event_time.desc())
            .limit(limit)
        )
        return list(conn.execute(stmt).all())

    def count_for_day(self, conn: Connection, work_date: str) -> dict[str, int]:
        stmt = (
            select(self.table.c.event_type, func.count())
            .where(
                and_(
                    self.table.c.work_date == work_date,
                    self.table.c.status == PunchStatus.VALID.value,
                    self.table.c.deleted_at.is_(None),
                )
            )
            .group_by(self.table.c.event_type)
        )
        return {row[0]: row[1] for row in conn.execute(stmt).all()}

    # --- Écriture ------------------------------------------------------------

    def record(
        self,
        conn: Connection,
        *,
        employee_uuid: str,
        event_type: PunchType,
        moment: datetime,
        work_date: str,
        method: PunchMethod,
        badge_uuid: str | None = None,
        face_score: float | None = None,
        face_threshold: float | None = None,
        liveness_passed: bool | None = None,
        anomaly: AnomalyCode | None = None,
        anomaly_note: str | None = None,
        status: PunchStatus = PunchStatus.VALID,
        supersedes_uuid: str | None = None,
        correction_reason: str | None = None,
    ) -> str:
        """Insère un pointage. Aucune mise à jour n'est jamais faite ici."""
        uuid = new_uuid()
        self.create(
            conn,
            {
                "uuid": uuid,
                "employee_uuid": employee_uuid,
                "device_uuid": self.ctx.device_uuid,
                "work_date": work_date,
                "event_type": event_type.value,
                "event_time": utc_iso(moment),
                "local_time": moment.strftime("%Y-%m-%dT%H:%M:%S"),
                "method": method.value,
                "badge_uuid": badge_uuid,
                "face_score": face_score,
                "face_threshold": face_threshold,
                "liveness_passed": liveness_passed,
                "status": status.value,
                "anomaly_code": anomaly.value if anomaly else None,
                "anomaly_note": anomaly_note,
                "supersedes_uuid": supersedes_uuid,
                "correction_reason": correction_reason,
                "created_by": self.ctx.user_uuid,
            },
        )
        return uuid

    def mark_superseded(self, conn: Connection, uuid: str) -> None:
        """Retire un pointage du calcul sans l'effacer.

        Passe par une mise à jour directe : le statut est un fait local de
        correction, et la ligne de remplacement porte déjà toute l'information
        utile aux autres postes.
        """
        conn.execute(
            update(self.table)
            .where(self.table.c.uuid == uuid)
            .values(status=PunchStatus.SUPERSEDED.value, updated_at=utc_iso())
        )


class AttendanceDayRepository:
    """Cache du bilan journalier. Table locale : recalculable, jamais synchronisée."""

    def __init__(self, device_uuid: str) -> None:
        self.device_uuid = device_uuid

    def upsert(self, conn: Connection, employee_uuid: str, work_date: str, values: dict) -> None:
        existing = conn.execute(
            select(schema.attendance_days.c.employee_uuid).where(
                and_(
                    schema.attendance_days.c.employee_uuid == employee_uuid,
                    schema.attendance_days.c.work_date == work_date,
                )
            )
        ).one_or_none()

        payload = {**values, "computed_at": utc_iso()}
        if existing is None:
            conn.execute(
                insert(schema.attendance_days),
                {"employee_uuid": employee_uuid, "work_date": work_date, **payload},
            )
        else:
            conn.execute(
                update(schema.attendance_days)
                .where(
                    and_(
                        schema.attendance_days.c.employee_uuid == employee_uuid,
                        schema.attendance_days.c.work_date == work_date,
                    )
                )
                .values(**payload)
            )

    def for_day(self, conn: Connection, work_date: str) -> list[Row]:
        return list(
            conn.execute(
                select(schema.attendance_days).where(
                    schema.attendance_days.c.work_date == work_date
                )
            ).all()
        )

    def for_employee(
        self, conn: Connection, employee_uuid: str, start: str, end: str
    ) -> list[Row]:
        stmt = (
            select(schema.attendance_days)
            .where(
                and_(
                    schema.attendance_days.c.employee_uuid == employee_uuid,
                    schema.attendance_days.c.work_date >= start,
                    schema.attendance_days.c.work_date <= end,
                )
            )
            .order_by(schema.attendance_days.c.work_date)
        )
        return list(conn.execute(stmt).all())


class IncidentRepository(BaseRepository):
    table = schema.incidents

    def open_incidents(self, conn: Connection) -> list[Row]:
        stmt = self._live().where(
            self.table.c.status.in_(
                (IncidentStatus.OPEN.value, IncidentStatus.IN_REVIEW.value)
            )
        )
        return list(conn.execute(stmt.order_by(self.table.c.occurred_at.desc())).all())

    def count_open(self, conn: Connection) -> int:
        return conn.execute(
            select(func.count())
            .select_from(self.table)
            .where(
                and_(
                    self.table.c.deleted_at.is_(None),
                    self.table.c.status == IncidentStatus.OPEN.value,
                )
            )
        ).scalar_one()

    def report(
        self,
        conn: Connection,
        *,
        incident_type: str,
        description: str,
        employee_uuid: str | None = None,
        occurred_at: datetime | None = None,
    ) -> str:
        uuid = new_uuid()
        self.create(
            conn,
            {
                "uuid": uuid,
                "device_uuid": self.ctx.device_uuid,
                "reported_by": self.ctx.user_uuid,
                "employee_uuid": employee_uuid,
                "incident_type": incident_type,
                "description": description,
                "occurred_at": utc_iso(occurred_at or local_now()),
                "status": IncidentStatus.OPEN.value,
            },
        )
        return uuid


def _parse_local(value: str | None) -> datetime | None:
    """Relit une heure locale stockée, en lui redonnant son fuseau.

    ``local_time`` est écrit sans suffixe de fuseau pour rester lisible en
    base. Sans cette réparation à la lecture, comparer un pointage relu à
    l'heure courante lève une ``TypeError``.
    """
    if not value:
        return None
    try:
        return ensure_local(datetime.fromisoformat(value))
    except ValueError:
        return None


def work_date_for(
    moment: datetime,
    *,
    shift_crosses_midnight: bool = False,
    shift_end: time | None = None,
) -> str:
    """Journée de rattachement d'un pointage.

    Une garde de nuit commencée le 24 à 20h et terminée le 25 à 8h est
    rattachée au **jour de début** (décision G3). ``shift_end`` permet de
    couvrir l'heure réelle de fin de l'horaire de nuit ; 05h00 reste le seuil
    historique pour les appelants qui ne fournissent pas cet horaire.
    """
    day: date = moment.date()
    local_time = moment.timetz().replace(tzinfo=None)
    before_shift_end = (
        local_time <= shift_end if shift_end is not None else moment.hour < 5
    )
    if shift_crosses_midnight and before_shift_end:
        day = date.fromordinal(day.toordinal() - 1)
    return day.isoformat()

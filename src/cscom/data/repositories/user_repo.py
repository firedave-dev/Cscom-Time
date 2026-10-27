"""Dépôt des comptes applicatifs et des sessions."""

from __future__ import annotations

from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Connection, Row

from cscom.core.clock import utc_iso
from cscom.core.enums import Role
from cscom.data import schema
from cscom.data.repositories.base_repo import BaseRepository, new_uuid


class UserRepository(BaseRepository):
    table = schema.users

    def by_username(self, conn: Connection, username: str) -> Row | None:
        """Recherche insensible à la casse : personne ne retient « Administration »."""
        return conn.execute(
            self._live().where(func.lower(self.table.c.username) == username.strip().lower())
        ).one_or_none()

    def username_taken(
        self, conn: Connection, username: str, *, ignore_uuid: str | None = None
    ) -> bool:
        stmt = self._live().where(func.lower(self.table.c.username) == username.strip().lower())
        if ignore_uuid:
            stmt = stmt.where(self.table.c.uuid != ignore_uuid)
        return conn.execute(stmt).first() is not None

    def list_accounts(self, conn: Connection, *, include_inactive: bool = True) -> list[Row]:
        stmt = self._live()
        if not include_inactive:
            stmt = stmt.where(self.table.c.is_active.is_(True))
        return list(conn.execute(stmt.order_by(self.table.c.role, self.table.c.username)).all())

    def by_role(self, conn: Connection, role: Role) -> list[Row]:
        return list(conn.execute(self._live().where(self.table.c.role == role.value)).all())

    def count(self, conn: Connection) -> int:
        return conn.execute(
            select(func.count()).select_from(self.table).where(self.table.c.deleted_at.is_(None))
        ).scalar_one()

    # --- Suivi des tentatives de connexion -----------------------------------
    # Ces écritures ne passent pas par ``update()`` : elles ne concernent que ce
    # poste et n'ont aucun intérêt pour les autres. Les faire transiter par la
    # synchronisation noierait la file utile sous des compteurs d'échecs.

    def register_success(self, conn: Connection, uuid: str, device_uuid: str) -> None:
        conn.execute(
            update(self.table)
            .where(self.table.c.uuid == uuid)
            .values(
                last_login_at=utc_iso(),
                last_login_device=device_uuid,
                failed_attempts=0,
                locked_until=None,
            )
        )

    def register_failure(self, conn: Connection, uuid: str, *, locked_until: str | None) -> int:
        attempts = int(
            conn.execute(
                select(self.table.c.failed_attempts).where(self.table.c.uuid == uuid)
            ).scalar_one()
        ) + 1
        conn.execute(
            update(self.table)
            .where(self.table.c.uuid == uuid)
            .values(failed_attempts=attempts, locked_until=locked_until)
        )
        return attempts

    def set_password(
        self, conn: Connection, uuid: str, password_hash: str, *, must_change: bool
    ) -> None:
        self.update(
            conn,
            uuid,
            {
                "password_hash": password_hash,
                "must_change_password": must_change,
                "password_changed_at": utc_iso(),
                "failed_attempts": 0,
                "locked_until": None,
            },
        )


class SessionRepository:
    """Sessions d'interface. Table locale : jamais synchronisée."""

    def __init__(self, device_uuid: str) -> None:
        self.device_uuid = device_uuid

    def open(self, conn: Connection, user_uuid: str) -> str:
        now = utc_iso()
        uuid = new_uuid()
        conn.execute(
            insert(schema.user_sessions),
            {
                "uuid": uuid,
                "user_uuid": user_uuid,
                "device_uuid": self.device_uuid,
                "started_at": now,
                "last_activity": now,
                "ended_at": None,
                "end_reason": None,
            },
        )
        return uuid

    def touch(self, conn: Connection, session_uuid: str) -> None:
        conn.execute(
            update(schema.user_sessions)
            .where(schema.user_sessions.c.uuid == session_uuid)
            .values(last_activity=utc_iso())
        )

    def close(self, conn: Connection, session_uuid: str, reason: str) -> None:
        conn.execute(
            update(schema.user_sessions)
            .where(
                (schema.user_sessions.c.uuid == session_uuid)
                & (schema.user_sessions.c.ended_at.is_(None))
            )
            .values(ended_at=utc_iso(), end_reason=reason)
        )

    def close_orphans(self, conn: Connection) -> int:
        """Clôture les sessions laissées ouvertes par un arrêt brutal.

        Appelé au démarrage : sans cela, un poste éteint par coupure de courant
        laisserait indéfiniment une session « en cours » dans le journal.
        """
        result = conn.execute(
            update(schema.user_sessions)
            .where(
                (schema.user_sessions.c.device_uuid == self.device_uuid)
                & (schema.user_sessions.c.ended_at.is_(None))
            )
            .values(ended_at=utc_iso(), end_reason="SHUTDOWN")
        )
        return result.rowcount or 0


class DeviceRepository(BaseRepository):
    table = schema.devices

    def by_activation_code(self, conn: Connection, code: str) -> Row | None:
        return conn.execute(
            self._live().where(self.table.c.activation_code == code.strip().upper())
        ).one_or_none()

    def touch_seen(self, conn: Connection, uuid: str) -> None:
        conn.execute(
            update(self.table).where(self.table.c.uuid == uuid).values(last_seen_at=utc_iso())
        )

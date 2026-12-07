"""Signalements du kiosque : les voir, puis les clôturer.

Un agent qui ne parvient pas à pointer (badge illisible, oublié, visage non
reconnu) le signale au kiosque. Le signalement reste « à traiter » jusqu'à ce
qu'un administrateur le clôture, avec une note : réglé, ou sans suite.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.engine import Connection

from cscom.core.clock import utc_iso
from cscom.core.enums import AuditCategory, IncidentStatus, IncidentType, Severity
from cscom.data import schema
from cscom.data.repositories.attendance_repo import IncidentRepository
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.services.context import AppContext
from cscom.sync import pulse


@dataclass(frozen=True, slots=True)
class OpenIncident:
    uuid: str
    kind: str
    description: str
    occurred_at: str
    employee: str | None
    device: str | None


class IncidentService:
    def __init__(self, context: AppContext) -> None:
        self.ctx = context
        self.incidents = IncidentRepository(context.write)
        self.audit = AuditRepository(context.write)

    def open_incidents(self, conn: Connection) -> list[OpenIncident]:
        employees = {
            row.uuid: f"{row.last_name.upper()} {row.first_name}"
            for row in conn.execute(
                select(
                    schema.employees.c.uuid,
                    schema.employees.c.last_name,
                    schema.employees.c.first_name,
                )
            )
        }
        devices = {
            row.uuid: row.name
            for row in conn.execute(select(schema.devices.c.uuid, schema.devices.c.name))
        }
        result = []
        for row in self.incidents.open_incidents(conn):
            try:
                kind = IncidentType(row.incident_type).label
            except ValueError:
                kind = row.incident_type
            result.append(
                OpenIncident(
                    uuid=row.uuid,
                    kind=kind,
                    description=(row.description or "").strip(),
                    occurred_at=row.occurred_at,
                    employee=employees.get(row.employee_uuid),
                    device=devices.get(row.device_uuid),
                )
            )
        return result

    def close(self, conn: Connection, incident_uuid: str, *, resolved: bool, note: str) -> None:
        """Clôture un signalement : réglé (``resolved``) ou classé sans suite."""
        self.ctx.require("incident.resolve")
        note = note.strip()
        if not note:
            raise ValueError("Indiquez en quelques mots ce qui a été fait.")
        incident = self.incidents.require(conn, incident_uuid)
        if incident.status not in (IncidentStatus.OPEN.value, IncidentStatus.IN_REVIEW.value):
            raise ValueError("Ce signalement est déjà clôturé.")

        status = IncidentStatus.RESOLVED if resolved else IncidentStatus.DISMISSED
        self.incidents.update(
            conn,
            incident_uuid,
            {
                "status": status.value,
                "resolution_note": note,
                "resolved_by": self.ctx.write.user_uuid,
                "resolved_at": utc_iso(),
            },
        )
        try:
            kind = IncidentType(incident.incident_type).label
        except ValueError:
            kind = incident.incident_type
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.PUNCH,
                action="incident.resolve" if resolved else "incident.dismiss",
                message=(
                    f"Signalement « {kind} » "
                    + ("réglé" if resolved else "classé sans suite")
                    + f" : {note}"
                ),
                severity=Severity.INFO,
                entity_type="incidents",
                entity_uuid=incident_uuid,
                entity_label=kind,
                justification=note,
            ),
        )
        pulse.request_push()

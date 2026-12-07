"""Impression groupée des badges : tout le personnel, ou un service.

Seuls les agents encore dans les effectifs et titulaires d'un badge **actif**
sont imprimés. Ceux qui n'en ont pas sont signalés plutôt qu'émis d'office :
émettre un badge en invalide un autre, ce doit rester un geste volontaire.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.engine import Connection

from cscom.core.enums import AuditCategory, EmployeeStatus, Severity
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.data.repositories.employee_repo import (
    BadgeRepository,
    EmployeeRepository,
    ServiceRepository,
)
from cscom.reports.pdf.badge_sheet import BadgeData, render_badge_sheet
from cscom.services.context import AppContext

_IN_WORKFORCE = [EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE, EmployeeStatus.SUSPENDED]
_NO_SERVICE = "Sans service"


@dataclass(slots=True)
class BadgeBatch:
    """Ce qu'une impression produirait."""

    label: str
    badges: list[BadgeData] = field(default_factory=list)
    badge_uuids: list[str] = field(default_factory=list)
    without_badge: list[str] = field(default_factory=list)


class BadgePrintService:
    def __init__(self, context: AppContext) -> None:
        self.ctx = context
        self.employees = EmployeeRepository(context.write)
        self.badges = BadgeRepository(context.write)
        self.audit = AuditRepository(context.write)

    def prepare(self, conn: Connection, service_uuid: str | None = None) -> BadgeBatch:
        """Badges à imprimer, triés par service puis par nom.

        ``service_uuid`` à ``None`` : tout le personnel.
        """
        self.ctx.require("badge.print")
        label = "Tout le personnel"
        if service_uuid:
            service = ServiceRepository(self.ctx.write).get(conn, service_uuid)
            label = service.name if service else "Service inconnu"

        rows = self.employees.search(conn, service_uuid=service_uuid, statuses=_IN_WORKFORCE)
        rows.sort(
            key=lambda row: (
                (row.service_name or _NO_SERVICE).casefold(),
                row.last_name.casefold(),
                row.first_name.casefold(),
            )
        )

        batch = BadgeBatch(label=label)
        for row in rows:
            full_name = f"{row.last_name.upper()} {row.first_name}"
            if not row.badge_code:
                batch.without_badge.append(f"{row.matricule} — {full_name}")
                continue
            active = self.badges.active_for(conn, row.uuid)
            batch.badges.append(
                BadgeData(
                    full_name=full_name,
                    matricule=row.matricule,
                    badge_code=row.badge_code,
                    service=row.service_name,
                    position=row.position_title,
                    serial=int(row.badge_serial or 1),
                )
            )
            if active is not None:
                batch.badge_uuids.append(active.uuid)
        return batch

    def print_batch(
        self, conn: Connection, batch: BadgeBatch, destination: Path | None = None
    ) -> Path:
        """Écrit la planche PDF, compte l'impression de chaque badge, journalise."""
        self.ctx.require("badge.print")
        if not batch.badges:
            raise ValueError("Aucun badge actif à imprimer pour cette sélection.")

        path = render_badge_sheet(
            batch.badges, destination, title=f"Badges — {batch.label}"
        )
        for badge_uuid in batch.badge_uuids:
            self.badges.mark_printed(conn, badge_uuid)

        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.EMPLOYEE,
                action="badge.print_batch",
                message=f"Impression de {len(batch.badges)} badge(s) : {batch.label}.",
                severity=Severity.INFO,
                details={
                    "selection": batch.label,
                    "printed": len(batch.badges),
                    "without_badge": len(batch.without_badge),
                },
            ),
        )
        return path

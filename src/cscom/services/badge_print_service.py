"""Impression groupée des badges : tout le personnel, ou un service.

Seuls les agents encore dans les effectifs et titulaires d'un badge **actif**
sont imprimés. Ceux qui n'en ont pas sont signalés plutôt qu'émis d'office :
émettre un badge en invalide un autre, ce doit rester un geste volontaire.

Ce geste volontaire existe : imprimer en **renouvelant** émet un nouveau badge
pour chaque agent de la sélection. Les cartes en circulation cessent aussitôt
de fonctionner ; seules celles de la nouvelle planche sont valides.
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
from cscom.sync import pulse

_IN_WORKFORCE = [EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE, EmployeeStatus.SUSPENDED]
_NO_SERVICE = "Sans service"


@dataclass(slots=True)
class BadgeBatch:
    """Ce qu'une impression produirait."""

    label: str
    service_uuid: str | None = None
    employee_uuids: list[str] = field(default_factory=list)
    badges: list[BadgeData] = field(default_factory=list)
    badge_uuids: list[str] = field(default_factory=list)
    without_badge: list[str] = field(default_factory=list)


class BadgePrintService:
    def __init__(self, context: AppContext) -> None:
        self.ctx = context
        self.employees = EmployeeRepository(context.write)
        self.badges = BadgeRepository(context.write)
        self.audit = AuditRepository(context.write)
        self.last_batch: BadgeBatch | None = None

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

        batch = BadgeBatch(label=label, service_uuid=service_uuid)
        for row in rows:
            batch.employee_uuids.append(row.uuid)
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
        self,
        conn: Connection,
        batch: BadgeBatch,
        destination: Path | None = None,
        *,
        renew: bool = False,
    ) -> Path:
        """Écrit la planche PDF, compte l'impression de chaque badge, journalise.

        ``renew`` : émet d'abord un nouveau badge pour chaque agent de la
        sélection, y compris ceux qui n'en avaient pas. Les anciennes cartes
        sont révoquées dans la même transaction que la planche est produite.
        """
        self.ctx.require("badge.print")
        if renew:
            batch = self._renew(conn, batch)
        self.last_batch = batch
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
        if renew:
            # Les anciennes cartes doivent être refusées partout au plus vite.
            pulse.request_push()
        return path

    def _renew(self, conn: Connection, batch: BadgeBatch) -> BadgeBatch:
        from cscom.services.employee_service import EmployeeService

        self.ctx.require("badge.issue")
        if not batch.employee_uuids:
            raise ValueError("Aucun agent dans cette sélection.")
        issuer = EmployeeService(self.ctx)
        for employee_uuid in batch.employee_uuids:
            issuer.issue_badge(conn, employee_uuid, log=False)
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.EMPLOYEE,
                action="badge.renew_batch",
                message=(
                    f"Renouvellement de {len(batch.employee_uuids)} badge(s) : "
                    f"{batch.label}. Les cartes précédentes ne sont plus valides."
                ),
                severity=Severity.WARNING,
                details={"selection": batch.label, "renewed": len(batch.employee_uuids)},
            ),
        )
        return self.prepare(conn, batch.service_uuid)

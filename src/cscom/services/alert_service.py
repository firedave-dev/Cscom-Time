"""Alertes : évaluation des règles et suivi des situations à traiter.

Les alertes ne sont pas générées par une tâche planifiée — un poste éteint la
nuit ne l'exécuterait jamais. Elles sont **recalculées à l'ouverture de
l'écran**, ce qui les rend toujours justes et sans dépendance à un service
d'arrière-plan.

Une même situation ne crée qu'une seule alerte ouverte : réévaluer dix fois par
jour ne doit pas noyer l'administration sous les doublons.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import and_, func, select
from sqlalchemy.engine import Connection, Row

from cscom.core.clock import local_today, utc_iso
from cscom.core.enums import AuditCategory, DayStatus, EmployeeStatus, Severity
from cscom.core.rules.attendance_rules import format_duration
from cscom.data import schema
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.data.repositories.base_repo import BaseRepository, new_uuid
from cscom.data.repositories.employee_repo import EmployeeRepository
from cscom.services.context import AppContext


class AlertRepository(BaseRepository):
    table = schema.alerts

    def open_alerts(self, conn: Connection) -> list[Row]:
        stmt = self._live().where(self.table.c.status.in_(("NEW", "ACKNOWLEDGED")))
        return list(
            conn.execute(
                stmt.order_by(self.table.c.severity, self.table.c.created_at.desc())
            ).all()
        )

    def count_new(self, conn: Connection) -> int:
        return conn.execute(
            select(func.count())
            .select_from(self.table)
            .where(
                and_(self.table.c.deleted_at.is_(None), self.table.c.status == "NEW")
            )
        ).scalar_one()

    def already_open(
        self, conn: Connection, rule_code: str, employee_uuid: str | None
    ) -> Row | None:
        """Alerte déjà ouverte pour la même règle et le même agent."""
        stmt = self._live().where(
            and_(
                self.table.c.rule_code == rule_code,
                self.table.c.status.in_(("NEW", "ACKNOWLEDGED")),
                self.table.c.employee_uuid == employee_uuid
                if employee_uuid
                else self.table.c.employee_uuid.is_(None),
            )
        )
        return conn.execute(stmt).first()


@dataclass(frozen=True, slots=True)
class RuleOutcome:
    """Une situation détectée par une règle."""

    rule_code: str
    severity: Severity
    title: str
    message: str
    employee_uuid: str | None = None
    service_uuid: str | None = None
    metric: float = 0.0


class AlertService:
    def __init__(self, context: AppContext) -> None:
        self.ctx = context
        self.alerts = AlertRepository(context.write)
        self.employees = EmployeeRepository(context.write)
        self.audit = AuditRepository(context.write)

    # --- Évaluation ----------------------------------------------------------

    def evaluate(self, conn: Connection) -> int:
        """Passe toutes les règles actives en revue. Renvoie le nombre créé."""
        rules = {
            row.code: row
            for row in conn.execute(
                select(schema.alert_rules).where(schema.alert_rules.c.is_enabled.is_(True))
            ).all()
        }

        outcomes: list[RuleOutcome] = []
        if "REPEATED_LATE" in rules:
            outcomes += self._repeated_late(conn, rules["REPEATED_LATE"])
        if "UNJUSTIFIED_ABSENCE" in rules:
            outcomes += self._unjustified_absences(conn, rules["UNJUSTIFIED_ABSENCE"])
        if "LOW_LEAVE_BALANCE" in rules:
            outcomes += self._low_balance(conn, rules["LOW_LEAVE_BALANCE"])
        if "INCOMPLETE_PUNCH" in rules:
            outcomes += self._incomplete_days(conn, rules["INCOMPLETE_PUNCH"])
        if "UNRESOLVED_CONFLICT" in rules:
            outcomes += self._stale_conflicts(conn, rules["UNRESOLVED_CONFLICT"])

        created = 0
        for outcome in outcomes:
            if self.alerts.already_open(conn, outcome.rule_code, outcome.employee_uuid):
                continue
            self._raise(conn, outcome)
            created += 1
        return created

    def _raise(self, conn: Connection, outcome: RuleOutcome) -> None:
        start, end = None, None
        self.alerts.create(
            conn,
            {
                "uuid": new_uuid(),
                "rule_code": outcome.rule_code,
                "employee_uuid": outcome.employee_uuid,
                "service_uuid": outcome.service_uuid,
                "severity": outcome.severity.value,
                "title": outcome.title,
                "message": outcome.message,
                "metric_value": outcome.metric,
                "period_start": start,
                "period_end": end,
                "status": "NEW",
            },
        )

    # --- Règles --------------------------------------------------------------

    def _repeated_late(self, conn: Connection, rule: Row) -> list[RuleOutcome]:
        """A1 — trois retards sur trente jours glissants."""
        since = (local_today() - timedelta(days=int(rule.window_days))).isoformat()
        stmt = (
            select(
                schema.attendance_days.c.employee_uuid,
                func.count(),
                func.sum(schema.attendance_days.c.late_minutes),
            )
            .where(
                and_(
                    schema.attendance_days.c.work_date >= since,
                    schema.attendance_days.c.day_status == DayStatus.LATE.value,
                )
            )
            .group_by(schema.attendance_days.c.employee_uuid)
            .having(func.count() >= int(rule.threshold_value))
        )

        outcomes = []
        for employee_uuid, count, minutes in conn.execute(stmt).all():
            employee = self.employees.detail(conn, employee_uuid)
            if employee is None:
                continue
            outcomes.append(
                RuleOutcome(
                    rule_code=rule.code,
                    severity=Severity(rule.severity),
                    title=f"{count} retards en {rule.window_days} jours",
                    message=(
                        f"{_name(employee)} cumule {count} retards "
                        f"({format_duration(int(minutes or 0))}) sur les "
                        f"{rule.window_days} derniers jours."
                    ),
                    employee_uuid=employee_uuid,
                    service_uuid=employee.service_uuid,
                    metric=float(count),
                )
            )
        return outcomes

    def _unjustified_absences(self, conn: Connection, rule: Row) -> list[RuleOutcome]:
        """A2 — deux absences non justifiées sur trente jours."""
        since = (local_today() - timedelta(days=int(rule.window_days))).isoformat()
        stmt = (
            select(schema.attendance_days.c.employee_uuid, func.count())
            .where(
                and_(
                    schema.attendance_days.c.work_date >= since,
                    schema.attendance_days.c.day_status
                    == DayStatus.ABSENT_UNJUSTIFIED.value,
                )
            )
            .group_by(schema.attendance_days.c.employee_uuid)
            .having(func.count() >= int(rule.threshold_value))
        )

        outcomes = []
        for employee_uuid, count in conn.execute(stmt).all():
            employee = self.employees.detail(conn, employee_uuid)
            if employee is None:
                continue
            outcomes.append(
                RuleOutcome(
                    rule_code=rule.code,
                    severity=Severity(rule.severity),
                    title=f"{count} absences non justifiées",
                    message=(
                        f"{_name(employee)} compte {count} absence(s) non "
                        f"justifiée(s) sur les {rule.window_days} derniers jours. "
                        "À régulariser ou à sanctionner."
                    ),
                    employee_uuid=employee_uuid,
                    service_uuid=employee.service_uuid,
                    metric=float(count),
                )
            )
        return outcomes

    def _low_balance(self, conn: Connection, rule: Row) -> list[RuleOutcome]:
        """A3 — solde de congés à trois jours ou moins."""
        from cscom.services.leave_service import LeaveService

        service = LeaveService(self.ctx)
        annual = service.types.by_code(conn, "ANNUAL")
        if annual is None:
            return []

        outcomes = []
        for employee in self.employees.search(
            conn, statuses=[EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE]
        ):
            balance = service.balance(conn, employee.uuid, annual.uuid)
            if balance.credited <= 0:
                continue  # aucun droit ouvert : rien à signaler
            if balance.remaining > rule.threshold_value:
                continue
            outcomes.append(
                RuleOutcome(
                    rule_code=rule.code,
                    severity=Severity(rule.severity),
                    title="Solde de congés bientôt épuisé",
                    message=(
                        f"{_name(employee)} n'a plus que "
                        f"{balance.remaining:g} jour(s) de congé disponible(s)."
                    ),
                    employee_uuid=employee.uuid,
                    service_uuid=employee.service_uuid,
                    metric=balance.remaining,
                )
            )
        return outcomes

    def _incomplete_days(self, conn: Connection, rule: Row) -> list[RuleOutcome]:
        """A4 — journée close avec une arrivée sans départ."""
        yesterday = (local_today() - timedelta(days=1)).isoformat()
        since = (local_today() - timedelta(days=7)).isoformat()

        stmt = select(schema.attendance_days).where(
            and_(
                schema.attendance_days.c.work_date >= since,
                schema.attendance_days.c.work_date <= yesterday,
                schema.attendance_days.c.day_status == DayStatus.INCOMPLETE.value,
            )
        )

        outcomes = []
        for row in conn.execute(stmt).all():
            employee = self.employees.detail(conn, row.employee_uuid)
            if employee is None:
                continue
            outcomes.append(
                RuleOutcome(
                    rule_code=rule.code,
                    severity=Severity(rule.severity),
                    title="Pointage incomplet",
                    message=(
                        f"{_name(employee)} : {row.anomaly_summary or 'pointage incomplet'} "
                        f"le {_fr(row.work_date)}. Une correction manuelle est nécessaire."
                    ),
                    employee_uuid=row.employee_uuid,
                    service_uuid=employee.service_uuid,
                    metric=1.0,
                )
            )
        return outcomes

    def _stale_conflicts(self, conn: Connection, rule: Row) -> list[RuleOutcome]:
        """Conflit de synchronisation non arbitré depuis trop longtemps."""
        cutoff_day = local_today() - timedelta(days=int(rule.threshold_value))
        limit = utc_iso(datetime.combine(cutoff_day, time(0, 0)))
        count = conn.execute(
            select(func.count())
            .select_from(schema.sync_conflicts)
            .where(
                and_(
                    schema.sync_conflicts.c.resolution.in_((None, "PENDING")),
                    schema.sync_conflicts.c.detected_at <= limit,
                )
            )
        ).scalar_one()

        if not count:
            return []
        return [
            RuleOutcome(
                rule_code=rule.code,
                severity=Severity(rule.severity),
                title="Conflits de synchronisation en attente",
                message=(
                    f"{count} conflit(s) attendent un arbitrage depuis plus de "
                    f"{int(rule.threshold_value)} jours. Les postes affichent des "
                    "informations qui peuvent diverger."
                ),
                metric=float(count),
            )
        ]

    # --- Traitement ----------------------------------------------------------

    def acknowledge(self, conn: Connection, alert_uuid: str, note: str = "") -> None:
        """Marque une alerte comme vue, sans la clore."""
        self.ctx.require("alert.acknowledge")
        self.alerts.update(
            conn,
            alert_uuid,
            {
                "status": "ACKNOWLEDGED",
                "acknowledged_by": self.ctx.write.user_uuid,
                "acknowledged_at": utc_iso(),
                "action_note": note or None,
            },
        )

    def close(self, conn: Connection, alert_uuid: str, note: str) -> None:
        """Clôt une alerte : la situation a été traitée."""
        self.ctx.require("alert.acknowledge")
        if len(note.strip()) < 5:
            raise ValueError("Indiquez ce qui a été fait pour traiter cette alerte.")

        alert = self.alerts.require(conn, alert_uuid)
        self.alerts.update(
            conn,
            alert_uuid,
            {
                "status": "ACTIONED",
                "acknowledged_by": self.ctx.write.user_uuid,
                "acknowledged_at": utc_iso(),
                "action_note": note.strip(),
            },
        )
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.SYSTEM,
                action="alert.actioned",
                message=f"Alerte traitée : {alert.title}.",
                severity=Severity.INFO,
                entity_type="alerts",
                entity_uuid=alert_uuid,
                entity_label=alert.title,
                justification=note.strip(),
            ),
        )

    def dismiss(self, conn: Connection, alert_uuid: str, note: str) -> None:
        """Écarte une alerte jugée sans objet. Le motif est conservé."""
        self.ctx.require("alert.acknowledge")
        if len(note.strip()) < 5:
            raise ValueError("Indiquez pourquoi cette alerte est écartée.")

        alert = self.alerts.require(conn, alert_uuid)
        self.alerts.update(
            conn,
            alert_uuid,
            {
                "status": "DISMISSED",
                "acknowledged_by": self.ctx.write.user_uuid,
                "acknowledged_at": utc_iso(),
                "action_note": note.strip(),
            },
        )
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.SYSTEM,
                action="alert.dismissed",
                message=f"Alerte écartée : {alert.title}.",
                severity=Severity.WARNING,
                entity_type="alerts",
                entity_uuid=alert_uuid,
                entity_label=alert.title,
                justification=note.strip(),
            ),
        )


def _name(employee: Row | None) -> str:
    if employee is None:
        return "Agent inconnu"
    return f"{employee.last_name.upper()} {employee.first_name}"


def _fr(iso: str) -> str:
    try:
        return date.fromisoformat(iso).strftime("%d/%m/%Y")
    except (ValueError, TypeError):
        return str(iso)

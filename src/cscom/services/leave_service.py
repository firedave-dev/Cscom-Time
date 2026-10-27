"""Congés et absences : demande, validation, soldes, régularisation.

Le solde n'est jamais écrit comme un nombre : chaque mouvement est une ligne du
journal ``leave_ledger``, et le solde est leur somme. Valider un congé ajoute un
débit ; l'annuler ajoute un crédit compensatoire — on ne retire jamais la ligne
d'origine. L'historique reste ainsi lisible et la synchronisation sans conflit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy.engine import Connection, Row

from cscom.core.clock import local_today, utc_iso
from cscom.core.enums import (
    AuditCategory,
    ContractType,
    LeaveLedgerEntry,
    LeaveStatus,
    Severity,
)
from cscom.core.rules.leave_rules import (
    Balance,
    LeavePeriod,
    LeaveTypeRules,
    LeaveValidation,
    accrued_days,
    carry_over_allowed,
    count_leave_days,
    validate_request,
)
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.data.repositories.base_repo import new_uuid
from cscom.data.repositories.employee_repo import EmployeeRepository
from cscom.data.repositories.leave_repo import (
    AbsenceRepository,
    HolidayRepository,
    LeaveLedgerRepository,
    LeaveRequestRepository,
    LeaveTypeRepository,
)
from cscom.services.context import AppContext


@dataclass(slots=True)
class LeaveForm:
    """Une demande telle que saisie."""

    employee_uuid: str
    leave_type_uuid: str
    start_date: str
    end_date: str
    start_half_day: bool = False
    end_half_day: bool = False
    reason: str | None = None
    replacement_employee_uuid: str | None = None
    document_uuid: str | None = None
    override_notice: bool = False


class LeaveService:
    def __init__(self, context: AppContext) -> None:
        self.ctx = context
        self.types = LeaveTypeRepository(context.write)
        self.requests = LeaveRequestRepository(context.write)
        self.ledger = LeaveLedgerRepository(context.write)
        self.absences = AbsenceRepository(context.write)
        self.holidays = HolidayRepository(context.write)
        self.employees = EmployeeRepository(context.write)
        self.audit = AuditRepository(context.write)

    # --- Types ---------------------------------------------------------------

    def rules_for(self, row: Row) -> LeaveTypeRules:
        return LeaveTypeRules(
            code=row.code,
            label=row.label,
            working_days_only=bool(row.counts_working_days_only),
            deducts_balance=bool(row.deducts_balance),
            requires_document=bool(row.requires_document),
            allows_half_day=bool(row.allows_half_day),
            max_days_per_year=row.max_days_per_year,
            min_notice_days=int(row.min_notice_days or 0),
        )

    # --- Soldes --------------------------------------------------------------

    def balance(
        self,
        conn: Connection,
        employee_uuid: str,
        leave_type_uuid: str,
        year: int | None = None,
    ) -> Balance:
        """Solde reconstruit depuis le journal. Aucune valeur mise en cache."""
        year = year or local_today().year
        totals = self.ledger.totals(conn, employee_uuid, leave_type_uuid, year)

        entitled = totals.get(LeaveLedgerEntry.ACCRUAL.value, 0.0) + totals.get(
            LeaveLedgerEntry.INITIAL.value, 0.0
        )
        carried = totals.get(LeaveLedgerEntry.CARRY_OVER.value, 0.0)
        expired = totals.get(LeaveLedgerEntry.EXPIRY.value, 0.0)
        adjustments = totals.get(LeaveLedgerEntry.ADJUSTMENT.value, 0.0) + expired

        # Les débits sont stockés négatifs : on les repasse en positif.
        taken = -(
            totals.get(LeaveLedgerEntry.TAKEN.value, 0.0)
            + totals.get(LeaveLedgerEntry.CANCELLED.value, 0.0)
        )

        pending = 0.0
        for row in self.requests.for_employee(conn, employee_uuid, year=year):
            if row.status == LeaveStatus.PENDING.value and row.leave_type_uuid == leave_type_uuid:
                pending += float(row.days_count or 0)

        return Balance(
            entitled=round(entitled, 2),
            carried_over=round(carried, 2),
            taken=round(max(0.0, taken), 2),
            pending=round(pending, 2),
            adjustments=round(adjustments, 2),
        )

    def ensure_accrual(
        self, conn: Connection, employee_uuid: str, year: int | None = None
    ) -> float:
        """Crédite les congés annuels acquis, une fois par an et par employé.

        Appelé à l'ouverture de l'écran des congés : l'acquisition ne dépend
        d'aucune tâche planifiée, elle se rattrape toute seule.
        """
        year = year or local_today().year
        annual = self.types.by_code(conn, "ANNUAL")
        if annual is None:
            return 0.0

        employee = self.employees.get(conn, employee_uuid)
        if employee is None:
            return 0.0

        contract = ContractType(employee.contract_type) if employee.contract_type else None
        if contract is not None and not contract.accrues_leave:
            return 0.0

        if self.ledger.has_accrual_for(conn, employee_uuid, annual.uuid, year):
            return 0.0

        days = accrued_days(
            date.fromisoformat(employee.hire_date), year, as_of=local_today()
        )
        if days <= 0:
            return 0.0

        self.ledger.add(
            conn,
            employee_uuid=employee_uuid,
            leave_type_uuid=annual.uuid,
            year=year,
            entry_type=LeaveLedgerEntry.ACCRUAL,
            days=days,
            effective_date=local_today().isoformat(),
            note=f"Acquisition {year} ({days} jours).",
        )
        return days

    def carry_over_from(
        self, conn: Connection, employee_uuid: str, from_year: int
    ) -> float:
        """Reporte le reliquat de l'année précédente, plafonné (C4)."""
        annual = self.types.by_code(conn, "ANNUAL")
        if annual is None:
            return 0.0

        previous = self.balance(conn, employee_uuid, annual.uuid, from_year)
        amount = carry_over_allowed(previous.available_now)
        if amount <= 0:
            return 0.0

        self.ledger.add(
            conn,
            employee_uuid=employee_uuid,
            leave_type_uuid=annual.uuid,
            year=from_year + 1,
            entry_type=LeaveLedgerEntry.CARRY_OVER,
            days=amount,
            effective_date=date(from_year + 1, 1, 1).isoformat(),
            note=f"Report de {from_year} (plafonné à 10 jours).",
        )
        return amount

    def adjust(
        self,
        conn: Connection,
        employee_uuid: str,
        leave_type_uuid: str,
        days: float,
        justification: str,
    ) -> None:
        """Correction manuelle d'un solde, justification obligatoire."""
        self.ctx.require("leave.adjust_balance")
        if len(justification.strip()) < 5:
            raise ValueError("La justification de l'ajustement est obligatoire.")

        year = local_today().year
        self.ledger.add(
            conn,
            employee_uuid=employee_uuid,
            leave_type_uuid=leave_type_uuid,
            year=year,
            entry_type=LeaveLedgerEntry.ADJUSTMENT,
            days=days,
            effective_date=local_today().isoformat(),
            note=justification.strip(),
        )
        employee = self.employees.detail(conn, employee_uuid)
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.CORRECTION,
                action="leave.adjust_balance",
                message=(
                    f"Ajustement de solde de {days:+.1f} jour(s) pour "
                    f"{_name(employee)}."
                ),
                severity=Severity.WARNING,
                entity_type="employees",
                entity_uuid=employee_uuid,
                entity_label=_name(employee),
                justification=justification.strip(),
                details={"days": days},
            ),
        )

    # --- Demandes ------------------------------------------------------------

    def validate(self, conn: Connection, form: LeaveForm) -> LeaveValidation:
        leave_type = self.types.get(conn, form.leave_type_uuid)
        if leave_type is None:
            result = LeaveValidation()
            result.add_error("leave_type", "Type de congé inconnu.")
            return result

        rules = self.rules_for(leave_type)
        period = _period(form)
        year = period.start.year
        holidays = self.holidays.for_year(conn, year)
        days = count_leave_days(
            period, working_days_only=rules.working_days_only, holidays=holidays
        )

        employee = self.employees.get(conn, form.employee_uuid)
        contract = (
            ContractType(employee.contract_type)
            if employee is not None and employee.contract_type
            else None
        )

        existing = [
            LeavePeriod(
                date.fromisoformat(row.start_date), date.fromisoformat(row.end_date)
            )
            for row in self.requests.blocking_for_employee(conn, form.employee_uuid)
        ]

        balance = (
            self.balance(conn, form.employee_uuid, form.leave_type_uuid, year)
            if rules.deducts_balance
            else None
        )

        return validate_request(
            period,
            rules,
            days=days,
            balance=balance,
            existing=existing,
            submitted_on=local_today(),
            has_document=form.document_uuid is not None,
            override_notice=form.override_notice,
            service_absence_ratio=self._service_absence_ratio(conn, employee, form),
            contract_accrues_leave=contract.accrues_leave if contract else True,
        )

    def days_for(self, conn: Connection, form: LeaveForm) -> float:
        leave_type = self.types.get(conn, form.leave_type_uuid)
        if leave_type is None:
            return 0.0
        rules = self.rules_for(leave_type)
        period = _period(form)
        return count_leave_days(
            period,
            working_days_only=rules.working_days_only,
            holidays=self.holidays.for_year(conn, period.start.year),
        )

    def submit(self, conn: Connection, form: LeaveForm) -> str:
        """Enregistre une demande en attente de validation."""
        self.ctx.require("leave.request")

        validation = self.validate(conn, form)
        if not validation.ok:
            raise ValueError("; ".join(validation.errors.values()))

        days = self.days_for(conn, form)
        year = date.fromisoformat(form.start_date).year
        uuid = new_uuid()

        self.requests.create(
            conn,
            {
                "uuid": uuid,
                "reference": self.requests.next_reference(conn, year),
                "employee_uuid": form.employee_uuid,
                "leave_type_uuid": form.leave_type_uuid,
                "start_date": form.start_date,
                "end_date": form.end_date,
                "start_half_day": form.start_half_day,
                "end_half_day": form.end_half_day,
                "days_count": days,
                "reason": form.reason,
                "replacement_employee_uuid": form.replacement_employee_uuid,
                "document_uuid": form.document_uuid,
                "status": LeaveStatus.PENDING.value,
                "submitted_by": self.ctx.write.user_uuid,
                "submitted_at": utc_iso(),
            },
        )

        employee = self.employees.detail(conn, form.employee_uuid)
        leave_type = self.types.get(conn, form.leave_type_uuid)
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.LEAVE,
                action="leave.submit",
                message=(
                    f"Demande de {leave_type.label.lower()} pour {_name(employee)} "
                    f"du {_fr(form.start_date)} au {_fr(form.end_date)} "
                    f"({days:g} jour(s))."
                ),
                severity=Severity.INFO,
                entity_type="leave_requests",
                entity_uuid=uuid,
                entity_label=_name(employee),
                details={"days": days, "type": leave_type.code},
            ),
        )
        return uuid

    def approve(self, conn: Connection, request_uuid: str, comment: str = "") -> None:
        """Valide une demande et débite le solde par une écriture au journal."""
        self.ctx.require("leave.approve")
        request = self.requests.require(conn, request_uuid)

        if request.status != LeaveStatus.PENDING.value:
            raise ValueError(
                f"Cette demande est déjà {LeaveStatus(request.status).label.lower()}."
            )

        self.requests.update(
            conn,
            request_uuid,
            {
                "status": LeaveStatus.APPROVED.value,
                "decided_by": self.ctx.write.user_uuid,
                "decided_at": utc_iso(),
                "decision_comment": comment or None,
            },
        )

        leave_type = self.types.get(conn, request.leave_type_uuid)
        if leave_type is not None and leave_type.deducts_balance:
            self.ledger.add(
                conn,
                employee_uuid=request.employee_uuid,
                leave_type_uuid=request.leave_type_uuid,
                year=date.fromisoformat(request.start_date).year,
                entry_type=LeaveLedgerEntry.TAKEN,
                days=-float(request.days_count),
                effective_date=request.start_date,
                leave_request_uuid=request_uuid,
                note=f"Congé validé {request.reference}.",
            )

        employee = self.employees.detail(conn, request.employee_uuid)
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.LEAVE,
                action="leave.approve",
                message=(
                    f"Congé {request.reference} validé pour {_name(employee)} "
                    f"({request.days_count:g} jour(s))."
                ),
                severity=Severity.INFO,
                entity_type="leave_requests",
                entity_uuid=request_uuid,
                entity_label=_name(employee),
                details={"comment": comment},
            ),
        )

    def reject(self, conn: Connection, request_uuid: str, comment: str) -> None:
        """Refuse une demande. Le motif est obligatoire, il sera lu par l'agent."""
        self.ctx.require("leave.reject")
        if len(comment.strip()) < 5:
            raise ValueError("Le motif du refus est obligatoire.")

        request = self.requests.require(conn, request_uuid)
        if request.status != LeaveStatus.PENDING.value:
            raise ValueError("Cette demande a déjà été traitée.")

        self.requests.update(
            conn,
            request_uuid,
            {
                "status": LeaveStatus.REJECTED.value,
                "decided_by": self.ctx.write.user_uuid,
                "decided_at": utc_iso(),
                "decision_comment": comment.strip(),
            },
        )

        employee = self.employees.detail(conn, request.employee_uuid)
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.LEAVE,
                action="leave.reject",
                message=f"Congé {request.reference} refusé pour {_name(employee)}.",
                severity=Severity.WARNING,
                entity_type="leave_requests",
                entity_uuid=request_uuid,
                entity_label=_name(employee),
                justification=comment.strip(),
            ),
        )

    def cancel(self, conn: Connection, request_uuid: str, reason: str) -> None:
        """Annule un congé et recrédite le solde (C9)."""
        self.ctx.require("leave.approve")
        if len(reason.strip()) < 5:
            raise ValueError("Le motif d'annulation est obligatoire.")

        request = self.requests.require(conn, request_uuid)
        if request.status in (LeaveStatus.CANCELLED.value, LeaveStatus.REJECTED.value):
            raise ValueError("Cette demande est déjà annulée ou refusée.")

        was_approved = request.status in (
            LeaveStatus.APPROVED.value,
            LeaveStatus.TAKEN.value,
        )

        self.requests.update(
            conn,
            request_uuid,
            {
                "status": LeaveStatus.CANCELLED.value,
                "cancelled_by": self.ctx.write.user_uuid,
                "cancelled_at": utc_iso(),
                "cancel_reason": reason.strip(),
            },
        )

        leave_type = self.types.get(conn, request.leave_type_uuid)
        if was_approved and leave_type is not None and leave_type.deducts_balance:
            # Écriture compensatoire : le débit d'origine reste au journal.
            self.ledger.add(
                conn,
                employee_uuid=request.employee_uuid,
                leave_type_uuid=request.leave_type_uuid,
                year=date.fromisoformat(request.start_date).year,
                entry_type=LeaveLedgerEntry.CANCELLED,
                days=float(request.days_count),
                effective_date=local_today().isoformat(),
                leave_request_uuid=request_uuid,
                note=f"Annulation de {request.reference} : {reason.strip()}",
            )

        employee = self.employees.detail(conn, request.employee_uuid)
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.LEAVE,
                action="leave.cancel",
                message=f"Congé {request.reference} annulé pour {_name(employee)}.",
                severity=Severity.WARNING,
                entity_type="leave_requests",
                entity_uuid=request_uuid,
                entity_label=_name(employee),
                justification=reason.strip(),
                details={"recredited": was_approved},
            ),
        )

    # --- Absences ------------------------------------------------------------

    def justify_absence(
        self,
        conn: Connection,
        employee_uuid: str,
        day: str,
        justification: str,
        *,
        document_uuid: str | None = None,
    ) -> None:
        self.ctx.require("leave.approve")
        if len(justification.strip()) < 5:
            raise ValueError("La justification est obligatoire.")

        existing = self.absences.on_date(conn, employee_uuid, day)
        values = {
            "is_justified": True,
            "justification": justification.strip(),
            "document_uuid": document_uuid,
            "justified_by": self.ctx.write.user_uuid,
            "justified_at": utc_iso(),
        }

        if existing is None:
            self.absences.create(
                conn,
                {
                    "uuid": new_uuid(),
                    "employee_uuid": employee_uuid,
                    "absence_date": day,
                    "duration": "FULL_DAY",
                    "detected_automatically": False,
                    **values,
                },
            )
        else:
            self.absences.update(conn, existing.uuid, values)

        employee = self.employees.detail(conn, employee_uuid)
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.CORRECTION,
                action="absence.justify",
                message=f"Absence du {_fr(day)} justifiée pour {_name(employee)}.",
                severity=Severity.INFO,
                entity_type="absences",
                entity_uuid=employee_uuid,
                entity_label=_name(employee),
                justification=justification.strip(),
            ),
        )

    # --- Divers --------------------------------------------------------------

    def _service_absence_ratio(
        self, conn: Connection, employee: Row | None, form: LeaveForm
    ) -> float | None:
        """Proportion du service déjà absente sur la période demandée (C10)."""
        if employee is None or not employee.service_uuid:
            return None

        colleagues = self.employees.search(conn, service_uuid=employee.service_uuid)
        if len(colleagues) <= 1:
            return None

        overlapping = self.requests.overlapping_period(
            conn, form.start_date, form.end_date
        )
        service_members = {row.uuid for row in colleagues}
        absent = {
            row.employee_uuid
            for row in overlapping
            if row.employee_uuid in service_members
        }
        absent.add(form.employee_uuid)
        return len(absent) / len(service_members)


def _period(form: LeaveForm) -> LeavePeriod:
    return LeavePeriod(
        start=date.fromisoformat(form.start_date),
        end=date.fromisoformat(form.end_date),
        start_half_day=form.start_half_day,
        end_half_day=form.end_half_day,
    )


def _name(employee: Row | None) -> str:
    if employee is None:
        return "employé inconnu"
    return f"{employee.last_name.upper()} {employee.first_name}"


def _fr(iso: str) -> str:
    try:
        return date.fromisoformat(iso).strftime("%d/%m/%Y")
    except ValueError:
        return iso

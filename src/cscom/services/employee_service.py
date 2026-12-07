"""Gestion du personnel : fiches, badges, affectations.

Le service porte les règles, l'interface ne fait que saisir. Chaque écriture est
journalisée avec le détail de ce qui a changé (avant / après), pour que
l'administration puisse répondre plus tard à « qui a modifié cette fiche ? ».
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy.engine import Connection, Row

from cscom.config.secrets import get_store
from cscom.core.clock import local_today, utc_iso
from cscom.core.enums import (
    AuditCategory,
    BadgeRevokeReason,
    ContractType,
    EmployeeStatus,
    Severity,
)
from cscom.core.security.badge_token import generate_badge_code
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.data.repositories.base_repo import new_uuid
from cscom.data.repositories.employee_repo import (
    BadgeRepository,
    EmployeeRepository,
    EmployeeScheduleRepository,
    ScheduleRepository,
    ServiceRepository,
)
from cscom.services.context import AppContext

# Champs recopiés tels quels depuis le formulaire vers la fiche.
_EDITABLE_FIELDS: tuple[str, ...] = (
    "last_name", "first_name", "gender", "birth_date", "birth_place", "national_id",
    "marital_status", "children_count", "phone", "phone_alt", "email", "address",
    "emergency_contact_name", "emergency_contact_phone", "service_uuid",
    "position_uuid", "manager_uuid", "contract_type", "hire_date",
    "contract_end_date", "is_shift_worker", "exempt_from_punch", "notes",
)

# Champs dont la modification mérite d'apparaître dans le journal.
_TRACKED_FIELDS: tuple[str, ...] = (
    "last_name", "first_name", "matricule", "service_uuid", "position_uuid",
    "contract_type", "hire_date", "status", "phone", "is_shift_worker",
    "exempt_from_punch",
)


@dataclass(slots=True)
class EmployeeForm:
    """Données saisies dans le formulaire de fiche employé."""

    last_name: str
    first_name: str
    hire_date: str
    service_uuid: str | None = None
    position_uuid: str | None = None
    contract_type: str | None = ContractType.CDI.value
    matricule: str | None = None
    gender: str | None = None
    birth_date: str | None = None
    birth_place: str | None = None
    national_id: str | None = None
    marital_status: str | None = None
    children_count: int = 0
    phone: str | None = None
    phone_alt: str | None = None
    email: str | None = None
    address: str | None = None
    emergency_contact_name: str | None = None
    emergency_contact_phone: str | None = None
    manager_uuid: str | None = None
    contract_end_date: str | None = None
    is_shift_worker: bool = False
    exempt_from_punch: bool = False
    notes: str | None = None

    def as_values(self) -> dict[str, Any]:
        return {field_name: getattr(self, field_name) for field_name in _EDITABLE_FIELDS}


@dataclass(slots=True)
class ValidationResult:
    ok: bool
    errors: dict[str, str] = field(default_factory=dict)

    def add(self, field_name: str, message: str) -> None:
        self.errors[field_name] = message
        self.ok = False


@dataclass(frozen=True, slots=True)
class BadgeIssue:
    badge_uuid: str
    badge_code: str
    serial: int


class EmployeeService:
    def __init__(self, context: AppContext) -> None:
        self.ctx = context
        self.employees = EmployeeRepository(context.write)
        self.badges = BadgeRepository(context.write)
        self.schedules = ScheduleRepository(context.write)
        self.assignments = EmployeeScheduleRepository(context.write)
        self.audit = AuditRepository(context.write)

    # --- Validation ----------------------------------------------------------

    def validate(
        self, conn: Connection, form: EmployeeForm, *, employee_uuid: str | None = None
    ) -> ValidationResult:
        result = ValidationResult(ok=True)

        if not form.last_name.strip():
            result.add("last_name", "Le nom est obligatoire.")
        if not form.first_name.strip():
            result.add("first_name", "Le prénom est obligatoire.")
        if not form.hire_date:
            result.add("hire_date", "La date d'embauche est obligatoire.")

        if form.hire_date:
            try:
                hired = date.fromisoformat(form.hire_date)
            except ValueError:
                result.add("hire_date", "Date d'embauche invalide.")
            else:
                if hired > local_today():
                    result.add("hire_date", "La date d'embauche ne peut pas être dans le futur.")

        if form.birth_date:
            try:
                born = date.fromisoformat(form.birth_date)
            except ValueError:
                result.add("birth_date", "Date de naissance invalide.")
            else:
                age = (local_today() - born).days / 365.25
                if age < 15:
                    result.add("birth_date", "L'employé doit avoir au moins 15 ans.")
                elif age > 75:
                    result.add("birth_date", "Date de naissance improbable, vérifiez la saisie.")

        if (
            form.contract_end_date
            and form.hire_date
            and form.contract_end_date < form.hire_date
        ):
            result.add(
                "contract_end_date", "La fin de contrat ne peut pas précéder l'embauche."
            )

        if form.matricule and self.employees.matricule_taken(
            conn, form.matricule, ignore_uuid=employee_uuid
        ):
            result.add("matricule", "Ce matricule est déjà attribué à un autre employé.")

        if form.manager_uuid and form.manager_uuid == employee_uuid:
            result.add("manager_uuid", "Un employé ne peut pas être son propre responsable.")

        return result

    # --- Création ------------------------------------------------------------

    def create(
        self, conn: Connection, form: EmployeeForm, *, issue_badge: bool = True
    ) -> tuple[str, BadgeIssue | None]:
        self.ctx.require("employee.create")

        validation = self.validate(conn, form)
        if not validation.ok:
            raise ValueError("; ".join(validation.errors.values()))

        matricule = form.matricule or self.employees.next_matricule(
            conn, date.fromisoformat(form.hire_date).year
        )
        employee_uuid = new_uuid()
        self.employees.create(
            conn,
            {
                "uuid": employee_uuid,
                "matricule": matricule,
                "status": EmployeeStatus.ACTIVE.value,
                **form.as_values(),
            },
        )

        self._assign_default_schedule(conn, employee_uuid, form)

        badge: BadgeIssue | None = None
        if issue_badge and self.ctx.can("badge.issue"):
            badge = self.issue_badge(conn, employee_uuid, log=False)

        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.EMPLOYEE,
                action="employee.create",
                message=(
                    f"Création de la fiche de {form.last_name.upper()} {form.first_name} "
                    f"({matricule})."
                ),
                severity=Severity.INFO,
                entity_type="employees",
                entity_uuid=employee_uuid,
                entity_label=f"{form.last_name.upper()} {form.first_name} ({matricule})",
                details={"badge_emis": badge.badge_code if badge else None},
            ),
            **self._actor(),
        )
        return employee_uuid, badge

    def _assign_default_schedule(
        self, conn: Connection, employee_uuid: str, form: EmployeeForm
    ) -> None:
        """Rattache l'horaire du service, sinon l'horaire administratif."""
        schedule_uuid: str | None = None
        if form.service_uuid:
            service_row = ServiceRepository(self.ctx.write).get(conn, form.service_uuid)
            if service_row is not None:
                schedule_uuid = service_row.default_schedule_uuid

        if schedule_uuid is None:
            default = self.schedules.default_schedule(conn)
            schedule_uuid = default.uuid if default is not None else None

        if schedule_uuid:
            self.assignments.assign(
                conn,
                employee_uuid,
                schedule_uuid,
                valid_from=form.hire_date,
                reason="Affectation à l'embauche",
            )

    # --- Modification --------------------------------------------------------

    def update(self, conn: Connection, employee_uuid: str, form: EmployeeForm) -> None:
        self.ctx.require("employee.update")

        validation = self.validate(conn, form, employee_uuid=employee_uuid)
        if not validation.ok:
            raise ValueError("; ".join(validation.errors.values()))

        before = self.employees.require(conn, employee_uuid)
        values = form.as_values()
        if form.matricule:
            values["matricule"] = form.matricule

        changes = self._diff(before, values)
        if not changes:
            return

        self.employees.update(conn, employee_uuid, values)
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.EMPLOYEE,
                action="employee.update",
                message=(
                    f"Modification de la fiche de {before.last_name.upper()} "
                    f"{before.first_name} : {', '.join(sorted(changes))}."
                ),
                severity=Severity.INFO,
                entity_type="employees",
                entity_uuid=employee_uuid,
                entity_label=f"{before.last_name.upper()} {before.first_name} ({before.matricule})",
                details={"modifications": changes},
            ),
            **self._actor(),
        )

    @staticmethod
    def _diff(before: Row, values: dict[str, Any]) -> dict[str, dict[str, Any]]:
        changes: dict[str, dict[str, Any]] = {}
        for field_name in _TRACKED_FIELDS:
            if field_name not in values:
                continue
            old = getattr(before, field_name, None)
            new = values[field_name]
            if isinstance(old, bool) or isinstance(new, bool):
                old, new = bool(old), bool(new)
            if old != new:
                changes[field_name] = {"avant": old, "après": new}
        return changes

    def deactivate(
        self,
        conn: Connection,
        employee_uuid: str,
        *,
        departure_date: str,
        reason: str,
        revoke_badge: bool = True,
    ) -> None:
        """Sortie des effectifs. La fiche et l'historique sont conservés."""
        self.ctx.require("employee.deactivate")
        if len(reason.strip()) < 5:
            raise ValueError("Le motif de départ est obligatoire.")

        before = self.employees.require(conn, employee_uuid)
        self.employees.update(
            conn,
            employee_uuid,
            {
                "status": EmployeeStatus.LEFT.value,
                "departure_date": departure_date,
                "departure_reason": reason,
            },
        )
        if revoke_badge:
            self.badges.revoke_active(
                conn,
                employee_uuid,
                reason=BadgeRevokeReason.DEPARTURE.value,
                note=f"Départ le {departure_date}",
            )

        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.EMPLOYEE,
                action="employee.deactivate",
                message=(
                    f"Sortie des effectifs de {before.last_name.upper()} {before.first_name} "
                    f"le {departure_date}."
                ),
                severity=Severity.WARNING,
                entity_type="employees",
                entity_uuid=employee_uuid,
                entity_label=f"{before.last_name.upper()} {before.first_name} ({before.matricule})",
                justification=reason,
            ),
            **self._actor(),
        )

    def delete_record(self, conn: Connection, employee_uuid: str, *, reason: str) -> None:
        """Supprime une fiche créée par erreur (fiche de test, doublon).

        Réservé au développeur et aux fiches déjà sorties des effectifs : un
        agent en activité se sort d'abord des effectifs, ce qui garde une trace
        lisible. La fiche est masquée partout (suppression logique synchronisée)
        ; son historique de pointage et le journal restent intacts.
        """
        from cscom.data.repositories.employee_repo import FaceEncodingRepository
        from cscom.sync import pulse

        self.ctx.require("employee.delete")
        if len(reason.strip()) < 5:
            raise ValueError("Le motif de suppression est obligatoire.")
        before = self.employees.require(conn, employee_uuid)
        if before.status != EmployeeStatus.LEFT.value:
            raise ValueError(
                "Seule une fiche sortie des effectifs peut être supprimée : "
                "faites d'abord « Sortie des effectifs »."
            )

        self.badges.revoke_active(
            conn,
            employee_uuid,
            reason=BadgeRevokeReason.DEPARTURE.value,
            note="Fiche supprimée",
        )
        FaceEncodingRepository(self.ctx.write).deactivate_all_for(conn, employee_uuid)
        self.employees.soft_delete(conn, employee_uuid)

        label = f"{before.last_name.upper()} {before.first_name} ({before.matricule})"
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.EMPLOYEE,
                action="employee.delete",
                message=f"Suppression de la fiche {label}.",
                severity=Severity.CRITICAL,
                entity_type="employees",
                entity_uuid=employee_uuid,
                entity_label=label,
                justification=reason.strip(),
            ),
            **self._actor(),
        )
        pulse.request_push()

    def reactivate(self, conn: Connection, employee_uuid: str) -> None:
        self.ctx.require("employee.update")
        before = self.employees.require(conn, employee_uuid)
        self.employees.update(
            conn,
            employee_uuid,
            {
                "status": EmployeeStatus.ACTIVE.value,
                "departure_date": None,
                "departure_reason": None,
            },
        )
        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.EMPLOYEE,
                action="employee.reactivate",
                message=(
                    f"Réintégration de {before.last_name.upper()} {before.first_name} "
                    "dans les effectifs."
                ),
                severity=Severity.WARNING,
                entity_type="employees",
                entity_uuid=employee_uuid,
                entity_label=f"{before.last_name.upper()} {before.first_name}",
            ),
            **self._actor(),
        )

    # --- Badges --------------------------------------------------------------

    def issue_badge(
        self, conn: Connection, employee_uuid: str, *, log: bool = True
    ) -> BadgeIssue:
        """Émet un badge. Le précédent, s'il existe, est révoqué."""
        self.ctx.require("badge.issue")
        employee = self.employees.require(conn, employee_uuid)

        self.badges.revoke_active(
            conn,
            employee_uuid,
            reason=BadgeRevokeReason.REISSUE.value,
            note="Remplacé par un nouveau badge",
        )

        serial = self.badges.next_serial(conn, employee_uuid)
        code = generate_badge_code(employee_uuid, serial, get_store().badge_key())
        badge_uuid = self.badges.create(
            conn,
            {
                "employee_uuid": employee_uuid,
                "badge_code": code,
                "serial": serial,
                "issued_at": utc_iso(),
                "issued_by": self.ctx.write.user_uuid,
                "is_active": True,
                "printed_count": 0,
            },
        )

        if log:
            self.audit.write(
                conn,
                AuditEntry(
                    category=AuditCategory.EMPLOYEE,
                    action="badge.issue",
                    message=(
                        f"Émission du badge n°{serial} pour {employee.last_name.upper()} "
                        f"{employee.first_name}."
                    ),
                    severity=Severity.INFO,
                    entity_type="employee_badges",
                    entity_uuid=badge_uuid,
                    entity_label=f"{employee.last_name.upper()} {employee.first_name}",
                    details={"serie": serial},
                ),
                **self._actor(),
            )
        return BadgeIssue(badge_uuid=badge_uuid, badge_code=code, serial=serial)

    def revoke_badge(
        self, conn: Connection, employee_uuid: str, *, reason: BadgeRevokeReason, note: str
    ) -> None:
        """Désactive le badge sans en émettre un nouveau (perte déclarée)."""
        self.ctx.require("badge.revoke")
        employee = self.employees.require(conn, employee_uuid)
        badge_uuid = self.badges.revoke_active(conn, employee_uuid, reason=reason.value, note=note)
        if badge_uuid is None:
            raise ValueError("Cet employé n'a pas de badge actif.")

        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.EMPLOYEE,
                action="badge.revoke",
                message=(
                    f"Badge de {employee.last_name.upper()} {employee.first_name} révoqué "
                    f"— {reason.label.lower()}."
                ),
                severity=Severity.WARNING,
                entity_type="employee_badges",
                entity_uuid=badge_uuid,
                entity_label=f"{employee.last_name.upper()} {employee.first_name}",
                justification=note,
            ),
            **self._actor(),
        )

    # --- Journalisation ------------------------------------------------------

    def _actor(self) -> dict[str, Any]:
        user = self.ctx.user
        return {
            "username": user.username if user else None,
            "role": user.role.value if user else None,
            "device_name": self.ctx.device.name,
        }

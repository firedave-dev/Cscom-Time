"""Parcours congés et gardes de bout en bout."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import select

from cscom.core.enums import ContractType, DeviceType
from cscom.core.rules.shift_rules import week_start
from cscom.data import schema
from cscom.data.database import connection, transaction
from cscom.data.repositories.employee_repo import ServiceRepository
from cscom.services import leave_service as leave_module
from cscom.services.auth_service import AuthService
from cscom.services.bootstrap_service import BootstrapService
from cscom.services.context import AppContext, PermissionDenied
from cscom.services.employee_service import EmployeeForm, EmployeeService
from cscom.services.leave_service import LeaveForm, LeaveService
from cscom.services.shift_service import ShiftService, ShiftWarning

MONDAY = date(2026, 8, 24)

# Les congés s'acquièrent au mois et se demandent avec préavis : une date
# « dans quatre semaines » tombe l'année suivante en décembre, où rien n'est
# encore acquis. Le jour courant est donc figé en milieu d'année.
TODAY = date(2026, 6, 15)


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch) -> None:
    monkeypatch.setattr(leave_module, "local_today", lambda: TODAY)


@pytest.fixture
def centre(context: AppContext):
    """Centre installé, session admin ouverte, deux agents de garde."""
    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Poste RH", device_type=DeviceType.ADMIN
        )
    passwords = {a.role.value: a.temporary_password for a in result.accounts}
    with transaction() as conn:
        AuthService(context).sign_in(conn, "administration", passwords["ADMIN"])

    with connection() as conn:
        services = {
            row.code: row.uuid
            for row in ServiceRepository(context.write).list_active(conn)
        }

    people = []
    for last_name in ("Diarra", "Traoré"):
        with transaction() as conn:
            uuid, _ = EmployeeService(context).create(
                conn,
                EmployeeForm(
                    last_name=last_name,
                    first_name="Test",
                    hire_date="2023-01-10",
                    service_uuid=services.get("MAT"),
                    is_shift_worker=True,
                ),
            )
        people.append(uuid)
    return context, people, services


# --- Congés -------------------------------------------------------------------

def test_leave_accrual_then_request_then_approval(centre) -> None:
    """Le parcours complet : acquisition, demande, validation, solde débité."""
    context, people, _ = centre
    service = LeaveService(context)
    employee = people[0]

    with transaction() as conn:
        accrued = service.ensure_accrual(conn, employee)
    assert accrued > 0

    with connection() as conn:
        annual = service.types.by_code(conn, "ANNUAL")
        before = service.balance(conn, employee, annual.uuid)
    assert before.remaining == accrued

    # Le congé doit respecter le préavis : on le place dans quelques semaines.
    start = week_start(TODAY + timedelta(weeks=4))
    form = LeaveForm(
        employee_uuid=employee,
        leave_type_uuid=annual.uuid,
        start_date=start.isoformat(),
        end_date=(start + timedelta(days=5)).isoformat(),
    )
    with transaction() as conn:
        request_uuid = service.submit(conn, form)

    with connection() as conn:
        pending = service.balance(conn, employee, annual.uuid)
    assert pending.pending == 6.0
    assert pending.remaining == before.remaining - 6.0

    with transaction() as conn:
        service.approve(conn, request_uuid)

    with connection() as conn:
        after = service.balance(conn, employee, annual.uuid)
    assert after.taken == 6.0
    assert after.pending == 0.0
    assert after.remaining == before.remaining - 6.0


def test_accrual_runs_only_once_per_year(centre) -> None:
    context, people, _ = centre
    service = LeaveService(context)

    with transaction() as conn:
        first = service.ensure_accrual(conn, people[0])
    with transaction() as conn:
        second = service.ensure_accrual(conn, people[0])

    assert first > 0
    assert second == 0.0


def test_interns_accrue_nothing(centre) -> None:
    """D6 — un stagiaire n'a pas de solde de congés."""
    context, _, services = centre
    with transaction() as conn:
        intern, _ = EmployeeService(context).create(
            conn,
            EmployeeForm(
                last_name="Stagiaire",
                first_name="Test",
                hire_date="2026-01-05",
                contract_type=ContractType.STAGE.value,
                service_uuid=services.get("MAT"),
            ),
        )
    with transaction() as conn:
        accrued = LeaveService(context).ensure_accrual(conn, intern)
    assert accrued == 0.0


def test_cancelling_an_approved_leave_gives_the_days_back(centre) -> None:
    """C9 — le débit d'origine reste au journal, un crédit le compense."""
    context, people, _ = centre
    service = LeaveService(context)
    employee = people[0]

    with transaction() as conn:
        service.ensure_accrual(conn, employee)
    with connection() as conn:
        annual = service.types.by_code(conn, "ANNUAL")
        before = service.balance(conn, employee, annual.uuid)

    # Le congé doit respecter le préavis : on le place dans quelques semaines.
    start = week_start(TODAY + timedelta(weeks=4))
    with transaction() as conn:
        request_uuid = service.submit(
            conn,
            LeaveForm(
                employee_uuid=employee,
                leave_type_uuid=annual.uuid,
                start_date=start.isoformat(),
                end_date=(start + timedelta(days=5)).isoformat(),
            ),
        )
    with transaction() as conn:
        service.approve(conn, request_uuid)
    with transaction() as conn:
        service.cancel(conn, request_uuid, "Congé reporté à la demande du chef de service.")

    with connection() as conn:
        after = service.balance(conn, employee, annual.uuid)
        entries = service.ledger.entries(conn, employee, annual.uuid, 2026)

    assert after.remaining == before.remaining
    # Le débit et le crédit coexistent : l'histoire reste lisible.
    kinds = [entry.entry_type for entry in entries]
    assert "TAKEN" in kinds
    assert "CANCELLED" in kinds


def test_rejection_requires_a_reason(centre) -> None:
    context, people, _ = centre
    service = LeaveService(context)
    # Le congé doit respecter le préavis : on le place dans quelques semaines.
    start = week_start(TODAY + timedelta(weeks=4))
    with transaction() as conn:
        service.ensure_accrual(conn, people[0])
        annual = service.types.by_code(conn, "ANNUAL")
        request_uuid = service.submit(
            conn,
            LeaveForm(
                employee_uuid=people[0],
                leave_type_uuid=annual.uuid,
                start_date=start.isoformat(),
                end_date=(start + timedelta(days=2)).isoformat(),
            ),
        )

    with pytest.raises(ValueError, match="motif"), transaction() as conn:
        service.reject(conn, request_uuid, "non")


def test_balance_adjustment_is_journalised(centre) -> None:
    context, people, _ = centre
    service = LeaveService(context)

    with connection() as conn:
        annual = service.types.by_code(conn, "ANNUAL")
    with transaction() as conn:
        service.adjust(conn, people[0], annual.uuid, 2.5, "Reliquat 2025 non reporté")

    with connection() as conn:
        balance = service.balance(conn, people[0], annual.uuid)
        entry = conn.execute(
            select(schema.audit_logs).where(
                schema.audit_logs.c.action == "leave.adjust_balance"
            )
        ).one()

    assert balance.remaining == 2.5
    assert entry.justification == "Reliquat 2025 non reporté"


def test_a_pointage_account_cannot_approve_leave(centre) -> None:
    context, people, _ = centre
    service = LeaveService(context)

    with connection() as conn:
        annual = service.types.by_code(conn, "ANNUAL")
    # Le congé doit respecter le préavis : on le place dans quelques semaines.
    start = week_start(TODAY + timedelta(weeks=4))
    with transaction() as conn:
        service.ensure_accrual(conn, people[0])
        request_uuid = service.submit(
            conn,
            LeaveForm(
                employee_uuid=people[0],
                leave_type_uuid=annual.uuid,
                start_date=start.isoformat(),
                end_date=(start + timedelta(days=2)).isoformat(),
            ),
        )

    from cscom.core.enums import Role
    from cscom.services.context import CurrentUser

    context.sign_in(
        CurrentUser(
            uuid="u-pointage",
            username="pointage",
            full_name="Chargé de pointage",
            role=Role.POINTAGE,
            must_change_password=False,
        ),
        "session",
    )
    with pytest.raises(PermissionDenied), transaction() as conn:
        service.approve(conn, request_uuid)


# --- Gardes -------------------------------------------------------------------

def test_assigning_a_shift_shows_up_in_the_week_grid(centre) -> None:
    context, people, services = centre
    service = ShiftService(context)

    with connection() as conn:
        types = {row.code: row.uuid for row in service.types.list_active(conn)}
    assert "J" in types, "les types de garde doivent être initialisés"

    with transaction() as conn:
        service.assign(conn, people[0], MONDAY, types["J"], service_uuid=services.get("MAT"))

    with connection() as conn:
        grid = service.week_grid(conn, MONDAY)

    assert grid.code_for(people[0], MONDAY) == "J"
    assert any(employee.uuid == people[0] for employee in grid.employees)


def test_reassigning_the_same_shift_is_harmless(centre) -> None:
    """Re-cliquer une case déjà remplie ne doit ni échouer ni créer un doublon."""
    context, people, _ = centre
    service = ShiftService(context)

    with connection() as conn:
        types = {row.code: row.uuid for row in service.types.list_active(conn)}

    with transaction() as conn:
        first = service.assign(conn, people[0], MONDAY, types["N"], force=True)
    with transaction() as conn:
        second = service.assign(conn, people[0], MONDAY, types["N"], force=True)

    assert first == second

    with connection() as conn:
        rows = service.assignments.for_employee_day(
            conn, people[0], MONDAY.isoformat()
        )
    assert len(rows) == 1


def test_genuinely_overlapping_shifts_are_refused(centre) -> None:
    """Garde de 24 h le lundi, puis nuit du lundi : les créneaux se recouvrent."""
    context, people, _ = centre
    service = ShiftService(context)

    with connection() as conn:
        types = {row.code: row.uuid for row in service.types.list_active(conn)}

    with transaction() as conn:
        service.assign(conn, people[0], MONDAY, types["G24"], force=True)

    with pytest.raises(ValueError, match="garde"), transaction() as conn:
        service.assign(conn, people[0], MONDAY, types["N"], force=True)


def test_shift_during_approved_leave_is_refused(centre) -> None:
    context, people, _ = centre
    leaves = LeaveService(context)
    shifts = ShiftService(context)

    with connection() as conn:
        annual = leaves.types.by_code(conn, "ANNUAL")
        types = {row.code: row.uuid for row in shifts.types.list_active(conn)}

    # Le congé doit respecter le préavis : on le place dans quelques semaines.
    start = week_start(TODAY + timedelta(weeks=4))
    with transaction() as conn:
        leaves.ensure_accrual(conn, people[0])
        request_uuid = leaves.submit(
            conn,
            LeaveForm(
                employee_uuid=people[0],
                leave_type_uuid=annual.uuid,
                start_date=start.isoformat(),
                end_date=(start + timedelta(days=4)).isoformat(),
            ),
        )
    with transaction() as conn:
        leaves.approve(conn, request_uuid)

    with pytest.raises(ValueError, match="congé"), transaction() as conn:
        shifts.assign(conn, people[0], start, types["J"])


def test_safety_rest_asks_for_confirmation(centre) -> None:
    """G4 — bloquant serait ingérable, silencieux serait dangereux."""
    context, people, _ = centre
    service = ShiftService(context)

    with connection() as conn:
        types = {row.code: row.uuid for row in service.types.list_active(conn)}

    with transaction() as conn:
        service.assign(conn, people[0], MONDAY, types["G24"], force=True)

    with pytest.raises(ShiftWarning), transaction() as conn:
        service.assign(conn, people[0], MONDAY + timedelta(days=1), types["J"])

    # Avec confirmation, la garde passe.
    with transaction() as conn:
        service.assign(
            conn, people[0], MONDAY + timedelta(days=1), types["J"], force=True
        )
    with connection() as conn:
        grid = service.week_grid(conn, MONDAY)
    assert grid.code_for(people[0], MONDAY + timedelta(days=1)) == "J"


def test_duplicating_a_week_copies_the_plan(centre) -> None:
    context, people, _ = centre
    service = ShiftService(context)

    with connection() as conn:
        types = {row.code: row.uuid for row in service.types.list_active(conn)}

    with transaction() as conn:
        service.assign(conn, people[0], MONDAY, types["J"], force=True)
        service.assign(conn, people[1], MONDAY + timedelta(days=2), types["N"], force=True)

    next_week = MONDAY + timedelta(weeks=1)
    with transaction() as conn:
        copied = service.duplicate_week(conn, MONDAY, next_week)

    assert copied == 2
    with connection() as conn:
        grid = service.week_grid(conn, next_week)
    assert grid.code_for(people[0], next_week) == "J"
    assert grid.code_for(people[1], next_week + timedelta(days=2)) == "N"


def test_coverage_gaps_are_reported(centre) -> None:
    """Une nuit sans personne de garde est le vrai problème d'un centre."""
    context, people, _ = centre
    service = ShiftService(context)

    with connection() as conn:
        types = {row.code: row.uuid for row in service.types.list_active(conn)}
    with transaction() as conn:
        service.assign(conn, people[0], MONDAY, types["N"], force=True)

    with connection() as conn:
        grid = service.week_grid(conn, MONDAY, required_codes=("N",))

    # Une nuit couverte sur sept.
    assert len(grid.gaps) == 6


def test_removing_a_shift_clears_the_cell(centre) -> None:
    context, people, _ = centre
    service = ShiftService(context)

    with connection() as conn:
        types = {row.code: row.uuid for row in service.types.list_active(conn)}
    with transaction() as conn:
        service.assign(conn, people[0], MONDAY, types["J"], force=True)
    with transaction() as conn:
        removed = service.unassign(conn, people[0], MONDAY, types["J"])

    assert removed
    with connection() as conn:
        grid = service.week_grid(conn, MONDAY)
    assert grid.code_for(people[0], MONDAY) == ""


def test_week_starts_on_monday() -> None:
    assert week_start(date(2026, 8, 30)) == date(2026, 8, 24)  # un dimanche
    assert week_start(date(2026, 8, 24)) == date(2026, 8, 24)

"""Parcours complet : installation, connexion, création d'employé, badge.

Ces tests valident l'assemblage des couches : service métier, dépôt, base,
journal d'audit et file de synchronisation dans une seule transaction.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from cscom.config.secrets import get_store
from cscom.core.enums import BadgeRevokeReason, EmployeeStatus, Role
from cscom.core.security.badge_token import BadgeTokenError, parse_badge_code
from cscom.data import schema
from cscom.data.database import connection, transaction
from cscom.data.repositories.employee_repo import BadgeRepository, EmployeeRepository
from cscom.services.auth_service import AuthService
from cscom.services.bootstrap_service import BootstrapService
from cscom.services.context import AppContext, PermissionDenied
from cscom.services.employee_service import EmployeeForm, EmployeeService


@pytest.fixture
def booted(context: AppContext) -> tuple[AppContext, dict[str, str]]:
    """Poste installé, avec les trois comptes et leurs mots de passe."""
    from cscom.core.enums import DeviceType

    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Poste de test", device_type=DeviceType.ADMIN
        )
    return context, {a.role.value: a.temporary_password for a in result.accounts}


@pytest.fixture
def as_admin(booted) -> AppContext:
    context, passwords = booted
    with transaction() as conn:
        result = AuthService(context).sign_in(conn, "administration", passwords["ADMIN"])
    assert result.ok
    return context


# --- Installation ------------------------------------------------------------

def test_bootstrap_creates_the_three_accounts(booted) -> None:
    _, passwords = booted
    assert set(passwords) == {"POINTAGE", "ADMIN", "DEV"}

    with connection() as conn:
        rows = conn.execute(select(schema.users)).all()
    assert len(rows) == 3
    assert all(row.is_system for row in rows)
    # Les mots de passe viennent de la base centrale et sont définitifs : plus
    # de mot de passe provisoire à remplacer à la première connexion.
    assert not any(row.must_change_password for row in rows)


def test_bootstrap_is_not_run_twice(booted) -> None:
    context, _ = booted
    from cscom.core.enums import DeviceType

    with transaction() as conn:
        second = BootstrapService(context).initialise_locally(
            conn, device_name="Poste de test", device_type=DeviceType.ADMIN
        )
    assert not second.performed


def test_reference_data_is_seeded(booted) -> None:
    with connection() as conn:
        services = conn.execute(select(func.count()).select_from(schema.services)).scalar()
        leave_types = conn.execute(
            select(func.count()).select_from(schema.leave_types)
        ).scalar()
        shift_types = conn.execute(
            select(func.count()).select_from(schema.shift_types)
        ).scalar()
    assert services == 7
    assert leave_types == 6
    assert shift_types == 4  # J, N, G24, ASTR


# --- Connexion ---------------------------------------------------------------

def test_login_and_lockout(booted) -> None:
    context, passwords = booted
    auth = AuthService(context)

    for _ in range(5):
        with transaction() as conn:
            failed = auth.sign_in(conn, "administration", "mauvais")
        assert not failed.ok

    # Le bon mot de passe doit lui aussi être refusé une fois le compte bloqué.
    with transaction() as conn:
        blocked = auth.sign_in(conn, "administration", passwords["ADMIN"])
    assert not blocked.ok
    assert blocked.locked


def test_login_does_not_reveal_whether_the_account_exists(booted) -> None:
    context, _ = booted
    auth = AuthService(context)

    with transaction() as conn:
        unknown = auth.sign_in(conn, "inexistant", "peu-importe")
    with transaction() as conn:
        wrong = auth.sign_in(conn, "administration", "mauvais")

    assert unknown.message.startswith("Identifiant ou mot de passe incorrect")
    assert wrong.message.startswith("Identifiant ou mot de passe incorrect")


def test_failed_attempts_are_logged_as_security_events(booted) -> None:
    context, _ = booted
    with transaction() as conn:
        AuthService(context).sign_in(conn, "administration", "mauvais")

    with connection() as conn:
        entries = conn.execute(
            select(schema.audit_logs).where(schema.audit_logs.c.category == "SECURITY")
        ).all()
    assert any(entry.action == "auth.failed" for entry in entries)


# --- Employés ----------------------------------------------------------------

def _form(**overrides) -> EmployeeForm:
    values = {
        "last_name": "Diarra",
        "first_name": "Aminata",
        "hire_date": "2024-03-01",
        "phone": "+223 76 12 34 56",
    }
    values.update(overrides)
    return EmployeeForm(**values)


def test_create_employee_assigns_matricule_and_badge(as_admin: AppContext) -> None:
    service = EmployeeService(as_admin)
    with transaction() as conn:
        uuid, badge = service.create(conn, _form())

    assert badge is not None
    with connection() as conn:
        employee = EmployeeRepository(as_admin.write).require(conn, uuid)

    assert employee.matricule == "CSC-2024-001"
    assert employee.status == EmployeeStatus.ACTIVE.value

    token = parse_badge_code(badge.badge_code, get_store().badge_key())
    assert token.employee_uuid == uuid


def test_matricule_counter_restarts_each_year(as_admin: AppContext) -> None:
    service = EmployeeService(as_admin)
    with transaction() as conn:
        service.create(conn, _form(hire_date="2024-03-01"))
        service.create(conn, _form(last_name="Traoré", hire_date="2024-05-01"))
        third, _ = service.create(conn, _form(last_name="Keïta", hire_date="2025-01-15"))

    with connection() as conn:
        assert EmployeeRepository(as_admin.write).require(conn, third).matricule == "CSC-2025-001"


def test_creation_is_journalised(as_admin: AppContext) -> None:
    service = EmployeeService(as_admin)
    with transaction() as conn:
        uuid, _ = service.create(conn, _form())

    with connection() as conn:
        entries = conn.execute(
            select(schema.audit_logs).where(schema.audit_logs.c.entity_uuid == uuid)
        ).all()

    assert entries, "la création d'une fiche doit laisser une trace"
    entry = entries[0]
    assert entry.category == "EMPLOYEE"
    assert entry.username_snapshot == "administration"
    assert "Diarra".upper() in entry.message.upper()


def test_writes_are_queued_for_synchronisation(as_admin: AppContext) -> None:
    """Chaque écriture doit partir vers les autres postes, sans code supplémentaire."""
    with transaction() as conn:
        EmployeeService(as_admin).create(conn, _form())

    with connection() as conn:
        queued = conn.execute(
            select(schema.sync_outbox.c.entity_table).where(
                schema.sync_outbox.c.status == "PENDING"
            )
        ).scalars().all()

    assert "employees" in queued
    assert "employee_badges" in queued


def test_local_only_tables_are_not_queued(as_admin: AppContext) -> None:
    """Les sessions et le cache de calcul n'ont pas à circuler entre les postes."""
    with connection() as conn:
        queued = conn.execute(select(schema.sync_outbox.c.entity_table)).scalars().all()

    assert "user_sessions" not in queued
    assert "attendance_days" not in queued


def test_future_hire_date_is_refused(as_admin: AppContext) -> None:
    with transaction() as conn:
        result = EmployeeService(as_admin).validate(conn, _form(hire_date="2099-01-01"))
    assert not result.ok
    assert "hire_date" in result.errors


def test_duplicate_matricule_is_refused(as_admin: AppContext) -> None:
    service = EmployeeService(as_admin)
    with transaction() as conn:
        service.create(conn, _form())
    with transaction() as conn:
        result = service.validate(conn, _form(last_name="Autre", matricule="CSC-2024-001"))
    assert "matricule" in result.errors


# --- Badges ------------------------------------------------------------------

def test_reissuing_a_badge_invalidates_the_previous_one(as_admin: AppContext) -> None:
    """Le cœur de la gestion des badges perdus."""
    service = EmployeeService(as_admin)
    with transaction() as conn:
        uuid, first = service.create(conn, _form())
    with transaction() as conn:
        second = service.issue_badge(conn, uuid)

    assert second.serial == first.serial + 1

    with connection() as conn:
        badges = BadgeRepository(as_admin.write).history_for(conn, uuid)
        active = BadgeRepository(as_admin.write).active_for(conn, uuid)

    assert len(badges) == 2
    assert active.badge_code == second.badge_code
    assert sum(1 for badge in badges if badge.is_active) == 1


def test_revoking_a_badge_leaves_the_employee_without_one(as_admin: AppContext) -> None:
    service = EmployeeService(as_admin)
    with transaction() as conn:
        uuid, _ = service.create(conn, _form())
    with transaction() as conn:
        service.revoke_badge(
            conn, uuid, reason=BadgeRevokeReason.LOST, note="Perdu au marché le 22/08"
        )

    with connection() as conn:
        assert BadgeRepository(as_admin.write).active_for(conn, uuid) is None


def test_revocation_reason_is_kept_in_the_journal(as_admin: AppContext) -> None:
    service = EmployeeService(as_admin)
    with transaction() as conn:
        uuid, _ = service.create(conn, _form())
    with transaction() as conn:
        service.revoke_badge(
            conn, uuid, reason=BadgeRevokeReason.STOLEN, note="Vol déclaré à la mairie"
        )

    with connection() as conn:
        entry = conn.execute(
            select(schema.audit_logs).where(schema.audit_logs.c.action == "badge.revoke")
        ).one()
    assert entry.justification == "Vol déclaré à la mairie"
    assert entry.severity == "WARNING"


# --- Départ ------------------------------------------------------------------

def test_departure_keeps_the_record_and_revokes_the_badge(as_admin: AppContext) -> None:
    service = EmployeeService(as_admin)
    with transaction() as conn:
        uuid, _ = service.create(conn, _form())
    with transaction() as conn:
        service.deactivate(
            conn, uuid, departure_date="2026-08-31", reason="Fin de contrat à durée déterminée"
        )

    with connection() as conn:
        employee = EmployeeRepository(as_admin.write).require(conn, uuid)
        assert employee.status == EmployeeStatus.LEFT.value
        assert employee.departure_date == "2026-08-31"
        assert BadgeRepository(as_admin.write).active_for(conn, uuid) is None


def test_departure_without_reason_is_refused(as_admin: AppContext) -> None:
    service = EmployeeService(as_admin)
    with transaction() as conn:
        uuid, _ = service.create(conn, _form())

    with pytest.raises(ValueError, match="motif"), transaction() as conn:
        service.deactivate(conn, uuid, departure_date="2026-08-31", reason="x")


# --- Permissions -------------------------------------------------------------

def test_pointage_account_cannot_create_an_employee(booted) -> None:
    context, passwords = booted
    with transaction() as conn:
        assert AuthService(context).sign_in(conn, "pointage", passwords["POINTAGE"]).ok

    with pytest.raises(PermissionDenied), transaction() as conn:
        EmployeeService(context).create(conn, _form())


def test_pointage_account_cannot_issue_a_badge(booted) -> None:
    context, passwords = booted
    with transaction() as conn:
        AuthService(context).sign_in(conn, "pointage", passwords["POINTAGE"])

    assert context.user is not None
    assert context.user.role is Role.POINTAGE

    with pytest.raises(PermissionDenied), transaction() as conn:
        EmployeeService(context).issue_badge(conn, "peu-importe")


def test_badge_of_a_departed_employee_no_longer_verifies_as_active(
    as_admin: AppContext,
) -> None:
    """Le jeton reste techniquement signé : c'est la base qui le refuse."""
    service = EmployeeService(as_admin)
    with transaction() as conn:
        uuid, badge = service.create(conn, _form())
    with transaction() as conn:
        service.deactivate(conn, uuid, departure_date="2026-08-31", reason="Démission")

    token = parse_badge_code(badge.badge_code, get_store().badge_key())
    assert token.employee_uuid == uuid

    with connection() as conn:
        stored = BadgeRepository(as_admin.write).by_code(conn, badge.badge_code)
    assert stored is not None
    assert not stored.is_active
    assert stored.revoke_reason == BadgeRevokeReason.DEPARTURE.value


def test_unknown_badge_raises(as_admin: AppContext) -> None:
    with pytest.raises(BadgeTokenError):
        parse_badge_code("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", get_store().badge_key())

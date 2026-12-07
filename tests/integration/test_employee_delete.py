"""Suppression d'une fiche créée par erreur : réservée au développeur, synchronisée."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from cscom.core.enums import DeviceType
from cscom.data import schema
from cscom.data.database import connection, transaction
from cscom.data.repositories.employee_repo import EmployeeRepository
from cscom.services.auth_service import AuthService
from cscom.services.bootstrap_service import BootstrapService
from cscom.services.context import AppContext
from cscom.services.employee_service import EmployeeForm, EmployeeService
from cscom.sync.engine import SyncEngine
from tests.sync.test_sync_engine import FakeBackend


def _signed_in(context: AppContext, account: str) -> AppContext:
    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Poste", device_type=DeviceType.ADMIN
        )
    passwords = {a.role.value: a.temporary_password for a in result.accounts}
    role = {"dev": "DEV", "administration": "ADMIN"}[account]
    with transaction() as conn:
        assert AuthService(context).sign_in(conn, account, passwords[role]).ok
    return context


def _test_record(context: AppContext, *, left: bool = True) -> str:
    service = EmployeeService(context)
    with transaction() as conn:
        uuid, _ = service.create(
            conn, EmployeeForm(last_name=";nbv", first_name="poijh", hire_date="2026-11-03")
        )
        if left:
            service.deactivate(conn, uuid, departure_date="2026-11-03", reason="Fiche de test")
    return uuid


def test_the_developer_deletes_a_test_record_everywhere(context: AppContext) -> None:
    ctx = _signed_in(context, "dev")
    uuid = _test_record(ctx)

    with transaction() as conn:
        EmployeeService(ctx).delete_record(conn, uuid, reason="Fiche de test")

    with connection() as conn:
        listed = EmployeeRepository(ctx.write).search(conn)
        logged = conn.execute(
            select(schema.audit_logs).where(schema.audit_logs.c.action == "employee.delete")
        ).one()
    assert uuid not in {row.uuid for row in listed}
    assert logged.severity == "CRITICAL"

    backend = FakeBackend()
    with transaction() as conn:
        SyncEngine(backend, ctx.write).push_only(conn)
    assert backend.store["employees"][uuid]["deleted_at"] is not None


def test_an_active_employee_must_leave_first(context: AppContext) -> None:
    ctx = _signed_in(context, "dev")
    uuid = _test_record(ctx, left=False)
    with pytest.raises(ValueError, match="Sortie des effectifs"), transaction() as conn:
        EmployeeService(ctx).delete_record(conn, uuid, reason="Fiche de test")


def test_administration_cannot_delete(context: AppContext) -> None:
    ctx = _signed_in(context, "administration")
    uuid = _test_record(ctx)
    with pytest.raises(PermissionError), transaction() as conn:
        EmployeeService(ctx).delete_record(conn, uuid, reason="Fiche de test")

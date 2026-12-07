"""Signalements du kiosque : visibles au tableau de bord, puis clôturés."""

from __future__ import annotations

import pytest

from cscom.core.enums import DeviceType, IncidentStatus, IncidentType
from cscom.data.database import connection, transaction
from cscom.data.repositories.attendance_repo import IncidentRepository
from cscom.services.auth_service import AuthService
from cscom.services.bootstrap_service import BootstrapService
from cscom.services.context import AppContext
from cscom.services.incident_service import IncidentService
from cscom.ui.views.dashboard.dashboard_view import _todo_hint


def _centre(context: AppContext, account: str) -> AppContext:
    with transaction() as conn:
        result = BootstrapService(context).initialise_locally(
            conn, device_name="Poste", device_type=DeviceType.ADMIN
        )
    passwords = {a.role.value: a.temporary_password for a in result.accounts}
    role = {"administration": "ADMIN", "pointage": "POINTAGE"}[account]
    with transaction() as conn:
        assert AuthService(context).sign_in(conn, account, passwords[role]).ok
    return context


def _report(context: AppContext) -> str:
    with transaction() as conn:
        return IncidentRepository(context.write).report(
            conn,
            incident_type=IncidentType.FORGOT_BADGE.value,
            description="ANNE KODIO",
        )


def test_an_open_incident_is_listed_then_closed(context: AppContext) -> None:
    ctx = _centre(context, "administration")
    uuid = _report(ctx)
    service = IncidentService(ctx)

    with connection() as conn:
        listed = service.open_incidents(conn)
    assert [(i.uuid, i.kind, i.description) for i in listed] == [
        (uuid, "Badge oublié", "ANNE KODIO")
    ]

    with transaction() as conn:
        service.close(conn, uuid, resolved=True, note="Pointage saisi à 7 h 45.")

    with connection() as conn:
        assert service.open_incidents(conn) == []
        row = IncidentRepository(ctx.write).get(conn, uuid)
    assert row.status == IncidentStatus.RESOLVED.value
    assert row.resolution_note == "Pointage saisi à 7 h 45."


def test_closing_requires_a_note_and_the_permission(context: AppContext) -> None:
    ctx = _centre(context, "administration")
    uuid = _report(ctx)
    with pytest.raises(ValueError), transaction() as conn:
        IncidentService(ctx).close(conn, uuid, resolved=False, note="  ")

    with transaction() as conn:
        IncidentService(ctx).close(conn, uuid, resolved=False, note="Erreur de manipulation")
        assert IncidentRepository(ctx.write).get(conn, uuid).status == "DISMISSED"
    with pytest.raises(ValueError), transaction() as conn:
        IncidentService(ctx).close(conn, uuid, resolved=True, note="Encore")


def test_the_kiosk_account_cannot_close(context: AppContext) -> None:
    ctx = _centre(context, "pointage")
    uuid = _report(ctx)
    with pytest.raises(PermissionError), transaction() as conn:
        IncidentService(ctx).close(conn, uuid, resolved=True, note="Réglé")


def test_the_dashboard_says_what_is_waiting() -> None:
    assert _todo_hint(0, 2) == "2 signalement(s) du kiosque"
    assert _todo_hint(1, 2) == "1 demande(s) de congé · 2 signalement(s) du kiosque"
    assert _todo_hint(0, 0) == "rien en attente"


def test_dashboard_and_print_dialog_show_the_new_controls(context: AppContext) -> None:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication, QPushButton

    app = QApplication.instance() or QApplication([])
    ctx = _centre(context, "administration")
    _report(ctx)

    from cscom.ui.dialogs.badge_print_dialog import BadgePrintDialog
    from cscom.ui.views.dashboard.dashboard_view import DashboardView

    view = DashboardView(ctx)
    view.show()
    app.processEvents()
    assert view.incidents_card.isVisible()
    buttons = [b.text() for b in view.incidents_card.findChildren(QPushButton)]
    assert buttons == ["Clôturer…"]
    view.close()

    dialog = BadgePrintDialog(ctx)
    assert dialog.renew.isVisibleTo(dialog)
    dialog.renew.setChecked(True)
    assert dialog.print_button.text() == "Renouveler et générer la planche"
    dialog.close()

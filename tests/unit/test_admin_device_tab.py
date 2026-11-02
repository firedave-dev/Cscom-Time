from __future__ import annotations

import os

import pytest
from PyQt6.QtWidgets import QApplication

from cscom.core.enums import Role
from cscom.services.audio_feedback import AudioFeedback
from cscom.services.context import AppContext, CurrentUser
from cscom.ui.views.admin.admin_view import AdminView


@pytest.fixture(scope="module")
def qt_app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _view_for(context: AppContext, role: Role, name: str) -> AdminView:
    context.sign_in(
        CurrentUser(
            uuid=f"user-{role.value.lower()}",
            username=name.lower(),
            full_name=name,
            role=role,
            must_change_password=False,
        ),
        f"session-{role.value.lower()}",
    )
    return AdminView(context)


def test_central_device_tab_is_only_built_for_developer(
    qt_app: QApplication, context: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(AudioFeedback, "available_voices", staticmethod(lambda: []))
    developer_view = _view_for(context, Role.DEV, "Développeur")
    assert any(
        developer_view.tabs.tabText(index) == "Postes centraux"
        for index in range(developer_view.tabs.count())
    )
    developer_view._central_devices = [
        {
            "device_id": "device-1",
            "name": "Kiosque entrée",
            "device_type": "KIOSK",
            "status": "APPROVED",
            "hostname": "KIOSK-PC",
            "app_version": "1.0",
            "active_sessions": 2,
        },
        {
            "device_id": "device-2",
            "name": "Bureau",
            "device_type": "ADMIN",
            "status": "REVOKED",
            "active_sessions": 0,
        },
    ]
    developer_view._update_device_stats()
    developer_view._filter_central_devices()
    assert developer_view.central_devices_table.rowCount() == 2
    developer_view.central_device_search.setText("kiosque")
    assert developer_view.central_devices_table.rowCount() == 1
    developer_view.central_device_search.clear()
    developer_view.central_device_filter.setCurrentIndex(1)
    assert developer_view.central_devices_table.rowCount() == 1
    developer_view.close()

    administrator_view = _view_for(context, Role.ADMIN, "Administration")
    assert all(
        administrator_view.tabs.tabText(index) != "Postes centraux"
        for index in range(administrator_view.tabs.count())
    )
    administrator_view.close()

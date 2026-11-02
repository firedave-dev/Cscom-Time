from __future__ import annotations

import os

import pytest
from PyQt6.QtWidgets import QApplication, QScrollArea

from cscom.ui.theme import apply_theme
from cscom.ui.views.employees.form_dialog import EmployeeFormDialog


@pytest.fixture(scope="module")
def qt_app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_employee_form_fields_fit_compact_dialog(qt_app: QApplication, context) -> None:
    apply_theme(qt_app, "light")
    dialog = EmployeeFormDialog(context)
    dialog.resize(480, 420)
    dialog.show()
    qt_app.processEvents()

    scroll_area = dialog.tabs.currentWidget()
    assert isinstance(scroll_area, QScrollArea)
    assert scroll_area.viewport().width() > 0
    assert dialog.last_name.width() >= 120
    assert dialog.last_name.geometry().right() <= dialog.last_name.parentWidget().width()

    dialog.close()

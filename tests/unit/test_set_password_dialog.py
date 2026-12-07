"""Le développeur choisit lui-même le nouveau mot de passe d'un compte."""

from __future__ import annotations

import os

import pytest
from PyQt6.QtWidgets import QApplication

from cscom.ui.views.admin.admin_view import _SetPasswordDialog


@pytest.fixture(scope="module")
def qt_app() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _filled(first: str, second: str) -> _SetPasswordDialog:
    dialog = _SetPasswordDialog("pointage")
    dialog.first.setText(first)
    dialog.second.setText(second)
    dialog._validate()
    return dialog


def test_a_valid_password_is_accepted(qt_app: QApplication) -> None:
    dialog = _filled("Socoura2026", "Socoura2026")
    assert dialog.result() == _SetPasswordDialog.DialogCode.Accepted
    assert dialog.password() == "Socoura2026"


@pytest.mark.parametrize(
    ("first", "second", "message"),
    [
        ("court1", "court1", "caractères"),
        ("sanschiffre", "sanschiffre", "chiffre"),
        ("Socoura2026", "Socoura2027", "identiques"),
    ],
)
def test_an_invalid_entry_is_refused_with_a_reason(
    qt_app: QApplication, first: str, second: str, message: str
) -> None:
    dialog = _filled(first, second)
    assert dialog.result() != _SetPasswordDialog.DialogCode.Accepted
    assert message in dialog.error.text()

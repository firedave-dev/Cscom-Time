"""Sortie des effectifs d'un employé.

Ce n'est jamais une suppression : la fiche, les pointages et l'historique de
congés restent en base. Un centre doit pouvoir produire l'attestation d'un agent
parti il y a deux ans.
"""

from __future__ import annotations

from PyQt6.QtCore import QDate
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy.engine import Row

from cscom.data.database import transaction
from cscom.services.context import AppContext
from cscom.services.employee_service import EmployeeService
from cscom.ui.widgets.common import ghost_button, notify, primary_button
from cscom.ui.widgets.date_picker import DatePicker


class DeactivateDialog(QDialog):
    def __init__(self, context: AppContext, employee: Row, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.employee = employee
        self.service = EmployeeService(context)

        self.setWindowTitle("Sortie des effectifs")
        self.setMinimumWidth(480)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 18)
        layout.setSpacing(12)

        title = QLabel("Sortie des effectifs")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        subject = QLabel(
            f"{employee.last_name.upper()} {employee.first_name} — {employee.matricule}"
        )
        subject.setObjectName("PageSubtitle")
        layout.addWidget(subject)

        note = QLabel(
            "La fiche est conservée avec tout son historique. L'employé n'apparaîtra "
            "plus dans les effectifs actifs et ne pourra plus pointer."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        layout.addWidget(note)

        layout.addWidget(self._label("Date de départ"))
        self.departure_date = DatePicker(QDate.currentDate())
        self.departure_date.setCalendarPopup(True)
        self.departure_date.setDisplayFormat("dd/MM/yyyy")
        layout.addWidget(self.departure_date)

        layout.addWidget(self._label("Motif du départ (obligatoire)"))
        self.reason = QPlainTextEdit()
        self.reason.setPlaceholderText(
            "Fin de contrat, démission, mutation, retraite…"
        )
        self.reason.setMaximumHeight(90)
        layout.addWidget(self.reason)

        self.revoke_badge = QCheckBox("Désactiver le badge (recommandé)")
        self.revoke_badge.setChecked(True)
        layout.addWidget(self.revoke_badge)

        self.error = QLabel()
        self.error.setObjectName("FieldError")
        self.error.setWordWrap(True)
        self.error.setVisible(False)
        layout.addWidget(self.error)

        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        confirm = primary_button("Confirmer la sortie", self._submit)
        confirm.setObjectName("Danger")
        buttons.addWidget(confirm)
        layout.addLayout(buttons)

    @staticmethod
    def _label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("FieldLabel")
        return label

    def _submit(self) -> None:
        reason = self.reason.toPlainText().strip()
        if len(reason) < 5:
            self.error.setText("Le motif du départ est obligatoire.")
            self.error.setVisible(True)
            return

        departure = self.departure_date.date().toString("yyyy-MM-dd")
        try:
            with transaction() as conn:
                self.service.deactivate(
                    conn,
                    self.employee.uuid,
                    departure_date=departure,
                    reason=reason,
                    revoke_badge=self.revoke_badge.isChecked(),
                )
        except PermissionError as exc:
            self.error.setText(str(exc))
            self.error.setVisible(True)
            return
        except ValueError as exc:
            self.error.setText(str(exc))
            self.error.setVisible(True)
            return

        notify(self.parent() or self, "Sortie des effectifs enregistrée.", "success")
        self.accept()

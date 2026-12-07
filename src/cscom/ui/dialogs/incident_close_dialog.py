"""Clôture d'un signalement du kiosque : réglé, ou classé sans suite."""

from __future__ import annotations

from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from cscom.core.clock import parse_iso
from cscom.services.incident_service import OpenIncident
from cscom.ui.formatting import format_display_datetime
from cscom.ui.widgets.common import ghost_button, primary_button, separator


def describe(incident: OpenIncident) -> str:
    """Une ligne lisible : quoi, qui, quand, où."""
    moment = parse_iso(incident.occurred_at)
    parts = [f"<b>{incident.kind}</b>"]
    if incident.employee:
        parts.append(incident.employee)
    elif incident.description:
        parts.append(incident.description)
    if moment is not None:
        parts.append(format_display_datetime(moment))
    if incident.device:
        parts.append(incident.device)
    return " — ".join(parts)


class IncidentCloseDialog(QDialog):
    def __init__(self, incident: OpenIncident, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.resolved = True
        self.setWindowTitle("Clôturer un signalement")
        self.setMinimumWidth(460)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(12)

        title = QLabel("Clôturer un signalement")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        summary = QLabel(describe(incident))
        summary.setWordWrap(True)
        layout.addWidget(summary)
        if incident.description and incident.employee:
            detail = QLabel(incident.description)
            detail.setObjectName("Muted")
            detail.setWordWrap(True)
            layout.addWidget(detail)

        layout.addWidget(QLabel("Ce qui a été fait :"))
        self.note = QPlainTextEdit()
        self.note.setPlaceholderText(
            "Ex. : pointage corrigé à 7 h 45, badge réimprimé, erreur de manipulation…"
        )
        self.note.setFixedHeight(90)
        layout.addWidget(self.note)

        self.error = QLabel()
        self.error.setObjectName("FieldError")
        self.error.setVisible(False)
        layout.addWidget(self.error)

        layout.addWidget(separator())
        buttons = QHBoxLayout()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        buttons.addStretch()
        buttons.addWidget(ghost_button("Classer sans suite", lambda: self._finish(False)))
        buttons.addWidget(primary_button("Marquer comme réglé", lambda: self._finish(True)))
        layout.addLayout(buttons)

    def note_text(self) -> str:
        return self.note.toPlainText().strip()

    def _finish(self, resolved: bool) -> None:
        if not self.note_text():
            self.error.setText("Indiquez en quelques mots ce qui a été fait.")
            self.error.setVisible(True)
            return
        self.resolved = resolved
        self.accept()

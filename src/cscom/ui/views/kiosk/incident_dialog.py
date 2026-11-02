"""Signalement d'un problème depuis le poste de pointage.

C'est la seule action, en dehors du pointage lui-même, ouverte au chargé de
pointage. Elle existe pour que l'agent qui n'arrive pas à pointer ne reparte
pas sans laisser de trace : sans ce bouton, l'oubli deviendrait une absence
injustifiée que personne ne pourrait expliquer trois semaines plus tard.

Les motifs sont proposés en gros boutons plutôt qu'en liste déroulante : on
s'en sert debout, souvent dans l'urgence.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from cscom.core.enums import AuditCategory, IncidentType, Severity
from cscom.data.database import transaction
from cscom.data.repositories.attendance_repo import IncidentRepository
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.services.context import AppContext
from cscom.ui.widgets.common import ghost_button, notify, primary_button

# Ordre choisi pour l'usage réel : ce qui arrive le plus souvent en premier.
_CHOICES: tuple[IncidentType, ...] = (
    IncidentType.FORGOT_BADGE,
    IncidentType.BADGE_LOST,
    IncidentType.QR_UNREADABLE,
    IncidentType.FACE_FAILED,
    IncidentType.CAMERA_ERROR,
    IncidentType.OTHER,
)


class IncidentDialog(QDialog):
    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self._selected: IncidentType | None = None

        self.setWindowTitle("Signaler un problème")
        self.setMinimumSize(460, 360)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 28, 32, 24)
        layout.setSpacing(16)

        title = QLabel("Que s'est-il passé ?")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        note = QLabel(
            "L'administration recevra votre signalement et régularisera la "
            "situation. Le pointage n'est pas enregistré."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        layout.addWidget(note)

        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        choices = QWidget()
        grid = QVBoxLayout(choices)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        for choice in _CHOICES:
            button = QPushButton(choice.label)
            button.setCheckable(True)
            button.setObjectName("ChoiceButton")
            button.setMinimumHeight(46)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _, c=choice: self._select(c))
            self._group.addButton(button)
            grid.addWidget(button)
        scroll = QScrollArea()
        scroll.setWidget(choices)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setMinimumHeight(150)
        scroll.setMaximumHeight(220)
        layout.addWidget(scroll, 1)

        self.name_hint = QLabel("Précisions (nom de l'agent, circonstances)")
        self.name_hint.setObjectName("FieldLabel")
        layout.addWidget(self.name_hint)

        self.description = QPlainTextEdit()
        self.description.setPlaceholderText(
            "Ex : Mme DIARRA a oublié son badge à la maison, arrivée à 07h50."
        )
        self.description.setMinimumHeight(72)
        layout.addWidget(self.description)

        self.error = QLabel()
        self.error.setObjectName("FieldError")
        self.error.setWordWrap(True)
        self.error.setVisible(False)
        layout.addWidget(self.error)

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = ghost_button("Annuler", self.reject)
        cancel.setMinimumHeight(46)
        buttons.addWidget(cancel)
        send = primary_button("Envoyer le signalement", self._submit)
        send.setMinimumHeight(46)
        buttons.addWidget(send)
        layout.addLayout(buttons)

    def _select(self, choice: IncidentType) -> None:
        self._selected = choice
        self.error.setVisible(False)

    def _submit(self) -> None:
        if self._selected is None:
            self.error.setText("Choisissez d'abord ce qui s'est passé.")
            self.error.setVisible(True)
            return

        description = self.description.toPlainText().strip()
        if len(description) < 5:
            self.error.setText(
                "Ajoutez une précision : sans le nom de l'agent, "
                "l'administration ne pourra rien régulariser."
            )
            self.error.setVisible(True)
            return

        with transaction() as conn:
            uuid = IncidentRepository(self.ctx.write).report(
                conn,
                incident_type=self._selected.value,
                description=description,
            )
            AuditRepository(self.ctx.write).write(
                conn,
                AuditEntry(
                    category=AuditCategory.PUNCH,
                    action="incident.report",
                    message=f"Incident signalé au poste de pointage : {self._selected.label}.",
                    severity=Severity.WARNING,
                    entity_type="incidents",
                    entity_uuid=uuid,
                    details={"type": self._selected.value, "description": description},
                ),
            )

        notify(self.parent() or self, "Signalement transmis à l'administration.", "success")
        self.accept()

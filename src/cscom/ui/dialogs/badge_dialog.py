"""Gestion du badge d'un employé : consultation, réémission, révocation, impression."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from cscom.core.clock import parse_iso
from cscom.core.enums import BadgeRevokeReason
from cscom.data.database import connection, transaction
from cscom.data.repositories.employee_repo import BadgeRepository, EmployeeRepository
from cscom.reports.pdf.badge_sheet import BadgeData, qr_pixmap, render_badge_sheet
from cscom.services.context import AppContext
from cscom.services.employee_service import EmployeeService
from cscom.ui.widgets.common import (
    Card,
    StatusPill,
    ghost_button,
    notify,
    primary_button,
    separator,
)


class BadgeDialog(QDialog):
    """Écran du badge.

    Le QR affiché est celui du badge **actif**. Réémettre invalide immédiatement
    l'ancien : c'est ce qui rend un badge perdu inoffensif, et c'est écrit noir
    sur blanc à l'écran pour que ce soit un geste conscient.
    """

    def __init__(
        self, context: AppContext, employee_uuid: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.ctx = context
        self.employee_uuid = employee_uuid
        self.service = EmployeeService(context)
        self._last_pdf: Path | None = None

        self.setWindowTitle("Badge de l'employé")
        self.setMinimumSize(520, 460)
        self.setObjectName("Root")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        self._layout = QVBoxLayout(content)
        self._layout.setContentsMargins(26, 22, 26, 20)
        self._layout.setSpacing(14)

        self._build()
        self._reload()
        scroll.setWidget(content)
        root.addWidget(scroll)

    def _build(self) -> None:
        self.title = QLabel()
        self.title.setObjectName("PageTitle")
        self._layout.addWidget(self.title)

        self.subtitle = QLabel()
        self.subtitle.setObjectName("PageSubtitle")
        self._layout.addWidget(self.subtitle)

        self.card = Card()
        body = self.card.body()

        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setMinimumHeight(160)
        body.addWidget(self.qr_label)

        self.status_row = QHBoxLayout()
        self.status_row.addStretch()
        self.status_pill = StatusPill("", "neutral")
        self.status_row.addWidget(self.status_pill)
        self.status_row.addStretch()
        body.addLayout(self.status_row)

        self.details = QLabel()
        self.details.setObjectName("Muted")
        self.details.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.details.setWordWrap(True)
        body.addWidget(self.details)

        self._layout.addWidget(self.card)
        self._layout.addStretch()
        self._layout.addWidget(separator())

        actions = QHBoxLayout()
        self.print_button = ghost_button("Imprimer le badge…", self._print_badge)
        actions.addWidget(self.print_button)

        self.revoke_button = ghost_button("Déclarer perdu…", self._revoke)
        actions.addWidget(self.revoke_button)

        actions.addStretch()
        actions.addWidget(ghost_button("Fermer", self.accept))
        self.reissue_button = primary_button("Réémettre un badge", self._reissue)
        actions.addWidget(self.reissue_button)
        self._layout.addLayout(actions)

    # --- Données -------------------------------------------------------------

    def _reload(self) -> None:
        with connection() as conn:
            employee = EmployeeRepository(self.ctx.write).detail(conn, self.employee_uuid)
            badge = BadgeRepository(self.ctx.write).active_for(conn, self.employee_uuid)
            history = BadgeRepository(self.ctx.write).history_for(conn, self.employee_uuid)

        if employee is None:
            self.title.setText("Employé introuvable")
            return

        self._employee = employee
        self._badge = badge

        self.title.setText(f"{employee.last_name.upper()} {employee.first_name}")
        self.subtitle.setText(
            f"{employee.matricule} · {employee.position_title or 'Fonction non précisée'}"
            f" · {employee.service_name or 'Service non précisé'}"
        )

        can_issue = self.ctx.can("badge.issue")
        self.reissue_button.setEnabled(can_issue)
        self.revoke_button.setEnabled(can_issue and badge is not None)
        self.print_button.setEnabled(badge is not None)

        if badge is None:
            self.qr_label.setPixmap(_placeholder_pixmap())
            self.qr_label.setText("")
            self.status_pill.setText("Aucun badge actif")
            self.status_pill.set_tone("danger")
            revoked = len(history)
            self.details.setText(
                "Cet employé ne peut pas pointer tant qu'aucun badge ne lui est attribué."
                + (f"\n{revoked} badge(s) révoqué(s) dans l'historique." if revoked else "")
            )
            self.reissue_button.setText("Émettre un badge")
            return

        self.qr_label.setPixmap(qr_pixmap(badge.badge_code, 240))
        self.status_pill.setText(f"Badge n°{badge.serial} — actif")
        self.status_pill.set_tone("success")

        issued = parse_iso(badge.issued_at)
        issued_text = issued.strftime("%d/%m/%Y") if issued else "date inconnue"
        printed = int(badge.printed_count or 0)
        self.details.setText(
            f"Émis le {issued_text} · imprimé {printed} fois\n"
            "Ce QR code identifie l'employé au poste de pointage. "
            "Il est signé : un badge recopié sans la clé du centre est refusé."
        )
        self.reissue_button.setText("Réémettre un badge")

    # --- Actions -------------------------------------------------------------

    def _reissue(self) -> None:
        has_badge = self._badge is not None
        if has_badge:
            confirm = QMessageBox.question(
                self,
                "Réémettre le badge",
                "Un nouveau badge va être créé.\n\n"
                f"Le badge n°{self._badge.serial} actuellement en circulation sera "
                "immédiatement refusé au pointage.\n\nContinuer ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return

        try:
            with transaction() as conn:
                self.service.issue_badge(conn, self.employee_uuid)
        except PermissionError as exc:
            notify(self, str(exc), "error")
            return

        notify(self, "Nouveau badge émis.", "success")
        self._reload()

    def _revoke(self) -> None:
        dialog = _RevokeDialog(self)
        if not dialog.exec():
            return

        try:
            with transaction() as conn:
                self.service.revoke_badge(
                    conn,
                    self.employee_uuid,
                    reason=dialog.reason(),
                    note=dialog.note(),
                )
        except PermissionError as exc:
            notify(self, str(exc), "error")
            return
        except ValueError as exc:
            notify(self, str(exc), "error")
            return

        notify(self, "Badge désactivé.", "warning")
        self._reload()

    def _print_badge(self) -> None:
        if self._badge is None:
            return

        data = BadgeData(
            full_name=f"{self._employee.last_name.upper()} {self._employee.first_name}",
            matricule=self._employee.matricule,
            badge_code=self._badge.badge_code,
            service=self._employee.service_name,
            position=self._employee.position_title,
            serial=int(self._badge.serial),
        )
        try:
            path = render_badge_sheet([data])
        except Exception as exc:  # pragma: no cover - dépend du système de fichiers
            notify(self, f"Impossible de créer le document : {exc}", "error")
            return

        with transaction() as conn:
            BadgeRepository(self.ctx.write).mark_printed(conn, self._badge.uuid)

        self._last_pdf = path
        _open_file(path)
        notify(self, "Badge prêt à imprimer.", "success")
        self._reload()


class _RevokeDialog(QDialog):
    """Motif de révocation — obligatoire, il finit dans le journal."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Déclarer un badge perdu ou hors service")
        self.setMinimumWidth(440)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(11)

        title = QLabel("Désactiver le badge")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        message = QLabel(
            "Le badge sera immédiatement refusé au poste de pointage. "
            "L'employé ne pourra plus pointer tant qu'un nouveau badge ne lui aura "
            "pas été remis."
        )
        message.setObjectName("Muted")
        message.setWordWrap(True)
        layout.addWidget(message)

        label = QLabel("Motif")
        label.setObjectName("FieldLabel")
        layout.addWidget(label)

        self.reason_combo = QComboBox()
        for reason in (
            BadgeRevokeReason.LOST,
            BadgeRevokeReason.STOLEN,
            BadgeRevokeReason.DAMAGED,
            BadgeRevokeReason.OTHER,
        ):
            self.reason_combo.addItem(reason.label, reason.value)
        layout.addWidget(self.reason_combo)

        note_label = QLabel("Précisions (obligatoire)")
        note_label.setObjectName("FieldLabel")
        layout.addWidget(note_label)

        self.note_field = QLineEdit()
        self.note_field.setPlaceholderText("Ex : perdu au marché le 22/08, déclaré par l'agent")
        layout.addWidget(self.note_field)

        self.error = QLabel()
        self.error.setObjectName("FieldError")
        self.error.setVisible(False)
        layout.addWidget(self.error)

        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        confirm = primary_button("Désactiver le badge", self._validate)
        confirm.setObjectName("Danger")
        buttons.addWidget(confirm)
        layout.addLayout(buttons)

    def _validate(self) -> None:
        if len(self.note_field.text().strip()) < 5:
            self.error.setText("Précisez le motif : cette information est conservée au journal.")
            self.error.setVisible(True)
            return
        self.accept()

    def reason(self) -> BadgeRevokeReason:
        return BadgeRevokeReason(self.reason_combo.currentData())

    def note(self) -> str:
        return self.note_field.text().strip()


def _placeholder_pixmap():
    from PyQt6.QtGui import QColor, QPainter, QPen, QPixmap

    pixmap = QPixmap(240, 240)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor("#CBD5E1"))
    pen.setWidth(2)
    pen.setStyle(Qt.PenStyle.DashLine)
    painter.setPen(pen)
    painter.drawRoundedRect(10, 10, 220, 220, 12, 12)
    painter.setPen(QColor("#94A3B8"))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "Pas de badge")
    painter.end()
    return pixmap


def _open_file(path: Path) -> None:
    """Ouvre le PDF avec la visionneuse du système."""
    try:
        if sys.platform == "win32":
            import os

            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.run(["open", str(path)], check=False)
        else:
            subprocess.run(["xdg-open", str(path)], check=False)
    except OSError:
        # Pas de visionneuse installée : le fichier existe, l'utilisateur le
        # retrouvera dans le dossier des exports.
        pass

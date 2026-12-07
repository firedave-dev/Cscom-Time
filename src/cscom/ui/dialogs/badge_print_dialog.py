"""Impression groupée des badges : tout le personnel ou un service."""

from __future__ import annotations

from PyQt6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from cscom.data.database import connection, transaction
from cscom.data.repositories.employee_repo import ServiceRepository
from cscom.services.badge_print_service import BadgeBatch, BadgePrintService
from cscom.services.context import AppContext
from cscom.ui.dialogs.badge_dialog import _open_file
from cscom.ui.widgets.common import ghost_button, notify, primary_button, separator

_MAX_LISTED = 8


class BadgePrintDialog(QDialog):
    def __init__(
        self,
        context: AppContext,
        parent: QWidget | None = None,
        *,
        service_uuid: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = context
        self.service = BadgePrintService(context)
        self._batch: BadgeBatch | None = None

        self.setWindowTitle("Imprimer des badges")
        self.setMinimumWidth(480)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(12)

        title = QLabel("Imprimer des badges")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        subtitle = QLabel(
            "Planche A4 de 9 badges verticaux, à découper. Imprimez à 100 %, "
            "sans « ajuster à la page », pour que le QR garde sa taille."
        )
        subtitle.setObjectName("Muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        self.everyone = QRadioButton("Tout le personnel")
        self.one_service = QRadioButton("Un service :")
        group = QButtonGroup(self)
        group.addButton(self.everyone)
        group.addButton(self.one_service)
        layout.addWidget(self.everyone)

        row = QHBoxLayout()
        row.addWidget(self.one_service)
        self.service_combo = QComboBox()
        self.service_combo.setMinimumWidth(220)
        with connection() as conn:
            for service in ServiceRepository(context.write).list_active(conn):
                self.service_combo.addItem(service.name, service.uuid)
        row.addWidget(self.service_combo, 1)
        layout.addLayout(row)

        if service_uuid and self.service_combo.findData(service_uuid) >= 0:
            self.one_service.setChecked(True)
            self.service_combo.setCurrentIndex(self.service_combo.findData(service_uuid))
        else:
            self.everyone.setChecked(True)
        self.one_service.setEnabled(self.service_combo.count() > 0)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.missing = QLabel()
        self.missing.setObjectName("Muted")
        self.missing.setWordWrap(True)
        layout.addWidget(self.missing)

        layout.addWidget(separator())
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        self.print_button = primary_button("Générer la planche PDF", self._print)
        buttons.addWidget(self.print_button)
        layout.addLayout(buttons)

        self.everyone.toggled.connect(self._update)
        self.service_combo.currentIndexChanged.connect(self._on_service_changed)
        self._update()

    def _on_service_changed(self) -> None:
        if not self.one_service.isChecked():
            self.one_service.setChecked(True)  # déclenche _update
        else:
            self._update()

    def _selected_service(self) -> str | None:
        return self.service_combo.currentData() if self.one_service.isChecked() else None

    def _update(self) -> None:
        try:
            with connection() as conn:
                self._batch = self.service.prepare(conn, self._selected_service())
        except PermissionError as error:
            self._batch = None
            self.summary.setText(str(error))
            self.print_button.setEnabled(False)
            return

        batch = self._batch
        count = len(batch.badges)
        pages = (count + 8) // 9
        self.summary.setText(
            f"<b>{count}</b> badge(s) à imprimer — {pages} page(s) A4."
            if count
            else "Aucun badge actif dans cette sélection."
        )
        self.print_button.setEnabled(count > 0)

        if batch.without_badge:
            listed = "<br>".join(batch.without_badge[:_MAX_LISTED])
            more = len(batch.without_badge) - _MAX_LISTED
            self.missing.setText(
                f"{len(batch.without_badge)} agent(s) sans badge actif, non imprimé(s) : "
                f"<br>{listed}" + (f"<br>… et {more} autre(s)." if more > 0 else "")
                + "<br>Émettez-leur un badge depuis « Badge et QR code »."
            )
            self.missing.setVisible(True)
        else:
            self.missing.setVisible(False)

    def _print(self) -> None:
        if not self._batch or not self._batch.badges:
            return
        try:
            with transaction() as conn:
                path = self.service.print_batch(conn, self._batch)
        except (PermissionError, ValueError) as error:
            notify(self, str(error), "error")
            return
        except OSError as error:  # pragma: no cover - dépend du système de fichiers
            notify(self, f"Impossible de créer le document : {error}", "error")
            return

        _open_file(path)
        count = len(self._batch.badges)
        notify(self.parentWidget() or self, f"{count} badge(s) prêts à imprimer.", "success")
        self.accept()

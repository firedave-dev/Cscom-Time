"""Choix de la caméra du poste.

Sur un portable, brancher une webcam USB ne suffit pas : Windows expose alors
deux — parfois trois — caméras, et rien n'indique laquelle est laquelle. Cet
écran les repère, écarte celles qui ne renvoient rien d'exploitable, et surtout
**montre l'image en direct** : c'est le seul moyen fiable de savoir laquelle on
a choisie.

Le repérage prend quelques secondes par caméra — c'est le temps d'ouverture du
pilote, pas un défaut. Il est donc déclenché par un bouton, jamais à
l'ouverture de la fenêtre.
"""

from __future__ import annotations

import numpy as np
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QBoxLayout,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cscom.biometrics.camera import CameraError, CameraInfo, CameraWorker, probe_cameras, to_qimage
from cscom.data.database import connection, transaction
from cscom.services.context import AppContext
from cscom.services.device_settings import camera_index, set_camera_index
from cscom.ui.widgets.common import Card, ghost_button, notify, primary_button, separator

AUTO = "auto"


class _ProbeWorker(QThread):
    """Repérage dans un fil séparé : l'ouverture d'un pilote bloque plusieurs secondes."""

    finished_probing = pyqtSignal(object)

    def run(self) -> None:
        try:
            self.finished_probing.emit(probe_cameras(3))
        except Exception:
            self.finished_probing.emit([])


class CameraDialog(QDialog):
    """Repérer, essayer et retenir la caméra du poste."""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.saved = False
        self._cameras: list[CameraInfo] = []
        self._preview: CameraWorker | None = None
        self._probe: _ProbeWorker | None = None

        self.setWindowTitle("Choisir la caméra du poste")
        self.setMinimumSize(520, 400)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(12)

        title = QLabel("Caméra du poste")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        subtitle = QLabel(
            "Ce réglage ne concerne que cet ordinateur : il n'est jamais "
            "transmis aux autres postes."
        )
        subtitle.setObjectName("PageSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        body = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._body_layout = body
        body.setSpacing(18)

        left = Card()
        left.add_title("Caméras détectées")
        self.list = QListWidget()
        self.list.setMinimumWidth(140)
        self.list.currentRowChanged.connect(self._on_selection)
        left.body().addWidget(self.list)

        self.status = QLabel("Cliquez sur « Rechercher les caméras ».")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        left.body().addWidget(self.status)

        left.body().addWidget(
            ghost_button("Rechercher les caméras", self._start_probe)
        )
        body.addWidget(left, 2)

        right = Card()
        right.add_title("Aperçu", "L'image de la caméra sélectionnée.")
        self.preview = QLabel()
        self.preview.setObjectName("KioskPreview")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(220, 160)
        self.preview.setText("Aucune caméra sélectionnée")
        right.body().addWidget(self.preview)
        body.addWidget(right, 3)

        layout.addLayout(body, 1)
        layout.addWidget(separator())

        buttons = QHBoxLayout()
        self.current_label = QLabel()
        self.current_label.setObjectName("Muted")
        buttons.addWidget(self.current_label)
        buttons.addStretch()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        buttons.addWidget(primary_button("Utiliser cette caméra", self._save))
        layout.addLayout(buttons)

        self._show_current()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        compact = self.width() < 850
        self._body_layout.setDirection(
            QBoxLayout.Direction.TopToBottom
            if compact
            else QBoxLayout.Direction.LeftToRight
        )
        preview_width, preview_height = (180, 130) if compact else (220, 160)
        self.preview.setMinimumSize(preview_width, preview_height)

    # --- État courant --------------------------------------------------------

    def _show_current(self) -> None:
        with connection() as conn:
            current = camera_index(conn)
        self.current_label.setText(
            "Réglage actuel : détection automatique"
            if current is None
            else f"Réglage actuel : caméra {current}"
        )
        self._current = current

    # --- Repérage ------------------------------------------------------------

    def _start_probe(self) -> None:
        if self._probe is not None and self._probe.isRunning():
            return

        self._stop_preview()
        self.list.clear()
        self.status.setText(
            "Recherche en cours… Chaque caméra demande quelques secondes "
            "d'ouverture."
        )

        self._probe = _ProbeWorker(self)
        self._probe.finished_probing.connect(self._on_probed)
        self._probe.start()

    def _on_probed(self, cameras: list[CameraInfo]) -> None:
        self._cameras = cameras
        self.list.clear()

        auto = QListWidgetItem("Détection automatique (recommandé)")
        auto.setData(Qt.ItemDataRole.UserRole, AUTO)
        self.list.addItem(auto)

        for camera in cameras:
            item = QListWidgetItem(camera.description)
            item.setData(Qt.ItemDataRole.UserRole, camera.index)
            self.list.addItem(item)

        if not cameras:
            self.status.setText(
                "Aucune caméra exploitable détectée.\n"
                "Vérifiez que la webcam est branchée et que son cache est ouvert, "
                "puis relancez la recherche."
            )
            return

        self.status.setText(
            f"{len(cameras)} caméra(s) exploitable(s). "
            "Sélectionnez-en une pour voir son image.\n"
            "Les caméras infrarouges de reconnaissance Windows sont écartées "
            "automatiquement : elles ne renvoient que du noir."
        )

        # Présélectionne le réglage en vigueur.
        target = AUTO if self._current is None else self._current
        for row in range(self.list.count()):
            if self.list.item(row).data(Qt.ItemDataRole.UserRole) == target:
                self.list.setCurrentRow(row)
                return
        self.list.setCurrentRow(0)

    # --- Aperçu --------------------------------------------------------------

    def _on_selection(self, row: int) -> None:
        self._stop_preview()
        if row < 0:
            return

        value = self.list.item(row).data(Qt.ItemDataRole.UserRole)
        if value == AUTO:
            self.preview.setPixmap(QPixmap())
            self.preview.setText(
                "L'application choisira seule la caméra la mieux définie\n"
                "parmi celles qui renvoient une image."
            )
            return

        self.preview.setText("Ouverture de la caméra…")
        self._preview = CameraWorker(int(value), self)
        self._preview.frameReady.connect(self._on_frame)
        self._preview.failed.connect(self._on_failure)
        self._preview.start()

    def _on_frame(self, frame: np.ndarray) -> None:
        pixmap = QPixmap.fromImage(to_qimage(frame)).scaled(
            self.preview.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.preview.setPixmap(pixmap)

    def _on_failure(self, error: CameraError) -> None:
        self.preview.setPixmap(QPixmap())
        self.preview.setText(f"{error.title}\n\n{error.advice}")

    def _stop_preview(self) -> None:
        if self._preview is not None:
            self._preview.stop()
            self._preview = None

    # --- Enregistrement ------------------------------------------------------

    def _save(self) -> None:
        row = self.list.currentRow()
        if row < 0:
            notify(self, "Choisissez d'abord une caméra.", "warning")
            return

        value = self.list.item(row).data(Qt.ItemDataRole.UserRole)
        index = None if value == AUTO else int(value)
        label = "" if index is None else self.list.item(row).text()

        with transaction() as conn:
            set_camera_index(conn, index, label=label, user_uuid=self.ctx.write.user_uuid)

        self.saved = True
        notify(
            self.parent() or self,
            "Caméra enregistrée. Elle sera utilisée au prochain démarrage du "
            "poste de pointage.",
            "success",
        )
        self.accept()

    # --- Fermeture -----------------------------------------------------------

    def closeEvent(self, event) -> None:
        self._stop_preview()
        if self._probe is not None and self._probe.isRunning():
            self._probe.wait(4000)
        event.accept()

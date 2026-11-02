"""Enregistrement du visage de référence d'un employé.

Étape faite une fois, au bureau, par l'administration — jamais au kiosque.
Sa qualité conditionne tous les pointages futurs de la personne : une
référence prise de travers ou dans la pénombre condamnerait l'agent à échouer
tous les matins. L'écran refuse donc explicitement les images médiocres, et
capture **plusieurs vues** pour couvrir les variations d'un jour à l'autre.

Ce qui est conservé n'est pas une photo mais un vecteur de nombres, chiffré.
On ne peut pas reconstituer un visage à partir de lui.
"""

from __future__ import annotations

import numpy as np
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QBoxLayout,
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy.engine import Row

from cscom.biometrics.camera import ANALYSIS_SCALE, CameraError, CameraWorker, downscale, to_qimage
from cscom.biometrics.face_engine import FaceEngine, build_engine
from cscom.config.secrets import get_store
from cscom.core.clock import utc_iso
from cscom.core.enums import AuditCategory, Severity
from cscom.core.security.crypto import KEY_ID_ORG, encrypt_embedding
from cscom.data.database import transaction
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.data.repositories.base_repo import new_uuid
from cscom.data.repositories.employee_repo import FaceEncodingRepository
from cscom.services.context import AppContext
from cscom.services.device_settings import resolve_camera_index
from cscom.ui.widgets.common import Card, ghost_button, notify, primary_button

# Nombre de vues conservées. Trois suffisent à couvrir les variations
# courantes ; au-delà, on rallonge la séance sans gagner en fiabilité.
SAMPLES_WANTED = 3

# Une référence doit être franchement meilleure qu'une image de pointage :
# c'est elle qui sert d'étalon.
MIN_QUALITY = 0.55

# Deux vues trop semblables n'apportent rien : on veut de la variété.
MAX_SIMILARITY_BETWEEN_SAMPLES = 0.97


class FaceEnrollDialog(QDialog):
    def __init__(self, context: AppContext, employee: Row, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.employee = employee
        self.saved = False

        self._engine: FaceEngine | None = None
        self._samples: list[np.ndarray] = []
        self._busy = False

        self.setWindowTitle("Enregistrer le visage")
        self.setMinimumSize(500, 380)
        self.setObjectName("Root")
        self._build()

        self.camera = CameraWorker(resolve_camera_index())
        self.camera.frameReady.connect(self._on_frame)
        self.camera.failed.connect(self._on_camera_failed)

        QTimer.singleShot(0, self._start)

    # --- Construction --------------------------------------------------------

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 20)
        layout.setSpacing(14)

        title = QLabel(f"{self.employee.last_name.upper()} {self.employee.first_name}")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        subtitle = QLabel(
            "Cette prise servira de référence à tous les pointages. "
            "Placez la personne bien en face, dans une lumière franche."
        )
        subtitle.setObjectName("PageSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        body = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._body_layout = body
        body.setSpacing(20)

        self.preview = QLabel()
        self.preview.setObjectName("KioskPreview")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(220, 160)
        body.addWidget(self.preview, 3)

        side = Card()
        side_body = side.body()

        self.status = QLabel("Démarrage de la caméra…")
        self.status.setWordWrap(True)
        self.status.setObjectName("FaceEnrollStatus")
        side_body.addWidget(self.status)

        self.advice = QLabel()
        self.advice.setObjectName("Muted")
        self.advice.setWordWrap(True)
        side_body.addWidget(self.advice)

        self.progress = QProgressBar()
        self.progress.setRange(0, SAMPLES_WANTED)
        self.progress.setValue(0)
        self.progress.setFormat("%v vue(s) sur %m")
        self.progress.setMinimumHeight(26)
        side_body.addWidget(self.progress)

        self.quality_label = QLabel()
        self.quality_label.setObjectName("Muted")
        side_body.addWidget(self.quality_label)

        side_body.addStretch()

        privacy = QLabel(
            "Aucune photo n'est conservée. Seule une empreinte numérique "
            "chiffrée est enregistrée ; elle ne permet pas de reconstituer "
            "le visage."
        )
        privacy.setObjectName("Muted")
        privacy.setWordWrap(True)
        side_body.addWidget(privacy)

        body.addWidget(side, 2)
        layout.addLayout(body, 1)

        buttons = QHBoxLayout()
        self.restart_button = ghost_button("Recommencer", self._restart)
        buttons.addWidget(self.restart_button)
        buttons.addStretch()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        self.save_button = primary_button("Enregistrer", self._save)
        self.save_button.setEnabled(False)
        buttons.addWidget(self.save_button)
        layout.addLayout(buttons)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        compact = self.width() < 850
        self._body_layout.setDirection(
            QBoxLayout.Direction.TopToBottom
            if compact
            else QBoxLayout.Direction.LeftToRight
        )
        preview_width, preview_height = (200, 130) if compact else (220, 160)
        self.preview.setMinimumSize(preview_width, preview_height)

    # --- Caméra --------------------------------------------------------------

    def _start(self) -> None:
        try:
            self._engine = build_engine()
        except Exception as exc:
            self.status.setText("Reconnaissance faciale indisponible")
            self.advice.setText(str(exc))
            return
        self.camera.start()

    def _on_camera_failed(self, error: CameraError) -> None:
        self.status.setText(error.title)
        self.advice.setText(error.advice)

    def _on_frame(self, frame: np.ndarray) -> None:
        self._render(frame)
        if self._busy or self._engine is None or len(self._samples) >= SAMPLES_WANTED:
            return

        self._busy = True
        try:
            self._consider(frame)
        finally:
            self._busy = False

    def _render(self, frame: np.ndarray) -> None:
        pixmap = QPixmap.fromImage(to_qimage(frame)).scaled(
            self.preview.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.preview.setPixmap(pixmap)

    # --- Capture -------------------------------------------------------------

    def _consider(self, frame: np.ndarray) -> None:
        small = downscale(frame)
        face = self._engine.largest_face(small)

        if face is None:
            self.status.setText("Aucun visage détecté")
            self.advice.setText("Placez la personne face à la caméra.")
            self.quality_label.setText("")
            return

        quality = self._engine.quality(small, face)
        self.quality_label.setText(f"Qualité de l'image : {quality:.0%}")

        if quality < MIN_QUALITY:
            self.status.setText("Image insuffisante")
            self.advice.setText(
                "Rapprochez-vous de la caméra et cherchez une meilleure lumière. "
                "Une référence médiocre ferait échouer les pointages."
            )
            return

        encoding = self._engine.encode(frame, face.scaled(1 / ANALYSIS_SCALE))

        if self._samples:
            closest = self._engine.compare_many(encoding, self._samples)
            if closest.similarity > MAX_SIMILARITY_BETWEEN_SAMPLES:
                self.status.setText("Changez légèrement de position")
                self.advice.setText(
                    "Tournez un peu la tête ou reculez : les vues doivent "
                    "différer pour couvrir les variations d'un jour à l'autre."
                )
                return

        self._samples.append(encoding)
        self.progress.setValue(len(self._samples))

        if len(self._samples) >= SAMPLES_WANTED:
            self.status.setText("Enregistrement prêt")
            self.advice.setText(
                f"{SAMPLES_WANTED} vues capturées. Cliquez sur « Enregistrer »."
            )
            self.save_button.setEnabled(True)
            self.camera.stop()
        else:
            self.status.setText(f"Vue {len(self._samples)} sur {SAMPLES_WANTED} capturée")
            self.advice.setText("Changez légèrement de position pour la vue suivante.")

    def _restart(self) -> None:
        self._samples.clear()
        self.progress.setValue(0)
        self.save_button.setEnabled(False)
        self.status.setText("Reprise…")
        self.advice.setText("")
        if not self.camera.isRunning():
            self.camera.start()

    # --- Enregistrement ------------------------------------------------------

    def _save(self) -> None:
        if not self._samples or self._engine is None:
            return
        if not self.ctx.can("face.enroll"):
            notify(self, "Vous n'avez pas l'autorisation d'enregistrer un visage.", "error")
            return

        key = get_store().org_key()
        repo = FaceEncodingRepository(self.ctx.write)

        with transaction() as conn:
            # Les anciennes références sont désactivées, jamais supprimées :
            # un pointage passé doit rester explicable par la référence qui
            # était en vigueur ce jour-là.
            replaced = repo.deactivate_all_for(conn, self.employee.uuid)

            for encoding in self._samples:
                sealed = encrypt_embedding(
                    [float(value) for value in encoding],
                    key,
                    KEY_ID_ORG,
                    self.employee.uuid,
                )
                repo.create(
                    conn,
                    {
                        "uuid": new_uuid(),
                        "employee_uuid": self.employee.uuid,
                        "engine": self._engine.name,
                        "model_version": self._engine.version,
                        "dimensions": int(self._engine.dimensions),
                        "encoding_cipher": sealed.cipher,
                        "encoding_nonce": sealed.nonce,
                        "encoding_tag": sealed.tag,
                        "key_id": KEY_ID_ORG,
                        "quality_score": None,
                        "captured_at": utc_iso(),
                        "captured_by": self.ctx.write.user_uuid,
                        "is_active": True,
                    },
                )

            AuditRepository(self.ctx.write).write(
                conn,
                AuditEntry(
                    category=AuditCategory.EMPLOYEE,
                    action="face.enroll",
                    message=(
                        f"Visage enregistré pour {self.employee.last_name.upper()} "
                        f"{self.employee.first_name} ({len(self._samples)} vues)."
                    ),
                    severity=Severity.INFO,
                    entity_type="employees",
                    entity_uuid=self.employee.uuid,
                    entity_label=f"{self.employee.last_name.upper()} {self.employee.first_name}",
                    details={
                        "samples": len(self._samples),
                        "engine": self._engine.name,
                        "replaced": replaced,
                    },
                ),
            )

        self.saved = True
        notify(self.parent() or self, "Visage enregistré.", "success")
        self.accept()

    # --- Fermeture -----------------------------------------------------------

    def closeEvent(self, event) -> None:
        self.camera.stop()
        event.accept()

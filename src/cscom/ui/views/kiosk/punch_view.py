"""Écran de pointage plein écran.

Conçu pour être utilisé debout, sans souris, par quelqu'un qui ne lit pas
forcément vite. Trois principes :

* **Un seul message à la fois**, en très gros. Jamais deux informations
  concurrentes à l'écran.
* **La couleur porte le sens avant le texte** : vert on peut partir, rouge il
  faut voir l'administration, bleu l'appareil travaille.
* **Aucun terme technique.** Ni « score », ni « seuil », ni « encodage ».

L'écran est une machine à états. Les images arrivent en continu du fil caméra ;
selon l'état, on y cherche un badge, un visage, ou rien du tout.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, auto

import numpy as np
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from cscom.biometrics.camera import (
    ANALYSIS_SCALE,
    CameraError,
    CameraWorker,
    downscale,
    to_qimage,
)
from cscom.biometrics.face_engine import FaceEngine, build_engine
from cscom.biometrics.qr_scanner import QRScanner, StableQRReader
from cscom.core.clock import local_now
from cscom.core.enums import AnomalyCode, PunchType
from cscom.data.database import connection, transaction
from cscom.services.audio_feedback import AudioFeedback
from cscom.services.context import AppContext
from cscom.services.device_settings import (
    audio_preferences,
    face_threshold,
    resolve_camera_index,
)
from cscom.services.punch_service import BadgeResolution, PunchService
from cscom.ui.formatting import format_display_datetime
from cscom.ui.theme import active_palette
from cscom.ui.views.kiosk.incident_dialog import IncidentDialog

# Durées d'affichage, en millisecondes.
RESULT_DURATION = 4000
ERROR_DURATION = 5000

# H14 : trois tentatives sur six secondes.
FACE_WINDOW_MS = 6000
FACE_MIN_SAMPLES = 3

# Qualité minimale d'une image pour être comparée. En deçà, on n'en tire rien
# de fiable et on préfère attendre l'image suivante.
MIN_FACE_QUALITY = 0.35

# Temps d'affichage de la confirmation d'identité, avant le résultat du
# pointage. L'écriture en base prend quelques millisecondes : sans cette pause,
# l'agent verrait « Regardez la caméra » basculer d'un coup sur « Arrivée
# enregistrée », sans jamais savoir si c'est bien lui qui a été reconnu.
CONFIRM_DURATION = 1100
CONFIRM_STEPS = 22


class State(Enum):
    STARTING = auto()
    WAITING = auto()
    VERIFYING = auto()
    CONFIRMED = auto()  # visage reconnu, écriture en cours
    CHOOSING = auto()
    RESULT = auto()
    CAMERA_DOWN = auto()


@dataclass
class Attempt:
    """Vérification faciale en cours."""

    resolution: BadgeResolution
    started: datetime
    references: list[np.ndarray]
    best_score: float = -1.0
    samples: int = 0
    scores: list[float] = field(default_factory=list)


class PunchView(QWidget):
    """Poste de pointage. Aucune action possible en dehors du pointage."""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.service = PunchService(context)
        self.scanner = QRScanner()
        self.stable = StableQRReader(confirmations=2)

        self._state = State.STARTING
        self._attempt: Attempt | None = None
        self._busy = False
        self._engine: FaceEngine | None = None
        self._engine_error: str | None = None
        self.audio: AudioFeedback | None = None
        self._pending_selection: tuple[str, float, float] | None = None
        # Seuil relu au démarrage : le régler dans l'administration doit avoir
        # un effet, sinon le réglage n'est qu'un décor.
        self._threshold: float | None = None

        self.setObjectName("Kiosk")
        self._build()

        self.camera = CameraWorker(resolve_camera_index())
        self.camera.frameReady.connect(self._on_frame)
        self.camera.failed.connect(self._on_camera_failed)
        self.camera.recovered.connect(self._on_camera_recovered)

        self._result_timer = QTimer(self)
        self._result_timer.setSingleShot(True)
        self._result_timer.timeout.connect(self._back_to_waiting)

        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._tick_clock)
        self._clock_timer.start(1000)
        self._tick_clock()

    # --- Cycle de vie --------------------------------------------------------

    def start(self) -> None:
        """Démarre la caméra et charge le moteur facial."""
        try:
            self._engine = build_engine()
        except Exception as exc:  # modèles absents, installation incomplète
            self._engine_error = str(exc)

        with connection() as conn:
            self._threshold = face_threshold(
                conn, self._engine.default_threshold if self._engine else 0.60
            )
            audio_enabled, audio_volume, audio_discreet, audio_voice = audio_preferences(
                conn
            )
        self.audio = AudioFeedback(
            enabled=audio_enabled,
            volume=audio_volume,
            discreet=audio_discreet,
            voice_id=audio_voice,
        )

        self._set_state(State.STARTING)
        self.camera.start()

    def stop(self) -> None:
        self.camera.stop()
        self._clock_timer.stop()
        if self.audio is not None:
            self.audio.close()

    # --- Construction --------------------------------------------------------

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_header())

        body = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._body_layout = body
        body.setContentsMargins(24, 16, 24, 16)
        body.setSpacing(20)

        self.preview = QLabel()
        self.preview.setObjectName("KioskPreview")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(220, 180)
        body.addWidget(self.preview, 3)

        panel = self._build_panel()
        # Largeur plancher : en dessous, un nom composé passe sur trois lignes
        # et le message perd toute force.
        panel.setMinimumWidth(0)
        self.panel_scroll = QScrollArea()
        self.panel_scroll.setWidget(panel)
        self.panel_scroll.setWidgetResizable(True)
        self.panel_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.panel_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.panel_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.panel_scroll.setMinimumWidth(0)
        self.panel_scroll.setMinimumHeight(0)
        body.addWidget(self.panel_scroll, 2)
        root.addLayout(body, 1)
        root.addWidget(self._build_footer())

    def _build_header(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("KioskHeader")
        bar.setMinimumHeight(64)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(36, 0, 36, 0)

        title = QLabel("CSCOM de Socoura — Pointage")
        title.setObjectName("KioskTitle")
        layout.addWidget(title)
        layout.addStretch()

        self.clock = QLabel()
        self.clock.setObjectName("KioskClock")
        self.clock.setMinimumWidth(0)
        layout.addWidget(self.clock)
        return bar

    def _build_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("KioskPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(34, 34, 34, 34)
        layout.setSpacing(18)
        layout.addStretch()

        self.icon = QLabel()
        self.icon.setObjectName("KioskIcon")
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.icon)

        self.headline = QLabel()
        self.headline.setObjectName("KioskHeadline")
        self.headline.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.headline.setWordWrap(True)
        layout.addWidget(self.headline)

        self.subline = QLabel()
        self.subline.setObjectName("KioskSubline")
        self.subline.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.subline.setWordWrap(True)
        layout.addWidget(self.subline)

        self.extra = QLabel()
        self.extra.setObjectName("KioskExtra")
        self.extra.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.extra.setWordWrap(True)
        layout.addWidget(self.extra)

        self.confirm_bar = QProgressBar()
        self.confirm_bar.setRange(0, 100)
        self.confirm_bar.setTextVisible(False)
        self.confirm_bar.setObjectName("KioskConfirmBar")
        self.confirm_bar.setFixedHeight(8)
        self.confirm_bar.setVisible(False)
        layout.addWidget(self.confirm_bar)

        self.action_container = QWidget()
        self.action_layout = QVBoxLayout(self.action_container)
        self.action_layout.setContentsMargins(0, 0, 0, 0)
        self.action_layout.setSpacing(8)
        self.action_container.setVisible(False)
        layout.addWidget(self.action_container)

        layout.addStretch()
        return panel

    def _build_footer(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("KioskFooter")
        bar.setMinimumHeight(56)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(36, 0, 36, 0)

        self.hint = QLabel("Le pointage est enregistré automatiquement.")
        self.hint.setObjectName("KioskHint")
        layout.addWidget(self.hint)
        layout.addStretch()

        report = QPushButton("Signaler un problème")
        report.setObjectName("Ghost")
        report.setMinimumHeight(44)
        report.setCursor(Qt.CursorShape.PointingHandCursor)
        report.clicked.connect(self._report_incident)
        layout.addWidget(report)
        return bar

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        compact = self.width() < 860 or self.height() < 500
        self._body_layout.setDirection(
            QBoxLayout.Direction.TopToBottom
            if compact
            else QBoxLayout.Direction.LeftToRight
        )
        preview_width, preview_height = (200, 120) if compact else (220, 180)
        self.preview.setMinimumSize(preview_width, preview_height)
        self.panel_scroll.setMinimumHeight(150 if compact else 0)

    # --- États ---------------------------------------------------------------

    def _set_state(self, state: State) -> None:
        self._state = state
        self.action_container.setVisible(False)
        if state is State.STARTING:
            self._show_panel("⏳", "Démarrage…", "La caméra s'allume.", "", "#0B6FB8")
        elif state is State.WAITING:
            self._show_panel(
                "🪪",
                "Présentez votre badge",
                "Tenez-le bien en face de la caméra.",
                "",
                "#0B6FB8",
            )

    def _show_panel(
        self, icon: str, headline: str, subline: str, extra: str, colour: str
    ) -> None:
        self.action_container.setVisible(False)
        self.icon.setText(icon)
        self.headline.setText(headline)
        colors = active_palette()
        semantic_colors = {
            "#0B6FB8": colors.primary,
            "#DC2626": colors.danger,
            "#16A34A": colors.success,
            "#F59E0B": colors.warning,
        }
        self.headline.setStyleSheet(
            f"font-size: 30px; font-weight: 800; "
            f"color: {semantic_colors.get(colour, colour)};"
        )
        self.subline.setText(subline)
        self.extra.setText(extra)

    def _back_to_waiting(self) -> None:
        self._attempt = None
        self._pending_outcome = None
        self._pending_selection = None
        self.action_container.setVisible(False)
        self.confirm_bar.setVisible(False)
        self.stable.reset()
        if self._state is not State.CAMERA_DOWN:
            self._set_state(State.WAITING)

    # --- Caméra --------------------------------------------------------------

    def _on_camera_failed(self, error: CameraError) -> None:
        self._state = State.CAMERA_DOWN
        self._attempt = None
        if self.audio is not None:
            self.audio.read_error()
        self.preview.setPixmap(QPixmap())
        self.preview.setText("")
        self._show_panel("📷", error.title, error.advice, "", "#DC2626")

    def _on_camera_recovered(self) -> None:
        self._set_state(State.WAITING)

    def _on_frame(self, frame: np.ndarray) -> None:
        """Point d'entrée de chaque image. Doit rester bref : on est dans l'UI."""
        self._render(frame)

        if self._busy or self._state in (
            State.CONFIRMED,
            State.CHOOSING,
            State.RESULT,
            State.CAMERA_DOWN,
        ):
            return

        self._busy = True
        try:
            if self._state in (State.STARTING, State.WAITING):
                self._look_for_badge(frame)
            elif self._state is State.VERIFYING:
                self._check_face(frame)
        finally:
            self._busy = False

    def _render(self, frame: np.ndarray) -> None:
        image = to_qimage(frame)
        pixmap = QPixmap.fromImage(image).scaled(
            self.preview.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.preview.setPixmap(pixmap)

    # --- Étape 1 : le badge --------------------------------------------------

    def _look_for_badge(self, frame: np.ndarray) -> None:
        if self._state is State.STARTING:
            self._set_state(State.WAITING)

        reading = self.stable.feed(self.scanner.scan(frame))
        if reading is None:
            return

        with connection() as conn:
            resolution = self.service.resolve_badge(conn, reading.text)

        if not resolution.ok:
            with transaction() as conn:
                self.service.record_rejection(
                    conn,
                    resolution=resolution,
                    anomaly=resolution.anomaly or AnomalyCode.UNKNOWN_BADGE,
                    detail=resolution.detail,
                )
            self._show_failure(resolution.message, resolution.detail)
            return

        if self._engine is None:
            # Sans moteur facial, on refuse plutôt que de pointer sans contrôle :
            # un pointage non vérifié vaudrait moins que pas de pointage du tout.
            self._show_failure(
                "Pointage indisponible",
                "Le contrôle du visage ne fonctionne pas sur ce poste.\n"
                "Prévenez l'administration.",
            )
            return

        with connection() as conn:
            references = self.service.face_references(conn, resolution.employee.uuid)
            stored = self.service.has_enrolled_face(conn, resolution.employee.uuid)

        if not references:
            detail = (
                "Visage enregistré sur un autre poste, illisible ici : clé non partagée."
                if stored
                else "Aucun visage de référence enregistré."
            )
            with transaction() as conn:
                self.service.record_rejection(
                    conn,
                    resolution=resolution,
                    anomaly=AnomalyCode.NO_FACE_ENROLLED,
                    detail=detail,
                )
            if stored:
                self._show_failure(
                    "Visage non lisible sur ce poste",
                    f"{resolution.display_name}, votre visage a été enregistré sur "
                    "un autre poste.\nPrésentez-vous à l'administration.",
                )
            else:
                self._show_failure(
                    "Visage non enregistré",
                    f"{resolution.display_name}, votre visage n'a pas encore été "
                    "enregistré.\nPrésentez-vous à l'administration.",
                )
            return

        self._attempt = Attempt(
            resolution=resolution, started=local_now(), references=references
        )
        self._state = State.VERIFYING
        self._show_panel(
            "🙂",
            resolution.display_name,
            "Regardez la caméra.",
            "Retirez chapeau et lunettes de soleil si besoin.",
            "#0B6FB8",
        )

    # --- Étape 2 : le visage -------------------------------------------------

    def _check_face(self, frame: np.ndarray) -> None:
        attempt = self._attempt
        if attempt is None or self._engine is None:
            return

        elapsed_ms = (local_now() - attempt.started).total_seconds() * 1000

        small = downscale(frame)
        face = self._engine.largest_face(small)

        if face is not None and self._engine.quality(small, face) >= MIN_FACE_QUALITY:
            # Détection sur l'image réduite pour la vitesse, encodage sur
            # l'image pleine pour la finesse.
            encoding = self._engine.encode(frame, face.scaled(1 / ANALYSIS_SCALE))
            comparison = self._engine.compare_many(
                encoding, attempt.references, threshold=self._threshold
            )
            attempt.samples += 1
            attempt.scores.append(comparison.similarity)
            attempt.best_score = max(attempt.best_score, comparison.similarity)

            if comparison.matches:
                self._accept(attempt, comparison.similarity, comparison.threshold)
                return

        if elapsed_ms < FACE_WINDOW_MS:
            if face is None:
                self.subline.setText("Placez-vous face à la caméra.")
            else:
                self.subline.setText("Ne bougez pas…")
            return

        # Fenêtre écoulée : on tranche.
        if attempt.samples < FACE_MIN_SAMPLES:
            self._reject_face(
                attempt,
                AnomalyCode.LOW_SCORE,
                "Nous n'avons pas pu voir votre visage",
                "Placez-vous bien en face, dans la lumière, puis réessayez.",
            )
        else:
            self._reject_face(
                attempt,
                AnomalyCode.FACE_MISMATCH,
                "Visage non reconnu",
                "Réessayez une fois. Si cela persiste, voyez l'administration.",
            )

    def _accept(self, attempt: Attempt, score: float, threshold: float) -> None:
        """Identité confirmée : on l'annonce avant d'enregistrer.

        La confirmation du visage et l'enregistrement du pointage sont deux
        informations distinctes. Les fondre en un seul écran priverait l'agent
        de la seule chose qu'il cherche à vérifier : que c'est bien lui que la
        machine a reconnu.
        """
        self._state = State.CONFIRMED
        self._show_confirmation(attempt.resolution.display_name)
        badge = attempt.resolution.badge
        assert badge is not None
        self._pending_selection = (badge.badge_code, score, threshold)

        # L'écriture qui suit est courte mais bloquante : sans ce rafraîchissement
        # explicite, la confirmation ne serait peinte qu'après, donc jamais vue.
        QApplication.processEvents()

        with transaction() as conn:
            outcome = self.service.execute(
                conn,
                badge.badge_code,
                face_score=score,
                face_threshold=threshold,
            )

        self._attempt = None
        self.stable.reset()

        # Laisse la confirmation se dérouler, puis affiche le résultat.
        self._pending_outcome = outcome
        QTimer.singleShot(CONFIRM_DURATION, self._show_outcome)

    def _show_confirmation(self, name: str) -> None:
        """Coche verte et barre de progression pendant l'enregistrement."""
        self._show_panel(
            "✅",
            "Identité confirmée",
            name,
            "Enregistrement en cours…",
            "#16A34A",
        )
        self.confirm_bar.setValue(0)
        self.confirm_bar.setVisible(True)

        step = max(1, CONFIRM_DURATION // CONFIRM_STEPS)
        self._confirm_timer = QTimer(self)
        self._confirm_timer.timeout.connect(self._advance_confirmation)
        self._confirm_timer.start(step)

    def _advance_confirmation(self) -> None:
        value = self.confirm_bar.value() + (100 // CONFIRM_STEPS) + 1
        self.confirm_bar.setValue(min(100, value))
        if value >= 100:
            self._confirm_timer.stop()

    def _show_outcome(self) -> None:
        outcome = getattr(self, "_pending_outcome", None)
        if outcome is None:
            return
        self._pending_outcome = None

        if hasattr(self, "_confirm_timer"):
            self._confirm_timer.stop()
        self.confirm_bar.setVisible(False)
        self._state = State.RESULT

        if not outcome.recorded:
            if outcome.available_types:
                self._pending_outcome = outcome
                self._show_movement_choices(outcome)
                return
            # Doublon le plus souvent : ce n'est pas un échec, seulement une
            # information.
            self._show_panel(
                "ℹ️", outcome.title, outcome.detail, "", "#0B6FB8"
            )
            if (
                outcome.anomaly not in (None, AnomalyCode.DUPLICATE)
                and self.audio is not None
            ):
                self.audio.operation_failed()
            self._result_timer.start(RESULT_DURATION)
            return

        event_type = outcome.event_type
        assert event_type is not None
        colour = "#F59E0B" if outcome.late_minutes else "#16A34A"
        icon = "✅" if not outcome.late_minutes else "⚠️"
        greeting = (
            "Bienvenue"
            if event_type is PunchType.IN
            else "Au revoir"
            if event_type is PunchType.OUT
            else outcome.employee_name
        )

        self._show_panel(
            icon,
            f"{greeting} {outcome.employee_name}"
            if event_type in (PunchType.IN, PunchType.OUT)
            else f"{event_type.label} enregistré",
            f"{event_type.label} à {outcome.moment:%H:%M}",
            outcome.detail,
            colour,
        )
        if self.audio is not None:
            self.audio.operation_succeeded(
                event_type,
                employee_name=outcome.employee_name,
                late_minutes=outcome.late_minutes,
                anomaly=outcome.anomaly,
            )
        self._result_timer.start(RESULT_DURATION)

    def _show_movement_choices(self, outcome) -> None:
        self._state = State.CHOOSING
        self._show_panel(
            "👆",
            "Choisissez votre mouvement",
            outcome.employee_name,
            outcome.detail,
            "#0B6FB8",
        )
        while self.action_layout.count():
            item = self.action_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        for event_type in outcome.available_types:
            button = QPushButton(event_type.label)
            button.setObjectName(
                "Primary" if event_type is PunchType.OUT else "Ghost"
            )
            button.setMinimumHeight(44)
            button.clicked.connect(
                lambda _, movement=event_type: self._select_movement(movement)
            )
            self.action_layout.addWidget(button)

        cancel = QPushButton("Annuler")
        cancel.setObjectName("Ghost")
        cancel.setMinimumHeight(40)
        cancel.clicked.connect(self._back_to_waiting)
        self.action_layout.addWidget(cancel)
        self.action_container.setVisible(True)

    def _select_movement(self, event_type: PunchType) -> None:
        selection = self._pending_selection
        pending = self._pending_outcome
        if selection is None or pending is None:
            return

        badge, score, threshold = selection
        self._state = State.CONFIRMED
        self._show_confirmation(pending.employee_name)
        QApplication.processEvents()
        with transaction() as conn:
            outcome = self.service.execute(
                conn,
                badge,
                face_score=score,
                face_threshold=threshold,
                requested_type=event_type,
                confirmation=True,
            )
        self._pending_outcome = outcome
        self._show_outcome()

    def _reject_face(
        self, attempt: Attempt, anomaly: AnomalyCode, title: str, detail: str
    ) -> None:
        with transaction() as conn:
            self.service.record_rejection(
                conn,
                resolution=attempt.resolution,
                anomaly=anomaly,
                detail=(
                    f"{attempt.samples} image(s) analysée(s), "
                    f"meilleure similarité {attempt.best_score:.2f}."
                ),
                face_score=attempt.best_score if attempt.best_score >= 0 else None,
            )
        self._attempt = None
        self._show_failure(title, detail)

    def _show_failure(self, title: str, detail: str) -> None:
        self._state = State.RESULT
        self.stable.reset()
        self._show_panel("⛔", title, detail, "", "#DC2626")
        if self.audio is not None:
            self.audio.operation_failed()
        self._result_timer.start(ERROR_DURATION)

    # --- Incident ------------------------------------------------------------

    def _report_incident(self) -> None:
        dialog = IncidentDialog(self.ctx, parent=self)
        dialog.exec()
        self._back_to_waiting()

    # --- Divers --------------------------------------------------------------

    def _tick_clock(self) -> None:
        now = local_now()
        text = format_display_datetime(
            now, weekday=True, year=False, seconds=True
        )
        self.clock.setText(text)
        self.clock.setToolTip(text)

    def sizeHint(self):
        from PyQt6.QtCore import QSize

        return QSize(1280, 800)

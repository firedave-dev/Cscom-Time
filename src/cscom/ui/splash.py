"""Écran de chargement affiché pendant l'ouverture de l'application.

Le démarrage prend plusieurs secondes : migration de la base, contrôle
d'intégrité, chargement des modèles de reconnaissance faciale (39 Mo). Sans
retour visuel, l'utilisateur croit que rien ne se passe et double-clique une
seconde fois sur l'icône.

L'écran affiche donc l'animation et, surtout, **ce que l'application est en
train de faire**. Une barre qui avance sans rien dire ne rassure personne ;
« Vérification de la base de données » si.
"""

from __future__ import annotations

import time

from PyQt6.QtCore import QSize, Qt, QTimer
from PyQt6.QtGui import QMovie
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from cscom.config import paths
from cscom.constants import APP_PUBLISHER, APP_VERSION

ANIMATION_FILE = "2_clyde_animated.gif"
ANIMATION_SIZE = 132

# Durée d'affichage minimale. Sur une machine rapide avec une base déjà à jour,
# le démarrage prend moins d'une demi-seconde : l'écran apparaissait et
# disparaissait avant qu'on ait pu le lire, ce qui donne un clignotement plus
# désagréable que pas d'écran du tout.
MINIMUM_VISIBLE_SECONDS = 2.2


class SplashScreen(QWidget):
    """Fenêtre de chargement, sans bordure, centrée à l'écran."""

    def __init__(self, total_steps: int = 5) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(460, 380)
        self._movie: QMovie | None = None
        self._shown_at = time.monotonic()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        card = QFrame()
        card.setObjectName("SplashCard")
        outer.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(36, 34, 36, 30)
        layout.setSpacing(14)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.animation = QLabel()
        self.animation.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.animation.setFixedHeight(ANIMATION_SIZE)
        layout.addWidget(self.animation)
        self._load_animation()

        title = QLabel("CSCOM de Socoura")
        title.setObjectName("SplashTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        subtitle = QLabel("Gestion du personnel")
        subtitle.setObjectName("SplashSubtitle")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(subtitle)

        layout.addSpacing(6)

        self.progress = QProgressBar()
        self.progress.setRange(0, max(1, total_steps))
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        layout.addWidget(self.progress)

        self.status = QLabel("Démarrage…")
        self.status.setObjectName("SplashStatus")
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        layout.addStretch()

        footer = QLabel(f"{APP_PUBLISHER} · version {APP_VERSION}")
        footer.setObjectName("SplashFooter")
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(footer)

        self._centre()

    # --- Animation -----------------------------------------------------------

    def _load_animation(self) -> None:
        """Charge le GIF animé, avec repli sur l'emblème s'il est absent.

        L'application doit démarrer même si un fichier d'illustration manque :
        un écran de chargement n'est pas une raison d'échouer.
        """
        path = paths.assets_dir() / ANIMATION_FILE
        if not path.exists():
            path = paths.assets_dir() / "images" / ANIMATION_FILE

        if path.exists():
            movie = QMovie(str(path))
            if movie.isValid():
                movie.setScaledSize(QSize(ANIMATION_SIZE, ANIMATION_SIZE))
                self.animation.setMovie(movie)
                movie.start()
                self._movie = movie
                return

        from cscom.ui.widgets.common import emblem_pixmap

        self.animation.setPixmap(emblem_pixmap(ANIMATION_SIZE - 24))

    def _centre(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geometry = screen.availableGeometry()
        self.move(
            geometry.center().x() - self.width() // 2,
            geometry.center().y() - self.height() // 2,
        )

    # --- Progression ---------------------------------------------------------

    def step(self, message: str) -> None:
        """Avance d'une étape et affiche ce qui se passe.

        ``processEvents`` est appelé explicitement : le démarrage est
        synchrone, sans lui l'écran resterait figé sur le premier message.
        """
        self.status.setText(message)
        self.progress.setValue(min(self.progress.value() + 1, self.progress.maximum()))
        QApplication.processEvents()

    def _wait_minimum(self) -> None:
        """Laisse l'animation vivre le temps qu'on la voie.

        On continue de traiter les événements pendant l'attente : l'animation
        tourne, et la fenêtre reste déplaçable au lieu de paraître figée.
        """
        remaining = MINIMUM_VISIBLE_SECONDS - (time.monotonic() - self._shown_at)
        while remaining > 0:
            QApplication.processEvents()
            time.sleep(0.03)
            remaining = MINIMUM_VISIBLE_SECONDS - (time.monotonic() - self._shown_at)

    def fail(self, message: str) -> None:
        """Affiche une erreur bloquante, en rouge, et arrête l'animation."""
        self.status.setText(message)
        self.status.setStyleSheet("color: #DC2626; font-weight: 600;")
        if self._movie is not None:
            self._movie.stop()
        QApplication.processEvents()

    def finish(self, window: QWidget | None = None) -> None:
        """Ferme l'écran, après une durée minimale de visibilité."""
        self._wait_minimum()

        if self._movie is not None:
            self._movie.stop()
        self.status.setText("Prêt.")
        QApplication.processEvents()

        if window is not None:
            window.show()
            window.raise_()
            window.activateWindow()
        # Fermeture différée : sans ce délai, la fenêtre principale n'est pas
        # encore peinte et l'écran clignote sur le bureau vide.
        QTimer.singleShot(80, self.close)


def splash_stylesheet(primary: str = "#0B6FB8") -> str:
    """Feuille de style de l'écran de chargement.

    Séparée du thème principal : l'écran s'affiche avant que le thème ne soit
    forcément appliqué, et il ne doit dépendre de rien.
    """
    return f"""
QFrame#SplashCard {{
    background: #FFFFFF;
    border: 1px solid #E3E8EF;
    border-radius: 18px;
}}
QLabel#SplashTitle {{
    font-size: 21px;
    font-weight: 800;
    color: #0F172A;
    background: transparent;
}}
QLabel#SplashSubtitle {{
    font-size: 13px;
    color: #6B7280;
    background: transparent;
}}
QLabel#SplashStatus {{
    font-size: 12.5px;
    color: {primary};
    background: transparent;
}}
QLabel#SplashFooter {{
    font-size: 10.5px;
    color: #9CA3AF;
    background: transparent;
}}
QProgressBar {{
    background: #EDF1F6;
    border: none;
    border-radius: 3px;
}}
QProgressBar::chunk {{
    background: {primary};
    border-radius: 3px;
}}
"""

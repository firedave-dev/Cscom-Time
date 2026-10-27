"""Accès à la caméra du poste de pointage.

La capture tourne dans un fil séparé : une image de webcam met 30 à 100 ms à
arriver, et l'interface ne doit jamais attendre. Le fil pousse les images, la
vue les affiche, personne ne se bloque.

Trois enseignements tirés des mesures sur le portable du centre, qui expliquent
les choix de ce module :

1. **Le moteur DirectShow ouvre la caméra en 3 s, Media Foundation en 25 s.**
   Vingt-cinq secondes d'écran noir au démarrage d'un kiosque sont
   inacceptables : on force DirectShow sous Windows.

2. **Un portable expose souvent deux caméras.** Sur la machine de test,
   l'index 0 est la caméra couleur et l'index 1 la caméra infrarouge de
   Windows Hello, qui ne renvoie que du noir tant que son émetteur est éteint.
   Choisir « la première caméra qui s'ouvre » donnerait un kiosque noir sans
   le moindre message d'erreur. On vérifie donc que le flux porte réellement
   une image.

3. **La détection coûte cher en pleine résolution.** On capture en 1280×720
   pour la qualité du visage, mais on analyse une copie réduite de moitié :
   44 ms au lieu de 141 ms pour la détection, 15 ms au lieu de 55 ms pour le
   QR code.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from enum import StrEnum

import cv2
import numpy as np
from PyQt6.QtCore import QMutex, QThread, pyqtSignal

# Résolution de capture : compromis entre qualité du visage et débit USB.
CAPTURE_WIDTH = 1280
CAPTURE_HEIGHT = 720

# Facteur de réduction pour l'analyse (mesuré : 3× plus rapide, même fiabilité).
ANALYSIS_SCALE = 0.5

# Images ignorées à l'ouverture, le temps que l'exposition automatique se cale.
WARMUP_FRAMES = 5

# En dessous de cette luminosité moyenne, l'image est considérée aveugle :
# obturateur fermé, caméra infrarouge, ou objectif masqué.
BLACK_FRAME_THRESHOLD = 8.0


class CameraError(StrEnum):
    """Causes d'échec, traduites pour l'agent d'accueil."""

    NOT_FOUND = "NOT_FOUND"
    BUSY = "BUSY"
    NO_IMAGE = "NO_IMAGE"
    BLACK_IMAGE = "BLACK_IMAGE"
    LOST = "LOST"

    @property
    def title(self) -> str:
        return {
            CameraError.NOT_FOUND: "Caméra non détectée",
            CameraError.BUSY: "Caméra déjà utilisée",
            CameraError.NO_IMAGE: "La caméra ne renvoie pas d'image",
            CameraError.BLACK_IMAGE: "L'image de la caméra est noire",
            CameraError.LOST: "Connexion avec la caméra perdue",
        }[self]

    @property
    def advice(self) -> str:
        """Message affiché en plein écran, sans un mot de jargon."""
        return {
            CameraError.NOT_FOUND: (
                "Aucune caméra n'est reconnue sur cet ordinateur.\n"
                "Prévenez l'administration."
            ),
            CameraError.BUSY: (
                "Un autre programme utilise la caméra.\n"
                "Fermez les autres applications, puis réessayez."
            ),
            CameraError.NO_IMAGE: (
                "La caméra est reconnue mais n'envoie aucune image.\n"
                "Redémarrez l'ordinateur, puis prévenez l'administration."
            ),
            CameraError.BLACK_IMAGE: (
                "La caméra ne voit rien.\n"
                "Vérifiez que le cache de la caméra est bien ouvert."
            ),
            CameraError.LOST: (
                "La caméra ne répond plus.\n"
                "Le pointage reprendra dès qu'elle sera de nouveau disponible."
            ),
        }[self]


@dataclass(frozen=True, slots=True)
class CameraInfo:
    """Une caméra utilisable, telle que découverte par le repérage."""

    index: int
    width: int
    height: int
    mean_luminance: float
    open_seconds: float

    @property
    def label(self) -> str:
        return f"Caméra {self.index} — {self.width}×{self.height}"

    @property
    def description(self) -> str:
        """Étiquette destinée à l'écran de choix."""
        kind = "intégrée" if self.index == 0 else "externe (USB)"
        return f"Caméra {self.index} · {self.width}×{self.height} · {kind}"


def _backend() -> int:
    """DirectShow sous Windows, réglage automatique ailleurs."""
    return cv2.CAP_DSHOW if sys.platform == "win32" else cv2.CAP_ANY


def _configure(capture: cv2.VideoCapture) -> None:
    capture.set(cv2.CAP_PROP_FRAME_WIDTH, CAPTURE_WIDTH)
    capture.set(cv2.CAP_PROP_FRAME_HEIGHT, CAPTURE_HEIGHT)
    # Tampon minimal : sur un pointage, mieux vaut l'image de maintenant qu'une
    # file d'images d'il y a deux secondes.
    capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)


def probe_cameras(max_index: int = 3) -> list[CameraInfo]:
    """Repère les caméras qui renvoient réellement une image exploitable.

    Les caméras aveugles (infrarouge, objectif masqué) sont écartées : les
    retenir reviendrait à proposer à l'utilisateur un choix qui ne marche pas.
    """
    found: list[CameraInfo] = []
    for index in range(max_index + 1):
        started = time.monotonic()
        capture = cv2.VideoCapture(index, _backend())
        if not capture.isOpened():
            capture.release()
            continue

        _configure(capture)
        luminance = 0.0
        width = height = 0
        for _ in range(WARMUP_FRAMES + 3):
            ok, frame = capture.read()
            if ok and frame is not None:
                height, width = frame.shape[:2]
                luminance = max(luminance, float(np.mean(frame)))
        capture.release()

        if width and luminance > BLACK_FRAME_THRESHOLD:
            found.append(
                CameraInfo(
                    index=index,
                    width=width,
                    height=height,
                    mean_luminance=luminance,
                    open_seconds=time.monotonic() - started,
                )
            )
    return found


def default_camera_index() -> int | None:
    """Meilleure caméra disponible, ou ``None`` si aucune n'est exploitable."""
    cameras = probe_cameras()
    if not cameras:
        return None
    # À image valable équivalente, on préfère la plus définie.
    return max(cameras, key=lambda camera: camera.width * camera.height).index


class CameraWorker(QThread):
    """Fil de capture. Émet les images, signale les pannes, se rétablit seul."""

    frameReady = pyqtSignal(object)  # np.ndarray BGR, pleine résolution
    failed = pyqtSignal(object)  # CameraError
    recovered = pyqtSignal()

    def __init__(self, index: int | None = None, parent=None) -> None:
        super().__init__(parent)
        self._index = index
        self._running = False
        self._mutex = QMutex()
        self._last_error: CameraError | None = None

    # --- Contrôle ------------------------------------------------------------

    def stop(self) -> None:
        self._running = False
        self.wait(3000)

    def set_index(self, index: int | None) -> None:
        self._mutex.lock()
        self._index = index
        self._mutex.unlock()

    # --- Boucle --------------------------------------------------------------

    def run(self) -> None:
        self._running = True

        while self._running:
            index = self._resolve_index()
            if index is None:
                self._report(CameraError.NOT_FOUND)
                self._sleep_before_retry()
                continue

            capture = cv2.VideoCapture(index, _backend())
            if not capture.isOpened():
                capture.release()
                # Une caméra présente mais impossible à ouvrir est presque
                # toujours accaparée par un autre programme.
                self._report(CameraError.BUSY)
                self._sleep_before_retry()
                continue

            _configure(capture)
            if not self._warm_up(capture):
                capture.release()
                self._sleep_before_retry()
                continue

            self._clear_error()
            self._pump(capture)
            capture.release()

        self._running = False

    def _resolve_index(self) -> int | None:
        """Index imposé, sinon réglage du poste, sinon détection automatique."""
        self._mutex.lock()
        index = self._index
        self._mutex.unlock()
        if index is not None:
            return index

        # Import différé : ce module doit rester utilisable sans base de
        # données (repérage des caméras depuis un script, par exemple).
        from cscom.services.device_settings import resolve_camera_index

        configured = resolve_camera_index()
        if configured is not None:
            return configured
        return default_camera_index()

    def _warm_up(self, capture: cv2.VideoCapture) -> bool:
        """Laisse l'exposition se caler et vérifie que l'image n'est pas aveugle."""
        best = 0.0
        for _ in range(WARMUP_FRAMES + 5):
            if not self._running:
                return False
            ok, frame = capture.read()
            if ok and frame is not None:
                best = max(best, float(np.mean(frame)))

        if best == 0.0:
            self._report(CameraError.NO_IMAGE)
            return False
        if best <= BLACK_FRAME_THRESHOLD:
            self._report(CameraError.BLACK_IMAGE)
            return False
        return True

    def _pump(self, capture: cv2.VideoCapture) -> None:
        misses = 0
        while self._running:
            ok, frame = capture.read()
            if not ok or frame is None:
                misses += 1
                # Quelques images perdues arrivent ; une rafale signifie que la
                # caméra a été débranchée ou s'est mise en veille.
                if misses >= 15:
                    self._report(CameraError.LOST)
                    return
                self.msleep(30)
                continue

            misses = 0
            self.frameReady.emit(frame)
            # ~30 images par seconde : au-delà, on chaufferait le processeur
            # pour des images que personne ne regarde.
            self.msleep(25)

    # --- Signalement ---------------------------------------------------------

    def _report(self, error: CameraError) -> None:
        if error is not self._last_error:
            self._last_error = error
            self.failed.emit(error)

    def _clear_error(self) -> None:
        if self._last_error is not None:
            self._last_error = None
            self.recovered.emit()

    def _sleep_before_retry(self) -> None:
        """Nouvelle tentative dans 3 s, en restant réactif à l'arrêt."""
        for _ in range(30):
            if not self._running:
                return
            self.msleep(100)


def downscale(frame: np.ndarray, scale: float = ANALYSIS_SCALE) -> np.ndarray:
    """Copie réduite pour l'analyse. Voir l'en-tête du module pour le gain."""
    if scale >= 1.0:
        return frame
    return cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)


def to_qimage(frame: np.ndarray):
    """Convertit une image OpenCV (BGR) en image Qt (RGB), en miroir.

    Le miroir est indispensable : sans lui, l'agent qui se décale vers la
    gauche voit son reflet partir vers la droite, et n'arrive plus à se placer.
    """
    from PyQt6.QtGui import QImage

    mirrored = cv2.flip(frame, 1)
    rgb = cv2.cvtColor(mirrored, cv2.COLOR_BGR2RGB)
    height, width, _ = rgb.shape
    # copy() : le tampon numpy est réutilisé par OpenCV à l'image suivante.
    return QImage(rgb.data, width, height, 3 * width, QImage.Format.Format_RGB888).copy()

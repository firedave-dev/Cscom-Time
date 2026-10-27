"""Lecture des badges QR dans le flux de la caméra.

Le détecteur ArUco d'OpenCV est retenu après mesure : sur une image réduite de
moitié, il décode un badge en 13 à 16 ms contre 22 à 24 ms pour le détecteur
classique, et reste fiable jusqu'à un badge occupant à peine 80 pixels. À ce
coût, on peut analyser chaque image sans jamais saccader l'aperçu.

Le module ne connaît rien aux employés : il rend le texte lu. C'est
``badge_token`` qui décide si ce texte est un badge du centre, et
``punch_service`` qui décide ce qu'on en fait.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from cscom.biometrics.camera import ANALYSIS_SCALE, downscale
from cscom.core.security.badge_token import is_well_formed


@dataclass(frozen=True, slots=True)
class QRReading:
    """Un QR code vu dans une image."""

    text: str
    corners: np.ndarray | None
    looks_like_badge: bool

    @property
    def centre(self) -> tuple[float, float] | None:
        if self.corners is None or len(self.corners) == 0:
            return None
        points = self.corners.reshape(-1, 2)
        return float(np.mean(points[:, 0])), float(np.mean(points[:, 1]))


class QRScanner:
    """Détecteur réutilisable.

    Instancié une fois et conservé : la construction du détecteur ArUco coûte
    plus cher que la détection elle-même.
    """

    def __init__(self, *, scale: float = ANALYSIS_SCALE) -> None:
        self._detector = cv2.QRCodeDetectorAruco()
        self._scale = scale

    def scan(self, frame: np.ndarray) -> QRReading | None:
        """Cherche un badge dans une image. ``None`` si rien n'est lisible."""
        small = downscale(frame, self._scale)
        try:
            text, corners, _ = self._detector.detectAndDecode(small)
        except cv2.error:
            # Une image tronquée par un débranchement en cours ne doit pas
            # remonter jusqu'à l'interface.
            return None

        if not text:
            return None

        if corners is not None and self._scale != 1.0:
            corners = corners / self._scale

        return QRReading(
            text=text.strip(),
            corners=corners,
            looks_like_badge=is_well_formed(text.strip()),
        )


class StableQRReader:
    """Exige la même lecture sur plusieurs images avant de la retenir.

    Un QR code capté au vol pendant que l'agent bouge la main peut se décoder
    de travers. Confirmer sur deux images consécutives supprime ces lectures
    fantômes, au prix d'une centaine de millisecondes que personne ne remarque.
    """

    def __init__(self, confirmations: int = 2) -> None:
        self._needed = max(1, confirmations)
        self._candidate: str | None = None
        self._count = 0

    def feed(self, reading: QRReading | None) -> QRReading | None:
        if reading is None:
            # Une image sans QR n'annule pas la série : le badge peut sortir du
            # cadre une fraction de seconde sans que l'agent l'ait bougé.
            return None

        if reading.text == self._candidate:
            self._count += 1
        else:
            self._candidate = reading.text
            self._count = 1

        if self._count >= self._needed:
            self.reset()
            return reading
        return None

    def reset(self) -> None:
        self._candidate = None
        self._count = 0

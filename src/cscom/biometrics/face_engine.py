"""Contrat du moteur de reconnaissance faciale.

L'interface existe pour que le choix du moteur reste réversible : le reste de
l'application ne connaît que ``FaceEngine``, jamais la bibliothèque derrière.
Changer de moteur, c'est changer une ligne dans ``build_engine()``.

Deux notions à ne pas confondre :

* **détecter** un visage — trouver un rectangle dans une image ;
* **encoder** un visage — en tirer un vecteur de nombres comparable à un autre.

Le vecteur n'est pas une photo : on ne peut pas reconstituer un visage à partir
de lui. C'est ce qui permet de le stocker (chiffré) sans conserver d'image.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True, slots=True)
class DetectedFace:
    """Un visage repéré dans une image."""

    x: int
    y: int
    width: int
    height: int
    confidence: float
    landmarks: np.ndarray | None = None
    raw: np.ndarray | None = None  # forme attendue par le moteur pour l'encodage

    @property
    def area(self) -> int:
        return self.width * self.height

    @property
    def centre(self) -> tuple[int, int]:
        return self.x + self.width // 2, self.y + self.height // 2

    def scaled(self, factor: float) -> DetectedFace:
        """Reporte ce visage sur une image d'une autre échelle.

        Indispensable au pointage : on **détecte** sur une image réduite, pour
        la vitesse, mais on **encode** toujours sur l'image pleine résolution.
        Encoder depuis l'image réduite fait chuter la similarité entre deux
        vues d'une même personne de 0,87 à 0,32 — soit un employé refusé alors
        qu'il est bien devant la caméra.
        """
        if factor == 1.0:
            return self

        raw = None
        if self.raw is not None:
            raw = self.raw.copy()
            # Les 14 premières valeurs de YuNet sont des coordonnées : le
            # rectangle puis les cinq points du visage. La quinzième est la
            # confiance, qui ne se met évidemment pas à l'échelle.
            raw[:14] = raw[:14] * factor

        return DetectedFace(
            x=int(self.x * factor),
            y=int(self.y * factor),
            width=int(self.width * factor),
            height=int(self.height * factor),
            confidence=self.confidence,
            landmarks=None if self.landmarks is None else self.landmarks * factor,
            raw=raw,
        )


@dataclass(frozen=True, slots=True)
class FaceComparison:
    """Résultat d'une comparaison entre un visage vu et un visage enregistré."""

    similarity: float
    threshold: float

    @property
    def matches(self) -> bool:
        return self.similarity >= self.threshold

    @property
    def margin(self) -> float:
        """Écart au seuil. Utile pour distinguer un refus net d'un cas limite."""
        return self.similarity - self.threshold


class FaceEngine(ABC):
    """Ce que tout moteur doit savoir faire."""

    #: Nom stocké avec chaque encodage, pour savoir avec quoi il a été produit.
    name: str = "abstrait"
    version: str = "0"
    dimensions: int = 0

    #: Seuil de similarité au-delà duquel deux visages sont la même personne.
    default_threshold: float = 0.0

    @abstractmethod
    def detect(self, frame: np.ndarray) -> list[DetectedFace]:
        """Tous les visages d'une image, du plus grand au plus petit."""

    @abstractmethod
    def encode(self, frame: np.ndarray, face: DetectedFace) -> np.ndarray:
        """Vecteur caractéristique d'un visage détecté."""

    @abstractmethod
    def compare(
        self, left: np.ndarray, right: np.ndarray, *, threshold: float | None = None
    ) -> FaceComparison:
        """Compare deux encodages."""

    def largest_face(self, frame: np.ndarray) -> DetectedFace | None:
        """Le visage le plus proche de la caméra, c'est-à-dire le plus grand.

        Au poste de pointage, c'est celui de la personne qui pointe — les
        collègues qui passent derrière sont plus petits dans l'image.
        """
        faces = self.detect(frame)
        return faces[0] if faces else None

    def quality(self, frame: np.ndarray, face: DetectedFace) -> float:
        """Note de 0 à 1 : un visage trop petit ou trop sombre encode mal.

        Sert à refuser un enregistrement de référence médiocre, qui
        condamnerait ensuite l'employé à échouer tous ses pointages.
        """
        height = frame.shape[0] or 1
        size_score = min(1.0, (face.height / height) / 0.35)

        region = frame[
            max(0, face.y) : face.y + face.height, max(0, face.x) : face.x + face.width
        ]
        if region.size == 0:
            return 0.0
        luminance = float(np.mean(region))
        # Pénalise autant la sous-exposition que la surexposition.
        light_score = max(0.0, 1.0 - abs(luminance - 120.0) / 120.0)

        return round(min(1.0, 0.6 * size_score + 0.4 * light_score) * face.confidence, 3)


def build_engine(name: str | None = None) -> FaceEngine:
    """Fabrique le moteur configuré.

    Point d'entrée unique : c'est ici, et nulle part ailleurs, que se décide
    quelle bibliothèque fait le travail.
    """
    from cscom.biometrics.face_opencv import OpenCVFaceEngine

    engines = {OpenCVFaceEngine.name: OpenCVFaceEngine}
    chosen = engines.get(name or OpenCVFaceEngine.name)
    if chosen is None:
        raise ValueError(
            f"Moteur de reconnaissance inconnu : {name!r}. "
            f"Disponibles : {', '.join(sorted(engines))}."
        )
    return chosen()

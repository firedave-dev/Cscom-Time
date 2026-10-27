"""Moteur facial : YuNet pour la détection, SFace pour l'encodage.

Les deux modèles sont des fichiers ONNX du dépôt officiel OpenCV, embarqués dans
``assets/models``. Aucun téléchargement au démarrage, aucun compilateur à
l'installation : c'est ce qui rend le poste réellement autonome hors ligne et
empaquetable tel quel.

Mesures faites sur la caméra intégrée du portable du centre :

* détection en 640×360 : **44 ms**, visage trouvé sur 25 images sur 25 ;
* encodage : vecteur de 128 nombres ;
* similarité entre deux images de la même personne : **0,87 à 0,96** ;
* similarité avec un vecteur quelconque : **-0,08**.

Le seuil retenu est 0,60 (décision H14) : très au-dessus du bruit, nettement
en dessous des valeurs observées pour une même personne. Il reste réglable,
car ces mesures portent sur une seule personne dans une seule lumière — la
vraie calibration se fera avec le personnel du centre.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from cscom.biometrics.face_engine import DetectedFace, FaceComparison, FaceEngine
from cscom.config import paths

DETECTOR_FILE = "face_detection_yunet_2023mar.onnx"
RECOGNISER_FILE = "face_recognition_sface_2021dec.onnx"

# Confiance minimale pour retenir une détection. Volontairement haut : au
# pointage, mieux vaut redemander à l'agent de se placer que d'encoder un
# demi-visage de passant.
DETECTION_CONFIDENCE = 0.85
NMS_THRESHOLD = 0.3


class ModelsMissingError(RuntimeError):
    """Les fichiers de modèle sont absents de l'installation."""


class OpenCVFaceEngine(FaceEngine):
    name = "opencv_yunet_sface"
    version = "2023mar+2021dec"
    dimensions = 128
    default_threshold = 0.60

    def __init__(self, models_dir: Path | None = None) -> None:
        directory = models_dir or paths.models_dir()
        detector_path = directory / DETECTOR_FILE
        recogniser_path = directory / RECOGNISER_FILE

        missing = [p.name for p in (detector_path, recogniser_path) if not p.exists()]
        if missing:
            raise ModelsMissingError(
                "Fichiers de reconnaissance faciale introuvables : "
                f"{', '.join(missing)} (dossier attendu : {directory})."
            )

        # La taille d'entrée est réajustée à chaque image : celle passée ici
        # n'est qu'une valeur de départ.
        self._detector = cv2.FaceDetectorYN.create(
            str(detector_path), "", (320, 320), DETECTION_CONFIDENCE, NMS_THRESHOLD, 5000
        )
        self._recogniser = cv2.FaceRecognizerSF.create(str(recogniser_path), "")
        self._input_size: tuple[int, int] | None = None

    # --- Détection -----------------------------------------------------------

    def detect(self, frame: np.ndarray) -> list[DetectedFace]:
        height, width = frame.shape[:2]
        if self._input_size != (width, height):
            self._detector.setInputSize((width, height))
            self._input_size = (width, height)

        try:
            _, raw_faces = self._detector.detect(frame)
        except cv2.error:
            return []

        if raw_faces is None:
            return []

        faces = [
            DetectedFace(
                x=int(row[0]),
                y=int(row[1]),
                width=int(row[2]),
                height=int(row[3]),
                confidence=float(row[14]),
                landmarks=row[4:14].reshape(5, 2).copy(),
                raw=row.copy(),
            )
            for row in raw_faces
        ]
        faces.sort(key=lambda face: face.area, reverse=True)
        return faces

    # --- Encodage ------------------------------------------------------------

    def encode(self, frame: np.ndarray, face: DetectedFace) -> np.ndarray:
        if face.raw is None:
            raise ValueError("Ce visage ne provient pas de ce moteur : encodage impossible.")

        # alignCrop redresse le visage à partir des cinq points repérés (yeux,
        # nez, coins de la bouche). Sans ce redressement, une tête penchée
        # produit un encodage très différent de la référence.
        aligned = self._recogniser.alignCrop(frame, face.raw)
        return self._recogniser.feature(aligned).flatten().astype(np.float32).copy()

    def compare(
        self, left: np.ndarray, right: np.ndarray, *, threshold: float | None = None
    ) -> FaceComparison:
        used = self.default_threshold if threshold is None else threshold
        similarity = float(
            self._recogniser.match(
                np.asarray(left, dtype=np.float32).reshape(1, -1),
                np.asarray(right, dtype=np.float32).reshape(1, -1),
                cv2.FaceRecognizerSF_FR_COSINE,
            )
        )
        return FaceComparison(similarity=similarity, threshold=used)

    def compare_many(
        self,
        candidate: np.ndarray,
        references: list[np.ndarray],
        *,
        threshold: float | None = None,
    ) -> FaceComparison:
        """Retient la meilleure correspondance parmi plusieurs références.

        Un employé peut avoir plusieurs visages enregistrés — avec et sans
        lunettes, par exemple. Il suffit qu'un seul corresponde.
        """
        best = FaceComparison(
            similarity=-1.0,
            threshold=self.default_threshold if threshold is None else threshold,
        )
        for reference in references:
            result = self.compare(candidate, reference, threshold=threshold)
            if result.similarity > best.similarity:
                best = result
        return best

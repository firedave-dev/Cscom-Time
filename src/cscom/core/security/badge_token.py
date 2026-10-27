"""Génération et vérification du contenu des badges QR.

Un badge ne contient pas le matricule en clair. Il porte un jeton signé (HMAC-
SHA256) : sans la clé du centre, personne ne peut fabriquer un badge valide avec
une simple imprimante. C'est la première des deux barrières du pointage, la
seconde étant la reconnaissance faciale.

Structure du jeton, avant encodage base32 :

    octet 0        version du format
    octets 1-16    uuid de l'employé (16 octets bruts)
    octets 17-18   numéro de série du badge (gros-boutiste)
    octets 19-28   signature HMAC-SHA256 tronquée à 10 octets

29 octets au total, soit 47 caractères base32 : un QR de version 3 largement
lisible par une webcam à 40 cm, même imprimé sur une étiquette de 3 cm.

Le numéro de série est ce qui rend un badge perdu inoffensif : la réémission
incrémente la série, et l'ancien jeton ne correspond plus au badge actif.
"""

from __future__ import annotations

import base64
import hmac
import uuid as uuid_module
from dataclasses import dataclass
from hashlib import sha256

from cscom.constants import BADGE_TOKEN_VERSION

_SIGNATURE_SIZE = 10
_PAYLOAD_SIZE = 1 + 16 + 2
_TOKEN_SIZE = _PAYLOAD_SIZE + _SIGNATURE_SIZE


class BadgeTokenError(ValueError):
    """Jeton de badge illisible, mal signé, ou d'une version inconnue."""


@dataclass(frozen=True, slots=True)
class BadgeToken:
    version: int
    employee_uuid: str
    serial: int


def _payload(employee_uuid: str, serial: int, version: int) -> bytes:
    if not 0 <= serial <= 0xFFFF:
        raise BadgeTokenError("Numéro de série de badge hors limites.")
    return (
        bytes([version])
        + uuid_module.UUID(employee_uuid).bytes
        + serial.to_bytes(2, "big")
    )


def _sign(payload: bytes, key: bytes) -> bytes:
    return hmac.new(key, payload, sha256).digest()[:_SIGNATURE_SIZE]


def generate_badge_code(
    employee_uuid: str, serial: int, key: bytes, version: int = BADGE_TOKEN_VERSION
) -> str:
    """Produit le contenu textuel à encoder dans le QR code."""
    payload = _payload(employee_uuid, serial, version)
    token = payload + _sign(payload, key)
    # base32 sans remplissage : alphabet majuscule, robuste à l'OCR et sans
    # caractère ambigu à l'impression.
    return base64.b32encode(token).decode("ascii").rstrip("=")


def parse_badge_code(code: str, key: bytes) -> BadgeToken:
    """Vérifie et décode un jeton lu par la caméra.

    Lève ``BadgeTokenError`` pour tout jeton douteux : c'est à l'appelant de
    traduire cela en message pour l'agent, et en journal de sécurité.
    """
    cleaned = code.strip().upper().replace(" ", "").replace("-", "")
    padding = "=" * (-len(cleaned) % 8)
    try:
        token = base64.b32decode(cleaned + padding, casefold=True)
    except (ValueError, base64.binascii.Error) as exc:  # type: ignore[attr-defined]
        raise BadgeTokenError("Badge illisible.") from exc

    if len(token) != _TOKEN_SIZE:
        raise BadgeTokenError("Badge non conforme.")

    # 29 octets tiennent sur 47 caractères base32, dont les 3 derniers bits ne
    # portent aucune information : plusieurs chaînes distinctes décodent donc le
    # même jeton. On impose la forme canonique, pour qu'un badge corresponde
    # toujours à une seule et même chaîne — c'est cette chaîne qui est stockée
    # en base et comparée lors d'un scan.
    if base64.b32encode(token).decode("ascii").rstrip("=") != cleaned:
        raise BadgeTokenError("Badge non conforme.")

    payload, signature = token[:_PAYLOAD_SIZE], token[_PAYLOAD_SIZE:]
    version = payload[0]
    if version != BADGE_TOKEN_VERSION:
        raise BadgeTokenError("Badge d'une version non prise en charge.")

    # compare_digest : comparaison à temps constant, pour ne pas laisser fuiter
    # la signature attendue par la mesure du temps de rejet.
    if not hmac.compare_digest(signature, _sign(payload, key)):
        raise BadgeTokenError("Badge non valide.")

    return BadgeToken(
        version=version,
        employee_uuid=str(uuid_module.UUID(bytes=payload[1:17])),
        serial=int.from_bytes(payload[17:19], "big"),
    )


def is_well_formed(code: str) -> bool:
    """Contrôle de forme sans vérification de signature.

    Sert au scanner à ignorer instantanément les QR codes qui ne sont pas des
    badges (affiches, emballages) sans les journaliser comme des tentatives.
    """
    cleaned = code.strip().upper().replace(" ", "").replace("-", "")
    if len(cleaned) != 47:
        return False
    return all(char in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567" for char in cleaned)

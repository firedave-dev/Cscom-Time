"""Chiffrement des données sensibles (biométrie, photos, secrets de configuration).

Deux clés distinctes, et c'est volontaire :

``local`` — dérivée d'un secret propre au poste, protégée par DPAPI Windows.
    Sert aux données qui ne quittent jamais la machine (cache, config).
    Copier le fichier de base sur un autre PC ne suffit pas à le lire.

``org``   — clé d'organisation, saisie à l'activation du poste, identique sur
    tous les postes du centre. Sert à tout ce qui transite par MongoDB
    (encodages faciaux, champs personnels sensibles). Un attaquant qui
    récupérerait l'URI Atlas ne verrait que du chiffré.

AES-256-GCM : chiffrement authentifié, donc toute altération d'un enregistrement
est détectée à la lecture plutôt que de produire silencieusement des données
fausses.
"""

from __future__ import annotations

import base64
import json
import os
import struct
from dataclasses import dataclass
from typing import Any

from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_ID_LOCAL = "local:v1"
KEY_ID_ORG = "org:v1"

_NONCE_SIZE = 12
_TAG_SIZE = 16
_KEY_SIZE = 32


class DecryptionError(RuntimeError):
    """Déchiffrement impossible : mauvaise clé, ou données altérées."""


@dataclass(frozen=True, slots=True)
class Ciphertext:
    """Chiffré décomposé, tel qu'il est rangé dans les colonnes BLOB."""

    cipher: bytes
    nonce: bytes
    tag: bytes
    key_id: str

    def combined(self) -> bytes:
        """Forme compacte ``nonce | tag | cipher`` pour un stockage en un champ."""
        return self.nonce + self.tag + self.cipher

    @classmethod
    def from_combined(cls, blob: bytes, key_id: str) -> Ciphertext:
        nonce = blob[:_NONCE_SIZE]
        tag = blob[_NONCE_SIZE : _NONCE_SIZE + _TAG_SIZE]
        cipher = blob[_NONCE_SIZE + _TAG_SIZE :]
        return cls(cipher=cipher, nonce=nonce, tag=tag, key_id=key_id)


def derive_key(secret: str, salt: bytes) -> bytes:
    """Dérive une clé AES-256 à partir d'un secret textuel (Argon2id)."""
    return hash_secret_raw(
        secret=secret.encode("utf-8"),
        salt=salt,
        time_cost=3,
        memory_cost=64 * 1024,
        parallelism=2,
        hash_len=_KEY_SIZE,
        type=Type.ID,
    )


def generate_key() -> bytes:
    return AESGCM.generate_key(bit_length=256)


def encrypt(plaintext: bytes, key: bytes, key_id: str, aad: bytes | None = None) -> Ciphertext:
    """Chiffre des octets. ``aad`` lie le chiffré à un contexte (ex. uuid employé)."""
    nonce = os.urandom(_NONCE_SIZE)
    sealed = AESGCM(key).encrypt(nonce, plaintext, aad)
    return Ciphertext(
        cipher=sealed[:-_TAG_SIZE], nonce=nonce, tag=sealed[-_TAG_SIZE:], key_id=key_id
    )


def decrypt(payload: Ciphertext, key: bytes, aad: bytes | None = None) -> bytes:
    try:
        return AESGCM(key).decrypt(payload.nonce, payload.cipher + payload.tag, aad)
    except InvalidTag as exc:
        raise DecryptionError(
            "Données illisibles : clé incorrecte ou enregistrement altéré."
        ) from exc


# --- Encodages faciaux -------------------------------------------------------

def encode_embedding(vector: list[float]) -> bytes:
    """Sérialise un vecteur facial en float32 compact avant chiffrement."""
    return struct.pack(f"<{len(vector)}f", *vector)


def decode_embedding(raw: bytes) -> list[float]:
    count = len(raw) // 4
    return list(struct.unpack(f"<{count}f", raw))


def encrypt_embedding(
    vector: list[float], key: bytes, key_id: str, employee_uuid: str
) -> Ciphertext:
    """Chiffre un encodage facial en le liant à son employé.

    L'uuid passé en données authentifiées interdit de déplacer un encodage d'une
    fiche à une autre : la substitution ferait échouer le déchiffrement.
    """
    return encrypt(encode_embedding(vector), key, key_id, aad=employee_uuid.encode())


def decrypt_embedding(payload: Ciphertext, key: bytes, employee_uuid: str) -> list[float]:
    return decode_embedding(decrypt(payload, key, aad=employee_uuid.encode()))


# --- Champs texte et documents JSON ------------------------------------------

def encrypt_text(value: str, key: bytes, key_id: str) -> str:
    """Chiffre une chaîne et la rend transportable en base64 (URI, webhook…)."""
    payload = encrypt(value.encode("utf-8"), key, key_id)
    return base64.b64encode(payload.combined()).decode("ascii")


def decrypt_text(encoded: str, key: bytes, key_id: str = KEY_ID_LOCAL) -> str:
    payload = Ciphertext.from_combined(base64.b64decode(encoded), key_id)
    return decrypt(payload, key).decode("utf-8")


def encrypt_json(data: dict[str, Any], key: bytes, key_id: str) -> str:
    return encrypt_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), key, key_id)


def decrypt_json(encoded: str, key: bytes, key_id: str = KEY_ID_LOCAL) -> dict[str, Any]:
    return json.loads(decrypt_text(encoded, key, key_id))


# --- Fichiers (photos de référence, pièces jointes) --------------------------

def encrypt_file(data: bytes, key: bytes, key_id: str, context: str) -> bytes:
    """Chiffre un fichier destiné au coffre. Rien n'est jamais écrit en clair."""
    return encrypt(data, key, key_id, aad=context.encode()).combined()


def decrypt_file(blob: bytes, key: bytes, context: str, key_id: str = KEY_ID_LOCAL) -> bytes:
    return decrypt(Ciphertext.from_combined(blob, key_id), key, aad=context.encode())

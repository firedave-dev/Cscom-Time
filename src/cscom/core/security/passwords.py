"""Hachage des mots de passe (Argon2id).

Argon2id est le choix retenu plutôt que bcrypt ou PBKDF2 : il résiste aux
attaques par GPU grâce à son coût mémoire, et c'est la recommandation actuelle
de l'OWASP. Les paramètres ci-dessous visent ~100 ms par vérification sur un PC
de bureau modeste — assez lent pour décourager le cassage hors ligne, assez
rapide pour ne pas gêner une connexion.
"""

from __future__ import annotations

import re
import secrets
import string
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from cscom.constants import MIN_PASSWORD_LENGTH

_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=64 * 1024,  # 64 Mo
    parallelism=2,
    hash_len=32,
    salt_len=16,
)


def hash_password(plain: str) -> str:
    return _hasher.hash(plain)


def verify_password(plain: str, stored_hash: str) -> bool:
    """Vérifie un mot de passe. Ne lève jamais : renvoie simplement False."""
    try:
        return _hasher.verify(stored_hash, plain)
    except (VerifyMismatchError, InvalidHashError, ValueError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    """Vrai si le hachage a été produit avec des paramètres obsolètes."""
    try:
        return _hasher.check_needs_rehash(stored_hash)
    except (InvalidHashError, ValueError):
        return True


@dataclass(frozen=True, slots=True)
class PasswordCheck:
    """Résultat d'un contrôle de robustesse, message prêt pour l'affichage."""

    ok: bool
    message: str


def check_strength(plain: str) -> PasswordCheck:
    """Contrôle volontairement simple : le personnel n'est pas informaticien.

    On exige de la longueur et un minimum de variété, sans imposer un jeu de
    caractères spéciaux qui pousserait à écrire le mot de passe sur un papier
    collé à l'écran.
    """
    if len(plain) < MIN_PASSWORD_LENGTH:
        return PasswordCheck(
            False, f"Le mot de passe doit contenir au moins {MIN_PASSWORD_LENGTH} caractères."
        )
    if not re.search(r"[A-Za-zÀ-ÿ]", plain):
        return PasswordCheck(False, "Le mot de passe doit contenir au moins une lettre.")
    if not re.search(r"\d", plain):
        return PasswordCheck(False, "Le mot de passe doit contenir au moins un chiffre.")
    if plain.lower() in _COMMON_PASSWORDS:
        return PasswordCheck(False, "Ce mot de passe est trop courant. Choisissez-en un autre.")
    return PasswordCheck(True, "Mot de passe accepté.")


_COMMON_PASSWORDS = frozenset(
    {
        "motdepasse", "motdepasse1", "password", "password1", "azerty123",
        "12345678", "123456789", "qwerty123", "cscom123", "socoura123",
        "admin123", "administrateur", "pointage123",
    }
)


_TEMP_ALPHABET = string.ascii_uppercase.replace("O", "").replace("I", "") + "23456789"


def generate_temporary_password(length: int = 10) -> str:
    """Mot de passe provisoire lisible : ni O/0 ni I/1, pour la dictée orale."""
    return "".join(secrets.choice(_TEMP_ALPHABET) for _ in range(length))

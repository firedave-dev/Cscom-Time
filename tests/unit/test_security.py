"""Tests des briques de sécurité : badges, mots de passe, chiffrement, permissions."""

from __future__ import annotations

import secrets as pysecrets
import uuid as uuid_module

import pytest

from cscom.core.enums import Role
from cscom.core.security import permissions as perms
from cscom.core.security.badge_token import (
    BadgeTokenError,
    generate_badge_code,
    is_well_formed,
    parse_badge_code,
)
from cscom.core.security.crypto import (
    KEY_ID_ORG,
    DecryptionError,
    decrypt_embedding,
    decrypt_text,
    encrypt_embedding,
    encrypt_text,
    generate_key,
)
from cscom.core.security.passwords import (
    check_strength,
    generate_temporary_password,
    hash_password,
    verify_password,
)

# --- Badges ------------------------------------------------------------------

@pytest.fixture
def badge_key() -> bytes:
    return pysecrets.token_bytes(32)


def test_badge_roundtrip(badge_key: bytes) -> None:
    employee = str(uuid_module.uuid4())
    code = generate_badge_code(employee, 3, badge_key)

    token = parse_badge_code(code, badge_key)
    assert token.employee_uuid == employee
    assert token.serial == 3


def test_badge_is_compact_enough_for_a_small_qr(badge_key: bytes) -> None:
    code = generate_badge_code(str(uuid_module.uuid4()), 1, badge_key)
    assert len(code) == 47
    assert is_well_formed(code)


def test_forged_badge_is_rejected(badge_key: bytes) -> None:
    """Modifier un seul caractère doit invalider le jeton."""
    code = generate_badge_code(str(uuid_module.uuid4()), 1, badge_key)
    tampered = code[:-1] + ("A" if code[-1] != "A" else "B")

    with pytest.raises(BadgeTokenError):
        parse_badge_code(tampered, badge_key)


def test_badge_from_another_centre_is_rejected(badge_key: bytes) -> None:
    """Un badge signé avec une autre clé ne doit pas ouvrir le pointage."""
    code = generate_badge_code(str(uuid_module.uuid4()), 1, pysecrets.token_bytes(32))

    with pytest.raises(BadgeTokenError):
        parse_badge_code(code, badge_key)


def test_reissued_badge_differs_from_the_lost_one(badge_key: bytes) -> None:
    """C'est ce qui rend un badge perdu inoffensif après réémission."""
    employee = str(uuid_module.uuid4())
    lost = generate_badge_code(employee, 1, badge_key)
    replacement = generate_badge_code(employee, 2, badge_key)

    assert lost != replacement
    assert parse_badge_code(lost, badge_key).serial == 1
    assert parse_badge_code(replacement, badge_key).serial == 2


def test_unreadable_scan_is_rejected_cleanly(badge_key: bytes) -> None:
    """Un QR code quelconque (affiche, emballage) ne doit pas faire planter."""
    for junk in ("", "https://example.org", "12345", "!!!!"):
        assert not is_well_formed(junk)
        with pytest.raises(BadgeTokenError):
            parse_badge_code(junk, badge_key)


# --- Mots de passe -----------------------------------------------------------

def test_password_hash_is_salted_and_verifiable() -> None:
    first = hash_password("Socoura2026")
    second = hash_password("Socoura2026")

    assert first != second, "deux hachages du même mot de passe doivent différer"
    assert verify_password("Socoura2026", first)
    assert verify_password("Socoura2026", second)


def test_wrong_password_is_refused() -> None:
    stored = hash_password("Socoura2026")
    assert not verify_password("socoura2026", stored)
    assert not verify_password("", stored)


def test_verify_never_raises_on_corrupt_hash() -> None:
    """Un enregistrement abîmé doit refuser la connexion, pas planter l'app."""
    assert not verify_password("peu importe", "ceci-n-est-pas-un-hachage")


def test_password_strength_rules() -> None:
    assert not check_strength("court1").ok
    assert not check_strength("motdepasse").ok  # pas de chiffre
    assert not check_strength("12345678").ok  # trop courant
    assert check_strength("Socoura2026").ok


def test_temporary_password_avoids_ambiguous_characters() -> None:
    """Ces mots de passe sont dictés oralement : ni O/0 ni I/1."""
    for _ in range(50):
        password = generate_temporary_password()
        assert len(password) == 10
        assert not set(password) & {"O", "0", "I", "1"}


# --- Chiffrement -------------------------------------------------------------

def test_face_embedding_roundtrip() -> None:
    key = generate_key()
    employee = str(uuid_module.uuid4())
    vector = [0.125, -0.5, 0.75] * 40

    sealed = encrypt_embedding(vector, key, KEY_ID_ORG, employee)
    restored = decrypt_embedding(sealed, key, employee)

    assert len(restored) == len(vector)
    assert all(abs(a - b) < 1e-6 for a, b in zip(vector, restored, strict=True))


def test_embedding_cannot_be_moved_to_another_employee() -> None:
    """L'uuid est authentifié : recopier un encodage sur une autre fiche échoue."""
    key = generate_key()
    sealed = encrypt_embedding([0.1, 0.2], key, KEY_ID_ORG, "employe-a")

    with pytest.raises(DecryptionError):
        decrypt_embedding(sealed, key, "employe-b")


def test_embedding_unreadable_with_another_key() -> None:
    sealed = encrypt_embedding([0.1, 0.2], generate_key(), KEY_ID_ORG, "employe-a")

    with pytest.raises(DecryptionError):
        decrypt_embedding(sealed, generate_key(), "employe-a")


def test_text_secret_roundtrip() -> None:
    key = generate_key()
    uri = "mongodb+srv://compte:motdepasse@cluster.exemple.net/cscom"

    encoded = encrypt_text(uri, key, "local:v1")
    assert uri not in encoded
    assert decrypt_text(encoded, key) == uri


# --- Permissions -------------------------------------------------------------

def test_pointage_role_is_strictly_limited() -> None:
    """Le chargé de pointage ne doit rien pouvoir consulter ni modifier."""
    allowed = perms.permissions_for(Role.POINTAGE)

    assert "punch.execute" in allowed
    assert "incident.report" in allowed
    for forbidden in (
        "employee.view",
        "employee.create",
        "attendance.view",
        "attendance.correct",
        "leave.approve",
        "report.view",
        "audit.view",
    ):
        assert forbidden not in allowed


def test_admin_cannot_destroy_data_or_manage_accounts() -> None:
    """La séparation qui rend la traçabilité crédible."""
    for forbidden in (
        "employee.delete",
        "attendance.delete",
        "data.purge",
        "user.create",
        "user.delete",
        "sync.configure",
        "settings.critical",
        "audit.view_technical",
    ):
        assert not perms.has_permission(Role.ADMIN, forbidden), forbidden


def test_admin_handles_daily_operations() -> None:
    for allowed in (
        "employee.create",
        "employee.update",
        "badge.issue",
        "attendance.correct",
        "leave.approve",
        "leave.adjust_balance",
        "shift.publish",
        "report.export_pdf",
        "audit.view",
    ):
        assert perms.has_permission(Role.ADMIN, allowed), allowed


def test_dev_has_every_permission() -> None:
    assert perms.permissions_for(Role.DEV) == frozenset(perms.PERMISSIONS_BY_CODE)


def test_unknown_permission_is_denied() -> None:
    """Une faute de frappe ne doit jamais ouvrir un accès."""
    assert not perms.has_permission(Role.DEV, "employee.destroy_everything")


def test_only_the_canonical_form_of_a_badge_is_accepted(badge_key: bytes) -> None:
    """29 octets tiennent sur 47 caractères base32 dont 3 bits sont du remplissage.

    Sans contrôle, plusieurs chaînes distinctes décoderaient le même jeton — et
    un scan valide pourrait ne pas correspondre au code enregistré en base.
    """
    code = generate_badge_code(str(uuid_module.uuid4()), 1, badge_key)
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"

    variants = [
        code[:-1] + letter for letter in alphabet if letter != code[-1]
    ]
    accepted = []
    for variant in variants:
        try:
            parse_badge_code(variant, badge_key)
        except BadgeTokenError:
            continue
        accepted.append(variant)

    assert accepted == [], "seule la forme canonique doit être acceptée"

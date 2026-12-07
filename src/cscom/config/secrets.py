"""Coffre à secrets local.

Contient ce qui ne doit jamais apparaître en clair sur le disque : la clé de
signature des badges, la clé d'organisation qui protège les encodages faciaux,
l'URL de l'API, les jetons du poste et des sessions utilisateur, ainsi que les
webhooks Discord. L'URI MongoDB n'est conservée que pour repérer les
installations héritées à migrer.

Protection : le fichier est chiffré en AES-256-GCM avec une clé elle-même
protégée par **DPAPI** (``CryptProtectData``, portée machine). Conséquence
pratique : copier ``vault/secrets.enc`` sur un autre ordinateur ne sert à rien,
le déchiffrement échoue. C'est ce qui fait qu'un poste volé ne livre ni les
badges ni la base distante.

Sur une plateforme sans DPAPI (poste de développement Linux, exécution des
tests), on retombe sur une clé dérivée d'un fichier local. Ce mode est signalé
par ``is_hardware_protected == False`` et n'est pas destiné à la production.
"""

from __future__ import annotations

import json
import os
import secrets as pysecrets
from pathlib import Path
from typing import Any

from cscom.config import paths
from cscom.core.security.crypto import (
    KEY_ID_LOCAL,
    Ciphertext,
    DecryptionError,
    decrypt,
    encrypt,
)

_SECRETS_FILE = "secrets.enc"
_KEY_FILE = "device.key"

# Noms des secrets gérés
BADGE_HMAC_KEY = "badge_hmac_key"
ORG_ENCRYPTION_KEY = "org_encryption_key"
MONGO_URI = "mongo_uri"
API_URL = "api_url"
DEVICE_TOKEN = "device_token"
API_USER_TOKENS = "api_user_tokens"
DISCORD_WEBHOOKS = "discord_webhooks"
ORG_KEYRING = "org_keyring"
BADGE_KEYRING = "badge_keyring"


def _parse_key(value: object) -> bytes | None:
    """Une clé de 32 octets en hexadécimal, ou ``None`` si la valeur n'en est pas une."""
    if not isinstance(value, str) or len(value) != 64:
        return None
    try:
        return bytes.fromhex(value)
    except ValueError:
        return None


def _dpapi_available() -> bool:
    try:
        import win32crypt  # noqa: F401
    except ImportError:
        return False
    return os.name == "nt"


def _protect(data: bytes) -> bytes:
    import win32crypt

    return win32crypt.CryptProtectData(data, "CSCOM Socoura", None, None, None, 0)


def _unprotect(blob: bytes) -> bytes:
    import win32crypt

    return win32crypt.CryptUnprotectData(blob, None, None, None, 0)[1]


class SecretStore:
    """Lecture/écriture des secrets du poste."""

    def __init__(self, vault_dir: Path | None = None) -> None:
        self._dir = vault_dir or paths.vault_dir()
        self._cache: dict[str, Any] | None = None

    @property
    def is_hardware_protected(self) -> bool:
        return _dpapi_available()

    # --- Clé de chiffrement du coffre ---------------------------------------

    def _key_path(self) -> Path:
        return self._dir / _KEY_FILE

    def _load_key(self) -> bytes:
        self._dir.mkdir(parents=True, exist_ok=True)
        key_path = self._key_path()

        if key_path.exists():
            blob = key_path.read_bytes()
            if _dpapi_available():
                try:
                    return _unprotect(blob)
                except Exception as exc:  # pragma: no cover - dépend de Windows
                    raise DecryptionError(
                        "Les données de ce poste ne peuvent pas être lues. "
                        "Elles ont été créées sur un autre ordinateur ou sous "
                        "un autre compte Windows."
                    ) from exc
            return blob

        key = pysecrets.token_bytes(32)
        key_path.write_bytes(_protect(key) if _dpapi_available() else key)
        # Fichier lisible par le seul propriétaire, quand la plateforme le permet.
        with contextlib_suppress():
            key_path.chmod(0o600)
        return key

    # --- Contenu -------------------------------------------------------------

    def _path(self) -> Path:
        return self._dir / _SECRETS_FILE

    def _load(self) -> dict[str, Any]:
        if self._cache is not None:
            return self._cache
        path = self._path()
        if not path.exists():
            self._cache = {}
            return self._cache
        payload = Ciphertext.from_combined(path.read_bytes(), KEY_ID_LOCAL)
        self._cache = json.loads(decrypt(payload, self._load_key()).decode("utf-8"))
        return self._cache

    def _save(self, data: dict[str, Any]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        blob = encrypt(
            json.dumps(data, ensure_ascii=False).encode("utf-8"),
            self._load_key(),
            KEY_ID_LOCAL,
        ).combined()
        # Écriture atomique : une coupure de courant en plein enregistrement ne
        # doit pas laisser un coffre tronqué, donc illisible.
        temporary = self._path().with_suffix(".tmp")
        temporary.write_bytes(blob)
        temporary.replace(self._path())
        self._cache = data

    def get(self, name: str, default: Any = None) -> Any:
        return self._load().get(name, default)

    def set(self, name: str, value: Any) -> None:
        data = dict(self._load())
        data[name] = value
        self._save(data)

    def delete(self, name: str) -> None:
        data = dict(self._load())
        data.pop(name, None)
        self._save(data)

    def exists(self) -> bool:
        return self._path().exists()

    # --- Secrets typés -------------------------------------------------------

    def badge_key(self) -> bytes:
        """Clé de signature des badges, créée au besoin.

        Elle doit être identique sur tous les postes du centre : un badge émis
        par le poste RH doit être vérifiable par le kiosque. Elle est donc
        transmise par la synchronisation lors de l'activation d'un poste (Lot 6).
        """
        stored = self.get(BADGE_HMAC_KEY)
        if stored:
            return bytes.fromhex(stored)
        key = pysecrets.token_bytes(32)
        self.set(BADGE_HMAC_KEY, key.hex())
        return key

    def set_badge_key(self, key: bytes) -> None:
        self.set(BADGE_HMAC_KEY, key.hex())

    def org_key(self) -> bytes:
        """Clé d'organisation protégeant les données biométriques synchronisées."""
        stored = self.get(ORG_ENCRYPTION_KEY)
        if stored:
            return bytes.fromhex(stored)
        key = pysecrets.token_bytes(32)
        self.set(ORG_ENCRYPTION_KEY, key.hex())
        return key

    def set_org_key(self, key: bytes) -> None:
        self.set(ORG_ENCRYPTION_KEY, key.hex())

    # --- Trousseau commun ----------------------------------------------------
    #
    # Chaque poste a longtemps tiré ses propres clés : un visage enregistré au
    # poste RH restait illisible au kiosque, un badge imprimé ailleurs y était
    # refusé. Le trousseau réunit les clés de tous les postes, échangées par
    # l'API (voir ``exchange_keys``). La clé principale chiffre et signe ; les
    # autres ne servent qu'à relire ce qui a été produit avant la mise en commun.

    def org_keys(self) -> list[bytes]:
        """Clés d'organisation connues, la principale en tête."""
        return self._ring(ORG_KEYRING, self.org_key())

    def badge_keys(self) -> list[bytes]:
        """Clés de signature des badges connues, la principale en tête."""
        return self._ring(BADGE_KEYRING, self.badge_key())

    def _ring(self, name: str, primary: bytes) -> list[bytes]:
        keys = [primary]
        for value in self.get(name, []) or []:
            key = _parse_key(value)
            if key is not None and key not in keys:
                keys.append(key)
        return keys

    def merge_keyring(
        self,
        *,
        org_keys: list[str],
        badge_keys: list[str],
        primary_org: str | None,
        primary_badge: str | None,
    ) -> bool:
        """Intègre le trousseau reçu du central. Vrai si quelque chose a changé.

        Aucune clé n'est jamais retirée : une clé oubliée rendrait illisibles
        les visages et invalides les badges qu'elle a produits.
        """
        data = dict(self._load())
        changed = False
        for ring_name, current_name, received, primary in (
            (ORG_KEYRING, ORG_ENCRYPTION_KEY, org_keys, primary_org),
            (BADGE_KEYRING, BADGE_HMAC_KEY, badge_keys, primary_badge),
        ):
            ring: list[str] = []
            for value in [
                *(data.get(ring_name) or []),
                data.get(current_name),
                *received,
                primary,
            ]:
                key = _parse_key(value)
                if key is not None and key.hex() not in ring:
                    ring.append(key.hex())
            if ring != list(data.get(ring_name) or []):
                data[ring_name] = ring
                changed = True
            if _parse_key(primary) is not None and data.get(current_name) != primary.lower():
                data[current_name] = primary.lower()
                changed = True
        if changed:
            self._save(data)
        return changed

    def mongo_uri(self) -> str | None:
        return self.get(MONGO_URI)

    def set_mongo_uri(self, uri: str) -> None:
        self.set(MONGO_URI, uri)

    def api_url(self) -> str | None:
        return self.get(API_URL)

    def set_api_url(self, url: str) -> None:
        self.set(API_URL, url.rstrip("/"))

    def device_token(self) -> str | None:
        return self.get(DEVICE_TOKEN)

    def set_device_token(self, token: str) -> None:
        self.set(DEVICE_TOKEN, token)

    def api_user_token(self, api_url: str, user_uuid: str) -> str | None:
        tokens = self.get(API_USER_TOKENS, {})
        endpoint_tokens = (
            tokens.get(api_url.rstrip("/"), {}) if isinstance(tokens, dict) else {}
        )
        token = endpoint_tokens.get(user_uuid) if isinstance(endpoint_tokens, dict) else None
        return token if isinstance(token, str) else None

    def api_user_tokens(self, api_url: str) -> dict[str, str]:
        tokens = self.get(API_USER_TOKENS, {})
        endpoint_tokens = (
            tokens.get(api_url.rstrip("/"), {}) if isinstance(tokens, dict) else {}
        )
        if not isinstance(endpoint_tokens, dict):
            return {}
        return {
            user_uuid: token
            for user_uuid, token in endpoint_tokens.items()
            if isinstance(user_uuid, str) and isinstance(token, str)
        }

    def set_api_user_token(
        self, api_url: str, user_uuid: str, token: str | None
    ) -> None:
        endpoint = api_url.rstrip("/")
        tokens = self.get(API_USER_TOKENS, {})
        tokens = dict(tokens) if isinstance(tokens, dict) else {}
        endpoint_tokens = tokens.get(endpoint, {})
        endpoint_tokens = dict(endpoint_tokens) if isinstance(endpoint_tokens, dict) else {}
        if token:
            endpoint_tokens[user_uuid] = token
        else:
            endpoint_tokens.pop(user_uuid, None)
        if endpoint_tokens:
            tokens[endpoint] = endpoint_tokens
        else:
            tokens.pop(endpoint, None)
        self.set(API_USER_TOKENS, tokens)

    def discord_webhooks(self) -> dict[str, str]:
        return self.get(DISCORD_WEBHOOKS, {}) or {}

    def set_discord_webhook(self, channel: str, url: str) -> None:
        hooks = dict(self.discord_webhooks())
        if url:
            hooks[channel] = url
        else:
            hooks.pop(channel, None)
        self.set(DISCORD_WEBHOOKS, hooks)


class contextlib_suppress:
    """``contextlib.suppress(Exception)`` sans l'import, pour rester lisible ici."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *_exc: object) -> bool:
        return True


_store: SecretStore | None = None


def get_store() -> SecretStore:
    global _store
    if _store is None:
        _store = SecretStore()
    return _store


def set_store(store: SecretStore | None) -> None:
    """Remplace le coffre partagé. Réservé aux tests."""
    global _store
    _store = store

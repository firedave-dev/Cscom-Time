"""Réglages propres à un poste, jamais synchronisés.

Le numéro de la caméra est l'exemple type : le kiosque de l'entrée utilise une
webcam USB branchée en position 1, le poste d'administration la caméra
intégrée en position 0. Faire circuler ce réglage entre les postes reviendrait
à ce que l'un casse la configuration de l'autre à chaque synchronisation.

Ces valeurs vivent donc dans ``app_settings`` avec ``is_synced = 0``, et la
table n'est de toute façon pas dans l'ordre de synchronisation.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Connection

from cscom.core.clock import utc_iso
from cscom.data import schema

# Clés connues, avec leur libellé pour l'écran d'administration.
CAMERA_INDEX = "camera.index"
CAMERA_LABEL = "camera.label"
FACE_THRESHOLD = "face.threshold"
AUDIO_ENABLED = "audio.enabled"
AUDIO_VOLUME = "audio.volume"
AUDIO_DISCREET = "audio.discreet"
AUDIO_VOICE = "audio.voice"

_DEFINITIONS: dict[str, dict[str, Any]] = {
    CAMERA_INDEX: {
        "label": "Caméra utilisée pour le pointage",
        "value_type": "int",
        "category": "general",
        "is_synced": False,
    },
    CAMERA_LABEL: {
        "label": "Nom de la caméra retenue",
        "value_type": "string",
        "category": "general",
        "is_synced": False,
    },
    FACE_THRESHOLD: {
        "label": "Seuil de reconnaissance faciale",
        "value_type": "float",
        "category": "security",
        "is_synced": False,
    },
    AUDIO_ENABLED: {
        "label": "Sons et annonces vocales",
        "value_type": "bool",
        "category": "general",
        "is_synced": False,
    },
    AUDIO_VOLUME: {
        "label": "Volume des annonces vocales",
        "value_type": "int",
        "category": "general",
        "is_synced": False,
    },
    AUDIO_DISCREET: {
        "label": "Mode discret des annonces vocales",
        "value_type": "bool",
        "category": "general",
        "is_synced": False,
    },
    AUDIO_VOICE: {
        "label": "Voix des annonces vocales",
        "value_type": "string",
        "category": "general",
        "is_synced": False,
    },
}


def get(conn: Connection, key: str, default: Any = None) -> Any:
    row = conn.execute(
        select(schema.app_settings.c.value).where(schema.app_settings.c.key == key)
    ).first()
    return row[0] if row else default


def set_value(conn: Connection, key: str, value: Any, *, user_uuid: str | None = None) -> None:
    definition = _DEFINITIONS.get(
        key,
        {"label": key, "value_type": "string", "category": "general", "is_synced": False},
    )
    stored = "" if value is None else str(value)

    exists = conn.execute(
        select(schema.app_settings.c.key).where(schema.app_settings.c.key == key)
    ).first()

    if exists is None:
        conn.execute(
            insert(schema.app_settings),
            {
                "key": key,
                "value": stored,
                "value_type": definition["value_type"],
                "label": definition["label"],
                "category": definition["category"],
                "min_role": "DEV",
                "is_synced": definition["is_synced"],
                "updated_at": utc_iso(),
                "updated_by": user_uuid,
            },
        )
    else:
        conn.execute(
            update(schema.app_settings)
            .where(schema.app_settings.c.key == key)
            .values(value=stored, updated_at=utc_iso(), updated_by=user_uuid)
        )


# --- Caméra -------------------------------------------------------------------

def camera_index(conn: Connection) -> int | None:
    """Caméra choisie pour ce poste. ``None`` = détection automatique."""
    raw = get(conn, CAMERA_INDEX)
    if raw in (None, "", "auto"):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def set_camera_index(
    conn: Connection,
    index: int | None,
    *,
    label: str = "",
    user_uuid: str | None = None,
) -> None:
    set_value(conn, CAMERA_INDEX, "auto" if index is None else index, user_uuid=user_uuid)
    set_value(conn, CAMERA_LABEL, label, user_uuid=user_uuid)


def camera_label(conn: Connection) -> str:
    return get(conn, CAMERA_LABEL, "") or ""


def face_threshold(conn: Connection, default: float = 0.60) -> float:
    raw = get(conn, FACE_THRESHOLD)
    try:
        return float(raw) if raw else default
    except (TypeError, ValueError):
        return default


def audio_settings(conn: Connection) -> tuple[bool, int]:
    """Réglages audio propres au poste, avec des valeurs sûres par défaut."""
    enabled_value = get(conn, AUDIO_ENABLED, "true")
    enabled = str(enabled_value).strip().lower() not in {"0", "false", "no", "off"}
    volume_value = get(conn, AUDIO_VOLUME, "80")
    try:
        volume = int(volume_value)
    except (TypeError, ValueError):
        volume = 80
    return enabled, max(0, min(100, volume))


def audio_preferences(conn: Connection) -> tuple[bool, int, bool, str | None]:
    enabled, volume = audio_settings(conn)
    discreet_value = get(conn, AUDIO_DISCREET, "true")
    discreet = str(discreet_value).strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
    voice_id = get(conn, AUDIO_VOICE) or None
    return enabled, volume, discreet, voice_id


def resolve_camera_index() -> int | None:
    """Lit le réglage du poste, en ouvrant sa propre connexion.

    Les vues caméra n'ont pas de connexion sous la main au moment où elles
    démarrent le fil de capture ; cette fonction leur évite de la porter.
    """
    from cscom.data.database import connection

    try:
        with connection() as conn:
            return camera_index(conn)
    except Exception:
        # Une base indisponible ne doit pas empêcher la caméra de démarrer :
        # on retombe simplement sur la détection automatique.
        return None

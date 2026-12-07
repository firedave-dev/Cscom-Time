"""Contexte d'exécution : poste courant, utilisateur connecté, horloge.

Un seul objet transporté dans toute l'application. Il évite d'avoir à faire
descendre l'utilisateur connecté et l'identifiant du poste en paramètre à
travers dix couches, et il centralise le contrôle des permissions : il n'existe
qu'un seul endroit où l'on demande « ai-je le droit ? ».
"""

from __future__ import annotations

import json
import platform
import socket
import uuid as uuid_module
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cscom.constants import APP_VERSION
from cscom.core.clock import HybridClock
from cscom.core.enums import DeviceType, Role
from cscom.core.security import permissions as perms
from cscom.data.repositories.base_repo import WriteContext


class PermissionDenied(PermissionError):
    """Action refusée. Le message est destiné à l'utilisateur final."""


@dataclass(frozen=True, slots=True)
class CurrentUser:
    uuid: str
    username: str
    full_name: str
    role: Role
    must_change_password: bool
    employee_uuid: str | None = None

    def can(self, permission_code: str) -> bool:
        return perms.has_permission(self.role, permission_code)


@dataclass(slots=True)
class DeviceInfo:
    uuid: str
    name: str
    device_type: DeviceType
    hostname: str
    activated: bool = False

    @property
    def is_kiosk(self) -> bool:
        return self.device_type is DeviceType.KIOSK


class AppContext:
    """État global de l'application pour la session en cours."""

    def __init__(self, device: DeviceInfo) -> None:
        self.device = device
        self.clock = HybridClock(device.uuid)
        self.write = WriteContext(device_uuid=device.uuid, clock=self.clock)
        self.user: CurrentUser | None = None
        self.session_uuid: str | None = None
        self.api_user_token: str | None = None
        # Identifiant et mot de passe de la session en cours, en mémoire
        # seulement : ils permettent de rouvrir la session centrale quand le
        # réseau revient (voir cscom.sync.central_session).
        self.central_credentials: tuple[str, str] | None = None
        # Le central a refusé le mot de passe saisi à la connexion.
        self.central_refused = False

    def bind_device_uuid(self, device_uuid: str) -> None:
        """Adopt the immutable identity allocated by the activation server."""
        self.device.uuid = device_uuid
        self.clock = HybridClock(device_uuid)
        self.write = WriteContext(
            device_uuid=device_uuid,
            clock=self.clock,
            user_uuid=self.user.uuid if self.user else None,
        )

    # --- Session -------------------------------------------------------------

    def sign_in(self, user: CurrentUser, session_uuid: str) -> None:
        self.user = user
        self.session_uuid = session_uuid
        self.write.with_user(user.uuid)

    def sign_out(self) -> None:
        self.user = None
        self.session_uuid = None
        self.api_user_token = None
        self.central_credentials = None
        self.central_refused = False
        self.write.with_user(None)

    @property
    def is_authenticated(self) -> bool:
        return self.user is not None

    # --- Permissions ---------------------------------------------------------

    def can(self, permission_code: str) -> bool:
        return self.user is not None and self.user.can(permission_code)

    def require(self, permission_code: str) -> None:
        """Barrière à placer à l'entrée de toute action sensible.

        Le contrôle vit ici, pas dans l'interface : masquer un bouton n'est pas
        une sécurité, c'est un confort.
        """
        if not self.can(permission_code):
            raise PermissionDenied(perms.denial_message(permission_code))

    @property
    def role(self) -> Role | None:
        return self.user.role if self.user else None


# --- Identité du poste -------------------------------------------------------

def load_or_create_device(config_path: Path) -> DeviceInfo:
    """Lit l'identité du poste, ou en crée une au premier lancement.

    L'identifiant est tiré au hasard et conservé : c'est lui qui apparaît dans
    ``origin_device`` et qui départage les horloges logiques. Il ne doit jamais
    changer sur une machine donnée, sous peine de rendre l'historique de
    synchronisation illisible.
    """
    if config_path.exists():
        data: dict[str, Any] = json.loads(config_path.read_text(encoding="utf-8"))
        return DeviceInfo(
            uuid=data["device_uuid"],
            name=data.get("device_name", "Poste sans nom"),
            device_type=DeviceType(data.get("device_type", "ADMIN")),
            hostname=data.get("hostname", socket.gethostname()),
            activated=bool(data.get("activated", False)),
        )

    hostname = socket.gethostname()
    device = DeviceInfo(
        uuid=str(uuid_module.uuid4()),
        name=f"Poste {hostname}",
        device_type=DeviceType.ADMIN,
        hostname=hostname,
        activated=False,
    )
    save_device(config_path, device)
    return device


def save_device(config_path: Path, device: DeviceInfo) -> None:
    config_path.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, Any] = {}
    if config_path.exists():
        existing = json.loads(config_path.read_text(encoding="utf-8"))
    existing.update(
        device_uuid=device.uuid,
        device_name=device.name,
        device_type=device.device_type.value,
        hostname=device.hostname,
        activated=device.activated,
        app_version=APP_VERSION,
        os_info=f"{platform.system()} {platform.release()}",
    )
    config_path.write_text(
        json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8"
    )

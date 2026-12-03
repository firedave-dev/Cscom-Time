"""Initialisation d'un poste.

Deux chemins possibles :

**Activation en ligne** — le poste se déclare auprès de l'API centrale avec un
code d'activation et récupère les comptes du centre. Le jeton MongoDB reste sur
le serveur API.

**Initialisation locale** (ce module) — crée les trois comptes directement dans
la base du poste, avec des mots de passe provisoires affichés une seule fois.
Elle sert tant que le cluster Atlas n'existe pas, et restera ensuite disponible
comme secours si le centre doit repartir d'un poste isolé.

Dans les deux cas, les trois comptes sont marqués ``is_system`` : personne, pas
même le compte développeur, ne peut les supprimer — seulement les désactiver.
Un centre qui perd ses trois comptes perd l'accès à ses propres données.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import update
from sqlalchemy.engine import Connection

from cscom.constants import APP_VERSION
from cscom.core.clock import utc_iso
from cscom.core.enums import AuditCategory, DeviceType, Role, Severity
from cscom.core.security.passwords import generate_temporary_password, hash_password
from cscom.data import schema
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.data.repositories.user_repo import DeviceRepository, UserRepository
from cscom.data.seed import role_default_username, seed_all
from cscom.services.context import AppContext

_ACCOUNT_DEFINITIONS: tuple[tuple[Role, str], ...] = (
    (Role.POINTAGE, "Chargé de pointage"),
    (Role.ADMIN, "Administration du centre"),
    (Role.DEV, "Compte développeur"),
)


@dataclass(frozen=True, slots=True)
class ProvisionedAccount:
    username: str
    temporary_password: str
    role: Role
    full_name: str


@dataclass(frozen=True, slots=True)
class BootstrapResult:
    performed: bool
    accounts: tuple[ProvisionedAccount, ...]
    seeded: dict[str, int]
    message: str


class BootstrapService:
    def __init__(self, context: AppContext) -> None:
        self.ctx = context
        self.users = UserRepository(context.write)
        self.devices = DeviceRepository(context.write)
        self.audit = AuditRepository(context.write)

    def is_initialised(self, conn: Connection) -> bool:
        """Un poste est initialisé dès qu'il possède au moins un compte."""
        return self.users.count(conn) > 0

    def initialise_locally(
        self, conn: Connection, *, device_name: str, device_type: DeviceType
    ) -> BootstrapResult:
        """Crée les référentiels, le poste et les trois comptes de base."""
        if self.is_initialised(conn):
            return BootstrapResult(
                performed=False,
                accounts=(),
                seeded={},
                message="Ce poste est déjà initialisé.",
            )

        seeded = seed_all(conn, year=date.today().year)
        self._register_device(conn, device_name, device_type)
        accounts = self._create_system_accounts(conn)

        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.SYSTEM,
                action="system.bootstrap",
                message=(
                    f"Initialisation du poste « {device_name} » : "
                    f"{len(accounts)} comptes de base créés."
                ),
                severity=Severity.WARNING,
                details={"seeded": seeded, "mode": "local"},
            ),
            username="système",
            role=Role.DEV.value,
            device_name=device_name,
        )
        return BootstrapResult(
            performed=True,
            accounts=accounts,
            seeded=seeded,
            message="Poste initialisé.",
        )

    def initialise_from_central(
        self,
        conn: Connection,
        *,
        api_url: str,
        activation_code: str,
        device_name: str,
        device_type: DeviceType,
    ) -> BootstrapResult:
        """Installe le poste depuis la base centrale.

        Les comptes ne sont **pas** créés ici : ils sont tirés de la base
        centrale, où ils ont été définis une fois pour toutes. Tous les postes
        partagent donc les mêmes identifiants, et l'agent n'a rien à noter au
        premier lancement.
        """
        from cscom.config.secrets import MONGO_URI, get_store
        from cscom.sync.api_backend import ApiBackend
        from cscom.sync.engine import SyncEngine

        already_initialised = self.is_initialised(conn)
        store = get_store()
        backend = ApiBackend(api_url)
        try:
            if not backend.ping():
                raise ConnectionError(
                    "L'API centrale ne répond pas. Vérifiez la connexion "
                    "internet et l'adresse saisie."
                )

            claimed = backend.claim_activation(
                activation_code,
                {
                    "expectedDeviceId": None,
                    "hostname": self.ctx.device.hostname,
                    "appVersion": APP_VERSION,
                },
            )
            if claimed is None:
                raise ValueError(
                    "Code d'activation invalide ou déjà utilisé. "
                    "Demandez un nouveau code à l'administration."
                )

            canonical_uuid = claimed["_id"]
            canonical_name = claimed["name"]
            canonical_type = DeviceType(claimed["deviceType"])
            previous_uuid = self.ctx.device.uuid
            if already_initialised and canonical_uuid != previous_uuid:
                self._rebind_local_device_id(conn, previous_uuid, canonical_uuid)
            self.ctx.bind_device_uuid(canonical_uuid)
            self.ctx.device.name = canonical_name
            self.ctx.device.device_type = canonical_type
            self.ctx.device.activated = True
            self.users = UserRepository(self.ctx.write)
            self.devices = DeviceRepository(self.ctx.write)
            self.audit = AuditRepository(self.ctx.write)

            if already_initialised:
                if self.devices.exists(conn, canonical_uuid):
                    self.devices.update(
                        conn,
                        canonical_uuid,
                        {
                            "name": canonical_name,
                            "device_type": canonical_type.value,
                            "hostname": self.ctx.device.hostname,
                            "os_info": self._os_info(),
                            "app_version": APP_VERSION,
                            "activated_at": utc_iso(),
                            "activation_code": None,
                            "is_active": True,
                            "last_seen_at": utc_iso(),
                        },
                    )
                else:
                    self._register_device(conn, canonical_name, canonical_type)
                store.set_api_url(api_url)
                store.set_device_token(backend.token)
                store.delete(MONGO_URI)
                return BootstrapResult(
                    performed=True,
                    accounts=(),
                    seeded={},
                    message="Poste relié à l'API centrale.",
                )

            self._register_device(conn, device_name, device_type)

            # Base centrale d'abord : ses services, postes et horaires sont
            # ceux auxquels les employés reçus sont rattachés. Créer les
            # référentiels par défaut avant aurait produit des doublons aux
            # identifiants propres à ce poste (« Maternité » ×2), et les
            # employés reçus seraient restés sans service.
            report = SyncEngine(backend, self.ctx.write).pull_only(conn)
            # Ne complète que ce que la base centrale n'a pas (codes absents).
            seeded = seed_all(conn, year=date.today().year)
        finally:
            backend.close()

        store = get_store()
        store.set_api_url(api_url)
        store.set_device_token(backend.token)
        store.delete(MONGO_URI)

        accounts = ()
        if not self.users.count(conn):
            # La base centrale n'a pas encore de comptes : on retombe sur une
            # création locale plutôt que de livrer un poste sans accès.
            accounts = self._create_system_accounts(conn)

        self.audit.write(
            conn,
            AuditEntry(
                category=AuditCategory.SYSTEM,
                action="system.bootstrap",
                message=(
                    f"Poste « {device_name} » activé sur la base centrale "
                    f"({report.pulled} enregistrement(s) reçu(s))."
                ),
                severity=Severity.WARNING,
                details={"seeded": seeded, "mode": "central", "pulled": report.pulled},
            ),
            username="système",
            role=Role.DEV.value,
            device_name=device_name,
        )

        return BootstrapResult(
            performed=True,
            accounts=accounts,
            seeded=seeded,
            message=(
                "Poste activé. Connectez-vous avec les identifiants du centre."
                if not accounts
                else "Poste activé."
            ),
        )

    def _rebind_local_device_id(
        self, conn: Connection, previous_uuid: str, canonical_uuid: str
    ) -> None:
        """Relie l'identité héritée au poste Mongo sans réécrire l'historique."""
        if self.devices.exists(conn, canonical_uuid):
            raise ValueError("L'identifiant central existe déjà dans cette base locale.")

        conn.execute(
            update(schema.devices)
            .where(schema.devices.c.uuid == previous_uuid)
            .values(uuid=canonical_uuid)
        )
        conn.execute(
            update(schema.sync_outbox)
            .where(
                (schema.sync_outbox.c.entity_table == "devices")
                & (schema.sync_outbox.c.entity_uuid == previous_uuid)
                & (schema.sync_outbox.c.status.in_(("PENDING", "FAILED", "IN_FLIGHT")))
            )
            .values(entity_uuid=canonical_uuid)
        )

    def _register_device(self, conn: Connection, name: str, device_type: DeviceType) -> None:
        self.devices.create(
            conn,
            {
                "uuid": self.ctx.device.uuid,
                "name": name,
                "device_type": device_type.value,
                "hostname": self.ctx.device.hostname,
                "os_info": self._os_info(),
                "app_version": APP_VERSION,
                "activated_at": utc_iso(),
                "activation_code": None,
                "is_active": True,
                "last_seen_at": utc_iso(),
            },
        )

    @staticmethod
    def _os_info() -> str:
        import platform

        return f"{platform.system()} {platform.release()}"

    def _create_system_accounts(self, conn: Connection) -> tuple[ProvisionedAccount, ...]:
        created: list[ProvisionedAccount] = []
        for role, full_name in _ACCOUNT_DEFINITIONS:
            username = role_default_username(role)
            if self.users.username_taken(conn, username):
                continue
            password = generate_temporary_password()
            self.users.create(
                conn,
                {
                    "username": username,
                    "password_hash": hash_password(password),
                    "full_name": full_name,
                    "role": role.value,
                    "is_active": True,
                    # Les mots de passe sont définis à la préparation de la
                    # base centrale et identiques sur tous les postes : il n'y
                    # a plus de mot de passe provisoire à remplacer.
                    "must_change_password": False,
                    "is_system": True,
                    "failed_attempts": 0,
                },
            )
            created.append(
                ProvisionedAccount(
                    username=username,
                    temporary_password=password,
                    role=role,
                    full_name=full_name,
                )
            )
        return tuple(created)

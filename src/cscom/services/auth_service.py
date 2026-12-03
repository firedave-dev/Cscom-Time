"""Authentification, verrouillage de compte, gestion des mots de passe.

Toutes les tentatives — réussies comme échouées — sont journalisées. Un compte
se verrouille après plusieurs échecs, ce qui rend inutile l'essai systématique
de mots de passe sur le poste d'accueil laissé sans surveillance.

Le service ne renvoie jamais d'indication permettant de savoir si un identifiant
existe : « Identifiant ou mot de passe incorrect » dans les deux cas.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta

from sqlalchemy.engine import Connection

from cscom.constants import LOCKOUT_MINUTES, MAX_LOGIN_ATTEMPTS
from cscom.core.clock import parse_iso, utc_iso, utc_now
from cscom.core.enums import AuditCategory, Role, Severity
from cscom.core.security.passwords import (
    check_strength,
    generate_temporary_password,
    hash_password,
    needs_rehash,
    verify_password,
)
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.data.repositories.user_repo import SessionRepository, UserRepository
from cscom.services.context import AppContext, CurrentUser

_GENERIC_FAILURE = "Identifiant ou mot de passe incorrect."


@dataclass(frozen=True, slots=True)
class LoginResult:
    ok: bool
    message: str
    user: CurrentUser | None = None
    must_change_password: bool = False
    locked: bool = False


class AuthService:
    def __init__(self, context: AppContext) -> None:
        self.ctx = context
        self.users = UserRepository(context.write)
        self.sessions = SessionRepository(context.device.uuid)
        self.audit = AuditRepository(context.write)

    # --- Connexion -----------------------------------------------------------

    def sign_in(self, conn: Connection, username: str, password: str) -> LoginResult:
        row = self.users.by_username(conn, username)

        if row is None:
            # Compte inexistant : on journalise pour repérer les tâtonnements,
            # mais l'utilisateur ne l'apprend pas.
            self._log(
                conn,
                AuditCategory.SECURITY,
                "auth.unknown_user",
                f"Tentative de connexion avec un identifiant inconnu : « {username} ».",
                Severity.WARNING,
            )
            return LoginResult(False, _GENERIC_FAILURE)

        if not row.is_active:
            self._log(
                conn,
                AuditCategory.SECURITY,
                "auth.inactive_account",
                f"Tentative de connexion sur le compte désactivé « {row.username} ».",
                Severity.WARNING,
                username=row.username,
            )
            return LoginResult(
                False, "Ce compte est désactivé. Adressez-vous au responsable du centre."
            )

        locked_until = parse_iso(row.locked_until)
        if locked_until and locked_until > utc_now():
            remaining = max(1, int((locked_until - utc_now()).total_seconds() // 60) + 1)
            return LoginResult(
                False,
                f"Compte temporairement bloqué. Réessayez dans {remaining} minute(s).",
                locked=True,
            )

        if not verify_password(password, row.password_hash):
            attempts = self._register_failure(conn, row)
            remaining = MAX_LOGIN_ATTEMPTS - attempts
            if remaining <= 0:
                return LoginResult(
                    False,
                    f"Trop d'essais. Le compte est bloqué pendant {LOCKOUT_MINUTES} minutes.",
                    locked=True,
                )
            return LoginResult(
                False, f"{_GENERIC_FAILURE} Il vous reste {remaining} essai(s)."
            )

        # Les paramètres Argon2 peuvent durcir avec le temps : on remet le
        # mot de passe au goût du jour pendant qu'on le connaît en clair.
        if needs_rehash(row.password_hash):
            self.users.set_password(
                conn, row.uuid, hash_password(password), must_change=bool(row.must_change_password)
            )

        self.users.register_success(conn, row.uuid, self.ctx.device.uuid)
        user = CurrentUser(
            uuid=row.uuid,
            username=row.username,
            full_name=row.full_name,
            role=Role(row.role),
            must_change_password=bool(row.must_change_password),
            employee_uuid=row.employee_uuid,
        )
        session_uuid = self.sessions.open(conn, row.uuid)
        self.ctx.sign_in(user, session_uuid)

        self._log(
            conn,
            AuditCategory.AUTH,
            "auth.login",
            f"Connexion de {row.full_name} ({Role(row.role).label}).",
            Severity.INFO,
            username=row.username,
            role=row.role,
        )
        return LoginResult(
            True,
            f"Bienvenue, {row.full_name}.",
            user=user,
            must_change_password=user.must_change_password,
        )

    def _register_failure(self, conn: Connection, row) -> int:
        attempts = int(row.failed_attempts) + 1
        locked_until = None
        if attempts >= MAX_LOGIN_ATTEMPTS:
            locked_until = utc_iso(utc_now() + timedelta(minutes=LOCKOUT_MINUTES))
        self.users.register_failure(conn, row.uuid, locked_until=locked_until)

        self._log(
            conn,
            AuditCategory.SECURITY,
            "auth.failed",
            (
                f"Compte « {row.username} » bloqué après {attempts} échecs de connexion."
                if locked_until
                else f"Échec de connexion sur le compte « {row.username} » ({attempts})."
            ),
            Severity.CRITICAL if locked_until else Severity.WARNING,
            username=row.username,
            role=row.role,
        )
        return attempts

    # --- Déconnexion ---------------------------------------------------------

    def sign_out(self, conn: Connection, reason: str = "LOGOUT") -> None:
        user = self.ctx.user
        if user is None:
            return
        if self.ctx.session_uuid:
            self.sessions.close(conn, self.ctx.session_uuid, reason)
        self._log(
            conn,
            AuditCategory.AUTH,
            "auth.logout",
            f"Déconnexion de {user.full_name}"
            + (" (inactivité)." if reason == "TIMEOUT" else "."),
            Severity.INFO,
            username=user.username,
            role=user.role.value,
        )
        self.ctx.sign_out()

    # --- Mot de passe --------------------------------------------------------

    def change_own_password(
        self, conn: Connection, current_password: str, new_password: str
    ) -> tuple[bool, str]:
        user = self.ctx.user
        if user is None:
            return False, "Vous devez être connecté."

        row = self.users.require(conn, user.uuid)
        if not verify_password(current_password, row.password_hash):
            self._log(
                conn,
                AuditCategory.SECURITY,
                "auth.password_change_failed",
                f"Échec de changement de mot de passe pour « {row.username} » "
                "(mot de passe actuel incorrect).",
                Severity.WARNING,
                username=row.username,
            )
            return False, "Le mot de passe actuel est incorrect."

        if verify_password(new_password, row.password_hash):
            return False, "Le nouveau mot de passe doit être différent de l'ancien."

        strength = check_strength(new_password)
        if not strength.ok:
            return False, strength.message

        self.users.set_password(conn, user.uuid, hash_password(new_password), must_change=False)

        # La session doit refléter le changement immédiatement. Sans cela, elle
        # continuerait de considérer le mot de passe comme provisoire et
        # redemanderait de le changer.
        self.ctx.user = replace(user, must_change_password=False)

        self._log(
            conn,
            AuditCategory.AUTH,
            "auth.password_changed",
            f"{row.full_name} a changé son mot de passe.",
            Severity.INFO,
            username=row.username,
            role=row.role,
        )
        return True, "Mot de passe modifié."

    def reset_password(
        self, conn: Connection, target_uuid: str, new_password: str
    ) -> tuple[bool, str]:
        """Réinitialisation par un administrateur système (compte développeur)."""
        self.ctx.require("user.reset_password")
        current = self.ctx.user
        if current is not None and current.uuid == target_uuid:
            # Le développeur réinitialise les deux autres comptes. Son propre
            # mot de passe se régénère hors de l'application
            # (tools/reinitialiser_mots_de_passe.py) : sinon une session
            # laissée ouverte suffirait à prendre le contrôle du compte.
            return False, (
                "Vous ne pouvez pas réinitialiser votre propre mot de passe ici."
            )

        strength = check_strength(new_password)
        if not strength.ok:
            return False, strength.message

        target = self.users.require(conn, target_uuid)
        if not target.is_active:
            return False, f"Le compte « {target.username} » est désactivé."
        # Le nouveau mot de passe est définitif, comme celui qu'il remplace :
        # il n'y a plus de changement en self-service pour le rendre provisoire.
        self.users.set_password(conn, target_uuid, hash_password(new_password), must_change=False)
        self._log(
            conn,
            AuditCategory.SECURITY,
            "user.password_reset",
            f"Mot de passe du compte « {target.username} » réinitialisé.",
            Severity.WARNING,
            entity_type="users",
            entity_uuid=target_uuid,
            entity_label=target.full_name,
        )
        # Les autres postes se connectent via l'API centrale : le nouveau
        # condensat doit y partir tout de suite, pas au prochain cycle.
        from cscom.sync import pulse

        pulse.request_push()
        return True, f"Mot de passe du compte « {target.username} » réinitialisé."

    def reset_password_generated(self, conn: Connection, target_uuid: str) -> str:
        """Tire un nouveau mot de passe et l'applique. Renvoie ce mot de passe.

        C'est le seul recours quand un mot de passe a fuité : puisqu'il n'y a
        plus de changement en self-service, sans cette porte le compte serait
        définitivement compromis.

        Le mot de passe n'est renvoyé qu'ici, une seule fois. Il n'est stocké
        que haché : personne, pas même le développeur, ne peut le relire.
        """
        password = generate_temporary_password()
        ok, message = self.reset_password(conn, target_uuid, password)
        if not ok:
            raise ValueError(message)
        return password

    # --- Journalisation ------------------------------------------------------

    def _log(
        self,
        conn: Connection,
        category: AuditCategory,
        action: str,
        message: str,
        severity: Severity,
        *,
        username: str | None = None,
        role: str | None = None,
        entity_type: str | None = None,
        entity_uuid: str | None = None,
        entity_label: str | None = None,
    ) -> None:
        current = self.ctx.user
        self.audit.write(
            conn,
            AuditEntry(
                category=category,
                action=action,
                message=message,
                severity=severity,
                entity_type=entity_type,
                entity_uuid=entity_uuid,
                entity_label=entity_label,
            ),
            username=username or (current.username if current else None),
            role=role or (current.role.value if current else None),
            device_name=self.ctx.device.name,
        )

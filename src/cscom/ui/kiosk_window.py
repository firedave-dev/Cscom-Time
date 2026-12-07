"""Fenêtre du poste de pointage.

Plein écran, sans barre de titre ni menu : une borne, pas un ordinateur.
La sortie demande le mot de passe d'un compte d'administration — sans quoi
n'importe qui pourrait fermer le pointage d'un clic et repartir.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QCloseEvent, QKeyEvent
from PyQt6.QtWidgets import QInputDialog, QLineEdit, QMainWindow, QMessageBox

from cscom.core.enums import AuditCategory, Role, Severity, SyncStatus
from cscom.core.security.passwords import verify_password
from cscom.data.database import transaction
from cscom.data.repositories.audit_repo import AuditEntry, AuditRepository
from cscom.data.repositories.user_repo import UserRepository
from cscom.services.auth_service import AuthService
from cscom.services.context import AppContext
from cscom.ui.views.kiosk.punch_view import PunchView


class KioskWindow(QMainWindow):
    def __init__(self, context: AppContext) -> None:
        super().__init__()
        self.ctx = context
        self.signed_out = False
        self._sync_blocked = False

        self.setWindowTitle("CSCOM Socoura — Pointage")
        self.view = PunchView(context)
        self.setCentralWidget(self.view)

        self.showFullScreen()
        self.view.start()
        self._start_sync()

    def _start_sync(self) -> None:
        """Le kiosque produit les pointages : il doit les envoyer lui-même."""
        from functools import partial

        from cscom.sync.central_session import reauthenticate
        from cscom.sync.manager import SyncManager

        self.sync = SyncManager(
            self.ctx.write,
            self,
            user_token=self.ctx.api_user_token,
            relogin=partial(reauthenticate, self.ctx),
        )
        self.sync.stateChanged.connect(self._on_sync_state)
        self.sync.start()

    def _on_sync_state(self, snapshot) -> None:
        if snapshot.status is SyncStatus.BLOCKED and not self._sync_blocked:
            self._sync_blocked = True
            self.view.stop()
            self.view.setEnabled(False)
            QMessageBox.critical(
                self,
                "Poste non approuvé",
                "L'API centrale a révoqué ou ne reconnaît pas ce poste. "
                "Les pointages locaux sont suspendus. Contactez l'administration "
                "puis redémarrez l'application avec le code de réactivation.",
            )
        elif self._sync_blocked and snapshot.status is SyncStatus.SYNCING:
            self._sync_blocked = False
            self.view.setEnabled(True)
            self.view.start()
            QMessageBox.information(
                self,
                "Poste réactivé",
                "L'API centrale a de nouveau approuvé ce poste.",
            )

    # --- Sortie protégée -----------------------------------------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Échap ne ferme pas : c'est la touche qu'on presse par réflexe."""
        if event.key() == Qt.Key.Key_Escape:
            event.ignore()
            return
        # Ctrl+Alt+Q : combinaison volontairement inhabituelle, connue de
        # l'administration seule, et de toute façon protégée par mot de passe.
        modifiers = event.modifiers()
        if (
            event.key() == Qt.Key.Key_Q
            and bool(modifiers & Qt.KeyboardModifier.ControlModifier)
            and bool(modifiers & Qt.KeyboardModifier.AltModifier)
        ):
            self._request_exit()
            return
        super().keyPressEvent(event)

    def _request_exit(self) -> None:
        password, confirmed = QInputDialog.getText(
            self,
            "Quitter le pointage",
            "Mot de passe d'un compte d'administration :",
            QLineEdit.EchoMode.Password,
        )
        if not confirmed:
            return

        if not self._is_admin_password(password):
            with transaction() as conn:
                AuditRepository(self.ctx.write).write(
                    conn,
                    AuditEntry(
                        category=AuditCategory.SECURITY,
                        action="kiosk.exit_denied",
                        message="Tentative de sortie du poste de pointage refusée.",
                        severity=Severity.WARNING,
                    ),
                )
            QMessageBox.warning(self, "Refusé", "Mot de passe incorrect.")
            return

        self.signed_out = False
        self.close()

    def _is_admin_password(self, password: str) -> bool:
        """Vérifie le mot de passe d'un compte ADMIN ou DEV, quel qu'il soit."""
        if not password:
            return False
        with transaction() as conn:
            users = UserRepository(self.ctx.write).list_accounts(conn)
        return any(
            user.role in (Role.ADMIN.value, Role.DEV.value)
            and user.is_active
            and verify_password(password, user.password_hash)
            for user in users
        )

    # --- Fermeture -----------------------------------------------------------

    def closeEvent(self, event: QCloseEvent) -> None:
        self.view.stop()
        if hasattr(self, "sync"):
            self.sync.stop()
        if self.ctx.is_authenticated:
            with transaction() as conn:
                AuthService(self.ctx).sign_out(conn, reason="SHUTDOWN")
        event.accept()

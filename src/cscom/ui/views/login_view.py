"""Écran de connexion et changement de mot de passe."""

from __future__ import annotations

from dataclasses import replace

import requests
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from cscom.config.secrets import get_store
from cscom.constants import APP_VERSION, ORG_HEADER_LINES
from cscom.core.enums import Role
from cscom.data.database import transaction
from cscom.services.auth_service import AuthService
from cscom.services.context import AppContext, CurrentUser
from cscom.sync import central_session
from cscom.sync.api_backend import ApiBackend, ApiError
from cscom.ui.widgets.common import Card, emblem_pixmap, ghost_button, primary_button


class LoginDialog(QDialog):
    """Fenêtre de connexion.

    Elle porte l'identité visuelle du centre : c'est le premier écran que voit
    l'utilisateur, et pour beaucoup ce sera la preuve qu'il s'agit bien de
    « l'application du centre » et non d'un logiciel générique.
    """

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.auth = AuthService(context)
        self.user: CurrentUser | None = None

        self.setWindowTitle("Connexion — CSCOM Socoura")
        self.setMinimumSize(680, 460)
        self.setObjectName("Root")

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_brand_panel(), 5)
        root.addWidget(self._build_form_panel(), 4)

    # --- Panneau gauche ------------------------------------------------------

    def _build_brand_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("Sidebar")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(48, 48, 48, 40)
        layout.setSpacing(18)
        layout.addStretch(1)

        emblem = QLabel()
        emblem.setPixmap(emblem_pixmap(120))
        emblem.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(emblem)

        title = QLabel("Gestion du personnel")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet(
            "color: #FFFFFF; font-size: 25px; font-weight: 700; background: transparent;"
        )
        layout.addWidget(title)

        subtitle = QLabel("Centre de Santé Communautaire de Socoura")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet(
            "color: rgba(255,255,255,0.75); font-size: 15px; background: transparent;"
        )
        layout.addWidget(subtitle)

        layout.addSpacing(24)
        for line in ORG_HEADER_LINES:
            mention = QLabel(line)
            mention.setAlignment(Qt.AlignmentFlag.AlignCenter)
            mention.setWordWrap(True)
            mention.setStyleSheet(
                "color: rgba(255,255,255,0.5); font-size: 11px; background: transparent;"
            )
            layout.addWidget(mention)

        layout.addStretch(1)
        return panel

    # --- Panneau droit -------------------------------------------------------

    def _build_form_panel(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("Root")
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(40, 40, 40, 28)
        outer.addStretch(1)

        card = Card(padding=28)
        card.add_title("Connexion", "Identifiez-vous pour accéder à l'application.")

        body = card.body()

        body.addWidget(self._field_label("Identifiant"))
        self.username = QLineEdit()
        self.username.setPlaceholderText("administration")
        body.addWidget(self.username)

        # Les trois comptes de base portent des identifiants fixes. Les rappeler
        # ici évite l'erreur la plus courante : saisir le mot de passe provisoire
        # dans le champ de l'identifiant.
        hint = QLabel("Comptes du centre : pointage · administration · dev")
        hint.setObjectName("Muted")
        body.addWidget(hint)

        body.addWidget(self._field_label("Mot de passe"))
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("••••••••")
        body.addWidget(self.password)

        self.show_password = QCheckBox("Afficher le mot de passe")
        self.show_password.toggled.connect(
            lambda shown: self.password.setEchoMode(
                QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password
            )
        )
        body.addWidget(self.show_password)

        self.error = QLabel()
        self.error.setObjectName("FieldError")
        self.error.setWordWrap(True)
        self.error.setVisible(False)
        body.addWidget(self.error)

        body.addSpacing(4)
        self.submit = primary_button("Se connecter", self._attempt_login)
        self.submit.setMinimumHeight(42)
        self.submit.setDefault(True)
        body.addWidget(self.submit)

        quit_button = ghost_button("Quitter l'application", self.reject)
        body.addWidget(quit_button, alignment=Qt.AlignmentFlag.AlignCenter)

        outer.addWidget(card)
        outer.addStretch(1)

        footer = QLabel(f"Version {APP_VERSION} — poste « {self.ctx.device.name} »")
        footer.setObjectName("Muted")
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(footer)

        self.username.returnPressed.connect(self.password.setFocus)
        self.password.returnPressed.connect(self._attempt_login)
        return panel

    @staticmethod
    def _field_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("FieldLabel")
        return label

    # --- Actions -------------------------------------------------------------

    def _attempt_login(self) -> None:
        username = self.username.text().strip()
        password = self.password.text()

        if not username or not password:
            self._show_error("Saisissez votre identifiant et votre mot de passe.")
            return

        self.submit.setEnabled(False)
        self.submit.setText("Vérification…")
        QApplication.processEvents()

        try:
            with transaction() as conn:
                result = self.auth.sign_in(conn, username, password)
            if not result.ok and not result.locked and self._accept_central_password(
                username, password
            ):
                with transaction() as conn:
                    result = self.auth.sign_in(conn, username, password)
            if result.ok and result.user:
                # Gardés en mémoire pour rouvrir la session centrale plus tard
                # (réseau revenu, session expirée), jamais écrits sur disque.
                self.ctx.central_credentials = (username, password)
                self.user = self._authenticate_centrally(username, password, result.user)
        finally:
            self.submit.setEnabled(True)
            self.submit.setText("Se connecter")

        if not result.ok:
            self._show_error(result.message)
            self.password.clear()
            self.password.setFocus()
            return

        self.accept()

    def _accept_central_password(self, username: str, password: str) -> bool:
        """Mot de passe refusé ici mais accepté par le central : le central fait foi.

        Cas d'un poste installé avant que les comptes centraux soient
        redéfinis : on se connecte avec le mot de passe du central, que le
        poste adopte (avec l'identifiant central du compte).
        """
        store = get_store()
        api_url, device_token = store.api_url(), store.device_token()
        if not api_url or not device_token:
            return False
        backend = ApiBackend(api_url, device_token)
        try:
            identity = backend.authenticate_user(username, password)
        except (ApiError, OSError, requests.RequestException, ValueError):
            return False
        finally:
            backend.close()
        central_uuid = str(identity.get("user_uuid") or "")
        with transaction() as conn:
            row = self.auth.users.by_username(conn, username)
            if row is None or not row.is_active or not central_uuid:
                return False
            if row.uuid != central_uuid and not central_session.adopt_central_identity(
                conn, self.ctx, row.uuid, central_uuid
            ):
                return False
            central_session.adopt_central_password(conn, central_uuid, password)
        return True

    def _authenticate_centrally(
        self, username: str, password: str, user: CurrentUser
    ) -> CurrentUser:
        store = get_store()
        api_url = store.api_url()
        device_token = store.device_token()
        if not api_url or not device_token:
            return user
        cached_token = store.api_user_token(api_url, user.uuid)
        self.ctx.api_user_token = cached_token

        backend: ApiBackend | None = None
        try:
            backend = ApiBackend(api_url, device_token, user_token=cached_token)
            identity = backend.authenticate_user(username, password)
        except ApiError as error:
            if error.status_code in (401, 403):
                store.set_api_user_token(api_url, user.uuid, None)
                self.ctx.api_user_token = None
                # Mot de passe du poste différent de celui du central : rien ne
                # pourra partir. Le fil de synchronisation le dira clairement.
                self.ctx.central_credentials = None
                self.ctx.central_refused = True
            return user
        except (OSError, requests.RequestException, ValueError):
            return user
        finally:
            if backend is not None:
                backend.close()

        central_uuid = str(identity.get("user_uuid") or "")
        if central_uuid != user.uuid:
            with transaction() as conn:
                adopted = central_session.adopt_central_identity(
                    conn, self.ctx, user.uuid, central_uuid
                )
            if not adopted:
                store.set_api_user_token(api_url, user.uuid, None)
                self.ctx.api_user_token = None
                return user
            central_session.switch_current_user(self.ctx, central_uuid)
            user = replace(user, uuid=central_uuid)

        try:
            central_role = Role(identity["role"])
        except (KeyError, ValueError):
            store.set_api_user_token(api_url, user.uuid, None)
            self.ctx.api_user_token = None
            return user

        updated_user = replace(
            user,
            role=central_role,
            full_name=str(identity.get("full_name") or user.full_name),
            must_change_password=bool(
                identity.get("must_change_password", user.must_change_password)
            ),
        )
        store.set_api_user_token(
            api_url, user.uuid, backend.user_token if backend else None
        )
        self.ctx.api_user_token = backend.user_token if backend else None
        if self.ctx.session_uuid:
            self.ctx.sign_in(updated_user, self.ctx.session_uuid)
        return updated_user

    def _show_error(self, message: str) -> None:
        self.error.setText(message)
        self.error.setVisible(True)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        # Échap ne doit pas fermer la fenêtre par inadvertance : la seule sortie
        # est le bouton « Quitter ».
        if event.key() == Qt.Key.Key_Escape:
            event.ignore()
            return
        super().keyPressEvent(event)

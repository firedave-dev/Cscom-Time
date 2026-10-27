"""Écran de connexion et changement de mot de passe."""

from __future__ import annotations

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

from cscom.constants import APP_VERSION, ORG_HEADER_LINES
from cscom.data.database import transaction
from cscom.services.auth_service import AuthService
from cscom.services.context import AppContext, CurrentUser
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
        self.setMinimumSize(880, 560)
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
        finally:
            self.submit.setEnabled(True)
            self.submit.setText("Se connecter")

        if not result.ok:
            self._show_error(result.message)
            self.password.clear()
            self.password.setFocus()
            return

        self.user = result.user
        self.accept()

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

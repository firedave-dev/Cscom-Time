"""Écran de première installation d'un poste.

On demande à quoi sert ce poste, puis on le rattache à la base centrale avec
son code d'activation. Les comptes en sont tirés : les identifiants sont les
mêmes sur tous les postes, et il n'y a rien à noter au premier lancement.

Dans l'application livrée, ce rattachement est **obligatoire** — c'est lui qui
apporte les comptes et qui prouve que le poste a le droit d'exister. Une
installation purement locale ne subsiste qu'en développement, lancée depuis les
sources ; elle engendre alors des mots de passe provisoires affichés une seule
fois, avec la possibilité de les enregistrer dans un fichier.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QGuiApplication, QKeyEvent
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from cscom.config import paths
from cscom.core.clock import local_now
from cscom.core.enums import DeviceType
from cscom.data.database import transaction
from cscom.services.bootstrap_service import BootstrapResult, BootstrapService
from cscom.services.context import AppContext, save_device
from cscom.ui.widgets.common import (
    Card,
    emblem_pixmap,
    ghost_button,
    notify,
    primary_button,
    separator,
)

_DEVICE_CHOICES: tuple[tuple[str, DeviceType, str], ...] = (
    (
        "Poste d'administration",
        DeviceType.ADMIN,
        "Gestion des employés, congés, gardes, rapports.",
    ),
    (
        "Poste de pointage (kiosque)",
        DeviceType.KIOSK,
        "Écran de pointage en plein écran, à l'entrée du centre.",
    ),
    (
        "Poste mixte",
        DeviceType.MIXED,
        "Les deux usages sur le même ordinateur.",
    ),
)


class BootstrapDialog(QDialog):
    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.service = BootstrapService(context)
        self.result_data: BootstrapResult | None = None

        self.setWindowTitle("Installation — CSCOM Socoura")
        self.setMinimumSize(480, 360)
        self.setObjectName("Root")

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(34, 30, 34, 26)
        self._layout.setSpacing(16)
        self._build_setup_step()

    # --- Étape 1 : identité du poste ----------------------------------------

    def _build_setup_step(self) -> None:
        header = QHBoxLayout()
        emblem = QLabel()
        emblem.setPixmap(emblem_pixmap(56))
        header.addWidget(emblem)

        titles = QVBoxLayout()
        title = QLabel("Installation de l'application")
        title.setObjectName("PageTitle")
        subtitle = QLabel("Centre de Santé Communautaire de Socoura")
        subtitle.setObjectName("Muted")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        header.addLayout(titles)
        header.addStretch()
        self._layout.addLayout(header)
        self._layout.addWidget(separator())

        card = Card()
        card.add_title(
            "À quoi sert cet ordinateur ?",
            "Ce choix détermine l'écran qui s'ouvre au démarrage. Il reste "
            "modifiable ensuite par le compte développeur.",
        )
        body = card.body()

        body.addWidget(self._label("Nom du poste"))
        self.device_name = QLineEdit(self.ctx.device.name)
        self.device_name.setPlaceholderText("Poste accueil, Bureau RH, Direction…")
        body.addWidget(self.device_name)

        body.addWidget(self._label("Usage du poste"))
        self.device_type = QComboBox()
        for label, _type, hint in _DEVICE_CHOICES:
            self.device_type.addItem(f"{label} — {hint}")
        body.addWidget(self.device_type)

        body.addWidget(separator())

        central = QLabel("Rattachement à la base centrale")
        central.setObjectName("CardTitle")
        body.addWidget(central)

        # Dans l'application livrée, le rattachement est obligatoire : c'est lui
        # qui apporte les comptes et qui prouve que ce poste a le droit
        # d'exister. L'installation purement locale ne subsiste qu'en
        # développement, lancée depuis les sources.
        note = QLabel(
            "Le poste doit être rattaché à la base centrale du centre. Il y "
            "récupère les comptes et les données : les identifiants sont donc "
            "les mêmes sur tous les postes.\n\n"
            "Une connexion internet est nécessaire pour cette seule étape. "
            "Ensuite, le poste fonctionne hors ligne indéfiniment."
            if paths.is_frozen()
            else "Renseignez ces deux champs pour rattacher le poste à la base "
            "centrale.\n\nLaissez vide pour une installation locale — "
            "possible uniquement en développement, depuis les sources."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        body.addWidget(note)

        body.addWidget(self._label("Adresse de l'API centrale"))
        self.api_url = QLineEdit()
        self.api_url.setPlaceholderText("https://api.centre.example")
        body.addWidget(self.api_url)

        body.addWidget(self._label("Code d'activation du poste"))
        self.activation_code = QLineEdit()
        self.activation_code.setPlaceholderText("XXXX-XXXX-XXXX")
        body.addWidget(self.activation_code)

        self.error = QLabel()
        self.error.setObjectName("FieldError")
        self.error.setWordWrap(True)
        self.error.setVisible(False)
        body.addWidget(self.error)

        self._add_scrollable(card)

        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        self.install_button = primary_button("Installer", self._run_install)
        self.install_button.setMinimumHeight(40)
        buttons.addWidget(self.install_button)
        self._layout.addLayout(buttons)

    def _run_install(self) -> None:
        name = self.device_name.text().strip() or self.ctx.device.name
        device_type = _DEVICE_CHOICES[self.device_type.currentIndex()][1]
        api_url = self.api_url.text().strip()
        code = self.activation_code.text().strip()

        self.error.setVisible(False)

        if paths.is_frozen() and not (api_url and code):
            self.error.setText(
                "L'adresse de l'API centrale et le code d'activation sont "
                "obligatoires. Demandez-les au développeur du centre."
            )
            self.error.setVisible(True)
            return

        if bool(api_url) != bool(code):
            self.error.setText(
                "L'adresse et le code d'activation vont ensemble : "
                "renseignez les deux, ou aucun des deux."
            )
            self.error.setVisible(True)
            return

        self.install_button.setEnabled(False)
        self.install_button.setText("Installation en cours…")
        QApplication.processEvents()

        try:
            with transaction() as conn:
                if api_url:
                    result = self.service.initialise_from_central(
                        conn,
                        api_url=api_url,
                        activation_code=code,
                        device_name=name,
                        device_type=device_type,
                    )
                else:
                    result = self.service.initialise_locally(
                        conn, device_name=name, device_type=device_type
                    )
        except Exception as exc:  # réseau, code refusé, base injoignable
            self.install_button.setEnabled(True)
            self.install_button.setText("Installer")
            self.error.setText(str(exc))
            self.error.setVisible(True)
            return

        if not api_url:
            self.ctx.device.name = name
            self.ctx.device.device_type = device_type
            self.ctx.device.activated = True
        save_device(paths.config_path(), self.ctx.device)

        self.result_data = result
        self._show_credentials(result)

    # --- Étape 2 : mots de passe provisoires --------------------------------

    def _show_credentials(self, result: BootstrapResult) -> None:
        self._clear_layout()
        self.setMinimumWidth(480)

        if not result.accounts:
            title = QLabel("Poste relié à l'API centrale")
            title.setObjectName("PageTitle")
            self._layout.addWidget(title)

            message = QLabel(result.message)
            message.setWordWrap(True)
            self._layout.addWidget(message)

            buttons = QHBoxLayout()
            buttons.addStretch()
            buttons.addWidget(primary_button("Continuer", self.accept))
            self._layout.addLayout(buttons)
            return

        title = QLabel("Installation terminée")
        title.setObjectName("PageTitle")
        self._layout.addWidget(title)

        warning = QLabel(
            "Notez ces mots de passe maintenant : ils ne seront plus jamais affichés. "
            "Chaque titulaire devra choisir son propre mot de passe à sa première connexion."
        )
        warning.setObjectName("FieldError")
        warning.setWordWrap(True)
        self._layout.addWidget(warning)

        # Identifiant et mot de passe sont présentés en deux champs distincts,
        # chacun sous son propre libellé. La première version n'affichait que le
        # mot de passe dans un champ copiable, l'identifiant en petit texte à
        # côté : on copiait le mot de passe en croyant prendre l'identifiant.
        card = Card()
        body = card.body()
        for index, account in enumerate(result.accounts):
            if index:
                body.addWidget(separator())

            role = QLabel(account.role.label)
            role.setObjectName("CardTitle")
            body.addWidget(role)

            credential_fields = QVBoxLayout()
            credential_fields.setSpacing(6)
            credential_fields.addWidget(self._field_caption("IDENTIFIANT"))
            credential_fields.addWidget(self._credential_field(account.username))
            credential_fields.addWidget(self._field_caption("MOT DE PASSE PROVISOIRE"))
            credential_fields.addWidget(
                self._credential_field(account.temporary_password)
            )
            credential_fields.addWidget(
                ghost_button(
                    "Copier les deux",
                    lambda _=False, a=account: self._copy_account(a),
                ),
                alignment=Qt.AlignmentFlag.AlignLeft,
            )
            body.addLayout(credential_fields)

        self._add_scrollable(card)

        copy_buttons = QHBoxLayout()
        copy_buttons.addWidget(ghost_button("Tout copier", self._copy_credentials))
        copy_buttons.addWidget(
            ghost_button("Enregistrer dans un fichier…", self._save_credentials)
        )
        copy_buttons.addStretch()
        self._layout.addLayout(copy_buttons)

        continue_row = QHBoxLayout()
        continue_row.addStretch()
        continue_row.addWidget(primary_button("J'ai noté, continuer", self.accept))
        self._layout.addLayout(continue_row)

    @staticmethod
    def _field_caption(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("KpiLabel")
        return label

    @staticmethod
    def _credential_field(value: str) -> QLineEdit:
        field = QLineEdit(value)
        field.setReadOnly(True)
        field.setCursorPosition(0)
        field.setStyleSheet(
            "font-family: Consolas, monospace; font-size: 15px; font-weight: 700;"
            " letter-spacing: 1px;"
        )
        return field

    def _copy_account(self, account) -> None:
        QGuiApplication.clipboard().setText(
            f"{account.role.label}\n"
            f"identifiant : {account.username}\n"
            f"mot de passe : {account.temporary_password}"
        )
        notify(self, f"Accès « {account.username} » copiés.", "success")

    def _credentials_text(self) -> str:
        if self.result_data is None:
            return ""
        lines = [
            "CSCOM de Socoura — comptes créés à l'installation",
            f"Poste : {self.ctx.device.name}",
            f"Date  : {local_now():%d/%m/%Y à %H:%M}",
            "",
        ]
        lines.extend(
            f"{account.role.label:<22} identifiant : {account.username:<16} "
            f"mot de passe provisoire : {account.temporary_password}"
            for account in self.result_data.accounts
        )
        lines.append("")
        lines.append(
            "Ces mots de passe sont provisoires : ils doivent être changés à la "
            "première connexion. Détruisez ce document ensuite."
        )
        return "\n".join(lines)

    def _copy_credentials(self) -> None:
        QGuiApplication.clipboard().setText(self._credentials_text())
        notify(self, "Identifiants copiés dans le presse-papiers.", "success")

    def _save_credentials(self) -> None:
        target, _ = QFileDialog.getSaveFileName(
            self,
            "Enregistrer les identifiants",
            str(paths.exports_dir() / "identifiants-cscom-socoura.txt"),
            "Fichier texte (*.txt)",
        )
        if not target:
            return
        try:
            with open(target, "w", encoding="utf-8") as handle:
                handle.write(self._credentials_text())
        except OSError as exc:
            notify(self, f"Enregistrement impossible : {exc.strerror}", "error")
            return
        notify(self, "Identifiants enregistrés.", "success")

    def _clear_layout(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
            elif item.layout() is not None:
                _delete_layout(item.layout())

    def _add_scrollable(self, widget: QWidget) -> None:
        scroll = QScrollArea()
        scroll.setWidget(widget)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setMinimumHeight(140)
        self._layout.addWidget(scroll, 1)

    @staticmethod
    def _label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("FieldLabel")
        return label

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            event.ignore()
            return
        super().keyPressEvent(event)


def _delete_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.deleteLater()
        elif item.layout() is not None:
            _delete_layout(item.layout())

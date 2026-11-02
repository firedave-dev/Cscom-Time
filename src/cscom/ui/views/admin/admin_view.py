"""Administration système — réservée au compte développeur.

Regroupe ce qui peut casser l'installation si on s'y trompe : comptes,
synchronisation, webhooks Discord, seuils de reconnaissance faciale. C'est
précisément pour cela que l'écran n'apparaît pas dans la navigation des autres
rôles.

Les secrets (jeton de poste, adresses Discord) ne sont jamais réaffichés une
fois enregistrés : on indique seulement qu'ils sont configurés. Un écran qui
réaffiche un mot de passe en clair est un écran qu'on photographie.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy import select
from sqlalchemy.engine import Row

from cscom.config.secrets import get_store
from cscom.core.clock import parse_iso, to_local
from cscom.core.enums import Role
from cscom.data import schema
from cscom.data.database import connection, transaction
from cscom.data.repositories.user_repo import DeviceRepository, UserRepository
from cscom.services.auth_service import AuthService
from cscom.services.context import AppContext
from cscom.services.device_settings import (
    AUDIO_ENABLED,
    AUDIO_VOLUME,
    audio_settings,
    set_value,
)
from cscom.sync.engine import count_conflicts, pending_conflicts, resolve_conflict
from cscom.ui.widgets.common import (
    Card,
    EmptyState,
    KpiCard,
    StatusPill,
    ghost_button,
    notify,
    primary_button,
    separator,
)


class AdminView(QWidget):
    """Page « Administration »."""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.auth = AuthService(context)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(16)

        header = QVBoxLayout()
        header.setSpacing(2)
        title = QLabel("Administration")
        title.setObjectName("PageTitle")
        subtitle = QLabel(
            "Comptes, synchronisation et paramètres critiques. Réservé au "
            "compte développeur."
        )
        subtitle.setObjectName("PageSubtitle")
        header.addWidget(title)
        header.addWidget(subtitle)
        layout.addLayout(header)

        layout.addLayout(self._build_kpis())

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_accounts_tab(), "Comptes")
        self.tabs.addTab(self._build_sync_tab(), "Synchronisation")
        self.tabs.addTab(self._build_discord_tab(), "Discord")
        self.tabs.addTab(self._build_settings_tab(), "Paramètres")
        layout.addWidget(self.tabs, 1)

        self.refresh()

    # --- En-tête -------------------------------------------------------------

    def _build_kpis(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(14)
        self.kpi_accounts = KpiCard("Comptes actifs", "—")
        self.kpi_devices = KpiCard("Postes déclarés", "—")
        self.kpi_queue = KpiCard("En attente d'envoi", "—")
        self.kpi_conflicts = KpiCard("Conflits à arbitrer", "—")
        for card in (
            self.kpi_accounts,
            self.kpi_devices,
            self.kpi_queue,
            self.kpi_conflicts,
        ):
            row.addWidget(card)
        return row

    # --- Onglet comptes ------------------------------------------------------

    def _build_accounts_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(12)

        self.accounts_table = _table(
            ("Identifiant", "Nom", "Rôle", "État", "Dernière connexion")
        )
        card = Card(padding=0)
        card.body().setContentsMargins(0, 0, 0, 0)
        card.body().addWidget(self.accounts_table)
        layout.addWidget(card, 1)

        buttons = QHBoxLayout()
        buttons.addWidget(
            ghost_button("Réinitialiser le mot de passe…", self._reset_password)
        )
        buttons.addWidget(ghost_button("Activer / désactiver", self._toggle_account))
        buttons.addStretch()
        layout.addLayout(buttons)

        note = QLabel(
            "Les trois comptes de base ne peuvent pas être supprimés. "
            "Réinitialiser un mot de passe force son changement à la connexion "
            "suivante, et l'opération est journalisée."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        return page

    # --- Onglet synchronisation ---------------------------------------------

    def _build_sync_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(14)

        card = Card()
        card.add_title(
            "API centrale",
            "Tant qu'aucune adresse n'est enregistrée, l'application fonctionne "
            "normalement en local et conserve tout ce qui reste à envoyer.",
        )
        body = card.body()

        self.api_state = QLabel()
        self.api_state.setWordWrap(True)
        body.addWidget(self.api_state)

        body.addWidget(_label("Adresse HTTPS de l'API"))
        self.api_url = QLineEdit()
        self.api_url.setPlaceholderText("https://api.centre.example")
        body.addWidget(self.api_url)

        row = QHBoxLayout()
        row.addWidget(ghost_button("Tester la connexion", self._test_api))
        row.addStretch()
        row.addWidget(primary_button("Enregistrer l'adresse", self._save_api))
        body.addLayout(row)
        layout.addWidget(card)

        conflicts = Card()
        conflicts.add_title(
            "Conflits à arbitrer",
            "Divergences entre postes qu'aucune règle automatique ne peut trancher.",
        )
        self.conflicts_table = _table(
            ("Détecté le", "Table", "Concerne", "Champs divergents")
        )
        conflicts.body().addWidget(self.conflicts_table)

        self.conflicts_empty = EmptyState(
            "Aucun conflit", "Tous les postes sont d'accord."
        )
        conflicts.body().addWidget(self.conflicts_empty)

        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(
            ghost_button("Garder la version locale", lambda: self._resolve("LOCAL"))
        )
        buttons.addWidget(
            primary_button("Garder la version distante", lambda: self._resolve("REMOTE"))
        )
        conflicts.body().addLayout(buttons)
        layout.addWidget(conflicts, 1)
        return page

    # --- Onglet Discord ------------------------------------------------------

    def _build_discord_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(14)

        card = Card()
        card.add_title(
            "Salons Discord",
            "Quatre salons possibles. Laisser vide pour ne rien envoyer sur un "
            "canal donné ; une seule adresse suffit si tout doit arriver au même "
            "endroit.",
        )
        body = card.body()

        self.webhook_fields: dict[str, QLineEdit] = {}
        for key, label in (
            ("punch", "Pointages (agrégés toutes les 30 minutes)"),
            ("change", "Modifications et corrections"),
            ("security", "Sécurité et erreurs"),
            ("auth", "Connexions"),
        ):
            body.addWidget(_label(label))
            field = QLineEdit()
            field.setEchoMode(QLineEdit.EchoMode.Password)
            field.setPlaceholderText("https://discord.com/api/webhooks/…")
            body.addWidget(field)
            self.webhook_fields[key] = field

        self.discord_state = QLabel()
        self.discord_state.setObjectName("Muted")
        self.discord_state.setWordWrap(True)
        body.addWidget(self.discord_state)

        row = QHBoxLayout()
        row.addWidget(ghost_button("Envoyer un message de test", self._test_discord))
        row.addStretch()
        row.addWidget(primary_button("Enregistrer les adresses", self._save_webhooks))
        body.addLayout(row)

        layout.addWidget(card)
        layout.addStretch()
        return page

    # --- Onglet paramètres ---------------------------------------------------

    def _build_settings_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(14)

        camera = Card()
        camera.add_title(
            "Caméra du poste",
            "Réglage propre à cet ordinateur : il n'est jamais transmis aux "
            "autres postes.",
        )
        camera_row = QHBoxLayout()
        self.camera_label = QLabel()
        self.camera_label.setWordWrap(True)
        camera_row.addWidget(self.camera_label, 1)
        camera_row.addWidget(
            primary_button("Choisir la caméra…", self._choose_camera)
        )
        camera.body().addLayout(camera_row)
        layout.addWidget(camera)

        audio = Card()
        audio.add_title(
            "Sons et annonces vocales",
            "Annonces hors ligne de Windows. Le volume règle la voix ; les sons "
            "système restent discrets.",
        )
        audio_row = QHBoxLayout()
        self.audio_enabled = QCheckBox("Activer les retours audio")
        audio_row.addWidget(self.audio_enabled, 1)
        audio_row.addWidget(_label("Volume vocal"))
        self.audio_volume = QSlider(Qt.Orientation.Horizontal)
        self.audio_volume.setRange(0, 100)
        self.audio_volume.setMinimumWidth(100)
        audio_row.addWidget(self.audio_volume, 1)
        self.audio_volume_label = QLabel("80 %")
        self.audio_volume_label.setMinimumWidth(42)
        self.audio_volume.valueChanged.connect(
            lambda value: self.audio_volume_label.setText(f"{value} %")
        )
        audio_row.addWidget(self.audio_volume_label)
        audio_row.addWidget(primary_button("Enregistrer", self._save_audio_settings))
        audio.body().addLayout(audio_row)
        layout.addWidget(audio)

        card = Card()
        card.add_title(
            "Reconnaissance faciale",
            "Le seuil décide à partir de quelle ressemblance un visage est "
            "accepté. Plus il est haut, plus l'application est stricte — et plus "
            "elle refuse de vraies personnes.",
        )
        body = card.body()

        row = QHBoxLayout()
        row.addWidget(_label("Seuil de similarité"))
        self.face_threshold = QDoubleSpinBox()
        self.face_threshold.setRange(0.30, 0.95)
        self.face_threshold.setSingleStep(0.05)
        self.face_threshold.setDecimals(2)
        self.face_threshold.setMinimumWidth(110)
        row.addWidget(self.face_threshold)
        row.addStretch()
        row.addWidget(primary_button("Enregistrer", self._save_threshold))
        body.addLayout(row)

        hint = QLabel(
            "Mesures faites sur le portable du centre : deux vues d'une même "
            "personne donnent 0,84 à 0,96 ; un visage quelconque reste sous 0,10. "
            "La valeur 0,60 laisse donc une marge confortable des deux côtés."
        )
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        body.addWidget(hint)
        layout.addWidget(card)

        devices = Card()
        devices.add_title("Postes déclarés")
        self.devices_table = _table(("Nom", "Usage", "Machine", "Vu la dernière fois"))
        devices.body().addWidget(self.devices_table)
        layout.addWidget(devices, 1)
        return page

    # --- Données -------------------------------------------------------------

    def refresh(self) -> None:
        store = get_store()

        with connection() as conn:
            self._accounts = UserRepository(self.ctx.write).list_accounts(conn)
            self._devices = DeviceRepository(self.ctx.write).list_all(conn)
            self._conflicts = pending_conflicts(conn)
            conflicts = count_conflicts(conn)
            queued = conn.execute(
                select(schema.sync_outbox).where(
                    schema.sync_outbox.c.status.in_(("PENDING", "FAILED"))
                )
            ).all()
            threshold = conn.execute(
                select(schema.app_settings.c.value).where(
                    schema.app_settings.c.key == "face.threshold"
                )
            ).scalar()
            audio_enabled, audio_volume = audio_settings(conn)

        self.kpi_accounts.set_value(
            str(sum(1 for row in self._accounts if row.is_active))
        )
        self.kpi_devices.set_value(str(len(self._devices)))
        self.kpi_queue.set_value(str(len(queued)))
        self.kpi_conflicts.set_value(
            str(conflicts), "à arbitrer" if conflicts else "aucun"
        )

        self._fill_accounts()
        self._fill_devices()
        self._fill_conflicts()

        configured = store.api_url()
        self.api_state.setText(
            "✅ L'adresse de l'API est enregistrée. La synchronisation passera "
            "par le service central dès qu'une connexion sera disponible."
            if configured
            else "⚠️ Aucune adresse enregistrée. L'application fonctionne en local "
            "et conserve tout ce qui reste à envoyer."
        )

        hooks = store.discord_webhooks()
        self.discord_state.setText(
            f"{len(hooks)} salon(s) configuré(s) : {', '.join(sorted(hooks))}."
            if hooks
            else "Aucun salon configuré. Les messages sont mis en file d'attente."
        )

        try:
            self.face_threshold.setValue(float(threshold) if threshold else 0.60)
        except (TypeError, ValueError):
            self.face_threshold.setValue(0.60)
        self.audio_enabled.setChecked(audio_enabled)
        self.audio_volume.setValue(audio_volume)

        from cscom.services.device_settings import camera_index, camera_label

        with connection() as conn:
            chosen = camera_index(conn)
            label = camera_label(conn)
        self.camera_label.setText(
            "Détection automatique : l'application retient la caméra la mieux "
            "définie qui renvoie une image."
            if chosen is None
            else f"Caméra retenue : {label or f'caméra {chosen}'}."
        )

    def _fill_accounts(self) -> None:
        table = self.accounts_table
        table.setRowCount(0)
        for row in self._accounts:
            index = table.rowCount()
            table.insertRow(index)
            table.setItem(index, 0, _cell(row.username))
            table.setItem(index, 1, _cell(row.full_name))
            table.setItem(index, 2, _cell(Role(row.role).label))
            table.setCellWidget(
                index,
                3,
                _centered(
                    StatusPill(
                        "Actif" if row.is_active else "Désactivé",
                        "success" if row.is_active else "neutral",
                    )
                ),
            )
            table.setItem(index, 4, _cell(_when(row.last_login_at)))
            table.item(index, 0).setData(Qt.ItemDataRole.UserRole, row.uuid)

    def _fill_devices(self) -> None:
        table = self.devices_table
        table.setRowCount(0)
        for row in self._devices:
            index = table.rowCount()
            table.insertRow(index)
            table.setItem(index, 0, _cell(row.name))
            table.setItem(index, 1, _cell(_device_label(row.device_type)))
            table.setItem(index, 2, _cell(row.hostname or "—"))
            table.setItem(index, 3, _cell(_when(row.last_seen_at)))

    def _fill_conflicts(self) -> None:
        table = self.conflicts_table
        table.setRowCount(0)
        for row in self._conflicts:
            index = table.rowCount()
            table.insertRow(index)
            table.setItem(index, 0, _cell(_when(row.detected_at)))
            table.setItem(index, 1, _cell(row.entity_table))
            table.setItem(index, 2, _cell(row.entity_label or row.entity_uuid[:8]))
            table.setItem(index, 3, _cell(_fields(row.conflict_fields)))
            table.item(index, 0).setData(Qt.ItemDataRole.UserRole, row.uuid)

        has_rows = bool(self._conflicts)
        self.conflicts_table.setVisible(has_rows)
        self.conflicts_empty.setVisible(not has_rows)

    # --- Actions comptes -----------------------------------------------------

    def _selected_account(self) -> Row | None:
        index = self.accounts_table.currentRow()
        if index < 0 or index >= len(self._accounts):
            return None
        return self._accounts[index]

    def _reset_password(self) -> None:
        account = self._selected_account()
        if account is None:
            notify(self, "Sélectionnez d'abord un compte.", "warning")
            return

        answer = QMessageBox.question(
            self,
            "Réinitialiser le mot de passe",
            f"Générer un nouveau mot de passe provisoire pour « {account.username} » ?\n\n"
            "L'ancien cessera immédiatement de fonctionner.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            with transaction() as conn:
                password = self.auth.reset_password_generated(conn, account.uuid)
        except (ValueError, PermissionError) as error:
            notify(self, str(error), "error")
            return

        _ShowPasswordDialog(account.username, password, parent=self).exec()
        self.refresh()

    def _toggle_account(self) -> None:
        account = self._selected_account()
        if account is None:
            notify(self, "Sélectionnez d'abord un compte.", "warning")
            return

        if account.is_system and account.is_active:
            notify(
                self,
                "Les trois comptes de base ne peuvent pas être désactivés : "
                "le poste deviendrait inutilisable.",
                "error",
            )
            return

        with transaction() as conn:
            UserRepository(self.ctx.write).update(
                conn, account.uuid, {"is_active": not account.is_active}
            )
        notify(
            self,
            "Compte désactivé." if account.is_active else "Compte réactivé.",
            "warning" if account.is_active else "success",
        )
        self.refresh()

    # --- Actions synchronisation ---------------------------------------------

    def _save_api(self) -> None:
        api_url = self.api_url.text().strip().rstrip("/")
        if not api_url:
            notify(self, "Saisissez une adresse.", "warning")
            return
        from cscom.sync.api_backend import ApiBackend

        try:
            validator = ApiBackend(api_url)
            validator.close()
        except ValueError as error:
            notify(self, str(error), "error")
            return

        get_store().set_api_url(api_url)
        self.api_url.clear()
        notify(self, "Adresse de l'API enregistrée.", "success")
        self.refresh()

    def _test_api(self) -> None:
        api_url = self.api_url.text().strip() or get_store().api_url()
        if not api_url:
            notify(self, "Aucune adresse à tester.", "warning")
            return

        from cscom.sync.api_backend import ApiBackend

        try:
            backend = ApiBackend(api_url, get_store().device_token())
            reachable = backend.ping()
            backend.close()
        except Exception as error:  # pragma: no cover - dépend du réseau
            notify(self, f"Connexion impossible : {error}", "error")
            return

        notify(
            self,
            "API centrale joignable." if reachable else "L'API ne répond pas.",
            "success" if reachable else "error",
        )

    def _resolve(self, choice: str) -> None:
        index = self.conflicts_table.currentRow()
        if index < 0 or index >= len(self._conflicts):
            notify(self, "Sélectionnez d'abord un conflit.", "warning")
            return

        conflict = self._conflicts[index]
        note, ok = _ask_text(
            self,
            "Arbitrer le conflit",
            "Expliquez le choix retenu. Cette note part au journal.",
        )
        if not ok:
            return

        try:
            with transaction() as conn:
                resolve_conflict(conn, self.ctx.write, conflict.uuid, choice, note)
        except Exception as error:
            notify(self, f"Résolution impossible : {error}", "error")
            return

        notify(self, "Conflit arbitré.", "success")
        self.refresh()

    # --- Actions Discord -----------------------------------------------------

    def _save_webhooks(self) -> None:
        store = get_store()
        saved = 0
        for key, field in self.webhook_fields.items():
            url = field.text().strip()
            if not url:
                continue
            if not url.startswith("https://discord.com/api/webhooks/"):
                notify(self, f"Adresse invalide pour le salon « {key} ».", "error")
                return
            store.set_discord_webhook(key, url)
            field.clear()
            saved += 1

        if not saved:
            notify(self, "Aucune adresse saisie.", "warning")
            return
        notify(self, f"{saved} adresse(s) enregistrée(s) et chiffrée(s).", "success")
        self.refresh()

    def _test_discord(self) -> None:
        from cscom.core.clock import local_now
        from cscom.logging_.discord_notifier import Embed, post

        hooks = get_store().discord_webhooks()
        if not hooks:
            notify(self, "Configurez d'abord au moins un salon.", "warning")
            return

        embed = Embed(
            title="✅ Test de configuration",
            description=(
                "Si vous lisez ce message, la liaison entre l'application du "
                "CSCOM de Socoura et ce salon fonctionne."
            ),
            colour=0x22C55E,
            fields=[("Poste", self.ctx.device.name, True)],
            footer="CSCOM de Socoura · message de test",
            timestamp=local_now().isoformat(),
        )

        failures = []
        for key, url in hooks.items():
            ok, error = post(url, embed.payload())
            if not ok:
                failures.append(f"{key} ({error})")

        if failures:
            notify(self, "Échec pour : " + ", ".join(failures), "error")
        else:
            notify(self, f"Message envoyé sur {len(hooks)} salon(s).", "success")

    # --- Actions paramètres --------------------------------------------------

    def _choose_camera(self) -> None:
        from cscom.ui.dialogs.camera_dialog import CameraDialog

        dialog = CameraDialog(self.ctx, parent=self)
        dialog.exec()
        if dialog.saved:
            self.refresh()

    def _save_threshold(self) -> None:
        from cscom.services.device_settings import FACE_THRESHOLD, set_value

        value = f"{self.face_threshold.value():.2f}"
        with transaction() as conn:
            set_value(conn, FACE_THRESHOLD, value, user_uuid=self.ctx.write.user_uuid)
        notify(self, f"Seuil enregistré à {value}.", "success")

    def _save_audio_settings(self) -> None:
        with transaction() as conn:
            set_value(
                conn,
                AUDIO_ENABLED,
                str(self.audio_enabled.isChecked()).lower(),
                user_uuid=self.ctx.write.user_uuid,
            )
            set_value(
                conn,
                AUDIO_VOLUME,
                self.audio_volume.value(),
                user_uuid=self.ctx.write.user_uuid,
            )
        notify(self, "Réglages audio enregistrés sur ce poste.", "success")


class _ShowPasswordDialog(QDialog):
    """Affiche une seule fois un mot de passe provisoire."""

    def __init__(self, username: str, password: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Nouveau mot de passe provisoire")
        self.setMinimumWidth(460)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(12)

        title = QLabel("Mot de passe provisoire")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        warning = QLabel(
            "Notez-le maintenant : il ne sera plus jamais affiché. "
            "Son titulaire devra le changer à la première connexion."
        )
        warning.setObjectName("FieldError")
        warning.setWordWrap(True)
        layout.addWidget(warning)

        row = QHBoxLayout()
        row.setSpacing(16)

        left = QVBoxLayout()
        left.setSpacing(3)
        left.addWidget(_caption("IDENTIFIANT"))
        left.addWidget(_readonly(username))
        row.addLayout(left, 1)

        right = QVBoxLayout()
        right.setSpacing(3)
        right.addWidget(_caption("MOT DE PASSE"))
        right.addWidget(_readonly(password))
        row.addLayout(right, 1)
        layout.addLayout(row)

        layout.addWidget(separator())
        buttons = QHBoxLayout()
        buttons.addWidget(
            ghost_button(
                "Copier les deux",
                lambda: _copy(f"identifiant : {username}\nmot de passe : {password}", self),
            )
        )
        buttons.addStretch()
        buttons.addWidget(primary_button("J'ai noté", self.accept))
        layout.addLayout(buttons)


# --- Utilitaires --------------------------------------------------------------

def _table(headers: tuple[str, ...]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.verticalHeader().setDefaultSectionSize(40)
    header = table.horizontalHeader()
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    for index in range(len(headers)):
        if index != 1:
            header.setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)
    return table


def _cell(text: str) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    return item


def _centered(widget: QWidget) -> QWidget:
    holder = QWidget()
    layout = QHBoxLayout(holder)
    layout.setContentsMargins(6, 0, 6, 0)
    layout.addWidget(widget, alignment=Qt.AlignmentFlag.AlignCenter)
    return holder


def _label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("FieldLabel")
    return label


def _caption(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("KpiLabel")
    return label


def _readonly(value: str) -> QLineEdit:
    field = QLineEdit(value)
    field.setReadOnly(True)
    field.setCursorPosition(0)
    field.setStyleSheet(
        "font-family: Consolas, monospace; font-size: 15px; font-weight: 700;"
        " letter-spacing: 1px;"
    )
    return field


def _copy(text: str, parent: QWidget) -> None:
    from PyQt6.QtGui import QGuiApplication

    QGuiApplication.clipboard().setText(text)
    notify(parent, "Copié.", "success")


def _ask_text(parent: QWidget, title: str, hint: str) -> tuple[str, bool]:
    from PyQt6.QtWidgets import QInputDialog

    text, ok = QInputDialog.getMultiLineText(parent, title, hint)
    if not ok or len(text.strip()) < 5:
        return "", False
    return text.strip(), True


def _when(iso: str | None) -> str:
    moment = parse_iso(iso)
    if moment is None:
        return "jamais"
    return to_local(moment).strftime("%d/%m/%Y à %H:%M")


def _device_label(kind: str) -> str:
    return {
        "KIOSK": "Poste de pointage",
        "ADMIN": "Administration",
        "MIXED": "Mixte",
    }.get(kind, kind)


def _fields(raw: str | None) -> str:
    if not raw:
        return "—"
    try:
        import json

        return ", ".join(json.loads(raw)) or "—"
    except (ValueError, TypeError):
        return raw

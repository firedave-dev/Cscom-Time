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

from typing import Any

from PyQt6.QtCore import QObject, Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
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
from cscom.constants import MIN_PASSWORD_LENGTH
from cscom.core.clock import parse_iso, to_local
from cscom.core.enums import Role
from cscom.core.security.passwords import check_strength
from cscom.data import schema
from cscom.data.database import connection, transaction
from cscom.data.repositories.user_repo import DeviceRepository, UserRepository
from cscom.services.audio_feedback import AudioFeedback
from cscom.services.auth_service import AuthService
from cscom.services.context import AppContext
from cscom.services.device_settings import (
    AUDIO_DISCREET,
    AUDIO_ENABLED,
    AUDIO_VOICE,
    AUDIO_VOLUME,
    audio_preferences,
    set_value,
)
from cscom.sync.api_backend import ApiBackend
from cscom.sync.engine import count_conflicts, pending_conflicts, resolve_conflict
from cscom.ui.formatting import format_display_datetime
from cscom.ui.widgets.common import (
    Card,
    EmptyState,
    KpiCard,
    ResponsiveCardGrid,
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
        self._device_worker: _DeviceManagementWorker | None = None
        self._voice_worker: _AudioVoiceWorker | None = None
        self._central_devices: list[dict] = []
        self._selected_audio_voice: str | None = None
        self._audio_voices: list[tuple[str, str]] | None = None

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

        layout.addWidget(self._build_kpis())

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_accounts_tab(), "Comptes")
        self.tabs.addTab(self._build_sync_tab(), "Synchronisation")
        if self.ctx.can("settings.critical"):
            self._central_devices_tab_index = self.tabs.addTab(
                self._build_central_devices_tab(), "Postes centraux"
            )
            self.tabs.currentChanged.connect(self._central_devices_tab_opened)
        self.tabs.addTab(self._build_discord_tab(), "Discord")
        self.tabs.addTab(self._build_settings_tab(), "Paramètres")
        layout.addWidget(self.tabs, 1)

        self.refresh()

    # --- En-tête -------------------------------------------------------------

    def _build_kpis(self) -> ResponsiveCardGrid:
        self.kpi_accounts = KpiCard("Comptes actifs", "—")
        self.kpi_devices = KpiCard("Postes déclarés", "—")
        self.kpi_queue = KpiCard("En attente d'envoi", "—")
        self.kpi_conflicts = KpiCard("Conflits à arbitrer", "—")
        return ResponsiveCardGrid((
            self.kpi_accounts,
            self.kpi_devices,
            self.kpi_queue,
            self.kpi_conflicts,
        ))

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
        if self.ctx.can("user.reset_password"):
            buttons.addWidget(
                ghost_button("Réinitialiser le mot de passe…", self._reset_password)
            )
        buttons.addWidget(ghost_button("Activer / désactiver", self._toggle_account))
        buttons.addStretch()
        layout.addLayout(buttons)

        note = QLabel(
            "Les trois comptes de base ne peuvent pas être supprimés. Le compte "
            "développeur peut réinitialiser le mot de passe des comptes "
            "« pointage » et « administration » : il saisit lui-même le nouveau "
            "mot de passe, qui est envoyé à l'API centrale et inscrit au journal "
            "d'audit."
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

    def _build_central_devices_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 14, 0, 0)
        layout.setSpacing(12)

        self.central_device_stats_cards = (
            KpiCard("Approuvés", "—"),
            KpiCard("En attente", "—"),
            KpiCard("Révoqués", "—"),
            KpiCard("Sessions actives", "—"),
        )
        self.central_device_stats = ResponsiveCardGrid(
            self.central_device_stats_cards
        )
        layout.addWidget(self.central_device_stats)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.central_device_search = QLineEdit()
        self.central_device_search.setPlaceholderText("Rechercher un poste…")
        self.central_device_search.textChanged.connect(self._filter_central_devices)
        toolbar.addWidget(self.central_device_search, 1)
        self.central_device_filter = QComboBox()
        self.central_device_filter.addItem("Tous les états", "")
        self.central_device_filter.addItem("Approuvé", "APPROVED")
        self.central_device_filter.addItem("En attente", "PENDING")
        self.central_device_filter.addItem("Révoqué", "REVOKED")
        self.central_device_filter.currentIndexChanged.connect(
            self._filter_central_devices
        )
        toolbar.addWidget(self.central_device_filter)
        toolbar.addWidget(
            ghost_button("Actualiser", lambda: self._run_device_action("list"))
        )
        layout.addLayout(toolbar)

        self.central_devices_table = _table(
            (
                "Nom",
                "Usage",
                "État",
                "Machine",
                "Version",
                "Dernière activité",
                "Sessions",
            )
        )
        self.central_devices_table.setSortingEnabled(True)
        self.central_devices_table.itemSelectionChanged.connect(
            self._update_device_actions
        )
        card = Card(padding=0)
        card.body().setContentsMargins(0, 0, 0, 0)
        card.body().addWidget(self.central_devices_table)
        layout.addWidget(card, 1)

        self.central_devices_state = QLabel(
            "La gestion centrale nécessite une connexion à l’API."
        )
        self.central_devices_state.setObjectName("Muted")
        self.central_devices_state.setWordWrap(True)
        layout.addWidget(self.central_devices_state)

        actions = QHBoxLayout()
        actions.addWidget(
            primary_button("Provisionner un poste…", self._provision_device)
        )
        self.device_details_button = ghost_button(
            "Détails et historique", self._show_device_details
        )
        self.device_revoke_button = ghost_button(
            "Révoquer", self._confirm_revoke_device
        )
        self.device_reactivate_button = ghost_button(
            "Réémettre un code", self._confirm_reactivate_device
        )
        actions.addWidget(self.device_details_button)
        actions.addWidget(self.device_revoke_button)
        actions.addWidget(self.device_reactivate_button)
        actions.addStretch()
        layout.addLayout(actions)
        self._update_device_actions()
        return page

    def _central_devices_tab_opened(self, index: int) -> None:
        if (
            index == self._central_devices_tab_index
            and not self._central_devices
            and self._device_worker is None
        ):
            self._run_device_action("list")

    def _run_device_action(self, action: str, **arguments: str) -> None:
        if self._device_worker is not None:
            notify(self, "Une opération sur les postes est déjà en cours.", "warning")
            return
        store = get_store()
        api_url = store.api_url()
        device_token = store.device_token()
        if not api_url or not device_token or not self.ctx.api_user_token:
            self.central_devices_state.setText(
                "Connectez ce poste à l’API et ouvrez une session développeur "
                "pour gérer les postes centraux."
            )
            notify(self, "Session développeur centrale indisponible.", "warning")
            return

        self.central_devices_state.setText("Opération en cours…")
        worker = _DeviceManagementWorker(
            api_url,
            device_token,
            self.ctx.api_user_token,
            action,
            arguments,
            QApplication.instance() or self,
        )
        self._device_worker = worker
        worker.succeeded.connect(self._device_action_succeeded)
        worker.failed.connect(self._device_action_failed)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _device_action_succeeded(self, action: str, result: Any) -> None:
        self._device_worker = None
        if action == "list":
            self._central_devices = result
            self._update_device_stats()
            self._filter_central_devices()
            self.central_devices_state.setText(
                f"{len(self._central_devices)} poste(s) chargé(s) depuis l’API."
                if self._central_devices
                else "Aucun poste central enregistré."
            )
        elif action == "details":
            self._show_device_details_dialog(result)
        elif action == "provision":
            self._show_activation_code(result, "Poste provisionné")
            self._run_device_action("list")
        elif action == "revoke":
            sessions = result.get("sessions_revoked", "0")
            notify(
                self,
                f"Poste révoqué ; {sessions} session(s) invalidée(s).",
                "success",
            )
            self._run_device_action("list")
        elif action == "reactivate":
            self._show_activation_code(result, "Nouveau code d’activation")
            self._run_device_action("list")

    def _device_action_failed(self, message: str) -> None:
        self._device_worker = None
        self.central_devices_state.setText(
            "Échec de l’opération centrale. Vérifiez la connexion puis réessayez."
        )
        notify(self, f"Opération sur les postes impossible : {message}", "error")

    def _update_device_stats(self) -> None:
        counts = {
            status: sum(device.get("status") == status for device in self._central_devices)
            for status in ("APPROVED", "PENDING", "REVOKED")
        }
        sessions = sum(
            int(device.get("active_sessions") or 0)
            for device in self._central_devices
        )
        for card, value in zip(
            self.central_device_stats_cards,
            (counts["APPROVED"], counts["PENDING"], counts["REVOKED"], sessions),
            strict=True,
        ):
            card.set_value(str(value))

    def _filter_central_devices(self, *_args: object) -> None:
        if not hasattr(self, "central_devices_table"):
            return
        search = self.central_device_search.text().strip().casefold()
        status_filter = self.central_device_filter.currentData()
        visible = [
            device
            for device in self._central_devices
            if (not status_filter or device.get("status") == status_filter)
            and search
            in " ".join(
                str(device.get(key) or "")
                for key in ("name", "device_type", "hostname", "app_version")
            ).casefold()
        ]
        table = self.central_devices_table
        table.setSortingEnabled(False)
        table.setRowCount(0)
        for device in visible:
            row = table.rowCount()
            table.insertRow(row)
            values = (
                device.get("name", ""),
                device.get("device_type", ""),
                device.get("status", "UNKNOWN"),
                device.get("hostname") or "—",
                device.get("app_version") or "—",
                _when(device.get("last_seen_at")),
                str(device.get("active_sessions", 0)),
            )
            for column, value in enumerate(values):
                item = _cell(str(value))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, device["device_id"])
                table.setItem(row, column, item)
        table.setSortingEnabled(True)
        self._update_device_actions()

    def _selected_central_device(self) -> dict | None:
        row = self.central_devices_table.currentRow()
        item = self.central_devices_table.item(row, 0) if row >= 0 else None
        device_id = item.data(Qt.ItemDataRole.UserRole) if item else None
        return next(
            (device for device in self._central_devices if device["device_id"] == device_id),
            None,
        )

    def _update_device_actions(self) -> None:
        if not hasattr(self, "device_details_button"):
            return
        device = self._selected_central_device()
        self.device_details_button.setEnabled(device is not None)
        self.device_revoke_button.setEnabled(
            device is not None and device.get("status") != "REVOKED"
        )
        self.device_reactivate_button.setEnabled(
            device is not None and device.get("status") in {"PENDING", "REVOKED"}
        )

    def _show_device_details(self) -> None:
        device = self._selected_central_device()
        if device is not None:
            self._run_device_action("details", device_id=device["device_id"])

    def _show_device_details_dialog(self, result: dict[str, Any]) -> None:
        device = result.get("device", {})
        history = device.get("history", [])
        lines = [
            f"Nom : {device.get('name') or '—'}",
            f"Identifiant : {device.get('device_id') or '—'}",
            f"Usage : {device.get('device_type') or '—'}",
            f"État : {device.get('status') or '—'}",
            f"Machine : {device.get('hostname') or '—'}",
            f"Version : {device.get('app_version') or '—'}",
            f"Dernière activité : {_when(device.get('last_seen_at'))}",
            f"Sessions actives : {device.get('active_sessions', 0)}",
            "",
            "Historique :",
        ]
        lines.extend(
            f"• {event.get('action', 'Événement')} — "
            f"{_when(event.get('occurred_at'))} — "
            f"{event.get('actor_username') or 'activation du poste'}"
            for event in history
        )
        QMessageBox.information(self, "Détails du poste", "\n".join(lines))

    def _provision_device(self) -> None:
        dialog = _ProvisionDeviceDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._run_device_action(
                "provision", name=dialog.device_name, device_type=dialog.device_type
            )

    def _confirm_revoke_device(self) -> None:
        device = self._selected_central_device()
        if device is None:
            return
        if device["device_id"] == self.ctx.device.uuid:
            notify(
                self,
                "Ce poste ne peut pas se révoquer lui-même. Utilisez un autre poste développeur.",
                "warning",
            )
            return
        answer = QMessageBox.question(
            self,
            "Révoquer ce poste",
            f"Révoquer « {device['name']} » ? Ses sessions centrales seront invalidées.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._run_device_action("revoke", device_id=device["device_id"])

    def _confirm_reactivate_device(self) -> None:
        device = self._selected_central_device()
        if device is None:
            return
        answer = QMessageBox.question(
            self,
            "Réémettre un code",
            f"Réémettre un code pour « {device['name']} » ? L’ancien jeton sera invalidé.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._run_device_action("reactivate", device_id=device["device_id"])

    def _show_activation_code(self, result: dict[str, Any], title: str) -> None:
        code = str(result.get("code", ""))
        if not code:
            notify(self, "Le serveur n’a retourné aucun code.", "error")
            return
        dialog = _ActivationCodeDialog(title, code, self)
        dialog.exec()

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
        camera_row.setSpacing(10)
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
        audio_controls = QVBoxLayout()
        audio_controls.setSpacing(8)
        audio_row = QHBoxLayout()
        audio_row.setSpacing(8)
        self.audio_enabled = QCheckBox("Activer les retours audio")
        audio_row.addWidget(self.audio_enabled)
        audio_row.addStretch()
        audio_controls.addLayout(audio_row)
        self.audio_discreet = QCheckBox(
            "Mode discret (ne pas annoncer le nom ni le retard)"
        )
        audio_controls.addWidget(self.audio_discreet)
        voice_row = QHBoxLayout()
        voice_row.addWidget(_label("Voix Windows"))
        self.audio_voice = QComboBox()
        self.audio_voice.setMinimumWidth(140)
        voice_row.addWidget(self.audio_voice, 1)
        audio_controls.addLayout(voice_row)
        volume_row = QHBoxLayout()
        volume_row.setSpacing(8)
        volume_row.addWidget(_label("Volume vocal"))
        self.audio_volume = QSlider(Qt.Orientation.Horizontal)
        self.audio_volume.setRange(0, 100)
        self.audio_volume.setMinimumWidth(80)
        volume_row.addWidget(self.audio_volume, 1)
        self.audio_volume_label = QLabel("80 %")
        self.audio_volume_label.setMinimumWidth(42)
        self.audio_volume.valueChanged.connect(
            lambda value: self.audio_volume_label.setText(f"{value} %")
        )
        volume_row.addWidget(self.audio_volume_label)
        volume_row.addWidget(primary_button("Enregistrer", self._save_audio_settings))
        audio_controls.addLayout(volume_row)
        audio.body().addLayout(audio_controls)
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
        row.setSpacing(10)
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
            audio_enabled, audio_volume, audio_discreet, audio_voice = audio_preferences(
                conn
            )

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
        self.audio_discreet.setChecked(audio_discreet)
        self.audio_volume.setValue(audio_volume)
        self._refresh_audio_voices(audio_voice)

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
        if self.ctx.user is not None and account.uuid == self.ctx.user.uuid:
            notify(
                self,
                "Votre propre mot de passe se réinitialise hors de l'application "
                "(outil de maintenance).",
                "warning",
            )
            return
        if not account.is_active:
            notify(self, "Ce compte est désactivé : réactivez-le d'abord.", "warning")
            return

        warning = None
        if get_store().api_url() and not self.ctx.api_user_token:
            warning = (
                "Aucune session centrale n'est ouverte sur ce poste : le nouveau "
                "mot de passe partira vers l'API dès qu'elle sera rétablie. "
                "D'ici là, il ne vaut que sur ce poste."
            )
        dialog = _SetPasswordDialog(account.username, warning=warning, parent=self)
        if not dialog.exec():
            return

        try:
            with transaction() as conn:
                ok, message = self.auth.reset_password(conn, account.uuid, dialog.password())
        except PermissionError as error:
            notify(self, str(error), "error")
            return

        notify(self, message, "success" if ok else "error")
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
            set_value(
                conn,
                AUDIO_DISCREET,
                str(self.audio_discreet.isChecked()).lower(),
                user_uuid=self.ctx.write.user_uuid,
            )
            set_value(
                conn,
                AUDIO_VOICE,
                self.audio_voice.currentData() or "",
                user_uuid=self.ctx.write.user_uuid,
            )
        notify(self, "Réglages audio enregistrés sur ce poste.", "success")

    def _refresh_audio_voices(self, selected_voice: str | None) -> None:
        self._selected_audio_voice = selected_voice
        if self._audio_voices is not None:
            self._populate_audio_voices()
            return
        self.audio_voice.clear()
        self.audio_voice.addItem("Voix système par défaut", "")
        self.audio_voice.setEnabled(False)
        if selected_voice:
            self.audio_voice.addItem("Voix enregistrée (chargement…)", selected_voice)
            self.audio_voice.setCurrentIndex(1)
        if self._voice_worker is None:
            worker = _AudioVoiceWorker(QApplication.instance() or self)
            self._voice_worker = worker
            worker.voices_ready.connect(self._available_audio_voices_loaded)
            worker.finished.connect(worker.deleteLater)
            worker.start()

    def _available_audio_voices_loaded(self, voices: list[tuple[str, str]]) -> None:
        self._audio_voices = voices
        self._voice_worker = None
        self._populate_audio_voices()

    def _populate_audio_voices(self) -> None:
        selected_voice = self._selected_audio_voice
        self.audio_voice.clear()
        self.audio_voice.addItem("Voix système par défaut", "")
        for voice_id, description in self._audio_voices or []:
            self.audio_voice.addItem(description, voice_id)
        if selected_voice and self.audio_voice.findData(selected_voice) < 0:
            self.audio_voice.addItem("Voix enregistrée indisponible", selected_voice)
        index = self.audio_voice.findData(selected_voice or "")
        self.audio_voice.setCurrentIndex(max(0, index))
        self.audio_voice.setEnabled(True)


class _SetPasswordDialog(QDialog):
    """Saisie du nouveau mot de passe d'un compte, choisi par le développeur.

    Il n'est jamais affiché ensuite : seul son condensat est conservé.
    """

    def __init__(
        self, username: str, *, warning: str | None = None, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Réinitialiser le mot de passe")
        self.setMinimumWidth(440)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(10)

        # Espaces insécables : le nom ne se sépare jamais de ses guillemets.
        title = QLabel(f"Nouveau mot de passe : « {username} »")
        title.setObjectName("PageTitle")
        title.setWordWrap(True)
        layout.addWidget(title)

        intro = QLabel(
            "L'ancien mot de passe cessera immédiatement de fonctionner, sur ce "
            "poste comme sur les autres après synchronisation. Au moins "
            f"{MIN_PASSWORD_LENGTH} caractères, dont au moins une lettre et un chiffre."
        )
        intro.setObjectName("Muted")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        if warning:
            notice = QLabel(warning)
            notice.setObjectName("FieldError")
            notice.setWordWrap(True)
            layout.addWidget(notice)

        layout.addWidget(_caption("NOUVEAU MOT DE PASSE"))
        self.first = QLineEdit()
        self.first.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addWidget(self.first)

        layout.addWidget(_caption("CONFIRMATION"))
        self.second = QLineEdit()
        self.second.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addWidget(self.second)

        show = QCheckBox("Afficher les mots de passe")
        show.toggled.connect(self._toggle_echo)
        layout.addWidget(show)

        self.error = QLabel()
        self.error.setObjectName("FieldError")
        self.error.setWordWrap(True)
        self.error.setVisible(False)
        layout.addWidget(self.error)

        layout.addWidget(separator())
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        buttons.addWidget(primary_button("Enregistrer le mot de passe", self._validate))
        layout.addLayout(buttons)

        self.first.returnPressed.connect(self.second.setFocus)
        self.second.returnPressed.connect(self._validate)
        self.first.setFocus()

    def _toggle_echo(self, shown: bool) -> None:
        mode = QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password
        self.first.setEchoMode(mode)
        self.second.setEchoMode(mode)

    def _validate(self) -> None:
        password = self.first.text()
        strength = check_strength(password)
        if not strength.ok:
            self._fail(strength.message)
        elif self.second.text() != password:
            self._fail("Les deux saisies ne sont pas identiques.")
        else:
            self.accept()

    def _fail(self, message: str) -> None:
        self.error.setText(message)
        self.error.setVisible(True)

    def password(self) -> str:
        return self.first.text()


class _ProvisionDeviceDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Provisionner un poste")
        self.setMinimumWidth(420)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(12)
        title = QLabel("Nouveau poste central")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        layout.addWidget(_label("Nom du poste"))
        self.name_field = QLineEdit()
        self.name_field.setMaxLength(100)
        self.name_field.setPlaceholderText("Ex. Accueil — poste 2")
        layout.addWidget(self.name_field)
        layout.addWidget(_label("Usage"))
        self.type_field = QComboBox()
        self.type_field.addItem("Administration", "ADMIN")
        self.type_field.addItem("Pointage (kiosque)", "KIOSK")
        layout.addWidget(self.type_field)
        note = QLabel(
            "Le code d’activation sera affiché une seule fois après la création."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        self.create_button = primary_button("Créer le poste", self._accept_if_valid)
        buttons.addWidget(self.create_button)
        layout.addLayout(buttons)

    @property
    def device_name(self) -> str:
        return self.name_field.text().strip()

    @property
    def device_type(self) -> str:
        return str(self.type_field.currentData())

    def _accept_if_valid(self) -> None:
        if not self.device_name:
            notify(self, "Saisissez un nom pour le poste.", "warning")
            return
        self.accept()


class _ActivationCodeDialog(QDialog):
    def __init__(
        self, title_text: str, code: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title_text)
        self.setMinimumWidth(440)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(12)
        title = QLabel(title_text)
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        warning = QLabel(
            "Ce code ne sera plus affiché. Transmettez-le au poste concerné "
            "par un canal sûr."
        )
        warning.setObjectName("FieldError")
        warning.setWordWrap(True)
        layout.addWidget(warning)
        self.code_field = _readonly(code)
        self.code_field.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.code_field)
        buttons = QHBoxLayout()
        buttons.addWidget(
            ghost_button("Copier le code", lambda: _copy(code, self))
        )
        buttons.addStretch()
        buttons.addWidget(primary_button("J’ai noté le code", self.accept))
        layout.addLayout(buttons)


class _DeviceManagementWorker(QThread):
    succeeded = pyqtSignal(str, object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        api_url: str,
        device_token: str,
        user_token: str,
        action: str,
        arguments: dict[str, str],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self.api_url = api_url
        self.device_token = device_token
        self.user_token = user_token
        self.action = action
        self.arguments = arguments

    def run(self) -> None:
        backend: ApiBackend | None = None
        try:
            backend = ApiBackend(
                self.api_url,
                self.device_token,
                user_token=self.user_token,
            )
            if self.action == "list":
                result = backend.admin_list_devices()
            elif self.action == "details":
                result = backend.admin_device_details(self.arguments["device_id"])
            elif self.action == "provision":
                result = backend.admin_provision_device(
                    self.arguments["name"], self.arguments["device_type"]
                )
            elif self.action == "revoke":
                result = backend.admin_revoke_device(self.arguments["device_id"])
            elif self.action == "reactivate":
                result = backend.admin_reactivate_device(self.arguments["device_id"])
            else:
                raise ValueError(f"Opération de gestion inconnue : {self.action}")
            self.succeeded.emit(self.action, result)
        except Exception as error:
            self.failed.emit(str(error))
        finally:
            if backend is not None:
                backend.close()


class _AudioVoiceWorker(QThread):
    voices_ready = pyqtSignal(object)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)

    def run(self) -> None:
        self.voices_ready.emit(AudioFeedback.available_voices())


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
    return format_display_datetime(to_local(moment), separator=" à ")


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

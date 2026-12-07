"""Liste du personnel : recherche, filtres, actions sur une fiche."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy.engine import Row

from cscom.core.enums import EmployeeStatus
from cscom.data.database import connection
from cscom.data.repositories.employee_repo import (
    EmployeeRepository,
    FaceEncodingRepository,
    ServiceRepository,
)
from cscom.services.context import AppContext
from cscom.services.punch_service import face_status
from cscom.ui.dialogs.badge_dialog import BadgeDialog
from cscom.ui.dialogs.badge_print_dialog import BadgePrintDialog
from cscom.ui.dialogs.deactivate_dialog import DeactivateDialog
from cscom.ui.views.employees.form_dialog import EmployeeFormDialog
from cscom.ui.widgets.common import (
    Card,
    EmptyState,
    KpiCard,
    ResponsiveCardGrid,
    SearchField,
    StatusPill,
    ghost_button,
    notify,
    primary_button,
)

_COLUMNS = (
    "Matricule", "Nom et prénom", "Service", "Fonction",
    "Badge", "Visage", "Statut",
)

_STATUS_TONES = {
    EmployeeStatus.ACTIVE: "success",
    EmployeeStatus.ON_LEAVE: "primary",
    EmployeeStatus.SUSPENDED: "warning",
    EmployeeStatus.LEFT: "neutral",
}


class EmployeeListView(QWidget):
    """Page « Employés »."""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self._rows: list[Row] = []
        self._with_face: set[str] = set()
        self._unreadable_face: set[str] = set()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(16)

        layout.addLayout(self._build_header())
        layout.addWidget(self._build_kpis())
        layout.addWidget(self._build_filters())

        self._stack = QStackedWidget()
        self._stack.addWidget(self._build_table())
        self._stack.addWidget(
            EmptyState(
                "Aucun employé ne correspond",
                "Modifiez la recherche ou les filtres, ou créez une nouvelle fiche.",
                action_label="Créer une fiche" if context.can("employee.create") else None,
                on_action=self.create_employee if context.can("employee.create") else None,
            )
        )
        layout.addWidget(self._stack, 1)

        self.refresh()

    # --- Construction --------------------------------------------------------

    def _build_header(self) -> QVBoxLayout:
        row = QVBoxLayout()
        title_row = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)

        title = QLabel("Personnel du centre")
        title.setObjectName("PageTitle")
        subtitle = QLabel("Fiches, badges et affectations des agents.")
        subtitle.setObjectName("PageSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)

        title_row.addLayout(titles)
        title_row.addStretch()
        row.addLayout(title_row)

        actions = QHBoxLayout()
        actions.addStretch()
        if self.ctx.can("face.enroll"):
            actions.addWidget(ghost_button("Enregistrer un visage", self.enroll_face))
        if self.ctx.can("badge.issue"):
            actions.addWidget(ghost_button("Badge et QR code", self.manage_badge))
        if self.ctx.can("badge.print"):
            actions.addWidget(ghost_button("Imprimer les badges…", self.print_badges))
        if self.ctx.can("employee.create"):
            actions.addWidget(primary_button("＋  Nouvel employé", self.create_employee))
        if actions.count() > 1:
            row.addLayout(actions)
        return row

    def _build_kpis(self) -> ResponsiveCardGrid:
        self.kpi_total = KpiCard("Effectif en activité", "—")
        self.kpi_leave = KpiCard("En congé", "—")
        self.kpi_badges = KpiCard("Sans badge actif", "—")
        self.kpi_face = KpiCard("Sans visage enregistré", "—")
        return ResponsiveCardGrid(
            (self.kpi_total, self.kpi_leave, self.kpi_badges, self.kpi_face)
        )

    def _build_filters(self) -> QWidget:
        card = Card(padding=14)
        filters = QVBoxLayout()
        filters.setSpacing(8)
        search_row = QHBoxLayout()

        self.search = SearchField("Rechercher un nom, un matricule, un téléphone…")
        self.search.searchTriggered.connect(lambda _: self.refresh())
        search_row.addWidget(self.search, 1)
        filters.addLayout(search_row)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.service_filter = QComboBox()
        self.service_filter.setMinimumWidth(150)
        self.service_filter.currentIndexChanged.connect(self.refresh)
        row.addWidget(self.service_filter)

        self.status_filter = QComboBox()
        self.status_filter.setMinimumWidth(145)
        self.status_filter.addItem("En activité", "ACTIVE_ONLY")
        self.status_filter.addItem("Tous les statuts", None)
        for status in EmployeeStatus:
            self.status_filter.addItem(status.label, status.value)
        self.status_filter.currentIndexChanged.connect(self.refresh)
        row.addWidget(self.status_filter)

        self.count_label = QLabel()
        self.count_label.setObjectName("Muted")
        row.addStretch()
        row.addWidget(self.count_label)

        filters.addLayout(row)
        card.body().addLayout(filters)
        return card

    def _build_table(self) -> QWidget:
        self.table = QTableWidget(0, len(_COLUMNS))
        self.table.setHorizontalHeaderLabels(_COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.doubleClicked.connect(lambda _: self.edit_selected())
        self.table.verticalHeader().setDefaultSectionSize(44)

        # Les deux dernières colonnes contiennent des pastilles : à largeur
        # automatique, leurs widgets réclament plus de place qu'il n'en faut et
        # font apparaître une barre de défilement horizontale. On les fixe.
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for index in (2, 3):
            header.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(2, 150)
        self.table.setColumnWidth(3, 190)
        for index in (4, 5, 6):
            header.setSectionResizeMode(index, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(4, 110)
        self.table.setColumnWidth(5, 130)
        self.table.setColumnWidth(6, 150)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

        wrapper = Card(padding=0)
        wrapper.body().setContentsMargins(0, 0, 0, 0)
        wrapper.body().addWidget(self.table)
        return wrapper

    # --- Données -------------------------------------------------------------

    def refresh(self) -> None:
        selected_service = self.service_filter.currentData()
        status_choice = self.status_filter.currentData()

        if status_choice == "ACTIVE_ONLY":
            statuses = [EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE]
        elif status_choice is None:
            statuses = None
        else:
            statuses = [EmployeeStatus(status_choice)]

        with connection() as conn:
            self._reload_services(conn, selected_service)
            self._rows = EmployeeRepository(self.ctx.write).search(
                conn,
                text_query=self.search.text().strip() or None,
                service_uuid=self.service_filter.currentData(),
                statuses=statuses,
            )
            counts = EmployeeRepository(self.ctx.write).count_by_status(conn)
            enrolled, readable = face_status(conn, FaceEncodingRepository(self.ctx.write))
            self._with_face = readable
            self._unreadable_face = enrolled - readable

        self._fill_table()
        self._fill_kpis(counts)

    def _reload_services(self, conn, current: str | None) -> None:
        if self.service_filter.count() == 0:
            services = ServiceRepository(self.ctx.write).list_active(conn)
            self.service_filter.blockSignals(True)
            self.service_filter.addItem("Tous les services", None)
            for row in services:
                self.service_filter.addItem(row.name, row.uuid)
            index = self.service_filter.findData(current)
            self.service_filter.setCurrentIndex(max(0, index))
            self.service_filter.blockSignals(False)

    def _fill_table(self) -> None:
        self.table.setRowCount(0)
        for row in self._rows:
            index = self.table.rowCount()
            self.table.insertRow(index)

            self.table.setItem(index, 0, _cell(row.matricule, monospace=True))
            self.table.setItem(index, 1, _cell(f"{row.last_name.upper()} {row.first_name}"))
            # Une fiche sans service ou sans fonction se voit : elle doit être
            # complétée, sinon le badge et les rapports en héritent.
            for column, value in ((2, row.service_name), (3, row.position_title)):
                if value:
                    self.table.setItem(index, column, _cell(value))
                else:
                    self.table.setItem(index, column, _cell(""))
                    self.table.setCellWidget(
                        index, column, _centered(StatusPill("À compléter", "warning"))
                    )

            badge_widget = StatusPill(
                "Actif" if row.badge_code else "Aucun",
                "success" if row.badge_code else "danger",
            )
            self.table.setCellWidget(index, 4, _centered(badge_widget))

            enrolled = row.uuid in self._with_face
            if enrolled:
                face_widget = StatusPill("Enregistré", "success")
            elif row.uuid in self._unreadable_face:
                face_widget = StatusPill("Illisible ici", "danger")
                face_widget.setToolTip(
                    "Visage enregistré sur un autre poste dont la clé n'est pas "
                    "encore partagée. Il le sera dès que ce poste se synchronisera "
                    "avec la version 1.2.2 ; sinon, réenregistrez le visage."
                )
            else:
                face_widget = StatusPill("À faire", "warning")
            self.table.setCellWidget(index, 5, _centered(face_widget))

            status = EmployeeStatus(row.status)
            self.table.setCellWidget(
                index, 6, _centered(StatusPill(status.label, _STATUS_TONES[status]))
            )

        self._stack.setCurrentIndex(0 if self._rows else 1)
        self.count_label.setText(
            f"{len(self._rows)} employé(s) affiché(s)" if self._rows else ""
        )

    def _fill_kpis(self, counts: dict[str, int]) -> None:
        active = counts.get(EmployeeStatus.ACTIVE.value, 0)
        on_leave = counts.get(EmployeeStatus.ON_LEAVE.value, 0)
        left = counts.get(EmployeeStatus.LEFT.value, 0)
        without_badge = sum(
            1
            for row in self._rows
            if not row.badge_code and row.status != EmployeeStatus.LEFT.value
        )

        self.kpi_total.set_value(str(active))
        self.kpi_leave.set_value(str(on_leave))
        self.kpi_badges.set_value(
            str(without_badge),
            "à équiper" if without_badge else "tout le monde est équipé",
        )
        without_face = sum(
            1
            for row in self._rows
            if row.uuid not in self._with_face
            and row.status != EmployeeStatus.LEFT.value
        )
        self.kpi_face.set_value(
            str(without_face),
            "ne peuvent pas pointer" if without_face else "tout le monde est prêt",
        )
        _ = left

    # --- Sélection -----------------------------------------------------------

    def selected_row(self) -> Row | None:
        index = self.table.currentRow()
        if index < 0 or index >= len(self._rows):
            return None
        return self._rows[index]

    def _show_context_menu(self, position) -> None:
        row = self.selected_row()
        if row is None:
            return

        menu = QMenu(self)
        if self.ctx.can("employee.update"):
            menu.addAction("Modifier la fiche", self.edit_selected)
        if self.ctx.can("badge.issue"):
            menu.addAction("Badge et QR code…", self.manage_badge)
        if self.ctx.can("face.enroll"):
            menu.addAction("Enregistrer le visage…", self.enroll_face)
        menu.addSeparator()
        if self.ctx.can("employee.deactivate"):
            if row.status == EmployeeStatus.LEFT.value:
                menu.addAction("Réintégrer dans les effectifs", self.reactivate_selected)
            else:
                menu.addAction("Sortie des effectifs…", self.deactivate_selected)
        if self.ctx.can("employee.delete") and row.status == EmployeeStatus.LEFT.value:
            menu.addAction("Supprimer la fiche…", self.delete_selected)
        if not menu.isEmpty():
            menu.exec(self.table.viewport().mapToGlobal(position))

    # --- Actions -------------------------------------------------------------

    def create_employee(self) -> None:
        dialog = EmployeeFormDialog(self.ctx, parent=self)
        if dialog.exec():
            self.refresh()
            if dialog.created_badge_code and dialog.employee_uuid:
                self._open_badge_dialog(dialog.employee_uuid)

    def edit_selected(self) -> None:
        row = self.selected_row()
        if row is None:
            return
        if not self.ctx.can("employee.update"):
            notify(self, "Vous n'avez pas l'autorisation de modifier une fiche.", "error")
            return
        dialog = EmployeeFormDialog(self.ctx, employee=row, parent=self)
        if dialog.exec():
            self.refresh()

    def manage_badge(self) -> None:
        row = self.selected_row()
        if row is not None:
            self._open_badge_dialog(row.uuid)

    def print_badges(self) -> None:
        """Planche de badges : tout le personnel ou le service filtré."""
        BadgePrintDialog(
            self.ctx, parent=self, service_uuid=self.service_filter.currentData()
        ).exec()
        self.refresh()

    def _open_badge_dialog(self, employee_uuid: str) -> None:
        dialog = BadgeDialog(self.ctx, employee_uuid, parent=self)
        dialog.exec()
        self.refresh()

    def enroll_face(self) -> None:
        row = self.selected_row()
        if row is None:
            return
        from cscom.ui.dialogs.face_enroll_dialog import FaceEnrollDialog

        dialog = FaceEnrollDialog(self.ctx, row, parent=self)
        dialog.exec()
        if dialog.saved:
            self.refresh()

    def deactivate_selected(self) -> None:
        row = self.selected_row()
        if row is None:
            return
        dialog = DeactivateDialog(self.ctx, row, parent=self)
        if dialog.exec():
            self.refresh()

    def delete_selected(self) -> None:
        """Supprime une fiche créée par erreur, après confirmation."""
        row = self.selected_row()
        if row is None:
            return
        from PyQt6.QtWidgets import QInputDialog

        from cscom.data.database import transaction
        from cscom.services.employee_service import EmployeeService

        name = f"{row.last_name.upper()} {row.first_name} ({row.matricule})"
        reason, ok = QInputDialog.getText(
            self,
            "Supprimer la fiche",
            f"Supprimer définitivement la fiche {name} ?\n\n"
            "Elle disparaîtra de tous les postes. Indiquez le motif "
            "(ex. : fiche de test, doublon) :",
        )
        if not ok:
            return
        try:
            with transaction() as conn:
                EmployeeService(self.ctx).delete_record(conn, row.uuid, reason=reason)
        except (PermissionError, ValueError) as exc:
            notify(self, str(exc), "error")
            return
        notify(self, f"Fiche {name} supprimée.", "success")
        self.refresh()

    def reactivate_selected(self) -> None:
        row = self.selected_row()
        if row is None:
            return
        confirm = QMessageBox.question(
            self,
            "Réintégration",
            f"Réintégrer {row.last_name.upper()} {row.first_name} dans les effectifs ?\n\n"
            "Un nouveau badge devra être émis.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return

        from cscom.data.database import transaction
        from cscom.services.employee_service import EmployeeService

        try:
            with transaction() as conn:
                EmployeeService(self.ctx).reactivate(conn, row.uuid)
        except PermissionError as exc:
            notify(self, str(exc), "error")
            return
        notify(self, "Employé réintégré.", "success")
        self.refresh()


def _cell(text: str, *, monospace: bool = False) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    if monospace:
        font = item.font()
        font.setFamily("Consolas")
        item.setFont(font)
    return item


def _centered(widget: QWidget) -> QWidget:
    """Enveloppe un widget pour le centrer dans une cellule de tableau."""
    holder = QWidget()
    layout = QHBoxLayout(holder)
    layout.setContentsMargins(6, 0, 6, 0)
    layout.addWidget(widget, alignment=Qt.AlignmentFlag.AlignCenter)
    return holder

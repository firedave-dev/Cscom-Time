"""Planning de garde : grille hebdomadaire éditable et export imprimable (G9).

La grille se manipule au clic : une case, un menu, un code. C'est la forme la
plus proche du tableau papier que le centre utilise déjà, et celle qui demande
le moins d'apprentissage.

Deux repères visuels portent l'information avant le texte :
* la couleur de la case dit le type de garde ;
* un liseré rouge signale un problème (agent en congé, repos non respecté).
"""

from __future__ import annotations

from datetime import date, timedelta

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cscom.core.clock import local_today
from cscom.core.rules.shift_rules import week_days, week_start
from cscom.data.database import connection, transaction
from cscom.data.repositories.employee_repo import ServiceRepository
from cscom.reports.pdf.shift_table import (
    WeekTableData,
    legend_from_types,
    render_week_table,
)
from cscom.services.context import AppContext
from cscom.services.shift_service import ShiftService, ShiftWarning
from cscom.ui.dialogs.badge_dialog import _open_file
from cscom.ui.theme import active_palette, contrasting_text_color
from cscom.ui.widgets.common import (
    Card,
    KpiCard,
    ResponsiveCardGrid,
    ghost_button,
    notify,
    primary_button,
)

EMPTY = "—"


class ShiftsView(QWidget):
    """Page « Gardes »."""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.service = ShiftService(context)
        self._anchor = week_start(local_today())
        self._types: list = []
        self._grid = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(16)

        layout.addLayout(self._build_header())
        layout.addWidget(self._build_kpis())
        layout.addWidget(self._build_toolbar())
        layout.addWidget(self._build_table(), 1)
        layout.addWidget(self._build_legend())

        self.refresh()

    # --- Construction --------------------------------------------------------

    def _build_header(self) -> QVBoxLayout:
        row = QVBoxLayout()
        title_row = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel("Tableau de garde")
        title.setObjectName("PageTitle")
        self.subtitle = QLabel()
        self.subtitle.setObjectName("PageSubtitle")
        titles.addWidget(title)
        titles.addWidget(self.subtitle)
        title_row.addLayout(titles)
        title_row.addStretch()
        row.addLayout(title_row)

        actions = QHBoxLayout()
        actions.addStretch()
        if self.ctx.can("shift.plan"):
            actions.addWidget(
                ghost_button("Dupliquer la semaine précédente", self._duplicate)
            )
        if self.ctx.can("report.export_pdf"):
            actions.addWidget(primary_button("Imprimer le tableau", self._export_pdf))
        if actions.count() > 1:
            row.addLayout(actions)
        return row

    def _build_kpis(self) -> ResponsiveCardGrid:
        self.kpi_shifts = KpiCard("Gardes planifiées", "—")
        self.kpi_agents = KpiCard("Agents concernés", "—")
        self.kpi_gaps = KpiCard("Créneaux non couverts", "—")
        self.kpi_max = KpiCard("Charge maximale", "—")
        return ResponsiveCardGrid(
            (self.kpi_shifts, self.kpi_agents, self.kpi_gaps, self.kpi_max)
        )

    def _build_toolbar(self) -> QWidget:
        card = Card(padding=14)
        controls = QVBoxLayout()
        controls.setSpacing(10)
        navigation = QHBoxLayout()
        navigation.setSpacing(8)
        previous = ghost_button("◀  Précédente", lambda: self._shift_week(-1))
        previous.setToolTip("Semaine précédente")
        navigation.addWidget(previous)
        navigation.addWidget(ghost_button("Aujourd'hui", self._go_today))
        following = ghost_button("Suivante  ▶", lambda: self._shift_week(1))
        following.setToolTip("Semaine suivante")
        navigation.addWidget(following)
        navigation.addStretch()
        controls.addLayout(navigation)

        row = QHBoxLayout()
        row.addWidget(QLabel("Service"))
        self.service_filter = QComboBox()
        self.service_filter.setMinimumWidth(170)
        self.service_filter.currentIndexChanged.connect(self.refresh)
        row.addWidget(self.service_filter, 1)

        controls.addLayout(row)
        card.body().addLayout(controls)
        return card

    def _build_table(self) -> QWidget:
        self.table = QTableWidget(0, 8)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(True)
        self.table.setAlternatingRowColors(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._cell_menu)
        self.table.cellDoubleClicked.connect(self._cell_double_clicked)
        self.table.verticalHeader().setDefaultSectionSize(46)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for index in range(1, 8):
            header.setSectionResizeMode(index, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(index, 104)

        wrapper = Card(padding=0)
        wrapper.body().setContentsMargins(0, 0, 0, 0)
        wrapper.body().addWidget(self.table)
        return wrapper

    def _build_legend(self) -> QWidget:
        card = Card(padding=12)
        self.legend_row = QHBoxLayout()
        self.legend_row.setSpacing(14)
        card.body().addLayout(self.legend_row)
        return card

    # --- Données -------------------------------------------------------------

    def refresh(self) -> None:
        service_uuid = self.service_filter.currentData()

        with connection() as conn:
            self._load_services(conn)
            self._types = self.service.types.list_active(conn)
            self._grid = self.service.week_grid(
                conn, self._anchor, service_uuid=self.service_filter.currentData()
            )

        self.subtitle.setText(
            f"Semaine {self._grid.label} — "
            f"{self.service_filter.currentText() or 'Tous les services'}"
        )
        self._fill_table()
        self._fill_legend()
        self._fill_kpis()
        _ = service_uuid

    def _load_services(self, conn) -> None:
        if self.service_filter.count():
            return
        self.service_filter.blockSignals(True)
        self.service_filter.addItem("Tous les services", None)
        for row in ServiceRepository(self.ctx.write).list_active(conn):
            self.service_filter.addItem(row.name, row.uuid)
        self.service_filter.blockSignals(False)

    def _fill_table(self) -> None:
        grid = self._grid
        days = grid.days

        self.table.setHorizontalHeaderLabels(
            ["Agent"] + [f"{_day_name(day)}\n{day:%d/%m}" for day in days]
        )
        self.table.setRowCount(len(grid.employees))

        colours = {row.code: row.color or "#F59E0B" for row in self._types}
        theme = active_palette()

        for row_index, employee in enumerate(grid.employees):
            name = QTableWidgetItem(
                f"{employee.last_name.upper()} {employee.first_name}"
            )
            name.setData(Qt.ItemDataRole.UserRole, employee.uuid)
            name.setFlags(name.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row_index, 0, name)

            for column_index, day in enumerate(days, start=1):
                code = grid.code_for(employee.uuid, day)
                cell = QTableWidgetItem(code or EMPTY)
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)

                if code:
                    colour = QColor(colours.get(code, "#F59E0B"))
                    cell.setBackground(QBrush(colour))
                    cell.setForeground(QBrush(contrasting_text_color(colour)))
                    font = cell.font()
                    font.setBold(True)
                    cell.setFont(font)
                elif day.isoweekday() == 7:
                    cell.setBackground(QBrush(QColor(theme.surface_alt)))
                    cell.setForeground(QBrush(QColor(theme.text_muted)))
                else:
                    cell.setForeground(QBrush(QColor(theme.border_strong)))

                self.table.setItem(row_index, column_index, cell)

    def _fill_legend(self) -> None:
        while self.legend_row.count():
            item = self.legend_row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        caption = QLabel("Légende :")
        caption.setObjectName("Muted")
        self.legend_row.addWidget(caption)

        for row in self._types:
            chip = QLabel(f"  {row.code}  ")
            colour = QColor(row.color or "#F59E0B")
            chip.setStyleSheet(
                f"background: {colour.name()}; "
                f"color: {contrasting_text_color(colour).name()};"
                " border-radius: 5px; font-weight: 700; padding: 3px 8px;"
            )
            self.legend_row.addWidget(chip)
            label = QLabel(row.label)
            label.setObjectName("Muted")
            self.legend_row.addWidget(label)

        self.legend_row.addStretch()

    def _fill_kpis(self) -> None:
        grid = self._grid
        total = len(grid.cells)
        agents = len({key[0] for key in grid.cells})
        heaviest = max(grid.workload.values()) if grid.workload else 0

        self.kpi_shifts.set_value(str(total))
        self.kpi_agents.set_value(str(agents))
        self.kpi_gaps.set_value(
            str(len(grid.gaps)),
            "à combler" if grid.gaps else "semaine complète",
        )
        self.kpi_max.set_value(
            f"{heaviest}", "gardes pour un même agent" if heaviest else ""
        )

    # --- Navigation ----------------------------------------------------------

    def _shift_week(self, direction: int) -> None:
        self._anchor = self._anchor + timedelta(weeks=direction)
        self.refresh()

    def _go_today(self) -> None:
        self._anchor = week_start(local_today())
        self.refresh()

    # --- Édition -------------------------------------------------------------

    def _cell_double_clicked(self, row: int, column: int) -> None:
        if column == 0:
            return
        self._open_cell_menu(row, column, self.table.viewport().rect().center())

    def _cell_menu(self, position) -> None:
        index = self.table.indexAt(position)
        if not index.isValid() or index.column() == 0:
            return
        self._open_cell_menu(index.row(), index.column(), position)

    def _open_cell_menu(self, row: int, column: int, position) -> None:
        if not self.ctx.can("shift.plan"):
            notify(self, "Vous n'avez pas l'autorisation de modifier le planning.", "error")
            return

        employee_item = self.table.item(row, 0)
        if employee_item is None:
            return
        employee_uuid = employee_item.data(Qt.ItemDataRole.UserRole)
        day = self._grid.days[column - 1]
        current = self._grid.code_for(employee_uuid, day)

        menu = QMenu(self)
        for type_row in self._types:
            action = menu.addAction(f"{type_row.code} — {type_row.label}")
            action.setCheckable(True)
            action.setChecked(type_row.code == current)
            action.triggered.connect(
                lambda _, t=type_row, e=employee_uuid, d=day: self._assign(e, d, t)
            )
        if current:
            menu.addSeparator()
            menu.addAction(
                "Retirer la garde",
                lambda e=employee_uuid, d=day: self._unassign(e, d, current),
            )

        menu.exec(self.table.viewport().mapToGlobal(position))

    def _assign(self, employee_uuid: str, day: date, type_row) -> None:
        try:
            with transaction() as conn:
                self.service.assign(
                    conn,
                    employee_uuid,
                    day,
                    type_row.uuid,
                    service_uuid=self.service_filter.currentData(),
                )
        except ShiftWarning as warning:
            answer = QMessageBox.question(
                self,
                "Confirmation",
                "\n".join(warning.warnings) + "\n\nPlacer quand même cette garde ?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            with transaction() as conn:
                self.service.assign(
                    conn,
                    employee_uuid,
                    day,
                    type_row.uuid,
                    service_uuid=self.service_filter.currentData(),
                    force=True,
                )
        except ValueError as error:
            notify(self, str(error), "error")
            return
        except PermissionError as error:
            notify(self, str(error), "error")
            return

        self.refresh()

    def _unassign(self, employee_uuid: str, day: date, code: str) -> None:
        type_row = next((row for row in self._types if row.code == code), None)
        if type_row is None:
            return
        try:
            with transaction() as conn:
                self.service.unassign(conn, employee_uuid, day, type_row.uuid)
        except PermissionError as error:
            notify(self, str(error), "error")
            return
        self.refresh()

    def _duplicate(self) -> None:
        previous = self._anchor - timedelta(weeks=1)
        answer = QMessageBox.question(
            self,
            "Dupliquer la semaine",
            f"Recopier le planning de la semaine du {previous:%d/%m/%Y} "
            f"sur celle du {self._anchor:%d/%m/%Y} ?\n\n"
            "Les agents en congé ou déjà occupés seront ignorés.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        try:
            with transaction() as conn:
                copied = self.service.duplicate_week(
                    conn,
                    previous,
                    self._anchor,
                    service_uuid=self.service_filter.currentData(),
                )
        except PermissionError as error:
            notify(self, str(error), "error")
            return

        notify(self, f"{copied} garde(s) recopiée(s).", "success")
        self.refresh()

    # --- Export --------------------------------------------------------------

    def _export_pdf(self) -> None:
        grid = self._grid
        rows = []
        for employee in grid.employees:
            cells = {
                day: grid.code_for(employee.uuid, day)
                for day in grid.days
                if grid.code_for(employee.uuid, day)
            }
            rows.append(
                (
                    f"{employee.last_name.upper()} {employee.first_name}",
                    getattr(employee, "position_title", "") or "",
                    cells,
                )
            )

        data = WeekTableData(
            days=grid.days,
            rows=rows,
            legend=legend_from_types(self._types),
            period_label=grid.label,
            service_label=self.service_filter.currentText() or "Tous les services",
            gaps=grid.gaps,
        )

        try:
            path = render_week_table(data)
        except Exception as error:  # pragma: no cover - dépend du disque
            notify(self, f"Impossible de créer le document : {error}", "error")
            return

        _open_file(path)
        notify(self, "Tableau de garde prêt à imprimer.", "success")


def _day_name(day: date) -> str:
    names = ("Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche")
    return names[day.isoweekday() - 1]


def _unused() -> None:  # pragma: no cover
    _ = week_days

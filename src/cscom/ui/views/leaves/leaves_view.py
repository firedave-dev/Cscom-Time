"""Congés et absences : demandes en attente, soldes, décisions.

L'écran s'ouvre sur ce qui demande une action — les demandes en attente — et
non sur un historique. Une administration qui doit chercher ce qu'elle a à
faire finit par ne plus rien faire.
"""

from __future__ import annotations

from datetime import date

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy.engine import Row

from cscom.core.clock import local_today
from cscom.core.enums import LeaveStatus
from cscom.data.database import connection, transaction
from cscom.data.repositories.employee_repo import EmployeeRepository
from cscom.services.context import AppContext
from cscom.services.leave_service import LeaveForm, LeaveService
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
from cscom.ui.widgets.date_picker import DatePicker, link_range

_STATUS_TONES = {
    LeaveStatus.PENDING: "warning",
    LeaveStatus.APPROVED: "success",
    LeaveStatus.REJECTED: "danger",
    LeaveStatus.CANCELLED: "neutral",
    LeaveStatus.TAKEN: "primary",
    LeaveStatus.DRAFT: "neutral",
}


class LeavesView(QWidget):
    """Page « Congés et absences »."""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.service = LeaveService(context)
        self._pending: list[Row] = []
        self._balances: list[tuple] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(16)

        layout.addLayout(self._build_header())
        layout.addWidget(self._build_kpis())

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_pending_tab(), "À valider")
        self.tabs.addTab(self._build_balance_tab(), "Soldes")
        layout.addWidget(self.tabs, 1)

        self.refresh()

    # --- Construction --------------------------------------------------------

    def _build_header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel("Congés et absences")
        title.setObjectName("PageTitle")
        subtitle = QLabel("Demandes, validations et soldes du personnel.")
        subtitle.setObjectName("PageSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        row.addLayout(titles)
        row.addStretch()
        if self.ctx.can("leave.request"):
            row.addWidget(primary_button("＋  Nouvelle demande", self._new_request))
        return row

    def _build_kpis(self) -> ResponsiveCardGrid:
        self.kpi_pending = KpiCard("En attente de validation", "—")
        self.kpi_current = KpiCard("En congé aujourd'hui", "—")
        self.kpi_soon = KpiCard("Départs sous 7 jours", "—")
        self.kpi_low = KpiCard("Soldes bientôt épuisés", "—")
        return ResponsiveCardGrid(
            (self.kpi_pending, self.kpi_current, self.kpi_soon, self.kpi_low)
        )

    def _build_pending_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 14, 0, 0)

        self.pending_table = _table(
            ("Référence", "Agent", "Type", "Du", "Au", "Jours", "Statut")
        )
        self.pending_table.doubleClicked.connect(lambda _: self._review_selected())

        card = Card(padding=0)
        card.body().setContentsMargins(0, 0, 0, 0)
        card.body().addWidget(self.pending_table)
        layout.addWidget(card, 1)

        buttons = QHBoxLayout()
        buttons.addStretch()
        if self.ctx.can("leave.approve"):
            buttons.addWidget(ghost_button("Refuser…", lambda: self._decide(False)))
            buttons.addWidget(primary_button("Valider", lambda: self._decide(True)))
        layout.addLayout(buttons)

        self.pending_empty = EmptyState(
            "Aucune demande en attente", "Toutes les demandes ont été traitées."
        )
        layout.addWidget(self.pending_empty)
        return page

    def _build_balance_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 14, 0, 0)

        self.balance_table = _table(
            ("Matricule", "Agent", "Acquis", "Reporté", "Pris", "En attente", "Restant")
        )
        card = Card(padding=0)
        card.body().setContentsMargins(0, 0, 0, 0)
        card.body().addWidget(self.balance_table)
        layout.addWidget(card, 1)

        note = QLabel(
            "Les soldes sont recalculés à partir du journal des mouvements : "
            "ils ne peuvent pas se désynchroniser entre postes."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        return page

    # --- Données -------------------------------------------------------------

    def refresh(self) -> None:
        with connection() as conn:
            self._pending = self.service.requests.pending(conn)
            employees = EmployeeRepository(self.ctx.write).search(conn)
            annual = self.service.types.by_code(conn, "ANNUAL")

            balances = []
            if annual is not None:
                for employee in employees:
                    balance = self.service.balance(conn, employee.uuid, annual.uuid)
                    balances.append((employee, balance))
            self._balances = balances

            today = local_today()
            on_leave = self.service.requests.overlapping_period(
                conn, today.isoformat(), today.isoformat()
            )
            horizon = (today.replace(day=today.day) ).isoformat()
            soon = [
                row
                for row in self.service.requests.overlapping_period(
                    conn, today.isoformat(), _plus_days(today, 7)
                )
                if row.start_date > today.isoformat()
            ]

        self._fill_pending()
        self._fill_balances()

        low = sum(1 for _, balance in self._balances if 0 < balance.remaining <= 3)
        self.kpi_pending.set_value(str(len(self._pending)))
        self.kpi_current.set_value(str(len(on_leave)))
        self.kpi_soon.set_value(str(len(soon)))
        self.kpi_low.set_value(str(low), "3 jours ou moins" if low else "")
        _ = horizon

    def _fill_pending(self) -> None:
        table = self.pending_table
        table.setRowCount(0)

        with connection() as conn:
            for row in self._pending:
                employee = EmployeeRepository(self.ctx.write).detail(
                    conn, row.employee_uuid
                )
                leave_type = self.service.types.get(conn, row.leave_type_uuid)
                index = table.rowCount()
                table.insertRow(index)
                table.setItem(index, 0, _cell(row.reference))
                table.setItem(index, 1, _cell(_name(employee)))
                table.setItem(index, 2, _cell(leave_type.label if leave_type else "—"))
                table.setItem(index, 3, _cell(_fr(row.start_date)))
                table.setItem(index, 4, _cell(_fr(row.end_date)))
                table.setItem(index, 5, _cell(f"{row.days_count:g}"))
                status = LeaveStatus(row.status)
                table.setCellWidget(
                    index, 6, _centered(StatusPill(status.label, _STATUS_TONES[status]))
                )
                table.item(index, 0).setData(Qt.ItemDataRole.UserRole, row.uuid)

        has_rows = bool(self._pending)
        self.pending_table.setVisible(has_rows)
        self.pending_empty.setVisible(not has_rows)

    def _fill_balances(self) -> None:
        table = self.balance_table
        table.setRowCount(0)
        for employee, balance in self._balances:
            index = table.rowCount()
            table.insertRow(index)
            table.setItem(index, 0, _cell(employee.matricule))
            table.setItem(index, 1, _cell(_name(employee)))
            table.setItem(index, 2, _cell(f"{balance.entitled:g}"))
            table.setItem(index, 3, _cell(f"{balance.carried_over:g}"))
            table.setItem(index, 4, _cell(f"{balance.taken:g}"))
            table.setItem(index, 5, _cell(f"{balance.pending:g}"))

            remaining = QTableWidgetItem(f"{balance.remaining:g}")
            remaining.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            font = remaining.font()
            font.setBold(True)
            remaining.setFont(font)
            table.setItem(index, 6, remaining)

    # --- Actions -------------------------------------------------------------

    def _selected_uuid(self) -> str | None:
        index = self.pending_table.currentRow()
        if index < 0:
            return None
        item = self.pending_table.item(index, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _review_selected(self) -> None:
        self._decide(True)

    def _decide(self, approve: bool) -> None:
        uuid = self._selected_uuid()
        if uuid is None:
            notify(self, "Sélectionnez d'abord une demande.", "warning")
            return

        if approve:
            answer = QMessageBox.question(
                self,
                "Valider le congé",
                "Valider cette demande ?\n\nLe solde de l'agent sera débité.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            try:
                with transaction() as conn:
                    self.service.approve(conn, uuid)
            except (ValueError, PermissionError) as error:
                notify(self, str(error), "error")
                return
            notify(self, "Congé validé.", "success")
        else:
            dialog = _ReasonDialog(
                "Refuser la demande",
                "Le motif sera visible par l'agent. Soyez précis.",
                parent=self,
            )
            if not dialog.exec():
                return
            try:
                with transaction() as conn:
                    self.service.reject(conn, uuid, dialog.reason())
            except (ValueError, PermissionError) as error:
                notify(self, str(error), "error")
                return
            notify(self, "Demande refusée.", "warning")

        self.refresh()

    def _new_request(self) -> None:
        dialog = LeaveRequestDialog(self.ctx, parent=self)
        if dialog.exec():
            self.refresh()


class LeaveRequestDialog(QDialog):
    """Saisie d'une demande de congé, avec décompte en direct."""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.service = LeaveService(context)

        self.setWindowTitle("Nouvelle demande de congé")
        self.setMinimumWidth(560)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(12)

        title = QLabel("Demande de congé")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        layout.addWidget(_label("Agent"))
        self.employee = QComboBox()
        layout.addWidget(self.employee)

        layout.addWidget(_label("Type de congé"))
        self.leave_type = QComboBox()
        self.leave_type.currentIndexChanged.connect(self._recompute)
        layout.addWidget(self.leave_type)

        dates = QHBoxLayout()
        start_block = QVBoxLayout()
        start_block.addWidget(_label("Du"))
        self.start = DatePicker(QDate.currentDate())
        self.start.setCalendarPopup(True)
        self.start.setDisplayFormat("dd/MM/yyyy")
        self.start.dateChanged.connect(self._recompute)
        start_block.addWidget(self.start)
        dates.addLayout(start_block)

        end_block = QVBoxLayout()
        end_block.addWidget(_label("Au"))
        self.end = DatePicker(QDate.currentDate().addDays(1))
        self.end.setCalendarPopup(True)
        self.end.setDisplayFormat("dd/MM/yyyy")
        self.end.dateChanged.connect(self._recompute)
        end_block.addWidget(self.end)
        dates.addLayout(end_block)
        layout.addLayout(dates)
        link_range(self.start, self.end)

        halves = QHBoxLayout()
        self.start_half = QCheckBox("Commence l'après-midi")
        self.start_half.stateChanged.connect(self._recompute)
        self.end_half = QCheckBox("Se termine le matin")
        self.end_half.stateChanged.connect(self._recompute)
        halves.addWidget(self.start_half)
        halves.addWidget(self.end_half)
        layout.addLayout(halves)

        layout.addWidget(_label("Motif (facultatif)"))
        self.reason = QPlainTextEdit()
        self.reason.setMaximumHeight(70)
        layout.addWidget(self.reason)

        self.override = QCheckBox("Passer outre le délai de prévenance")
        self.override.stateChanged.connect(self._recompute)
        layout.addWidget(self.override)

        self.summary = QLabel()
        self.summary.setObjectName("Muted")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.error = QLabel()
        self.error.setObjectName("FieldError")
        self.error.setWordWrap(True)
        self.error.setVisible(False)
        layout.addWidget(self.error)

        layout.addWidget(separator())
        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        buttons.addWidget(primary_button("Envoyer la demande", self._submit))
        layout.addLayout(buttons)

        self._load()

    def _load(self) -> None:
        with connection() as conn:
            for employee in EmployeeRepository(self.ctx.write).search(conn):
                self.employee.addItem(
                    f"{employee.last_name.upper()} {employee.first_name} "
                    f"({employee.matricule})",
                    employee.uuid,
                )
            for leave_type in self.service.types.list_active(conn):
                self.leave_type.addItem(leave_type.label, leave_type.uuid)
        self.employee.currentIndexChanged.connect(self._recompute)
        self._recompute()

    def _form(self) -> LeaveForm:
        return LeaveForm(
            employee_uuid=self.employee.currentData() or "",
            leave_type_uuid=self.leave_type.currentData() or "",
            start_date=self.start.date().toString("yyyy-MM-dd"),
            end_date=self.end.date().toString("yyyy-MM-dd"),
            start_half_day=self.start_half.isChecked(),
            end_half_day=self.end_half.isChecked(),
            reason=self.reason.toPlainText().strip() or None,
            override_notice=self.override.isChecked(),
        )

    def _recompute(self) -> None:
        """Décompte et solde affichés à chaque frappe : aucune surprise à l'envoi."""
        if not self.employee.currentData() or not self.leave_type.currentData():
            return
        form = self._form()
        with connection() as conn:
            days = self.service.days_for(conn, form)
            validation = self.service.validate(conn, form)
            balance = self.service.balance(
                conn, form.employee_uuid, form.leave_type_uuid
            )

        parts = [f"<b>{days:g} jour(s)</b> décompté(s)"]
        parts.append(f"solde restant : <b>{balance.remaining:g}</b>")
        if validation.warnings:
            parts.append(f"<i>{validation.warnings[0]}</i>")
        self.summary.setText(" · ".join(parts))

        if validation.errors:
            self.error.setText(" ".join(validation.errors.values()))
            self.error.setVisible(True)
        else:
            self.error.setVisible(False)

    def _submit(self) -> None:
        try:
            with transaction() as conn:
                self.service.submit(conn, self._form())
        except (ValueError, PermissionError) as error:
            self.error.setText(str(error))
            self.error.setVisible(True)
            return
        notify(self.parent() or self, "Demande enregistrée.", "success")
        self.accept()


class _ReasonDialog(QDialog):
    def __init__(self, title: str, hint: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(440)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(10)

        heading = QLabel(title)
        heading.setObjectName("PageTitle")
        layout.addWidget(heading)

        note = QLabel(hint)
        note.setObjectName("Muted")
        note.setWordWrap(True)
        layout.addWidget(note)

        self.text = QPlainTextEdit()
        self.text.setMinimumHeight(90)
        layout.addWidget(self.text)

        self.error = QLabel()
        self.error.setObjectName("FieldError")
        self.error.setVisible(False)
        layout.addWidget(self.error)

        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        buttons.addWidget(primary_button("Confirmer", self._validate))
        layout.addLayout(buttons)

    def _validate(self) -> None:
        if len(self.text.toPlainText().strip()) < 5:
            self.error.setText("Le motif est obligatoire.")
            self.error.setVisible(True)
            return
        self.accept()

    def reason(self) -> str:
        return self.text.toPlainText().strip()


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


def _name(employee: Row | None) -> str:
    if employee is None:
        return "—"
    return f"{employee.last_name.upper()} {employee.first_name}"


def _fr(iso: str) -> str:
    try:
        return date.fromisoformat(iso).strftime("%d/%m/%Y")
    except (ValueError, TypeError):
        return str(iso)


def _plus_days(day: date, count: int) -> str:
    from datetime import timedelta

    return (day + timedelta(days=count)).isoformat()

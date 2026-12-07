"""Pointages : consultation par journée et corrections justifiées.

L'écran montre **tout le personnel attendu**, pas seulement ceux qui ont pointé.
C'est le contraire d'un journal : on vient ici pour trouver qui manque, et une
ligne absente d'un tableau ne se remarque pas.

Toute correction ouvre une fenêtre qui exige une justification. Ce n'est pas une
formalité : c'est elle qu'on relira dans six mois.
"""

from __future__ import annotations

from datetime import date, datetime, time

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from cscom.constants import MIN_JUSTIFICATION_LENGTH
from cscom.core.clock import local_today
from cscom.core.enums import DayStatus, PunchType
from cscom.core.rules.attendance_rules import format_duration
from cscom.data.database import connection, transaction
from cscom.data.repositories.employee_repo import ServiceRepository
from cscom.services.attendance_service import AttendanceService, DayRow
from cscom.services.context import AppContext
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
    separator,
)
from cscom.ui.widgets.date_picker import DatePicker

_TONES = {
    DayStatus.PRESENT: "success",
    DayStatus.SHIFT: "success",
    DayStatus.LATE: "warning",
    DayStatus.PARTIAL: "primary",
    DayStatus.ON_LEAVE: "primary",
    DayStatus.HOLIDAY: "neutral",
    DayStatus.REST_DAY: "neutral",
    DayStatus.INCOMPLETE: "warning",
    DayStatus.ABSENT_JUSTIFIED: "neutral",
    DayStatus.ABSENT_UNJUSTIFIED: "danger",
}

_COLUMNS = (
    "Matricule", "Agent", "Service", "Arrivée", "Départ",
    "Travaillé", "Retard", "Situation",
)


class AttendanceView(QWidget):
    """Page « Pointages »."""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.service = AttendanceService(context)
        self._rows: list[DayRow] = []
        self._filtered: list[DayRow] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(16)

        layout.addLayout(self._build_header())
        layout.addWidget(self._build_kpis())
        layout.addWidget(self._build_toolbar())
        layout.addWidget(self._build_table(), 1)
        layout.addWidget(self._build_hint())

        self.refresh()

    # --- Construction --------------------------------------------------------

    def _build_header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel("Pointages")
        title.setObjectName("PageTitle")
        self.subtitle = QLabel()
        self.subtitle.setObjectName("PageSubtitle")
        titles.addWidget(title)
        titles.addWidget(self.subtitle)
        row.addLayout(titles)
        row.addStretch()
        if self.ctx.can("attendance.correct"):
            row.addWidget(primary_button("Ajouter un pointage oublié", self._add_missing))
        return row

    def _build_kpis(self) -> ResponsiveCardGrid:
        self.kpi_present = KpiCard("Présents", "—")
        self.kpi_late = KpiCard("En retard", "—")
        self.kpi_absent = KpiCard("Absents", "—")
        self.kpi_incomplete = KpiCard("Pointages incomplets", "—")
        return ResponsiveCardGrid(
            (self.kpi_present, self.kpi_late, self.kpi_absent, self.kpi_incomplete)
        )

    def _build_toolbar(self) -> QWidget:
        card = Card(padding=14)
        controls = QVBoxLayout()
        controls.setSpacing(10)
        date_row = QHBoxLayout()
        date_row.setSpacing(8)
        date_row.addWidget(ghost_button("◀", lambda: self._shift_day(-1)))
        self.date_picker = DatePicker(QDate.currentDate())
        self.date_picker.setCalendarPopup(True)
        self.date_picker.setDisplayFormat("dd/MM/yyyy")
        self.date_picker.setMinimumWidth(125)
        self.date_picker.dateChanged.connect(lambda _: self.refresh())
        date_row.addWidget(self.date_picker)
        date_row.addWidget(ghost_button("▶", lambda: self._shift_day(1)))
        date_row.addWidget(ghost_button("Aujourd'hui", self._go_today))
        date_row.addStretch()
        controls.addLayout(date_row)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.search = SearchField("Rechercher un agent…")
        self.search.searchTriggered.connect(lambda _: self._apply_filters())
        row.addWidget(self.search, 1)

        self.service_filter = QComboBox()
        self.service_filter.setMinimumWidth(145)
        self.service_filter.currentIndexChanged.connect(self.refresh)
        row.addWidget(self.service_filter)

        self.status_filter = QComboBox()
        self.status_filter.setMinimumWidth(145)
        self.status_filter.addItem("Toutes les situations", None)
        self.status_filter.addItem("Seulement les anomalies", "ANOMALIES")
        for status in DayStatus:
            self.status_filter.addItem(status.label, status.value)
        self.status_filter.currentIndexChanged.connect(self._apply_filters)
        row.addWidget(self.status_filter)

        controls.addLayout(row)
        card.body().addLayout(controls)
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
        self.table.customContextMenuRequested.connect(self._row_menu)
        self.table.doubleClicked.connect(lambda _: self._open_detail())
        self.table.verticalHeader().setDefaultSectionSize(42)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for index in (0, 2, 3, 4, 5, 6):
            header.setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(7, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(7, 170)

        wrapper = Card(padding=0)
        wrapper.body().setContentsMargins(0, 0, 0, 0)
        wrapper.body().addWidget(self.table)

        self.empty = EmptyState(
            "Aucun agent ne correspond",
            "Modifiez la date ou les filtres.",
        )
        wrapper.body().addWidget(self.empty)
        return wrapper

    def _build_hint(self) -> QWidget:
        card = Card(padding=12)
        self.hint = QLabel()
        self.hint.setObjectName("Muted")
        self.hint.setWordWrap(True)
        card.body().addWidget(self.hint)
        return card

    # --- Données -------------------------------------------------------------

    def refresh(self) -> None:
        day = self.date_picker.date().toPyDate()

        with connection() as conn:
            self._load_services(conn)
            self._rows = self.service.day_view(
                conn, day, service_uuid=self.service_filter.currentData()
            )
            without_face = len(self.service.employees_without_face(conn))
            missing = self.service.missing_punch_count(conn)

        self.subtitle.setText(
            f"Journée du {day:%d/%m/%Y} — {len(self._rows)} agent(s) attendu(s)"
        )
        self._apply_filters()
        self._fill_kpis(missing)

        notes = []
        if without_face:
            notes.append(
                f"{without_face} agent(s) n'ont pas encore de visage enregistré et "
                "ne peuvent donc pas pointer — page Employés, bouton « Visage »."
            )
        if missing:
            notes.append(
                f"{missing} journée(s) close(s) sans pointage de départ attendent "
                "une correction."
            )
        self.hint.setText(
            "  ·  ".join(notes)
            or "Clic droit sur une ligne pour corriger un pointage."
        )

    def _load_services(self, conn) -> None:
        if self.service_filter.count():
            return
        self.service_filter.blockSignals(True)
        self.service_filter.addItem("Tous les services", None)
        for row in ServiceRepository(self.ctx.write).list_active(conn):
            self.service_filter.addItem(row.name, row.uuid)
        self.service_filter.blockSignals(False)

    def _apply_filters(self) -> None:
        text = self.search.text().strip().lower()
        choice = self.status_filter.currentData()

        rows = self._rows
        if text:
            rows = [
                row
                for row in rows
                if text in row.employee_name.lower() or text in row.matricule.lower()
            ]
        if choice == "ANOMALIES":
            rows = [
                row
                for row in rows
                if row.status
                in (
                    DayStatus.INCOMPLETE,
                    DayStatus.ABSENT_UNJUSTIFIED,
                    DayStatus.LATE,
                )
                or row.anomaly
            ]
        elif choice:
            rows = [row for row in rows if row.status.value == choice]

        self._filtered = rows
        self._fill_table()

    def _fill_table(self) -> None:
        self.table.setRowCount(0)
        for row in self._filtered:
            index = self.table.rowCount()
            self.table.insertRow(index)
            self.table.setItem(index, 0, _cell(row.matricule))
            self.table.setItem(index, 1, _cell(row.employee_name))
            self.table.setItem(index, 2, _cell(row.service or "—"))
            self.table.setItem(index, 3, _cell(row.first_in or "—", centre=True))
            self.table.setItem(index, 4, _cell(row.last_out or "—", centre=True))
            self.table.setItem(
                index, 5, _cell(format_duration(row.worked_minutes), centre=True)
            )
            self.table.setItem(
                index,
                6,
                _cell(
                    format_duration(row.late_minutes) if row.late_minutes else "—",
                    centre=True,
                ),
            )
            self.table.setCellWidget(
                index,
                7,
                _centered(StatusPill(row.status.label, _TONES.get(row.status, "neutral"))),
            )

        has_rows = bool(self._filtered)
        self.table.setVisible(has_rows)
        self.empty.setVisible(not has_rows)

    def _fill_kpis(self, missing: int) -> None:
        present = sum(1 for row in self._rows if row.status.counts_as_present)
        late = sum(1 for row in self._rows if row.status is DayStatus.LATE)
        absent = sum(
            1
            for row in self._rows
            if row.status
            in (DayStatus.ABSENT_UNJUSTIFIED, DayStatus.ABSENT_JUSTIFIED)
        )
        incomplete = sum(1 for row in self._rows if row.status is DayStatus.INCOMPLETE)

        self.kpi_present.set_value(str(present), f"sur {len(self._rows)} attendus")
        self.kpi_late.set_value(str(late))
        self.kpi_absent.set_value(str(absent))
        self.kpi_incomplete.set_value(
            str(incomplete), f"{missing} au total" if missing else ""
        )

    # --- Navigation ----------------------------------------------------------

    def _shift_day(self, direction: int) -> None:
        self.date_picker.setDate(self.date_picker.date().addDays(direction))

    def _go_today(self) -> None:
        today = local_today()
        self.date_picker.setDate(QDate(today.year, today.month, today.day))

    def _selected(self) -> DayRow | None:
        index = self.table.currentRow()
        if index < 0 or index >= len(self._filtered):
            return None
        return self._filtered[index]

    # --- Actions -------------------------------------------------------------

    def _row_menu(self, position) -> None:
        row = self._selected()
        if row is None:
            return
        menu = QMenu(self)
        menu.addAction("Voir le détail de la journée…", self._open_detail)
        if self.ctx.can("attendance.correct"):
            menu.addSeparator()
            menu.addAction("Ajouter un pointage oublié…", self._add_missing)
        menu.exec(self.table.viewport().mapToGlobal(position))

    def _open_detail(self) -> None:
        row = self._selected()
        if row is None:
            return
        dialog = DayDetailDialog(self.ctx, row, parent=self)
        dialog.exec()
        if dialog.changed:
            self.refresh()

    def _add_missing(self) -> None:
        row = self._selected()
        dialog = AddPunchDialog(
            self.ctx,
            work_date=self.date_picker.date().toPyDate(),
            employee=row,
            parent=self,
        )
        if dialog.exec():
            self.refresh()


class DayDetailDialog(QDialog):
    """Détail d'une journée : tous les événements, corrigeables un à un."""

    def __init__(self, context: AppContext, row: DayRow, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.row = row
        self.service = AttendanceService(context)
        self.changed = False

        self.setWindowTitle("Détail de la journée")
        self.setMinimumSize(700, 460)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(12)

        title = QLabel(row.employee_name)
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        subtitle = QLabel(
            f"{row.matricule} · {row.service or 'sans service'} · "
            f"journée du {_fr(row.work_date)}"
        )
        subtitle.setObjectName("PageSubtitle")
        layout.addWidget(subtitle)

        self.events_table = QTableWidget(0, 5)
        self.events_table.setHorizontalHeaderLabels(
            ("Heure", "Type", "Méthode", "État", "Note")
        )
        self.events_table.verticalHeader().setVisible(False)
        self.events_table.setShowGrid(False)
        self.events_table.setAlternatingRowColors(True)
        self.events_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.events_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.events_table.horizontalHeader().setSectionResizeMode(
            4, QHeaderView.ResizeMode.Stretch
        )
        layout.addWidget(self.events_table, 1)

        self.empty = EmptyState(
            "Aucun pointage ce jour-là",
            "Utilisez « Ajouter un pointage oublié » pour régulariser.",
        )
        layout.addWidget(self.empty)

        layout.addWidget(separator())
        buttons = QHBoxLayout()
        if context.can("attendance.correct"):
            buttons.addWidget(ghost_button("Corriger l'heure…", self._correct))
            buttons.addWidget(ghost_button("Annuler ce pointage…", self._cancel_event))
        buttons.addStretch()
        buttons.addWidget(primary_button("Fermer", self.accept))
        layout.addLayout(buttons)

        self._load()

    def _load(self) -> None:
        with connection() as conn:
            self._events = self.service.events_of(conn, self.row.employee_uuid, self.row.work_date)

        self.events_table.setRowCount(0)
        for event in self._events:
            index = self.events_table.rowCount()
            self.events_table.insertRow(index)
            self.events_table.setItem(index, 0, _cell(_hhmm(event.local_time)))
            self.events_table.setItem(index, 1, _cell(PunchType(event.event_type).label))
            self.events_table.setItem(index, 2, _cell(_method_label(event.method)))
            self.events_table.setItem(index, 3, _cell(_status_label(event.status)))
            self.events_table.setItem(
                index, 4, _cell(event.correction_reason or event.anomaly_note or "")
            )

        has_rows = bool(self._events)
        self.events_table.setVisible(has_rows)
        self.empty.setVisible(not has_rows)

    def _selected_event(self):
        index = self.events_table.currentRow()
        if index < 0 or index >= len(self._events):
            return None
        return self._events[index]

    def _correct(self) -> None:
        event = self._selected_event()
        if event is None:
            notify(self, "Sélectionnez d'abord un pointage.", "warning")
            return

        dialog = _CorrectionDialog(
            "Corriger l'heure du pointage",
            current=_hhmm(event.local_time),
            parent=self,
        )
        if not dialog.exec():
            return

        moment = datetime.combine(
            date.fromisoformat(self.row.work_date), dialog.new_time()
        )
        try:
            with transaction() as conn:
                self.service.correct(
                    conn,
                    event_uuid=event.uuid,
                    new_time=moment,
                    justification=dialog.justification(),
                )
        except (ValueError, PermissionError) as error:
            notify(self, str(error), "error")
            return

        self.changed = True
        notify(self, "Pointage corrigé.", "success")
        self._load()

    def _cancel_event(self) -> None:
        event = self._selected_event()
        if event is None:
            notify(self, "Sélectionnez d'abord un pointage.", "warning")
            return

        dialog = _CorrectionDialog(
            "Annuler ce pointage", current=None, parent=self
        )
        if not dialog.exec():
            return

        try:
            with transaction() as conn:
                self.service.cancel(conn, event.uuid, dialog.justification())
        except (ValueError, PermissionError) as error:
            notify(self, str(error), "error")
            return

        self.changed = True
        notify(self, "Pointage annulé.", "warning")
        self._load()


class AddPunchDialog(QDialog):
    """Ajout d'un pointage oublié (H12)."""

    def __init__(
        self,
        context: AppContext,
        *,
        work_date: date,
        employee: DayRow | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctx = context
        self.service = AttendanceService(context)
        self.work_date = work_date

        self.setWindowTitle("Ajouter un pointage oublié")
        self.setMinimumWidth(520)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(11)

        title = QLabel("Pointage oublié")
        title.setObjectName("PageTitle")
        layout.addWidget(title)

        note = QLabel(
            "L'application n'invente jamais une heure de pointage. "
            "Saisissez celle que vous constatez, et expliquez sur quelle base."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        layout.addWidget(note)

        layout.addWidget(_label("Agent"))
        self.employee = QComboBox()
        layout.addWidget(self.employee)

        row = QHBoxLayout()
        left = QVBoxLayout()
        left.addWidget(_label("Journée"))
        self.date_picker = DatePicker(
            QDate(work_date.year, work_date.month, work_date.day)
        )
        self.date_picker.setCalendarPopup(True)
        self.date_picker.setDisplayFormat("dd/MM/yyyy")
        left.addWidget(self.date_picker)
        row.addLayout(left)

        middle = QVBoxLayout()
        middle.addWidget(_label("Type"))
        self.event_type = QComboBox()
        for value in (
            PunchType.IN,
            PunchType.BREAK_OUT,
            PunchType.BREAK_IN,
            PunchType.TEMP_OUT,
            PunchType.RETURN,
            PunchType.OUT,
        ):
            self.event_type.addItem(value.label, value.value)
        middle.addWidget(self.event_type)
        row.addLayout(middle)

        right = QVBoxLayout()
        right.addWidget(_label("Heure"))
        self.time_picker = QTimeEdit()
        self.time_picker.setDisplayFormat("HH:mm")
        self.time_picker.setTime(self.time_picker.time().fromString("08:00", "HH:mm"))
        right.addWidget(self.time_picker)
        row.addLayout(right)
        layout.addLayout(row)

        layout.addWidget(
            _label(
                "Justification (obligatoire, "
                f"{MIN_JUSTIFICATION_LENGTH} caractères minimum)"
            )
        )
        self.justification = QPlainTextEdit()
        self.justification.setPlaceholderText(
            "Ex : badge oublié à la maison, arrivée constatée par le chef de service."
        )
        self.justification.setMaximumHeight(80)
        layout.addWidget(self.justification)

        self.error = QLabel()
        self.error.setObjectName("FieldError")
        self.error.setWordWrap(True)
        self.error.setVisible(False)
        layout.addWidget(self.error)

        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        buttons.addWidget(primary_button("Enregistrer", self._submit))
        layout.addLayout(buttons)

        self._load(employee)

    def _load(self, preselected: DayRow | None) -> None:
        from cscom.core.enums import EmployeeStatus
        from cscom.data.repositories.employee_repo import EmployeeRepository

        with connection() as conn:
            for row in EmployeeRepository(self.ctx.write).search(
                conn, statuses=[EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE]
            ):
                self.employee.addItem(
                    f"{row.last_name.upper()} {row.first_name} ({row.matricule})",
                    row.uuid,
                )
        if preselected is not None:
            index = self.employee.findData(preselected.employee_uuid)
            if index >= 0:
                self.employee.setCurrentIndex(index)

    def _submit(self) -> None:
        employee_uuid = self.employee.currentData()
        if not employee_uuid:
            self.error.setText("Choisissez un agent.")
            self.error.setVisible(True)
            return

        work_date = self.date_picker.date().toPyDate()
        chosen = self.time_picker.time()
        moment = datetime.combine(work_date, time(chosen.hour(), chosen.minute()))

        try:
            with transaction() as conn:
                self.service.add_missing(
                    conn,
                    employee_uuid=employee_uuid,
                    work_date=work_date.isoformat(),
                    event_type=PunchType(self.event_type.currentData()),
                    moment=moment,
                    justification=self.justification.toPlainText(),
                )
        except (ValueError, PermissionError) as error:
            self.error.setText(str(error))
            self.error.setVisible(True)
            return

        notify(self.parent() or self, "Pointage ajouté.", "success")
        self.accept()


class _CorrectionDialog(QDialog):
    """Saisie d'une nouvelle heure et de la justification."""

    def __init__(self, title: str, *, current: str | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(460)
        self.setObjectName("Root")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(10)

        heading = QLabel(title)
        heading.setObjectName("PageTitle")
        layout.addWidget(heading)

        note = QLabel(
            "Le pointage d'origine est conservé : cette correction s'ajoute et "
            "le remplace. La justification apparaîtra au journal des actions."
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        layout.addWidget(note)

        self.time_picker: QTimeEdit | None = None
        if current is not None:
            layout.addWidget(_label(f"Nouvelle heure (actuellement {current})"))
            self.time_picker = QTimeEdit()
            self.time_picker.setDisplayFormat("HH:mm")
            self.time_picker.setTime(
                self.time_picker.time().fromString(current, "HH:mm")
            )
            layout.addWidget(self.time_picker)

        layout.addWidget(
            _label(f"Justification (obligatoire, {MIN_JUSTIFICATION_LENGTH} caractères minimum)")
        )
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText(
            "Ex : erreur de manipulation constatée, heure confirmée par le registre papier."
        )
        self.text.setMinimumHeight(84)
        layout.addWidget(self.text)

        self.error = QLabel()
        self.error.setObjectName("FieldError")
        self.error.setWordWrap(True)
        self.error.setVisible(False)
        layout.addWidget(self.error)

        buttons = QHBoxLayout()
        buttons.addStretch()
        buttons.addWidget(ghost_button("Annuler", self.reject))
        buttons.addWidget(primary_button("Confirmer", self._validate))
        layout.addLayout(buttons)

    def _validate(self) -> None:
        if len(self.text.toPlainText().strip()) < MIN_JUSTIFICATION_LENGTH:
            self.error.setText(
                "La justification est obligatoire et doit être explicite "
                f"({MIN_JUSTIFICATION_LENGTH} caractères minimum)."
            )
            self.error.setVisible(True)
            return
        self.accept()

    def new_time(self) -> time:
        if self.time_picker is None:
            return time(0, 0)
        chosen = self.time_picker.time()
        return time(chosen.hour(), chosen.minute())

    def justification(self) -> str:
        return self.text.toPlainText().strip()


# --- Utilitaires --------------------------------------------------------------

def _cell(text: str, *, centre: bool = False) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    if centre:
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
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


def _hhmm(local_time: str | None) -> str:
    if not local_time:
        return "—"
    try:
        return datetime.fromisoformat(local_time).strftime("%H:%M")
    except ValueError:
        return str(local_time)


def _fr(iso: str) -> str:
    try:
        return date.fromisoformat(iso).strftime("%d/%m/%Y")
    except (ValueError, TypeError):
        return str(iso)


def _method_label(method: str) -> str:
    return {
        "QR_FACE": "Badge + visage",
        "QR_ONLY": "Badge seul",
        "FACE_ONLY": "Visage seul",
        "MANUAL": "Saisie manuelle",
        "IMPORT": "Import",
        "AUTO_CLOSE": "Clôture automatique",
    }.get(method, method)


def _status_label(status: str) -> str:
    return {
        "VALID": "Valide",
        "REJECTED": "Refusé",
        "SUPERSEDED": "Remplacé",
        "CANCELLED": "Annulé",
    }.get(status, status)

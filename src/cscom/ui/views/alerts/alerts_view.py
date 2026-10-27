"""Alertes : situations détectées qui attendent une décision.

Les règles sont réévaluées à chaque ouverture de l'écran. Une alerte se traite
(« voici ce que j'ai fait ») ou s'écarte (« voici pourquoi elle est sans
objet ») — dans les deux cas avec une note, qui part au journal. Une alerte
qu'on peut faire disparaître d'un clic sans rien dire finit par être cliquée
sans être lue.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy.engine import Row

from cscom.core.clock import parse_iso
from cscom.core.enums import Severity
from cscom.data.database import connection, transaction
from cscom.services.alert_service import AlertService
from cscom.services.context import AppContext
from cscom.ui.widgets.common import (
    Card,
    EmptyState,
    KpiCard,
    StatusPill,
    ghost_button,
    notify,
    primary_button,
)

_TONES = {
    Severity.CRITICAL: "danger",
    Severity.ERROR: "danger",
    Severity.WARNING: "warning",
    Severity.INFO: "primary",
    Severity.DEBUG: "neutral",
}

_SEVERITY_LABELS = {
    Severity.CRITICAL: "Critique",
    Severity.ERROR: "Erreur",
    Severity.WARNING: "À surveiller",
    Severity.INFO: "Information",
    Severity.DEBUG: "Technique",
}

_COLUMNS = ("Gravité", "Situation", "Agent", "Détectée le", "État")


class AlertsView(QWidget):
    """Page « Alertes »."""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.service = AlertService(context)
        self._rows: list[Row] = []
        self._filtered: list[Row] = []
        self._names: dict[str, str] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(16)

        layout.addLayout(self._build_header())
        layout.addLayout(self._build_kpis())
        layout.addWidget(self._build_toolbar())
        layout.addWidget(self._build_table(), 1)
        layout.addWidget(self._build_detail())

        self.refresh()

    # --- Construction --------------------------------------------------------

    def _build_header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel("Alertes")
        title.setObjectName("PageTitle")
        self.subtitle = QLabel(
            "Retards répétés, absences non justifiées, pointages incomplets."
        )
        self.subtitle.setObjectName("PageSubtitle")
        titles.addWidget(title)
        titles.addWidget(self.subtitle)
        row.addLayout(titles)
        row.addStretch()
        row.addWidget(ghost_button("Réévaluer maintenant", self._reevaluate))
        return row

    def _build_kpis(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(14)
        self.kpi_critical = KpiCard("Critiques", "—")
        self.kpi_warning = KpiCard("À surveiller", "—")
        self.kpi_info = KpiCard("Informations", "—")
        self.kpi_new = KpiCard("Jamais consultées", "—")
        for card in (self.kpi_critical, self.kpi_warning, self.kpi_info, self.kpi_new):
            row.addWidget(card)
        return row

    def _build_toolbar(self) -> QWidget:
        card = Card(padding=14)
        row = QHBoxLayout()
        row.setSpacing(10)

        row.addWidget(QLabel("Gravité"))
        self.severity_filter = QComboBox()
        self.severity_filter.setMinimumWidth(170)
        self.severity_filter.addItem("Toutes", None)
        for severity in (Severity.CRITICAL, Severity.WARNING, Severity.INFO):
            self.severity_filter.addItem(_SEVERITY_LABELS[severity], severity.value)
        self.severity_filter.currentIndexChanged.connect(self._apply_filters)
        row.addWidget(self.severity_filter)

        row.addStretch()
        self.count_label = QLabel()
        self.count_label.setObjectName("Muted")
        row.addWidget(self.count_label)

        card.body().addLayout(row)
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
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.itemSelectionChanged.connect(self._show_detail)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 130)
        for index in (2, 3, 4):
            header.setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)

        wrapper = Card(padding=0)
        wrapper.body().setContentsMargins(0, 0, 0, 0)
        wrapper.body().addWidget(self.table)

        self.empty = EmptyState(
            "Aucune alerte",
            "Rien ne demande votre attention pour le moment.",
        )
        wrapper.body().addWidget(self.empty)
        return wrapper

    def _build_detail(self) -> QWidget:
        card = Card(padding=16)
        body = card.body()

        self.detail_title = QLabel("Sélectionnez une alerte")
        self.detail_title.setObjectName("CardTitle")
        body.addWidget(self.detail_title)

        self.detail_message = QLabel()
        self.detail_message.setObjectName("Muted")
        self.detail_message.setWordWrap(True)
        body.addWidget(self.detail_message)

        buttons = QHBoxLayout()
        buttons.addStretch()
        if self.ctx.can("alert.acknowledge"):
            self.dismiss_button = ghost_button("Écarter…", self._dismiss)
            buttons.addWidget(self.dismiss_button)
            self.action_button = primary_button("Marquer comme traitée…", self._close)
            buttons.addWidget(self.action_button)
        body.addLayout(buttons)
        return card

    # --- Données -------------------------------------------------------------

    def refresh(self) -> None:
        from cscom.data.repositories.employee_repo import EmployeeRepository

        with transaction() as conn:
            self.service.evaluate(conn)

        with connection() as conn:
            self._rows = self.service.alerts.open_alerts(conn)
            self._names = {
                row.uuid: f"{row.last_name.upper()} {row.first_name}"
                for row in EmployeeRepository(self.ctx.write).search(conn)
            }

        self._apply_filters()
        self._fill_kpis()

    def _apply_filters(self) -> None:
        choice = self.severity_filter.currentData()
        self._filtered = [
            row for row in self._rows if choice is None or row.severity == choice
        ]
        self._fill_table()

    def _fill_table(self) -> None:
        self.table.setRowCount(0)
        for row in self._filtered:
            index = self.table.rowCount()
            self.table.insertRow(index)

            severity = Severity(row.severity)
            self.table.setCellWidget(
                index,
                0,
                _centered(
                    StatusPill(_SEVERITY_LABELS[severity], _TONES.get(severity, "neutral"))
                ),
            )
            self.table.setItem(index, 1, _cell(row.title))
            self.table.setItem(
                index, 2, _cell(self._names.get(row.employee_uuid or "", "—"))
            )
            self.table.setItem(index, 3, _cell(_when(row.created_at)))
            self.table.setItem(
                index,
                4,
                _cell("Nouvelle" if row.status == "NEW" else "Vue", centre=True),
            )

        has_rows = bool(self._filtered)
        self.table.setVisible(has_rows)
        self.empty.setVisible(not has_rows)
        self.count_label.setText(
            f"{len(self._filtered)} alerte(s) affichée(s)" if has_rows else ""
        )

    def _fill_kpis(self) -> None:
        counts = {severity: 0 for severity in Severity}
        for row in self._rows:
            counts[Severity(row.severity)] += 1
        never_seen = sum(1 for row in self._rows if row.status == "NEW")

        self.kpi_critical.set_value(str(counts[Severity.CRITICAL]))
        self.kpi_warning.set_value(str(counts[Severity.WARNING]))
        self.kpi_info.set_value(str(counts[Severity.INFO]))
        self.kpi_new.set_value(str(never_seen))

    # --- Sélection -----------------------------------------------------------

    def _selected(self) -> Row | None:
        index = self.table.currentRow()
        if index < 0 or index >= len(self._filtered):
            return None
        return self._filtered[index]

    def _show_detail(self) -> None:
        row = self._selected()
        if row is None:
            self.detail_title.setText("Sélectionnez une alerte")
            self.detail_message.setText("")
            return

        self.detail_title.setText(row.title)
        self.detail_message.setText(row.message)

        # Consulter une alerte suffit à la marquer comme vue : redemander un
        # clic supplémentaire n'apporterait rien.
        if row.status == "NEW" and self.ctx.can("alert.acknowledge"):
            with transaction() as conn:
                self.service.acknowledge(conn, row.uuid)

    # --- Actions -------------------------------------------------------------

    def _reevaluate(self) -> None:
        with transaction() as conn:
            created = self.service.evaluate(conn)
        self.refresh()
        notify(
            self,
            f"{created} nouvelle(s) alerte(s)." if created else "Aucune situation nouvelle.",
            "warning" if created else "success",
        )

    def _close(self) -> None:
        self._decide(
            "Marquer l'alerte comme traitée",
            "Décrivez ce qui a été fait. Cette note part au journal des actions.",
            self.service.close,
            "Alerte traitée.",
        )

    def _dismiss(self) -> None:
        self._decide(
            "Écarter l'alerte",
            "Expliquez pourquoi cette alerte est sans objet.",
            self.service.dismiss,
            "Alerte écartée.",
        )

    def _decide(self, title: str, hint: str, handler, success: str) -> None:
        row = self._selected()
        if row is None:
            notify(self, "Sélectionnez d'abord une alerte.", "warning")
            return

        dialog = _NoteDialog(title, hint, parent=self)
        if not dialog.exec():
            return

        try:
            with transaction() as conn:
                handler(conn, row.uuid, dialog.note())
        except (ValueError, PermissionError) as error:
            notify(self, str(error), "error")
            return

        notify(self, success, "success")
        self.refresh()


class _NoteDialog(QDialog):
    def __init__(self, title: str, hint: str, parent: QWidget | None = None) -> None:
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
            self.error.setText("Une note est obligatoire.")
            self.error.setVisible(True)
            return
        self.accept()

    def note(self) -> str:
        return self.text.toPlainText().strip()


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


def _when(iso: str | None) -> str:
    moment = parse_iso(iso)
    if moment is None:
        return "—"
    from cscom.core.clock import to_local

    return to_local(moment).strftime("%d/%m/%Y à %H:%M")

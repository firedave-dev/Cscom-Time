"""Rapports : choisir une période, produire le document.

Trois documents pour trois usages. L'écran les présente comme tels — « à qui
sert ce papier » — plutôt que par leur nom technique.
"""

from __future__ import annotations

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from cscom.core.clock import local_today
from cscom.data.database import connection
from cscom.data.repositories.attendance_repo import AttendanceDayRepository
from cscom.data.repositories.employee_repo import EmployeeRepository, ServiceRepository
from cscom.reports.charts import chart_factory
from cscom.reports.pdf.attendance_reports import (
    render_centre_report,
    render_employee_sheet,
    render_period_summary,
)
from cscom.services.context import AppContext
from cscom.services.stats_service import Period, StatsService
from cscom.ui.dialogs.badge_dialog import _open_file
from cscom.ui.widgets.common import Card, ghost_button, notify, primary_button
from cscom.ui.widgets.date_picker import DatePicker, link_range


class ReportsView(QWidget):
    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.service = StatsService(context)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(16)

        header = QVBoxLayout()
        header.setSpacing(2)
        title = QLabel("Rapports")
        title.setObjectName("PageTitle")
        subtitle = QLabel(
            "Documents officiels en-têtés, prêts à signer et à archiver."
        )
        subtitle.setObjectName("PageSubtitle")
        header.addWidget(title)
        header.addWidget(subtitle)
        layout.addLayout(header)

        layout.addWidget(self._build_period_card())
        layout.addWidget(self._build_documents_card())
        layout.addStretch()

        self.refresh()

    # --- Construction --------------------------------------------------------

    def _build_period_card(self) -> QWidget:
        card = Card()
        card.add_title("Période", "Les dates s'ajustent au choix, et restent modifiables.")

        controls = QVBoxLayout()
        controls.setSpacing(8)
        dates = QHBoxLayout()
        dates.setSpacing(8)

        self.period = QComboBox()
        for value in Period:
            self.period.addItem(value.label, value.value)
        self.period.setCurrentIndex(2)  # Mois
        self.period.currentIndexChanged.connect(self._apply_period)
        dates.addWidget(self.period, 1)

        dates.addWidget(QLabel("Du"))
        self.start = DatePicker(QDate.currentDate())
        self.start.setCalendarPopup(True)
        self.start.setDisplayFormat("dd/MM/yyyy")
        self.start.setMinimumWidth(140)
        dates.addWidget(self.start)

        dates.addWidget(QLabel("Au"))
        self.end = DatePicker(QDate.currentDate())
        self.end.setCalendarPopup(True)
        self.end.setDisplayFormat("dd/MM/yyyy")
        self.end.setMinimumWidth(140)
        dates.addWidget(self.end)
        link_range(self.start, self.end)
        dates.addStretch()
        controls.addLayout(dates)

        service_row = QHBoxLayout()
        service_row.addWidget(QLabel("Service"))
        self.service_filter = QComboBox()
        self.service_filter.setMinimumWidth(150)
        service_row.addWidget(self.service_filter, 1)
        controls.addLayout(service_row)

        card.body().addLayout(controls)
        self._apply_period()
        return card

    def _build_documents_card(self) -> QWidget:
        card = Card()
        card.add_title("Documents disponibles")
        body = card.body()

        body.addLayout(
            self._document_row(
                "Fiche de présence individuelle",
                "Le détail jour par jour d'un agent. À remettre en cas de contestation.",
                self._employee_sheet,
                with_employee=True,
            )
        )
        body.addLayout(
            self._document_row(
                "Synthèse de présence",
                "Un tableau récapitulatif de tout le personnel sur la période.",
                self._period_summary,
            )
        )
        body.addLayout(
            self._document_row(
                "Rapport d'activité du centre",
                "Chiffres clés, graphiques et situations à traiter. Pour la direction.",
                self._centre_report,
            )
        )
        return card

    def _document_row(
        self, title: str, description: str, handler, *, with_employee: bool = False
    ) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(14)

        texts = QVBoxLayout()
        texts.setSpacing(1)
        heading = QLabel(title)
        heading.setObjectName("CardTitle")
        heading.setWordWrap(True)
        note = QLabel(description)
        note.setObjectName("Muted")
        note.setWordWrap(True)
        texts.addWidget(heading)
        texts.addWidget(note)
        row.addLayout(texts, 1)

        if with_employee:
            self.employee_picker = QComboBox()
            self.employee_picker.setMinimumWidth(170)
            row.addWidget(self.employee_picker)

        button = (
            primary_button("Générer", handler)
            if not with_employee
            else ghost_button("Générer", handler)
        )
        button.setMinimumWidth(96)
        row.addWidget(button, alignment=Qt.AlignmentFlag.AlignVCenter)
        return row

    # --- Données -------------------------------------------------------------

    def refresh(self) -> None:
        if self.service_filter.count():
            return
        with connection() as conn:
            self.service_filter.addItem("Tous les services", None)
            for row in ServiceRepository(self.ctx.write).list_active(conn):
                self.service_filter.addItem(row.name, row.uuid)
            for employee in EmployeeRepository(self.ctx.write).search(conn):
                self.employee_picker.addItem(
                    f"{employee.last_name.upper()} {employee.first_name}", employee.uuid
                )

    def _apply_period(self) -> None:
        period = Period(self.period.currentData())
        start, end = period.bounds(local_today())
        self.start.setDate(QDate(start.year, start.month, start.day))
        self.end.setDate(QDate(end.year, end.month, end.day))

    def _bounds(self):
        start = self.start.date().toPyDate()
        end = self.end.date().toPyDate()
        return start, end

    def _period_label(self) -> str:
        start, end = self._bounds()
        return f"du {start:%d/%m/%Y} au {end:%d/%m/%Y}"

    # --- Génération ----------------------------------------------------------

    def _employee_sheet(self) -> None:
        if not self.ctx.can("report.export_pdf"):
            notify(self, "Vous n'avez pas l'autorisation de générer un rapport.", "error")
            return

        employee_uuid = self.employee_picker.currentData()
        if not employee_uuid:
            notify(self, "Choisissez d'abord un agent.", "warning")
            return

        start, end = self._bounds()
        with connection() as conn:
            employee = EmployeeRepository(self.ctx.write).detail(conn, employee_uuid)
            stats = self.service.for_employee(conn, employee, start, end)
            days = AttendanceDayRepository(self.ctx.device.uuid).for_employee(
                conn, employee_uuid, start.isoformat(), end.isoformat()
            )

        self._produce(
            lambda: render_employee_sheet(stats, days, self._period_label())
        )

    def _period_summary(self) -> None:
        if not self.ctx.can("report.export_pdf"):
            notify(self, "Vous n'avez pas l'autorisation de générer un rapport.", "error")
            return

        start, end = self._bounds()
        with connection() as conn:
            stats = self.service.for_centre(
                conn, start, end, service_uuid=self.service_filter.currentData()
            )

        self._produce(
            lambda: render_period_summary(
                stats,
                self._period_label(),
                service_label=self.service_filter.currentText(),
            )
        )

    def _centre_report(self) -> None:
        if not self.ctx.can("report.export_pdf"):
            notify(self, "Vous n'avez pas l'autorisation de générer un rapport.", "error")
            return

        start, end = self._bounds()
        with connection() as conn:
            stats = self.service.for_centre(conn, start, end)
            series = self.service.daily_series(conn, start, end)

        charts = []
        try:
            charts.append(chart_factory.attendance_trend(series))
            charts.append(chart_factory.service_comparison(stats.by_service))
        except Exception:  # pragma: no cover - le rapport reste utile sans courbe
            charts = []

        self._produce(
            lambda: render_centre_report(stats, self._period_label(), charts=charts)
        )

    def _produce(self, factory) -> None:
        try:
            path = factory()
        except Exception as error:  # pragma: no cover - dépend du disque
            notify(self, f"Impossible de créer le document : {error}", "error")
            return
        _open_file(path)
        notify(self, "Document généré.", "success")

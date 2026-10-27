"""Tableau de bord : l'état du centre aujourd'hui, en un écran.

Ce que la direction veut savoir en arrivant le matin : qui est là, qui manque,
et ce qui attend une décision. Le reste est à un clic.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from cscom.core.clock import local_now, local_today
from cscom.core.rules.attendance_rules import format_duration
from cscom.data.database import connection
from cscom.reports.charts import chart_factory
from cscom.services.context import AppContext
from cscom.services.stats_service import Period, StatsService
from cscom.ui.widgets.common import Card, EmptyState, KpiCard


class DashboardView(QWidget):
    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.service = StatsService(context)
        self._chart_path = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(16)

        header = QVBoxLayout()
        header.setSpacing(2)
        title = QLabel("Tableau de bord")
        title.setObjectName("PageTitle")
        self.subtitle = QLabel()
        self.subtitle.setObjectName("PageSubtitle")
        header.addWidget(title)
        header.addWidget(self.subtitle)
        layout.addLayout(header)

        layout.addLayout(self._build_today())
        layout.addWidget(self._build_chart(), 1)
        layout.addLayout(self._build_month())

        self.refresh()

    def _build_today(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(14)
        self.kpi_present = KpiCard("Présents aujourd'hui", "—")
        self.kpi_late = KpiCard("En retard", "—")
        self.kpi_absent = KpiCard("Absents", "—")
        self.kpi_leave = KpiCard("En congé", "—")
        self.kpi_todo = KpiCard("À traiter", "—")
        for card in (
            self.kpi_present,
            self.kpi_late,
            self.kpi_absent,
            self.kpi_leave,
            self.kpi_todo,
        ):
            row.addWidget(card)
        return row

    def _build_chart(self) -> QWidget:
        card = Card()
        card.add_title(
            "Tendance de présence", "Trente derniers jours, tous services confondus."
        )
        self.chart = QLabel()
        self.chart.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.chart.setMinimumHeight(260)
        card.body().addWidget(self.chart)

        self.chart_empty = EmptyState(
            "Pas encore de données",
            "La courbe apparaîtra dès les premiers jours de pointage.",
        )
        card.body().addWidget(self.chart_empty)
        return card

    def _build_month(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(14)
        self.kpi_rate = KpiCard("Taux de présence du mois", "—")
        self.kpi_late_total = KpiCard("Retards cumulés du mois", "—")
        self.kpi_unjustified = KpiCard("Absences non justifiées", "—")
        self.kpi_headcount = KpiCard("Effectif", "—")
        for card in (
            self.kpi_rate,
            self.kpi_late_total,
            self.kpi_unjustified,
            self.kpi_headcount,
        ):
            row.addWidget(card)
        return row

    # --- Données -------------------------------------------------------------

    def refresh(self) -> None:
        today = local_today()
        month_start, month_end = Period.MONTH.bounds(today)
        trend_start = _minus_days(today, 30)

        with connection() as conn:
            snapshot = self.service.today_snapshot(conn)
            month = self.service.for_centre(conn, month_start, month_end)
            series = self.service.daily_series(conn, trend_start, today)

        self.subtitle.setText(
            local_now().strftime("%A %d %B %Y").capitalize()
            + f" — {month.headcount} agent(s) en activité"
        )

        self.kpi_present.set_value(
            str(snapshot["present"]), f"sur {snapshot['expected']} attendus"
        )
        self.kpi_late.set_value(str(snapshot["late"]))
        self.kpi_absent.set_value(str(snapshot["absent"]))
        self.kpi_leave.set_value(str(snapshot["leave"]))
        self.kpi_todo.set_value(
            str(month.pending_leaves + month.open_incidents),
            "congés et incidents",
        )

        self.kpi_rate.set_value(f"{month.attendance_rate:.0f} %")
        self.kpi_late_total.set_value(format_duration(month.total_late_minutes))
        self.kpi_unjustified.set_value(str(month.total_unjustified))
        self.kpi_headcount.set_value(str(month.headcount))

        self._draw_chart(series)

    def _draw_chart(self, series) -> None:
        if not series:
            self.chart.setVisible(False)
            self.chart_empty.setVisible(True)
            return

        self.chart.setVisible(True)
        self.chart_empty.setVisible(False)
        try:
            path = chart_factory.attendance_trend(series)
        except Exception:  # pragma: no cover - dépend de matplotlib
            self.chart.setVisible(False)
            self.chart_empty.setVisible(True)
            return

        self._chart_path = path
        pixmap = chart_factory.to_pixmap(path)
        self.chart.setPixmap(
            pixmap.scaledToWidth(
                max(600, self.width() - 120), Qt.TransformationMode.SmoothTransformation
            )
        )


def _minus_days(day, count: int):
    from datetime import timedelta

    return day - timedelta(days=count)

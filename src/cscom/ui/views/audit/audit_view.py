"""Journal des actions : qui a fait quoi, quand, et pourquoi.

C'est l'écran qui rend la traçabilité utilisable. Un journal qu'on ne peut pas
filtrer est un journal qu'on ne consulte jamais — la recherche porte donc sur
le texte du message, qui est rédigé en français et contient les noms.

L'administration voit le journal métier. Le détail technique (contenu avant /
après, traces d'erreur) est réservé au compte développeur : ce sont deux
publics et deux besoins différents.
"""

from __future__ import annotations

import json

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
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

from cscom.core.clock import parse_iso, to_local
from cscom.core.enums import AuditCategory, Severity
from cscom.data.database import connection
from cscom.data.repositories.audit_repo import AuditRepository
from cscom.services.context import AppContext
from cscom.ui.formatting import format_display_datetime
from cscom.ui.widgets.common import (
    Card,
    EmptyState,
    KpiCard,
    ResponsiveCardGrid,
    SearchField,
    StatusPill,
    ghost_button,
    notify,
)
from cscom.ui.widgets.date_picker import DatePicker, link_range

_CATEGORY_LABELS = {
    AuditCategory.AUTH: "Connexions",
    AuditCategory.PUNCH: "Pointages",
    AuditCategory.EMPLOYEE: "Employés",
    AuditCategory.LEAVE: "Congés",
    AuditCategory.SHIFT: "Gardes",
    AuditCategory.CORRECTION: "Corrections",
    AuditCategory.REPORT: "Rapports",
    AuditCategory.CONFIG: "Configuration",
    AuditCategory.SYNC: "Synchronisation",
    AuditCategory.SECURITY: "Sécurité",
    AuditCategory.SYSTEM: "Système",
}

_SEVERITY_LABELS = {
    Severity.CRITICAL: "Critique",
    Severity.ERROR: "Erreur",
    Severity.WARNING: "Attention",
    Severity.INFO: "Information",
    Severity.DEBUG: "Technique",
}

_TONES = {
    Severity.CRITICAL: "danger",
    Severity.ERROR: "danger",
    Severity.WARNING: "warning",
    Severity.INFO: "primary",
    Severity.DEBUG: "neutral",
}

_COLUMNS = ("Date et heure", "Gravité", "Catégorie", "Action", "Par", "Poste")
PAGE_SIZE = 200


class AuditView(QWidget):
    """Page « Journal des actions »."""

    def __init__(self, context: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = context
        self.repo = AuditRepository(context.write)
        self._rows: list[Row] = []
        self._offset = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(16)

        layout.addLayout(self._build_header())
        layout.addWidget(self._build_kpis())
        layout.addWidget(self._build_toolbar())
        layout.addWidget(self._build_table(), 1)
        layout.addWidget(self._build_detail())

        self.refresh()

    # --- Construction --------------------------------------------------------

    def _build_header(self) -> QHBoxLayout:
        row = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        title = QLabel("Journal des actions")
        title.setObjectName("PageTitle")
        subtitle = QLabel(
            "Toute action significative est enregistrée, sans exception et sans "
            "possibilité d'effacement."
        )
        subtitle.setObjectName("PageSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        row.addLayout(titles)
        row.addStretch()
        if self.ctx.can("report.export_pdf"):
            row.addWidget(ghost_button("Exporter en CSV", self._export))
        return row

    def _build_kpis(self) -> ResponsiveCardGrid:
        self.kpi_total = KpiCard("Entrées affichées", "—")
        self.kpi_security = KpiCard("Événements de sécurité", "—")
        self.kpi_corrections = KpiCard("Corrections manuelles", "—")
        self.kpi_errors = KpiCard("Erreurs", "—")
        return ResponsiveCardGrid((
            self.kpi_total,
            self.kpi_security,
            self.kpi_corrections,
            self.kpi_errors,
        ))

    def _build_toolbar(self) -> QWidget:
        card = Card(padding=14)

        controls = QVBoxLayout()
        controls.setSpacing(8)
        first = QHBoxLayout()
        first.setSpacing(8)

        self.search = SearchField("Rechercher un nom, une action…")
        self.search.searchTriggered.connect(lambda _: self.refresh())
        first.addWidget(self.search, 1)

        self.category_filter = QComboBox()
        self.category_filter.setMinimumWidth(145)
        self.category_filter.addItem("Toutes les catégories", None)
        for category in AuditCategory:
            self.category_filter.addItem(_CATEGORY_LABELS[category], category.value)
        self.category_filter.currentIndexChanged.connect(self.refresh)
        first.addWidget(self.category_filter, 1)
        controls.addLayout(first)

        second = QHBoxLayout()
        second.setSpacing(8)
        self.severity_filter = QComboBox()
        self.severity_filter.setMinimumWidth(130)
        self.severity_filter.addItem("Toutes gravités", None)
        for severity in (
            Severity.CRITICAL,
            Severity.ERROR,
            Severity.WARNING,
            Severity.INFO,
        ):
            self.severity_filter.addItem(_SEVERITY_LABELS[severity], severity.value)
        self.severity_filter.currentIndexChanged.connect(self.refresh)
        second.addWidget(self.severity_filter, 1)

        second.addWidget(QLabel("Du"))
        self.date_from = DatePicker(QDate.currentDate().addDays(-30))
        self.date_from.setCalendarPopup(True)
        self.date_from.setDisplayFormat("dd/MM/yyyy")
        self.date_from.setMinimumWidth(140)
        self.date_from.dateChanged.connect(lambda _: self.refresh())
        second.addWidget(self.date_from)

        second.addWidget(QLabel("Au"))
        self.date_to = DatePicker(QDate.currentDate())
        self.date_to.setCalendarPopup(True)
        self.date_to.setDisplayFormat("dd/MM/yyyy")
        self.date_to.setMinimumWidth(140)
        self.date_to.dateChanged.connect(lambda _: self.refresh())
        second.addWidget(self.date_to)
        link_range(self.date_from, self.date_to)

        controls.addLayout(second)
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
        self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.itemSelectionChanged.connect(self._show_detail)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for index in (0, 2, 4, 5):
            header.setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 120)

        wrapper = Card(padding=0)
        wrapper.body().setContentsMargins(0, 0, 0, 0)
        wrapper.body().addWidget(self.table)

        self.empty = EmptyState(
            "Aucune entrée",
            "Élargissez la période ou changez les filtres.",
        )
        wrapper.body().addWidget(self.empty)

        pager = QHBoxLayout()
        pager.addStretch()
        self.page_label = QLabel()
        self.page_label.setObjectName("Muted")
        pager.addWidget(self.page_label)
        pager.addWidget(ghost_button("◀ Précédent", lambda: self._page(-1)))
        pager.addWidget(ghost_button("Suivant ▶", lambda: self._page(1)))
        wrapper.body().addLayout(pager)
        return wrapper

    def _build_detail(self) -> QWidget:
        card = Card(padding=16)
        body = card.body()

        self.detail_title = QLabel("Sélectionnez une entrée")
        self.detail_title.setObjectName("CardTitle")
        body.addWidget(self.detail_title)

        self.detail_message = QLabel()
        self.detail_message.setObjectName("Muted")
        self.detail_message.setWordWrap(True)
        body.addWidget(self.detail_message)

        # Le détail technique n'a de sens que pour le compte développeur.
        self.technical = QPlainTextEdit()
        self.technical.setReadOnly(True)
        self.technical.setMaximumHeight(120)
        self.technical.setStyleSheet("font-family: Consolas, monospace; font-size: 11px;")
        self.technical.setVisible(self.ctx.can("audit.view_technical"))
        body.addWidget(self.technical)
        return card

    # --- Données -------------------------------------------------------------

    def refresh(self) -> None:
        self._offset = 0
        self._load()

    def _load(self) -> None:
        category = self.category_filter.currentData()
        severity = self.severity_filter.currentData()

        with connection() as conn:
            self._rows = self.repo.search(
                conn,
                categories=[AuditCategory(category)] if category else None,
                severities=[Severity(severity)] if severity else None,
                date_from=self.date_from.date().toString("yyyy-MM-dd"),
                date_to=self.date_to.date().toString("yyyy-MM-dd"),
                text_query=self.search.text().strip() or None,
                limit=PAGE_SIZE,
                offset=self._offset,
            )

        self._fill_table()
        self._fill_kpis()

    def _fill_table(self) -> None:
        self.table.setRowCount(0)
        for row in self._rows:
            index = self.table.rowCount()
            self.table.insertRow(index)

            self.table.setItem(index, 0, _cell(_when(row.occurred_at)))
            severity = Severity(row.severity)
            self.table.setCellWidget(
                index,
                1,
                _centered(
                    StatusPill(_SEVERITY_LABELS[severity], _TONES.get(severity, "neutral"))
                ),
            )
            self.table.setItem(
                index, 2, _cell(_CATEGORY_LABELS.get(AuditCategory(row.category), row.category))
            )
            self.table.setItem(index, 3, _cell(row.message))
            self.table.setItem(index, 4, _cell(row.username_snapshot or "—"))
            self.table.setItem(index, 5, _cell(row.device_name or "—"))

        has_rows = bool(self._rows)
        self.table.setVisible(has_rows)
        self.empty.setVisible(not has_rows)

        start = self._offset + 1 if has_rows else 0
        self.page_label.setText(
            f"Entrées {start} à {self._offset + len(self._rows)}" if has_rows else ""
        )

    def _fill_kpis(self) -> None:
        security = sum(1 for row in self._rows if row.category == AuditCategory.SECURITY.value)
        corrections = sum(
            1 for row in self._rows if row.category == AuditCategory.CORRECTION.value
        )
        errors = sum(
            1
            for row in self._rows
            if row.severity in (Severity.ERROR.value, Severity.CRITICAL.value)
        )
        self.kpi_total.set_value(str(len(self._rows)))
        self.kpi_security.set_value(str(security))
        self.kpi_corrections.set_value(str(corrections))
        self.kpi_errors.set_value(str(errors))

    def _page(self, direction: int) -> None:
        new_offset = self._offset + direction * PAGE_SIZE
        if new_offset < 0:
            return
        if direction > 0 and len(self._rows) < PAGE_SIZE:
            return  # dernière page déjà atteinte
        self._offset = new_offset
        self._load()

    # --- Détail --------------------------------------------------------------

    def _show_detail(self) -> None:
        index = self.table.currentRow()
        if index < 0 or index >= len(self._rows):
            self.detail_title.setText("Sélectionnez une entrée")
            self.detail_message.setText("")
            self.technical.setPlainText("")
            return

        row = self._rows[index]
        self.detail_title.setText(row.message)

        parts = [f"Action : {row.action}"]
        if row.entity_label:
            parts.append(f"Concerne : {row.entity_label}")
        if row.username_snapshot:
            parts.append(f"Par : {row.username_snapshot} ({row.role_snapshot or '—'})")
        if row.device_name:
            parts.append(f"Poste : {row.device_name}")
        if row.justification:
            parts.append(f"Justification : {row.justification}")
        self.detail_message.setText("  ·  ".join(parts))

        if self.ctx.can("audit.view_technical"):
            self.technical.setPlainText(_pretty_json(row.details_json))

    def _export(self) -> None:
        import csv

        from cscom.config import paths
        from cscom.core.clock import local_now
        from cscom.ui.dialogs.badge_dialog import _open_file

        paths.ensure_directories()
        target = paths.exports_dir() / f"journal-{local_now():%Y%m%d-%H%M%S}.csv"

        try:
            # utf-8-sig : Excel ouvre le fichier avec les bons accents.
            with target.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle, delimiter=";")
                writer.writerow(
                    ["Date", "Gravité", "Catégorie", "Action", "Message",
                     "Par", "Poste", "Justification"]
                )
                for row in self._rows:
                    writer.writerow(
                        [
                            _when(row.occurred_at),
                            _SEVERITY_LABELS.get(Severity(row.severity), row.severity),
                            _CATEGORY_LABELS.get(AuditCategory(row.category), row.category),
                            row.action,
                            row.message,
                            row.username_snapshot or "",
                            row.device_name or "",
                            row.justification or "",
                        ]
                    )
        except OSError as error:
            notify(self, f"Export impossible : {error}", "error")
            return

        _open_file(target)
        notify(self, f"{len(self._rows)} entrée(s) exportée(s).", "success")


# --- Utilitaires --------------------------------------------------------------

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


def _when(iso: str | None) -> str:
    moment = parse_iso(iso)
    if moment is None:
        return "—"
    return format_display_datetime(
        to_local(moment), seconds=True, separator=" à "
    )


def _pretty_json(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        return json.dumps(json.loads(raw), ensure_ascii=False, indent=2)
    except (ValueError, TypeError):
        return raw

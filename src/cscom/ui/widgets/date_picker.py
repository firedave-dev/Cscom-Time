"""Sélecteur de date commun à toute l'application.

Le ``QDateEdit`` brut posait plusieurs problèmes au quotidien :

* le calendrier commençait le dimanche, en anglais selon le poste, avec les
  numéros de semaine et une grille chargée ;
* la molette de la souris changeait la date en survolant le champ pendant le
  défilement d'un formulaire, sans que personne ne s'en aperçoive ;
* une date facultative (« Non renseignée ») ouvrait le calendrier en 1900 ;
* aucun moyen rapide de revenir à aujourd'hui.

``DatePicker`` règle tout cela à un seul endroit.
"""

from __future__ import annotations

from PyQt6.QtCore import QDate, QEvent, QLocale, QObject, Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QTextCharFormat, QWheelEvent
from PyQt6.QtWidgets import (
    QCalendarWidget,
    QDateEdit,
    QHBoxLayout,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

DISPLAY_FORMAT = "dd/MM/yyyy"


class _Calendar(QCalendarWidget):
    """Calendrier à la française : lundi en tête, week-end en couleur, aujourd'hui marqué."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("DateCalendar")
        self.setLocale(QLocale(QLocale.Language.French, QLocale.Country.Mali))
        self.setFirstDayOfWeek(Qt.DayOfWeek.Monday)
        self.setGridVisible(False)
        self.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        self.setHorizontalHeaderFormat(
            QCalendarWidget.HorizontalHeaderFormat.ShortDayNames
        )
        self.setMinimumSize(300, 270)

        weekend = QTextCharFormat()
        weekend.setForeground(QColor("#B45309"))
        for day in (Qt.DayOfWeek.Saturday, Qt.DayOfWeek.Sunday):
            self.setWeekdayTextFormat(day, weekend)
        self._mark_today()

        # Flèches lisibles à la place des icônes du système, souvent minuscules.
        for name, text, tip in (
            ("qt_calendar_prevmonth", "‹", "Mois précédent"),
            ("qt_calendar_nextmonth", "›", "Mois suivant"),
        ):
            button = self.findChild(QToolButton, name)
            if button is not None:
                button.setIcon(QIcon())
                button.setText(text)
                button.setToolTip(tip)

        self._add_today_button()

    def _mark_today(self) -> None:
        today = QTextCharFormat()
        today.setFontWeight(QFont.Weight.Bold)
        today.setForeground(QColor("#0B6FB8"))
        today.setFontUnderline(True)
        self.setDateTextFormat(QDate.currentDate(), today)

    def _add_today_button(self) -> None:
        """Bouton « Aujourd'hui » sous la grille : le geste le plus fréquent."""
        layout = self.layout()
        if not isinstance(layout, QVBoxLayout):
            return
        bar = QWidget()
        bar.setObjectName("DateCalendarFooter")
        row = QHBoxLayout(bar)
        row.setContentsMargins(8, 4, 8, 6)
        row.addStretch()
        button = QPushButton("Aujourd'hui")
        button.setObjectName("DateTodayButton")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(self._pick_today)
        row.addWidget(button)
        layout.addWidget(bar)

    def _pick_today(self) -> None:
        today = QDate.currentDate()
        if self.minimumDate() <= today <= self.maximumDate():
            self.setSelectedDate(today)
            # Même effet qu'un clic sur la case : le champ se met à jour et
            # la fenêtre du calendrier se referme.
            self.clicked.emit(today)
            self.activated.emit(today)


class DatePicker(QDateEdit):
    """Champ de date avec calendrier, au format jj/mm/aaaa.

    ``optional=True`` : la date peut rester vide (« Non renseignée »). Le
    calendrier s'ouvre alors sur ``open_on`` (aujourd'hui par défaut) au lieu
    du 1er janvier 1900.
    """

    EMPTY = QDate(1900, 1, 1)

    def __init__(
        self,
        date: QDate | None = None,
        parent: QWidget | None = None,
        *,
        optional: bool = False,
        empty_text: str = "Non renseignée",
        open_on: QDate | None = None,
    ) -> None:
        super().__init__(parent)
        self._optional = optional
        self._open_on = open_on
        self.setCalendarPopup(True)
        self.setDisplayFormat(DISPLAY_FORMAT)
        self.setCalendarWidget(_Calendar(self))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumWidth(140)
        self.setToolTip("Saisissez la date (jj/mm/aaaa) ou cliquez pour le calendrier.")
        if optional:
            self.setMinimumDate(self.EMPTY)
            self.setMaximumDate(QDate(2100, 12, 31))
            self.setSpecialValueText(empty_text)
            self.setDate(date if date is not None else self.EMPTY)
        else:
            self.setDate(date if date is not None else QDate.currentDate())
        self.calendarWidget().installEventFilter(self)

    # --- Valeur --------------------------------------------------------------

    def is_empty(self) -> bool:
        return self._optional and self.date() == self.EMPTY

    def iso(self) -> str | None:
        """Date au format AAAA-MM-JJ, ou ``None`` si facultative et vide."""
        if self.is_empty():
            return None
        return self.date().toString("yyyy-MM-dd")

    def set_iso(self, value: str | None) -> None:
        if not value:
            self.setDate(self.EMPTY if self._optional else QDate.currentDate())
            return
        parsed = QDate.fromString(value[:10], "yyyy-MM-dd")
        if parsed.isValid():
            self.setDate(parsed)

    def clear_date(self) -> None:
        if self._optional:
            self.setDate(self.EMPTY)

    # --- Confort -------------------------------------------------------------

    def wheelEvent(self, event: QWheelEvent | None) -> None:
        """La molette ne change la date que si l'on est dans le champ.

        Sinon, faire défiler un formulaire modifiait silencieusement les dates
        survolées.
        """
        if event is not None and not self.hasFocus():
            event.ignore()
            return
        super().wheelEvent(event)

    def eventFilter(self, watched: QObject | None, event: QEvent | None) -> bool:
        if (
            event is not None
            and event.type() == QEvent.Type.Show
            and watched is self.calendarWidget()
        ):
            calendar = self.calendarWidget()
            if self.is_empty():
                anchor = self._open_on or QDate.currentDate()
                calendar.setCurrentPage(anchor.year(), anchor.month())
            else:
                calendar.setSelectedDate(self.date())
        return super().eventFilter(watched, event)


def link_range(start: DatePicker, end: DatePicker) -> None:
    """Garde « Du » avant « Au » : déplacer l'un pousse l'autre au besoin.

    Plutôt qu'un message d'erreur après coup, la période reste toujours valide.
    """

    def start_moved(value: QDate) -> None:
        if end.date() < value:
            end.setDate(value)

    def end_moved(value: QDate) -> None:
        if start.date() > value:
            start.setDate(value)

    start.dateChanged.connect(start_moved)
    end.dateChanged.connect(end_moved)

"""Composants d'interface réutilisables.

Regroupés dans un seul module : ce sont de petites briques, et les éparpiller
en une douzaine de fichiers d'une trentaine de lignes rendrait la navigation
plus pénible qu'utile.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from cscom.core.enums import SyncStatus
from cscom.ui.theme import active_palette


class Card(QFrame):
    """Panneau blanc à coins arrondis, brique de base de toutes les pages."""

    def __init__(self, parent: QWidget | None = None, *, padding: int = 20) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(padding, padding, padding, padding)
        self._layout.setSpacing(14)

    def body(self) -> QVBoxLayout:
        return self._layout

    def add_title(self, text: str, subtitle: str | None = None) -> None:
        title = QLabel(text)
        title.setObjectName("CardTitle")
        self._layout.addWidget(title)
        if subtitle:
            sub = QLabel(subtitle)
            sub.setObjectName("Muted")
            sub.setWordWrap(True)
            self._layout.addWidget(sub)


class KpiCard(Card):
    """Indicateur chiffré du tableau de bord."""

    def __init__(
        self,
        label: str,
        value: str = "—",
        *,
        hint: str | None = None,
        accent: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, padding=18)
        self.setMinimumHeight(100)

        self._value = QLabel(value)
        self._value.setObjectName("KpiValue")
        if accent:
            self._value.setStyleSheet(f"color: {accent};")

        caption = QLabel(label.upper())
        caption.setObjectName("KpiLabel")
        caption.setWordWrap(True)
        caption.setMinimumWidth(0)

        self._layout.setSpacing(4)
        self._layout.addWidget(caption)
        self._layout.addWidget(self._value)
        self._value.setMinimumWidth(0)

        self._hint = QLabel(hint or "")
        self._hint.setObjectName("Muted")
        self._hint.setVisible(bool(hint))
        self._layout.addWidget(self._hint)

    def set_value(self, value: str, hint: str | None = None) -> None:
        self._value.setText(value)
        if hint is not None:
            self._hint.setText(hint)
            self._hint.setVisible(bool(hint))


class ResponsiveCardGrid(QWidget):
    """Réorganise les cartes en plusieurs colonnes selon l'espace disponible."""

    def __init__(
        self,
        cards: tuple[QWidget, ...],
        *,
        minimum_card_width: int = 170,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._cards = cards
        self._minimum_card_width = minimum_card_width
        self._columns = 0
        self._layout = QGridLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setHorizontalSpacing(14)
        self._layout.setVerticalSpacing(14)
        self._reflow()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._reflow()

    def _reflow(self) -> None:
        spacing = self._layout.horizontalSpacing()
        columns = max(
            1,
            min(
                len(self._cards),
                (self.width() + spacing) // (self._minimum_card_width + spacing),
            ),
        )
        if columns == self._columns:
            return

        self._columns = columns
        for index, card in enumerate(self._cards):
            self._layout.removeWidget(card)
            self._layout.addWidget(card, index // columns, index % columns)
        for column in range(len(self._cards)):
            self._layout.setColumnStretch(column, int(column < columns))


class StatusPill(QLabel):
    """Étiquette colorée pour un statut (présent, en congé, badge révoqué…)."""

    _TONE_OBJECTS: ClassVar[dict[str, str]] = {
        "success": "BadgeSuccess",
        "warning": "BadgeWarning",
        "danger": "BadgeDanger",
        "neutral": "BadgeNeutral",
        "primary": "Badge",
    }

    def __init__(
        self, text: str = "", tone: str = "neutral", parent: QWidget | None = None
    ) -> None:
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set_tone(tone)

    def set_tone(self, tone: str) -> None:
        self.setObjectName(self._TONE_OBJECTS.get(tone, "BadgeNeutral"))
        # Un changement de nom d'objet n'est pas pris en compte tant que la
        # feuille de style n'est pas réappliquée sur ce widget.
        self.style().unpolish(self)
        self.style().polish(self)


class SearchField(QLineEdit):
    """Champ de recherche avec déclenchement différé.

    La recherche part 250 ms après la dernière frappe : sur 50 employés le coût
    serait négligeable, mais le même composant sert aux journaux d'audit qui
    comptent des dizaines de milliers de lignes.
    """

    searchTriggered = pyqtSignal(str)

    def __init__(self, placeholder: str = "Rechercher…", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Search")
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(True)
        self.setMinimumWidth(120)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(lambda: self.searchTriggered.emit(self.text().strip()))
        self.textChanged.connect(lambda _: self._timer.start())


class EmptyState(QWidget):
    """Message affiché quand une liste est vide, avec une action proposée."""

    def __init__(
        self,
        title: str,
        message: str,
        *,
        action_label: str | None = None,
        on_action: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(10)

        heading = QLabel(title)
        heading.setObjectName("CardTitle")
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)

        body = QLabel(message)
        body.setObjectName("Muted")
        body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.setWordWrap(True)
        body.setMaximumWidth(420)

        layout.addWidget(heading)
        layout.addWidget(body)

        if action_label and on_action:
            button = QPushButton(action_label)
            button.setObjectName("Primary")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(on_action)
            row = QHBoxLayout()
            row.addStretch()
            row.addWidget(button)
            row.addStretch()
            layout.addLayout(row)


class Toast(QFrame):
    """Notification discrète, en bas à droite, qui disparaît d'elle-même."""

    _TONE_KEYS: ClassVar[dict[str, tuple[str, str]]] = {
        "success": ("success", "success_soft"),
        "error": ("danger", "danger_soft"),
        "warning": ("warning", "warning_soft"),
        "info": ("primary", "primary_soft"),
    }

    def __init__(
        self,
        parent: QWidget,
        message: str,
        tone: str = "info",
        duration: int = 3500,
    ) -> None:
        super().__init__(parent)
        colors = active_palette()
        colour_key, background_key = self._TONE_KEYS.get(tone, self._TONE_KEYS["info"])
        colour = getattr(colors, colour_key)
        background = getattr(colors, background_key)
        self.setStyleSheet(
            f"QFrame {{ background: {background}; border: 1px solid {colour};"
            f" border-radius: 10px; }}"
            f" QLabel {{ color: {colour}; font-weight: 600; background: transparent; }}"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        label = QLabel(message)
        label.setWordWrap(True)
        label.setMaximumWidth(360)
        layout.addWidget(label)

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 55))
        self.setGraphicsEffect(shadow)

        self.adjustSize()
        self._reposition()
        self.show()
        self.raise_()

        QTimer.singleShot(duration, self._fade_out)

    def _reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.move(parent.width() - self.width() - 28, parent.height() - self.height() - 28)

    def _fade_out(self) -> None:
        effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(effect)
        self._animation = QPropertyAnimation(effect, b"opacity", self)
        self._animation.setDuration(400)
        self._animation.setStartValue(1.0)
        self._animation.setEndValue(0.0)
        self._animation.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self._animation.finished.connect(self.deleteLater)
        self._animation.start()


def notify(parent: QWidget, message: str, tone: str = "info") -> None:
    """Raccourci d'affichage d'une notification."""
    window = parent.window()
    Toast(window, message, tone)


class SyncIndicator(QFrame):
    """Indicateur permanent de l'état de synchronisation (exigence du cahier).

    Toujours visible, toujours explicite : l'agent doit pouvoir répondre à
    « mes pointages sont-ils partis ? » sans ouvrir de menu.
    """

    _STATES: ClassVar[dict[SyncStatus, tuple[str, str, str]]] = {
        SyncStatus.SYNCED: ("●", "Synchronisé", "success"),
        SyncStatus.SYNCING: ("⟳", "Synchronisation…", "primary"),
        SyncStatus.OFFLINE: ("⏳", "Hors ligne", "warning"),
        SyncStatus.CONFLICT: ("⚠", "Conflits à résoudre", "danger"),
        SyncStatus.BLOCKED: ("⛔", "Synchronisation bloquée", "danger"),
    }

    clicked = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SyncBadge")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 4, 12, 4)
        layout.setSpacing(7)

        self._icon = QLabel()
        self._text = QLabel()
        self._text.setMinimumWidth(0)
        self._text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._full_label = ""
        font = QFont()
        font.setPointSize(9)
        font.setWeight(QFont.Weight.DemiBold)
        self._text.setFont(font)

        layout.addWidget(self._icon)
        layout.addWidget(self._text)

        self.set_state(SyncStatus.OFFLINE, pending=0)

    def set_state(
        self, status: SyncStatus, *, pending: int = 0, detail: str | None = None
    ) -> None:
        icon, label, colour_key = self._STATES[status]
        colour = getattr(active_palette(), colour_key)
        if pending and status in (SyncStatus.OFFLINE, SyncStatus.SYNCING):
            label = f"{label} — {pending} en attente"
        elif status is SyncStatus.CONFLICT and pending:
            label = f"{pending} conflit(s) à résoudre"
        elif detail:
            label = f"{label} — {detail}"

        self._icon.setText(icon)
        self._icon.setStyleSheet(f"color: {colour}; font-size: 14px; background: transparent;")
        self._full_label = label
        self._text.setStyleSheet(f"color: {colour}; background: transparent;")
        self.setStyleSheet(
            f"QFrame#SyncBadge {{ background: {colour}1A; border: 1px solid {colour}44;"
            " border-radius: 14px; }"
        )
        self.setToolTip(detail or label)
        self._update_label()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_label()

    def _update_label(self) -> None:
        layout = self.layout()
        if layout is None:
            return
        available = max(
            0,
            self.width()
            - layout.contentsMargins().left()
            - layout.contentsMargins().right()
            - self._icon.sizeHint().width()
            - layout.spacing(),
        )
        self._text.setText(
            self._text.fontMetrics().elidedText(
                self._full_label, Qt.TextElideMode.ElideRight, available
            )
        )

    def mousePressEvent(self, event) -> None:
        self.clicked.emit()
        super().mousePressEvent(event)


class Avatar(QLabel):
    """Pastille ronde avec les initiales, à défaut de photo."""

    def __init__(
        self,
        initials: str,
        size: int = 40,
        colour: str = "#0B6FB8",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setFixedSize(QSize(size, size))
        self._render(initials, size, colour)

    def _render(self, initials: str, size: int, colour: str) -> None:
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(colour))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(0, 0, size, size)

        painter.setPen(QColor("#FFFFFF"))
        font = painter.font()
        font.setPointSize(max(8, int(size * 0.32)))
        font.setWeight(QFont.Weight.Bold)
        painter.setFont(font)
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, initials[:2].upper())
        painter.end()

        self.setPixmap(pixmap)


def separator() -> QFrame:
    line = QFrame()
    line.setObjectName("Separator")
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFixedHeight(1)
    line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return line


def primary_button(text: str, on_click: Callable[[], None] | None = None) -> QPushButton:
    button = QPushButton(text)
    button.setObjectName("Primary")
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if on_click:
        button.clicked.connect(on_click)
    return button




def ghost_button(text: str, on_click: Callable[[], None] | None = None) -> QPushButton:
    button = QPushButton(text)
    button.setObjectName("Ghost")
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if on_click:
        button.clicked.connect(on_click)
    return button


def emblem_pixmap(size: int) -> QPixmap:
    """Étoile de vie, mise à l'échelle avec lissage."""
    from cscom.config import paths

    pixmap = QPixmap(str(paths.emblem_path()))
    if pixmap.isNull():
        return QPixmap()
    return pixmap.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


def emblem_icon(size: int = 64) -> QIcon:
    pixmap = emblem_pixmap(size)
    return QIcon(pixmap) if not pixmap.isNull() else QIcon()

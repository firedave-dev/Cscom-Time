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
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from cscom.core.enums import SyncStatus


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
        # Hauteur commune : sans cela, la seule carte portant une précision
        # sous la valeur est plus haute que ses voisines et la rangée louche.
        self.setFixedHeight(116)

        self._value = QLabel(value)
        self._value.setObjectName("KpiValue")
        if accent:
            self._value.setStyleSheet(f"color: {accent};")

        caption = QLabel(label.upper())
        caption.setObjectName("KpiLabel")

        self._layout.setSpacing(4)
        self._layout.addWidget(caption)
        self._layout.addWidget(self._value)

        self._hint = QLabel(hint or "")
        self._hint.setObjectName("Muted")
        self._hint.setVisible(bool(hint))
        self._layout.addWidget(self._hint)

    def set_value(self, value: str, hint: str | None = None) -> None:
        self._value.setText(value)
        if hint is not None:
            self._hint.setText(hint)
            self._hint.setVisible(bool(hint))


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
        self.setMinimumWidth(260)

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

    _TONES: ClassVar[dict[str, tuple[str, str]]] = {
        "success": ("#16A34A", "#E8F6EE"),
        "error": ("#DC2626", "#FDECEC"),
        "warning": ("#B45309", "#FEF3E2"),
        "info": ("#0B6FB8", "#E7F1FA"),
    }

    def __init__(
        self,
        parent: QWidget,
        message: str,
        tone: str = "info",
        duration: int = 3500,
    ) -> None:
        super().__init__(parent)
        colour, background = self._TONES.get(tone, self._TONES["info"])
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
        SyncStatus.SYNCED: ("●", "Synchronisé", "#16A34A"),
        SyncStatus.SYNCING: ("⟳", "Synchronisation…", "#0B6FB8"),
        SyncStatus.OFFLINE: ("⏳", "Hors ligne", "#B45309"),
        SyncStatus.CONFLICT: ("⚠", "Conflits à résoudre", "#DC2626"),
        SyncStatus.BLOCKED: ("⛔", "Synchronisation bloquée", "#DC2626"),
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
        icon, label, colour = self._STATES[status]
        if pending and status in (SyncStatus.OFFLINE, SyncStatus.SYNCING):
            label = f"{label} — {pending} en attente"
        elif status is SyncStatus.CONFLICT and pending:
            label = f"{pending} conflit(s) à résoudre"
        elif detail:
            label = f"{label} — {detail}"

        self._icon.setText(icon)
        self._icon.setStyleSheet(f"color: {colour}; font-size: 14px; background: transparent;")
        self._text.setText(label)
        self._text.setStyleSheet(f"color: {colour}; background: transparent;")
        self.setStyleSheet(
            f"QFrame#SyncBadge {{ background: {colour}1A; border: 1px solid {colour}44;"
            " border-radius: 14px; }"
        )
        self.setToolTip(detail or label)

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

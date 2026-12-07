"""Fenêtre principale : navigation latérale, barre supérieure, pages.

La navigation n'affiche que ce que le rôle autorise. Ce n'est pas la sécurité —
elle est assurée par ``AppContext.require()`` avant chaque action — mais c'est
ce qui rend l'application lisible : un chargé de pointage ne doit pas se
demander pourquoi la moitié des menus lui est refusée.
"""

from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from cscom.constants import APP_VERSION
from cscom.core.clock import local_now
from cscom.core.enums import SyncStatus
from cscom.data.database import connection, transaction
from cscom.services.auth_service import AuthService
from cscom.services.context import AppContext
from cscom.ui.formatting import format_display_datetime
from cscom.ui.views.admin.admin_view import AdminView
from cscom.ui.views.alerts.alerts_view import AlertsView
from cscom.ui.views.attendance.attendance_view import AttendanceView
from cscom.ui.views.audit.audit_view import AuditView
from cscom.ui.views.dashboard.dashboard_view import DashboardView
from cscom.ui.views.employees.list_view import EmployeeListView
from cscom.ui.views.leaves.leaves_view import LeavesView
from cscom.ui.views.reports.reports_view import ReportsView
from cscom.ui.views.shifts.shifts_view import ShiftsView
from cscom.ui.widgets.common import (
    Avatar,
    Card,
    EmptyState,
    SyncIndicator,
    emblem_pixmap,
)


@dataclass(frozen=True, slots=True)
class NavEntry:
    key: str
    label: str
    permission: str | None
    builder: str  # nom de la méthode de construction


# Sur un écran étroit, 248 px de barre latérale, c'est le quart de la largeur
# utile. On la resserre plutôt que de rogner sur le contenu.
SIDEBAR_WIDE = 248
SIDEBAR_NARROW = 180
NARROW_WINDOW = 1180

_NAV: tuple[NavEntry, ...] = (
    NavEntry("dashboard", "Tableau de bord", "dashboard.view", "_build_dashboard"),
    NavEntry("employees", "Employés", "employee.view", "_build_employees"),
    NavEntry("attendance", "Pointages", "attendance.view", "_build_attendance"),
    NavEntry("leaves", "Congés et absences", "leave.view", "_build_leaves"),
    NavEntry("shifts", "Gardes", "shift.view", "_build_shifts"),
    NavEntry("reports", "Rapports", "report.view", "_build_reports"),
    NavEntry("alerts", "Alertes", "alert.view", "_build_alerts"),
    NavEntry("audit", "Journal des actions", "audit.view", "_build_audit"),
    NavEntry("admin", "Administration", "settings.critical", "_build_admin"),
)


class MainWindow(QMainWindow):
    def __init__(self, context: AppContext) -> None:
        super().__init__()
        self.ctx = context
        self.auth = AuthService(context)
        self._pages: dict[str, int] = {}
        self._sync_blocked = False

        user = context.user
        self.setWindowTitle(f"CSCOM Socoura — {user.full_name if user else ''}")
        # Le plancher tient sur un portable 1366x768, format courant au Mali.
        # En dessous, on ne comprime pas : on fait défiler (voir _scrollable).
        self.setMinimumSize(760, 460)
        self._size_to_screen()

        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)

        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._build_sidebar())

        right = QWidget()
        right.setObjectName("Root")
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        right_layout.addWidget(self._build_topbar())

        self.stack = QStackedWidget()
        right_layout.addWidget(self.stack, 1)
        layout.addWidget(right, 1)

        self._build_pages()
        self._start_clock()
        self._start_sync()


    def resizeEvent(self, event) -> None:
        """Resserre la barre latérale quand la fenêtre devient étroite."""
        super().resizeEvent(event)
        sidebar = getattr(self, "sidebar", None)
        if sidebar is not None:
            sidebar.setFixedWidth(
                SIDEBAR_NARROW if self.width() < NARROW_WINDOW else SIDEBAR_WIDE
            )
            self._brand_subtitle.setVisible(self.width() >= NARROW_WINDOW)
            if hasattr(self, "clock_label"):
                self._update_clock()

    def _size_to_screen(self) -> None:
        """Ouvre la fenêtre à une taille qui tient sur l'écran réel.

        Un ``resize`` fixe déborde d'un écran 1366x768 et cache la barre des
        tâches ; sur un grand écran, il gâche la place disponible.
        """
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            self.resize(1280, 760)
            return

        available = screen.availableGeometry()
        width = min(1440, int(available.width() * 0.92))
        height = min(920, int(available.height() * 0.92))
        self.resize(width, height)
        self.move(
            available.x() + (available.width() - width) // 2,
            available.y() + (available.height() - height) // 2,
        )

    # --- Barre latérale ------------------------------------------------------

    def _build_sidebar(self) -> QWidget:
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(SIDEBAR_WIDE)
        self.sidebar = sidebar

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(14, 20, 14, 16)
        layout.setSpacing(6)

        brand = QHBoxLayout()
        brand.setSpacing(11)
        emblem = QLabel()
        emblem.setPixmap(emblem_pixmap(38))
        brand.addWidget(emblem)

        names = QVBoxLayout()
        names.setSpacing(0)
        title = QLabel("CSCOM Socoura")
        title.setMinimumWidth(0)
        title.setWordWrap(True)
        title.setObjectName("BrandName")
        title.setToolTip("CSCOM Socoura")
        subtitle = QLabel("Gestion du personnel")
        subtitle.setMinimumWidth(0)
        subtitle.setWordWrap(True)
        subtitle.setObjectName("BrandSub")
        subtitle.setToolTip("Gestion du personnel")
        self._brand_subtitle = subtitle
        names.addWidget(title)
        names.addWidget(subtitle)
        brand.addLayout(names, 1)
        brand.addStretch()
        layout.addLayout(brand)
        layout.addSpacing(18)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: dict[str, QPushButton] = {}
        nav_content = QWidget()
        nav_layout = QVBoxLayout(nav_content)
        nav_layout.setContentsMargins(0, 0, 0, 0)
        nav_layout.setSpacing(6)

        for entry in _NAV:
            if entry.permission and not self.ctx.can(entry.permission):
                continue
            button = QPushButton(entry.label)
            button.setObjectName("NavItem")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(entry.label)
            button.clicked.connect(lambda _, key=entry.key: self.show_page(key))
            self.nav_group.addButton(button)
            self.nav_buttons[entry.key] = button
            nav_layout.addWidget(button)

        nav_layout.addStretch()
        self.nav_scroll = QScrollArea()
        self.nav_scroll.setObjectName("SidebarNavigation")
        self.nav_scroll.setWidget(nav_content)
        self.nav_scroll.setWidgetResizable(True)
        self.nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.nav_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.nav_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        layout.addWidget(self.nav_scroll, 1)
        layout.addWidget(self._build_user_footer())
        return sidebar

    def _build_user_footer(self) -> QWidget:
        user = self.ctx.user
        footer = QFrame()
        footer.setObjectName("SidebarFooter")
        layout = QHBoxLayout(footer)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        initials = "".join(part[0] for part in (user.full_name.split()[:2] if user else ["?"]))
        layout.addWidget(Avatar(initials or "?", 36, "#3B9BE0"))

        names = QVBoxLayout()
        names.setSpacing(0)
        name = QLabel(user.full_name if user else "—")
        name.setMinimumWidth(0)
        name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        name.setWordWrap(True)
        name.setToolTip(user.full_name if user else "")
        name.setStyleSheet(
            "color: #FFFFFF; font-weight: 600; font-size: 13px; background: transparent;"
        )
        role = QLabel(user.role.label if user else "")
        role.setMinimumWidth(0)
        role.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        role.setWordWrap(True)
        role.setStyleSheet(
            "color: rgba(255,255,255,0.6); font-size: 11px; background: transparent;"
        )
        names.addWidget(name)
        names.addWidget(role)
        layout.addLayout(names, 1)

        menu_button = QPushButton("⋮")
        menu_button.setObjectName("IconButton")
        menu_button.setMinimumSize(28, 28)
        menu_button.setCursor(Qt.CursorShape.PointingHandCursor)
        menu_button.setStyleSheet("color: rgba(255,255,255,0.75); font-size: 17px;")
        menu_button.clicked.connect(lambda: self._show_user_menu(menu_button))
        layout.addWidget(menu_button)
        return footer

    def _show_user_menu(self, anchor: QWidget) -> None:
        # Plus de changement de mot de passe en self-service : les identifiants
        # sont définis une fois pour toutes à la préparation de la base
        # centrale, et seul le compte développeur peut les réinitialiser.
        menu = QMenu(self)
        menu.addAction("Se déconnecter", self._sign_out)
        menu.addAction("Quitter l'application", self.close)
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    # --- Barre supérieure ----------------------------------------------------

    def _build_topbar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("TopBar")
        bar.setMinimumHeight(58)

        layout = QHBoxLayout(bar)
        layout.setContentsMargins(24, 0, 20, 0)
        layout.setSpacing(14)

        self.page_title = QLabel()
        self.page_title.setStyleSheet("font-size: 16px; font-weight: 600;")
        layout.addWidget(self.page_title)
        layout.addStretch()

        self.clock_label = QLabel()
        self.clock_label.setObjectName("Muted")
        self.clock_label.setMinimumWidth(0)
        self.clock_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        layout.addWidget(self.clock_label)

        layout.addWidget(_vertical_separator())

        self.sync_indicator = SyncIndicator()
        self.sync_indicator.clicked.connect(self._show_sync_details)
        layout.addWidget(self.sync_indicator)
        return bar

    def _start_clock(self) -> None:
        self._update_clock()
        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._update_clock)
        self._clock_timer.start(30_000)

    def _update_clock(self) -> None:
        now = local_now()
        text = format_display_datetime(
            now,
            weekday=self.width() >= NARROW_WINDOW,
            separator=" — " if self.width() >= NARROW_WINDOW else " ",
        )
        self.clock_label.setText(text)
        self.clock_label.setToolTip(format_display_datetime(now, weekday=True))

    def _start_sync(self) -> None:
        """Démarre le fil de synchronisation et lui confie l'indicateur."""
        from functools import partial

        from cscom.sync.central_session import reauthenticate
        from cscom.sync.manager import SyncManager

        self.sync = SyncManager(
            self.ctx.write,
            self,
            user_token=self.ctx.api_user_token,
            relogin=partial(reauthenticate, self.ctx),
        )
        self.sync.stateChanged.connect(self._on_sync_state)
        self.sync.start()

    def _on_sync_state(self, snapshot) -> None:
        self.sync_indicator.set_state(
            snapshot.status,
            pending=snapshot.conflicts if snapshot.conflicts else snapshot.pending,
            detail=snapshot.detail or None,
        )
        self._last_sync = snapshot
        if snapshot.status is SyncStatus.BLOCKED and not self._sync_blocked:
            self._sync_blocked = True
            self.stack.setEnabled(False)
            QMessageBox.warning(
                self,
                "Poste non approuvé",
                "L'API centrale a révoqué ou ne reconnaît pas ce poste. "
                "Les données locales sont conservées, mais les opérations sont "
                "suspendues. Contactez l'administration, puis redémarrez "
                "l'application avec le code de réactivation.",
            )
        elif self._sync_blocked and snapshot.status is SyncStatus.SYNCING:
            self._sync_blocked = False
            self.stack.setEnabled(True)
            QMessageBox.information(
                self,
                "Poste réactivé",
                "L'API centrale a de nouveau approuvé ce poste.",
            )

    def _show_sync_details(self) -> None:
        with connection() as conn:
            pending = conn.exec_driver_sql(
                "SELECT count(*) FROM sync_outbox WHERE status IN ('PENDING','FAILED')"
            ).scalar()

        snapshot = getattr(self, "_last_sync", None)
        status = snapshot.status.value if snapshot else "OFFLINE"
        detail = snapshot.detail if snapshot else "Synchronisation non encore démarrée."
        QMessageBox.information(
            self,
            "Synchronisation",
            f"État : {status}\n{detail}\n\n"
            f"Modifications en attente d'envoi : {pending}\n\n"
            "Aucune donnée n'est perdue : tout ce qui est saisi hors ligne est "
            "conservé et sera transmis dès que le poste pourra joindre l'API centrale.",
        )

    # --- Pages ---------------------------------------------------------------

    def _build_pages(self) -> None:
        for entry in _NAV:
            if entry.permission and not self.ctx.can(entry.permission):
                continue
            widget = getattr(self, entry.builder)()
            self._pages[entry.key] = self.stack.addWidget(_scrollable(widget))

        first = next(iter(self._pages), None)
        if first:
            self.show_page(first)

    def show_page(self, key: str) -> None:
        index = self._pages.get(key)
        if index is None:
            return
        self.stack.setCurrentIndex(index)
        button = self.nav_buttons.get(key)
        if button is not None:
            button.setChecked(True)
            self.page_title.setText(button.text())

        page = self.stack.widget(index)
        if isinstance(page, QScrollArea):
            page = page.widget()
        if hasattr(page, "refresh"):
            page.refresh()

    def _build_employees(self) -> QWidget:
        return EmployeeListView(self.ctx)

    def _build_dashboard(self) -> QWidget:
        return DashboardView(self.ctx)

    def _build_attendance(self) -> QWidget:
        return AttendanceView(self.ctx)

    def _build_leaves(self) -> QWidget:
        return LeavesView(self.ctx)

    def _build_shifts(self) -> QWidget:
        return ShiftsView(self.ctx)

    def _build_reports(self) -> QWidget:
        return ReportsView(self.ctx)

    def _build_alerts(self) -> QWidget:
        return AlertsView(self.ctx)

    def _build_audit(self) -> QWidget:
        return AuditView(self.ctx)

    def _build_admin(self) -> QWidget:
        return AdminView(self.ctx)

    # --- Compte --------------------------------------------------------------

    def _sign_out(self) -> None:
        with transaction() as conn:
            self.auth.sign_out(conn)
        self.signed_out = True
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        if hasattr(self, "sync"):
            self.sync.stop()
        if not getattr(self, "signed_out", False) and self.ctx.is_authenticated:
            with transaction() as conn:
                self.auth.sign_out(conn, reason="SHUTDOWN")
        event.accept()


def _scrollable(widget: QWidget) -> QScrollArea:
    """Garde les pages accessibles dans les fenêtres étroites ou peu hautes."""
    widget.setMinimumWidth(0)
    widget.setSizePolicy(
        QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
    )

    area = QScrollArea()
    area.setWidget(widget)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    return area


def _placeholder(title: str, message: str) -> QWidget:
    """Page annoncée mais pas encore livrée.

    Affichée plutôt que masquée : l'utilisateur voit le périmètre complet de
    l'application et sait ce qui reste à venir.
    """
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(26, 22, 26, 22)

    card = Card()
    card.body().addWidget(
        EmptyState(f"{title} — bientôt disponible", f"{message}\n\nVersion {APP_VERSION}.")
    )
    layout.addWidget(card)
    return page


def _vertical_separator() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.VLine)
    line.setFixedWidth(1)
    line.setObjectName("VerticalSeparator")
    return line

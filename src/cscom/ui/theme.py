"""Thème de l'interface : palettes claire et sombre, feuille de style Qt.

La feuille de style est produite ici à partir d'un gabarit et d'un dictionnaire
de couleurs, plutôt que lue depuis des fichiers ``.qss``. Deux raisons : une
seule définition pour les deux thèmes, et aucun fichier externe à retrouver dans
l'exécutable empaqueté — une ressource manquante donnerait une application sans
style, ce qui est un échec très visible pour un défaut très bête.

Police : « Segoe UI », présente sur toute installation Windows 10/11, avec une
chaîne de repli. On évite ainsi d'embarquer une fonte et de dépendre de son
chargement.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from PyQt6.QtGui import QColor, QFont, QFontDatabase
from PyQt6.QtWidgets import QApplication


@dataclass(frozen=True, slots=True)
class Palette:
    # Fonds
    bg: str
    surface: str
    surface_alt: str
    sidebar: str
    overlay: str
    # Texte
    text: str
    text_muted: str
    text_inverse: str
    # Marque
    primary: str
    primary_hover: str
    primary_pressed: str
    primary_soft: str
    # États
    success: str
    success_soft: str
    warning: str
    warning_soft: str
    danger: str
    danger_soft: str
    info: str
    # Traits
    border: str
    border_strong: str
    focus: str


LIGHT = Palette(
    bg="#F4F6F9",
    surface="#FFFFFF",
    surface_alt="#F9FAFB",
    sidebar="#0C2B45",
    overlay="rgba(12, 43, 69, 0.45)",
    text="#111827",
    text_muted="#6B7280",
    text_inverse="#FFFFFF",
    primary="#0B6FB8",
    primary_hover="#0A63A5",
    primary_pressed="#095A96",
    primary_soft="#E7F1FA",
    success="#16A34A",
    success_soft="#E8F6EE",
    warning="#B45309",
    warning_soft="#FEF3E2",
    danger="#DC2626",
    danger_soft="#FDECEC",
    info="#0284C7",
    border="#E3E8EF",
    border_strong="#CBD5E1",
    focus="#7CB8E8",
)

DARK = Palette(
    bg="#0F172A",
    surface="#182234",
    surface_alt="#1E293B",
    sidebar="#0A1727",
    overlay="rgba(2, 6, 23, 0.6)",
    text="#E8EDF5",
    text_muted="#94A3B8",
    text_inverse="#FFFFFF",
    primary="#3B9BE0",
    primary_hover="#54A9E6",
    primary_pressed="#2E86C6",
    primary_soft="#132C41",
    success="#34D399",
    success_soft="#122E25",
    warning="#FBBF24",
    warning_soft="#33280F",
    danger="#F87171",
    danger_soft="#3A1A1A",
    info="#38BDF8",
    border="#2A3548",
    border_strong="#3E4C63",
    focus="#3B9BE0",
)


_QSS = """
* {{
    font-family: "Segoe UI", "Inter", "Noto Sans", Arial, sans-serif;
    font-size: 14px;
    color: {text};
}}

QWidget#Root, QMainWindow, QDialog {{
    background: {bg};
}}

/* ------------------------------------------------------------------ Cartes */
QFrame#Card, QFrame#Panel {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
}}
QFrame#Card:hover {{
    border-color: {border_strong};
}}

QLabel#CardTitle {{
    font-size: 15px;
    font-weight: 600;
    color: {text};
}}
QLabel#PageTitle {{
    font-size: 24px;
    font-weight: 700;
    color: {text};
}}
QLabel#PageSubtitle, QLabel#Muted {{
    color: {text_muted};
    font-size: 13px;
}}
QLabel#KpiValue {{
    font-size: 30px;
    font-weight: 700;
    color: {primary};
}}
QLabel#KpiLabel {{
    color: {text_muted};
    font-size: 12px;
    text-transform: uppercase;
    letter-spacing: 1px;
}}
QLabel#SectionTitle {{
    font-size: 12px;
    font-weight: 700;
    color: {text_muted};
    text-transform: uppercase;
    letter-spacing: 1px;
}}

/* --------------------------------------------------------------- Barre nav */
QFrame#Sidebar {{
    background: {sidebar};
    border: none;
}}
QLabel#BrandName {{
    color: #FFFFFF;
    font-size: 15px;
    font-weight: 700;
}}
QLabel#BrandSub {{
    color: rgba(255, 255, 255, 0.62);
    font-size: 11px;
}}
QPushButton#NavItem {{
    background: transparent;
    border: none;
    border-radius: 8px;
    color: rgba(255, 255, 255, 0.78);
    padding: 11px 14px;
    text-align: left;
    font-size: 14px;
    font-weight: 500;
}}
QPushButton#NavItem:hover {{
    background: rgba(255, 255, 255, 0.09);
    color: #FFFFFF;
}}
QPushButton#NavItem:checked {{
    background: {primary};
    color: #FFFFFF;
    font-weight: 600;
}}
QFrame#SidebarFooter {{
    background: rgba(255, 255, 255, 0.05);
    border: none;
    border-radius: 10px;
}}

/* ---------------------------------------------------------------- Boutons */
QPushButton {{
    background: {surface};
    border: 1px solid {border_strong};
    border-radius: 8px;
    padding: 9px 16px;
    font-weight: 500;
    min-height: 20px;
}}
QPushButton:hover {{ background: {surface_alt}; }}
QPushButton:pressed {{ background: {primary_soft}; }}
QPushButton:disabled {{ color: {text_muted}; background: {surface_alt}; border-color: {border}; }}

QPushButton#Primary {{
    background: {primary};
    border: 1px solid {primary};
    color: {text_inverse};
    font-weight: 600;
}}
QPushButton#Primary:hover {{ background: {primary_hover}; border-color: {primary_hover}; }}
QPushButton#Primary:pressed {{ background: {primary_pressed}; }}
QPushButton#Primary:disabled {{
    background: {border_strong};
    border-color: {border_strong};
    color: {surface};
}}

QPushButton#Danger {{
    background: {danger};
    border: 1px solid {danger};
    color: #FFFFFF;
    font-weight: 600;
}}
QPushButton#Danger:hover {{ background: #C21F1F; }}

QPushButton#Ghost {{
    background: transparent;
    border: none;
    color: {primary};
    font-weight: 600;
    padding: 7px 10px;
}}
QPushButton#Ghost:hover {{ background: {primary_soft}; border-radius: 6px; }}

QPushButton#IconButton {{
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 6px;
}}
QPushButton#IconButton:hover {{ background: {surface_alt}; }}

/* ------------------------------------------------------------------ Champs */
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit, QTimeEdit {{
    background: {surface};
    border: 1px solid {border_strong};
    border-radius: 8px;
    padding: 9px 11px;
    selection-background-color: {primary};
    selection-color: #FFFFFF;
    min-height: 20px;
}}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus,
QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus, QTimeEdit:focus {{
    border: 2px solid {primary};
    padding: 8px 10px;
}}
QLineEdit:disabled, QComboBox:disabled, QDateEdit:disabled {{
    background: {surface_alt};
    color: {text_muted};
}}
QLineEdit[invalid="true"], QComboBox[invalid="true"], QDateEdit[invalid="true"] {{
    border: 2px solid {danger};
    padding: 8px 10px;
}}
QLineEdit#Search {{
    border-radius: 18px;
    padding-left: 14px;
}}

QComboBox::drop-down {{ border: none; width: 26px; }}
QComboBox::down-arrow {{
    image: none;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid {text_muted};
    margin-right: 10px;
}}
QComboBox QAbstractItemView {{
    background: {surface};
    border: 1px solid {border_strong};
    border-radius: 8px;
    padding: 4px;
    selection-background-color: {primary_soft};
    selection-color: {text};
    outline: none;
}}

QLabel#FieldLabel {{
    color: {text_muted};
    font-size: 12px;
    font-weight: 600;
}}
QLabel#FieldError {{
    color: {danger};
    font-size: 12px;
}}
QLabel#Required {{ color: {danger}; }}

QCheckBox, QRadioButton {{ spacing: 8px; }}
QCheckBox::indicator, QRadioButton::indicator {{
    width: 18px; height: 18px;
    border: 1px solid {border_strong};
    background: {surface};
}}
QCheckBox::indicator {{ border-radius: 4px; }}
QRadioButton::indicator {{ border-radius: 9px; }}
QCheckBox::indicator:checked {{
    background: {primary};
    border-color: {primary};
    image: none;
}}
QRadioButton::indicator:checked {{
    background: {primary};
    border: 5px solid {surface};
    outline: 1px solid {primary};
}}

/* ------------------------------------------------------------------ Tables */
QTableView, QTableWidget {{
    background: {surface};
    alternate-background-color: {surface_alt};
    border: 1px solid {border};
    border-radius: 10px;
    gridline-color: transparent;
    selection-background-color: {primary_soft};
    selection-color: {text};
    outline: none;
}}
QTableView::item, QTableWidget::item {{
    padding: 10px 12px;
    border-bottom: 1px solid {border};
}}
QTableView::item:selected, QTableWidget::item:selected {{
    background: {primary_soft};
    color: {text};
}}
QHeaderView::section {{
    background: {surface_alt};
    color: {text_muted};
    padding: 11px 12px;
    border: none;
    border-bottom: 1px solid {border_strong};
    font-size: 12px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.5px;
}}
QHeaderView::section:first {{ border-top-left-radius: 10px; }}
QHeaderView::section:last {{ border-top-right-radius: 10px; }}
QTableCornerButton::section {{ background: {surface_alt}; border: none; }}

/* --------------------------------------------------------------- Étiquettes */
QLabel#Badge, QLabel#BadgeSuccess, QLabel#BadgeWarning, QLabel#BadgeDanger, QLabel#BadgeNeutral {{
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 600;
}}
QLabel#BadgeSuccess {{ background: {success_soft}; color: {success}; }}
QLabel#BadgeWarning {{ background: {warning_soft}; color: {warning}; }}
QLabel#BadgeDanger  {{ background: {danger_soft};  color: {danger}; }}
QLabel#BadgeNeutral {{ background: {surface_alt};  color: {text_muted}; }}
QLabel#Badge        {{ background: {primary_soft}; color: {primary}; }}

/* ------------------------------------------------------------ Barre du haut */
QFrame#TopBar {{
    background: {surface};
    border: none;
    border-bottom: 1px solid {border};
}}
QFrame#SyncBadge {{
    border-radius: 14px;
    padding: 4px 12px;
}}

/* ------------------------------------------------------------- Défilement */
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {border_strong};
    border-radius: 5px;
    min-height: 30px;
}}
QScrollBar::handle:vertical:hover {{ background: {text_muted}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{
    background: {border_strong};
    border-radius: 5px;
    min-width: 30px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ---------------------------------------------------------------- Onglets */
QTabWidget::pane {{
    border: 1px solid {border};
    border-radius: 10px;
    background: {surface};
    top: -1px;
}}
QTabBar::tab {{
    background: transparent;
    color: {text_muted};
    padding: 10px 18px;
    border: none;
    border-bottom: 2px solid transparent;
    font-weight: 600;
}}
QTabBar::tab:selected {{ color: {primary}; border-bottom: 2px solid {primary}; }}
QTabBar::tab:hover:!selected {{ color: {text}; }}

/* ------------------------------------------------------------------ Divers */
QToolTip {{
    background: {sidebar};
    color: #FFFFFF;
    border: none;
    border-radius: 6px;
    padding: 6px 9px;
}}
QFrame#Separator {{ background: {border}; max-height: 1px; border: none; }}
QProgressBar {{
    background: {surface_alt};
    border: none;
    border-radius: 4px;
    height: 8px;
    text-align: center;
}}
QProgressBar::chunk {{ background: {primary}; border-radius: 4px; }}
QMenu {{
    background: {surface};
    border: 1px solid {border_strong};
    border-radius: 8px;
    padding: 5px;
}}
QMenu::item {{ padding: 8px 26px 8px 14px; border-radius: 6px; }}
QMenu::item:selected {{ background: {primary_soft}; }}
QMenu::separator {{ height: 1px; background: {border}; margin: 4px 8px; }}

/* --- Poste de pointage -----------------------------------------------------
   Tout y est plus grand qu'ailleurs : l'écran se lit debout, à un mètre. */

QWidget#Kiosk {{ background: {bg}; }}

QFrame#KioskHeader {{
    background: {primary};
    border: none;
}}

QFrame#KioskFooter {{
    background: {surface};
    border: none;
    border-top: 1px solid {border};
}}

QFrame#KioskPanel {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 18px;
}}

QLabel#KioskPreview {{
    background: #0F172A;
    border: 1px solid {border_strong};
    border-radius: 18px;
    color: {text_muted};
}}

/* Motifs d'incident : de grands boutons qu'on vise sans souris. */
QPushButton#ChoiceButton {{
    background: {surface};
    border: 2px solid {border_strong};
    border-radius: 10px;
    padding: 12px 18px;
    font-size: 16px;
    text-align: left;
}}
QPushButton#ChoiceButton:hover {{ border-color: {primary}; background: {primary_soft}; }}
QPushButton#ChoiceButton:checked {{
    border-color: {primary};
    background: {primary_soft};
    font-weight: 700;
    color: {primary};
}}
"""


def build_stylesheet(palette: Palette) -> str:
    return _QSS.format(**asdict(palette))


def palette_for(theme: str) -> Palette:
    return DARK if theme == "dark" else LIGHT


def apply_theme(app: QApplication, theme: str = "light") -> Palette:
    """Applique le thème à toute l'application et renvoie la palette active."""
    palette = palette_for(theme)
    app.setStyleSheet(build_stylesheet(palette))

    font = QFont(_first_available(("Segoe UI", "Inter", "Noto Sans", "Arial")), 10)
    app.setFont(font)
    return palette


def _first_available(candidates: tuple[str, ...]) -> str:
    families = set(QFontDatabase.families())
    for name in candidates:
        if name in families:
            return name
    return candidates[-1]


def qcolor(value: str) -> QColor:
    return QColor(value)

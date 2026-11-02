from __future__ import annotations

import pytest
from PyQt6.QtCore import QLocale
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication, QLabel

from cscom.ui.theme import (
    DARK,
    LIGHT,
    apply_theme,
    configure_display_locale,
    contrasting_text_color,
)
from cscom.ui.widgets.common import ResponsiveCardGrid


def _contrast_ratio(foreground: str, background: str) -> float:
    def luminance(color: QColor) -> float:
        channels = (color.red(), color.green(), color.blue())
        linear = tuple(
            channel / 255 / 12.92
            if channel / 255 <= 0.04045
            else ((channel / 255 + 0.055) / 1.055) ** 2.4
            for channel in channels
        )
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    values = (luminance(QColor(foreground)), luminance(QColor(background)))
    return (max(values) + 0.05) / (min(values) + 0.05)


@pytest.fixture(scope="module")
def qt_app() -> QApplication:
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_display_locale_is_french_for_qt_controls(qt_app: QApplication) -> None:
    configure_display_locale()

    assert QLocale().name() == "fr_ML"
    assert QLocale().monthName(2) == "février"


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_apply_theme_sets_palette_and_scroll_area_styles(
    qt_app: QApplication, theme: str
) -> None:
    expected = LIGHT if theme == "light" else DARK

    apply_theme(qt_app, theme)

    assert (
        qt_app.palette().color(QPalette.ColorRole.Window).name()
        == QColor(expected.bg).name()
    )
    assert (
        qt_app.palette().color(QPalette.ColorRole.Base).name()
        == QColor(expected.surface).name()
    )
    assert (
        qt_app.palette().color(QPalette.ColorRole.Text).name()
        == QColor(expected.text).name()
    )
    assert "QWidget#FormPage" in qt_app.styleSheet()
    assert "QCalendarWidget QWidget" in qt_app.styleSheet()

    apply_theme(qt_app, "light")


def test_colored_shift_cells_use_readable_foreground() -> None:
    assert contrasting_text_color(QColor("#F59E0B")).name() == QColor("#111827").name()
    assert contrasting_text_color(QColor("#0C2B45")).name() == QColor("#FFFFFF").name()


def test_light_status_badges_meet_wcag_text_contrast() -> None:
    color_pairs = (
        (LIGHT.success, LIGHT.success_soft),
        (LIGHT.warning, LIGHT.warning_soft),
        (LIGHT.danger, LIGHT.danger_soft),
        (LIGHT.info, LIGHT.primary_soft),
    )

    assert all(_contrast_ratio(text, background) >= 4.5 for text, background in color_pairs)


def test_responsive_cards_reflow_to_fit_available_width(qt_app: QApplication) -> None:
    grid = ResponsiveCardGrid(tuple(QLabel(f"Carte {index}") for index in range(4)))
    grid.resize(400, 200)
    grid.show()
    qt_app.processEvents()

    assert [grid._layout.getItemPosition(index)[1] for index in range(4)] == [
        0,
        1,
        0,
        1,
    ]

    grid.resize(300, 200)
    qt_app.processEvents()
    assert [grid._layout.getItemPosition(index)[1] for index in range(4)] == [0] * 4

    for width in (1366, 1600, 1920, 2560):
        grid.resize(width, 720)
        qt_app.processEvents()
        assert [grid._layout.getItemPosition(index)[1] for index in range(4)] == [
            0,
            1,
            2,
            3,
        ]
    grid.close()

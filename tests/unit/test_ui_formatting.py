from datetime import datetime

from cscom.ui.formatting import format_display_datetime


def test_datetime_format_is_french_independent_of_system_locale() -> None:
    value = datetime(2024, 1, 1, 8, 7, 9)

    assert format_display_datetime(value, weekday=True) == (
        "Lundi 01 janvier 2024 — 08:07"
    )
    assert format_display_datetime(
        value, weekday=True, year=False, seconds=True
    ) == "Lundi 01 janvier — 08:07:09"

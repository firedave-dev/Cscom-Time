"""Formats de dates visibles dans l'interface, indépendants de Windows."""

from __future__ import annotations

from datetime import datetime

_WEEKDAYS = (
    "lundi",
    "mardi",
    "mercredi",
    "jeudi",
    "vendredi",
    "samedi",
    "dimanche",
)
_MONTHS = (
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre",
)


def format_display_datetime(
    value: datetime,
    *,
    weekday: bool = False,
    year: bool = True,
    include_time: bool = True,
    seconds: bool = False,
    separator: str = " — ",
) -> str:
    """Formate un instant en français sans dépendre de la locale du système."""
    date_text = f"{value.day:02d} {_MONTHS[value.month - 1]}"
    if year:
        date_text += f" {value.year}"
    if weekday:
        date_text = f"{_WEEKDAYS[value.weekday()].capitalize()} {date_text}"
    if not include_time:
        return date_text

    time_format = "%H:%M:%S" if seconds else "%H:%M"
    return f"{date_text}{separator}{value.strftime(time_format)}"

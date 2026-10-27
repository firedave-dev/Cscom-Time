"""Tableau de garde hebdomadaire imprimable (décision G9).

Reprend la forme des plannings papier affichés au mur dans les centres de
santé : une ligne par agent, une colonne par jour, un code court dans chaque
case. A4 paysage, lisible à un mètre.

Le tableau porte volontairement une **légende** et une ligne de **couverture**
en bas : sur un planning mural, ce qui compte n'est pas seulement qui travaille,
mais de voir d'un coup d'œil s'il manque quelqu'un cette nuit-là.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

from cscom.reports.pdf.base_document import (
    PRIMARY,
    RULE,
    ZEBRA,
    DocumentInfo,
    build,
    french_day_name,
    output_path,
    signature_block,
    styles,
)

EMPTY_CELL = "—"
SUNDAY = 7


@dataclass(frozen=True, slots=True)
class ShiftLegendEntry:
    code: str
    label: str
    colour: str


@dataclass(frozen=True, slots=True)
class WeekTableData:
    """Tout ce qu'il faut pour imprimer une semaine."""

    days: list[date]
    #: (nom affiché, fonction, {jour: code})
    rows: list[tuple[str, str, dict[date, str]]]
    legend: list[ShiftLegendEntry]
    period_label: str
    service_label: str = "Tous les services"
    gaps: list[tuple[date, str]] | None = None


def render_week_table(data: WeekTableData, destination: Path | None = None) -> Path:
    """Produit le tableau de garde de la semaine. Renvoie le chemin du PDF."""
    target = destination or output_path("tableau-garde")
    sheet = styles()

    info = DocumentInfo(
        title="Tableau de garde",
        period=f"Semaine {data.period_label} — {data.service_label}",
        landscape_mode=True,
    )

    story: list = []
    story.append(_grid(data, sheet))
    story.append(Spacer(1, 6 * mm))
    story.append(_legend(data.legend, sheet))

    if data.gaps:
        story.append(Spacer(1, 4 * mm))
        story.append(_gap_notice(data.gaps, sheet))

    story.append(Spacer(1, 8 * mm))
    story.append(signature_block())
    return build(target, info, story)


def _grid(data: WeekTableData, sheet: dict) -> Table:
    colour_by_code = {entry.code: entry.colour for entry in data.legend}

    header = [
        Paragraph("<b>Agent</b>", sheet["cell"]),
        Paragraph("<b>Fonction</b>", sheet["cell"]),
    ]
    for day in data.days:
        header.append(
            Paragraph(
                f"<b>{french_day_name(day).capitalize()}</b><br/>{day:%d/%m}",
                sheet["cell"],
            )
        )

    body: list[list] = [header]
    for name, role, cells in data.rows:
        line = [
            Paragraph(f"<b>{name}</b>", sheet["cell"]),
            Paragraph(role or "", sheet["small"]),
        ]
        for day in data.days:
            line.append(cells.get(day, "") or EMPTY_CELL)
        body.append(line)

    if not data.rows:
        body.append(
            [Paragraph("<i>Aucun agent planifié cette semaine.</i>", sheet["cell"])]
            + [""] * (len(data.days) + 1)
        )

    # Largeurs : A4 paysage moins les marges = 265 mm environ.
    widths = [46 * mm, 34 * mm] + [26 * mm] * len(data.days)
    table = Table(body, colWidths=widths, repeatRows=1)

    commands = [
        ("BACKGROUND", (0, 0), (-1, 0), PRIMARY),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (2, 1), (-1, -1), 11),
        ("ALIGN", (2, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, RULE),
        ("BOX", (0, 0), (-1, -1), 1.0, PRIMARY),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]

    # Dimanche grisé : il se repère instantanément sur un planning mural.
    for index, day in enumerate(data.days):
        if day.isoweekday() == SUNDAY:
            column = index + 2
            commands.append(("BACKGROUND", (column, 1), (column, -1), ZEBRA))

    # Couleur de fond par type de garde.
    for row_index, (_, _, cells) in enumerate(data.rows, start=1):
        for column_index, day in enumerate(data.days, start=2):
            code = cells.get(day)
            if not code:
                continue
            colour = colour_by_code.get(code)
            if colour:
                commands.append(
                    (
                        "BACKGROUND",
                        (column_index, row_index),
                        (column_index, row_index),
                        colors.HexColor(colour),
                    )
                )
                commands.append(
                    (
                        "TEXTCOLOR",
                        (column_index, row_index),
                        (column_index, row_index),
                        colors.white,
                    )
                )
                commands.append(
                    (
                        "FONTNAME",
                        (column_index, row_index),
                        (column_index, row_index),
                        "Helvetica-Bold",
                    )
                )

    table.setStyle(TableStyle(commands))
    return table


def _legend(entries: list[ShiftLegendEntry], sheet: dict) -> Table:
    if not entries:
        return Table([[Paragraph("", sheet["small"])]])

    cells = [[], []]
    for entry in entries:
        cells[0].append(Paragraph(f"<b>{entry.code}</b>", sheet["cell"]))
        cells[1].append(Paragraph(entry.label, sheet["small"]))

    widths = [30 * mm] * len(entries)
    table = Table(cells, colWidths=widths)

    commands = [
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BOX", (0, 0), (-1, -1), 0.5, RULE),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, RULE),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]
    for index, entry in enumerate(entries):
        commands.append(
            ("BACKGROUND", (index, 0), (index, 0), colors.HexColor(entry.colour))
        )
        commands.append(("TEXTCOLOR", (index, 0), (index, 0), colors.white))

    table.setStyle(TableStyle(commands))
    return Table(
        [[Paragraph("<b>Légende</b>", sheet["small"]), table]],
        colWidths=[22 * mm, None],
        style=TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE")]),
    )


def _gap_notice(gaps: list[tuple[date, str]], sheet: dict) -> Paragraph:
    """Créneaux non couverts : l'information la plus importante du tableau."""
    listed = ", ".join(
        f"{french_day_name(day)} {day:%d/%m} ({code})" for day, code in gaps[:8]
    )
    if len(gaps) > 8:
        listed += f" et {len(gaps) - 8} autre(s)"
    return Paragraph(
        f'<font color="#DC2626"><b>Créneaux non couverts :</b> {listed}.</font>',
        sheet["body"],
    )


def legend_from_types(rows) -> list[ShiftLegendEntry]:
    """Construit la légende depuis les types de garde de la base."""
    return [
        ShiftLegendEntry(
            code=row.code, label=row.label, colour=row.color or "#F59E0B"
        )
        for row in rows
    ]

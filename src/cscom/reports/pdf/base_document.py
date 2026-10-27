"""Socle commun des documents PDF du centre.

Tous les documents produits par l'application partagent le même en-tête
administratif, la même numérotation et le même bloc de signature. Les
centraliser ici évite qu'un rapport imprimé en mars ne ressemble plus à celui
de janvier.

En-tête officiel (décision R2, texte exact) :

    République du Mali — Un Peuple – Un But – Une Foi
    Région de Mopti — Cercle de Mopti
    Commune de Socoura — Centre de Socoura

Les polices sont les Type 1 standard de ReportLab (Helvetica) : présentes dans
tout lecteur PDF, elles évitent d'embarquer une fonte et de dépendre de son
chargement. Elles gèrent les accents français via l'encodage WinAnsi.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from cscom.config import paths
from cscom.constants import (
    APP_PUBLISHER,
    APP_VERSION,
    COLOR_PRIMARY,
    ORG_DOC_PREFIX,
    ORG_HEADER_LINES,
    ORG_SIGNATURE_TITLE,
)
from cscom.core.clock import local_now

PRIMARY = colors.HexColor(COLOR_PRIMARY)
INK = colors.HexColor("#111827")
MUTED = colors.HexColor("#6B7280")
RULE = colors.HexColor("#D8DEE7")
ZEBRA = colors.HexColor("#F5F7FA")

MARGIN = 16 * mm
HEADER_HEIGHT = 34 * mm
FOOTER_HEIGHT = 14 * mm

FRENCH_MONTHS = (
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
)
FRENCH_DAYS = (
    "lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche",
)


def french_date(day: date) -> str:
    return f"{day.day} {FRENCH_MONTHS[day.month - 1]} {day.year}"


def french_day_name(day: date) -> str:
    return FRENCH_DAYS[day.isoweekday() - 1]


@dataclass(slots=True)
class DocumentInfo:
    """Métadonnées d'un document officiel."""

    title: str
    subtitle: str = ""
    reference: str | None = None
    period: str = ""
    author: str = ""
    landscape_mode: bool = False


def styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle(
            "DocTitle",
            parent=base["Title"],
            fontName="Helvetica-Bold",
            fontSize=15,
            leading=19,
            textColor=INK,
            spaceAfter=2,
        ),
        "subtitle": ParagraphStyle(
            "DocSubtitle",
            parent=base["Normal"],
            fontName="Helvetica",
            fontSize=10,
            leading=13,
            alignment=TA_CENTER,
            textColor=MUTED,
        ),
        "body": ParagraphStyle(
            "DocBody", parent=base["Normal"], fontName="Helvetica", fontSize=9,
            leading=12, textColor=INK,
        ),
        "small": ParagraphStyle(
            "DocSmall", parent=base["Normal"], fontName="Helvetica", fontSize=7.5,
            leading=10, textColor=MUTED,
        ),
        "section": ParagraphStyle(
            "DocSection", parent=base["Normal"], fontName="Helvetica-Bold",
            fontSize=11, leading=14, textColor=PRIMARY, spaceBefore=8, spaceAfter=4,
        ),
        "cell": ParagraphStyle(
            "DocCell", parent=base["Normal"], fontName="Helvetica", fontSize=8,
            leading=10, textColor=INK,
        ),
    }


class CscomDocument(BaseDocTemplate):
    """Gabarit officiel : en-tête sur chaque page, pied paginé."""

    def __init__(self, path: Path, info: DocumentInfo) -> None:
        pagesize = landscape(A4) if info.landscape_mode else A4
        super().__init__(
            str(path),
            pagesize=pagesize,
            leftMargin=MARGIN,
            rightMargin=MARGIN,
            topMargin=MARGIN + HEADER_HEIGHT,
            bottomMargin=MARGIN + FOOTER_HEIGHT,
            title=info.title,
            author=APP_PUBLISHER,
            subject=info.subtitle,
        )
        self.info = info
        frame = Frame(
            self.leftMargin,
            self.bottomMargin,
            self.width,
            self.height,
            id="corps",
        )
        self.addPageTemplates(
            [PageTemplate(id="officiel", frames=[frame], onPage=self._decorate)]
        )

    # --- Habillage -----------------------------------------------------------

    def _decorate(self, canvas, doc) -> None:
        canvas.saveState()
        self._draw_header(canvas)
        self._draw_footer(canvas, doc)
        canvas.restoreState()

    def _draw_header(self, canvas) -> None:
        width, height = self.pagesize
        top = height - MARGIN

        emblem = paths.emblem_path()
        if emblem.exists():
            canvas.drawImage(
                str(emblem),
                MARGIN,
                top - 20 * mm,
                width=18 * mm,
                height=18 * mm,
                mask="auto",
                preserveAspectRatio=True,
            )

        # Mentions officielles, à gauche de l'emblème.
        text_x = MARGIN + 22 * mm
        canvas.setFillColor(INK)
        canvas.setFont("Helvetica-Bold", 8.5)
        canvas.drawString(text_x, top - 5 * mm, ORG_HEADER_LINES[0])
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(text_x, top - 9 * mm, ORG_HEADER_LINES[1])
        canvas.drawString(text_x, top - 12.5 * mm, ORG_HEADER_LINES[2])

        # Référence du document, à droite.
        if self.info.reference:
            canvas.setFont("Helvetica-Bold", 8.5)
            canvas.setFillColor(PRIMARY)
            canvas.drawRightString(width - MARGIN, top - 5 * mm, self.info.reference)
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawRightString(
            width - MARGIN, top - 9 * mm, f"Édité le {french_date(local_now().date())}"
        )

        canvas.setStrokeColor(PRIMARY)
        canvas.setLineWidth(1.2)
        canvas.line(MARGIN, top - 22 * mm, width - MARGIN, top - 22 * mm)

        canvas.setFillColor(INK)
        canvas.setFont("Helvetica-Bold", 13)
        canvas.drawCentredString(width / 2, top - 28.5 * mm, self.info.title.upper())
        if self.info.period:
            canvas.setFont("Helvetica", 9)
            canvas.setFillColor(MUTED)
            canvas.drawCentredString(width / 2, top - 32.5 * mm, self.info.period)

    def _draw_footer(self, canvas, doc) -> None:
        width, _ = self.pagesize
        baseline = MARGIN + 4 * mm

        canvas.setStrokeColor(RULE)
        canvas.setLineWidth(0.5)
        canvas.line(MARGIN, baseline + 6 * mm, width - MARGIN, baseline + 6 * mm)

        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(MUTED)
        canvas.drawString(MARGIN, baseline, f"{APP_PUBLISHER} — Gestion du personnel")
        canvas.drawCentredString(width / 2, baseline, f"Page {doc.page}")
        canvas.drawRightString(width - MARGIN, baseline, f"Version {APP_VERSION}")


# --- Blocs réutilisables ------------------------------------------------------

def data_table(
    rows: list[list],
    column_widths: list[float],
    *,
    align_centre: tuple[int, ...] = (),
    zebra: bool = True,
    font_size: float = 8,
) -> Table:
    """Tableau à en-tête bleu et lignes alternées."""
    table = Table(rows, colWidths=column_widths, repeatRows=1)
    commands = [
        ("BACKGROUND", (0, 0), (-1, 0), PRIMARY),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), font_size),
        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
        ("TEXTCOLOR", (0, 1), (-1, -1), INK),
        ("GRID", (0, 0), (-1, -1), 0.4, RULE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
    ]
    for column in align_centre:
        commands.append(("ALIGN", (column, 0), (column, -1), "CENTER"))
    if zebra:
        for index in range(1, len(rows)):
            if index % 2 == 0:
                commands.append(("BACKGROUND", (0, index), (-1, index), ZEBRA))
    table.setStyle(TableStyle(commands))
    return table


def signature_block(title: str = ORG_SIGNATURE_TITLE, width: float = 70 * mm) -> Table:
    """Cartouche « nom, date et signature » en bas de document (R3)."""
    inner = Table(
        [
            [Paragraph(f"<b>{title}</b>", styles()["body"])],
            [Spacer(1, 18 * mm)],
            [Paragraph("Nom, date et signature", styles()["small"])],
        ],
        colWidths=[width],
    )
    inner.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.6, RULE),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ]
        )
    )
    return Table([["", inner]], colWidths=[None, width])


def kpi_strip(items: list[tuple[str, str]], total_width: float) -> Table:
    """Bandeau de chiffres clés en tête de rapport."""
    cells = [
        [Paragraph(f"<b>{value}</b>", styles()["title"]) for _, value in items],
        [Paragraph(label.upper(), styles()["small"]) for label, _ in items],
    ]
    column = total_width / max(1, len(items))
    table = Table(cells, colWidths=[column] * len(items))
    table.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("BOX", (0, 0), (-1, -1), 0.6, RULE),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, RULE),
                ("BACKGROUND", (0, 0), (-1, -1), ZEBRA),
                ("TOPPADDING", (0, 0), (-1, 0), 8),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 8),
            ]
        )
    )
    return table


def next_reference(kind: str, sequence: int, year: int | None = None) -> str:
    """Numérotation officielle `N° NNN/CSCOM-S/AAAA` (R4)."""
    year = year or local_now().year
    return f"N° {sequence:03d}/{ORG_DOC_PREFIX}-{kind}/{year}"


def build(path: Path, info: DocumentInfo, story: list) -> Path:
    """Assemble et écrit un document. Renvoie son chemin."""
    paths.ensure_directories()
    document = CscomDocument(path, info)
    document.build(story)
    return path


def output_path(name: str) -> Path:
    """Chemin d'export horodaté, dans le dossier des exports du poste."""
    paths.ensure_directories()
    return paths.exports_dir() / f"{name}-{local_now():%Y%m%d-%H%M%S}.pdf"

"""Génération des badges : image QR à l'écran et planche imprimable.

Le badge est **vertical**, au format carte bancaire (54 × 85,6 mm) : celui des
pochettes plastique et des porte-badges à pince ou à cordon. La planche A4 en
regroupe neuf (3 × 3) avec un tracé de découpe, pour équiper un service ou
tout le personnel en une impression.

Le QR occupe toute la largeur de la carte, marge blanche comprise : 46 mm pour
un code de 29 modules, soit des modules de 1,2 mm. La marge blanche de quatre
modules exigée par la norme fait partie de l'image : sans elle, les détecteurs
peinent à isoler le code (l'ancien badge n'en avait qu'un).

Le QR contient un jeton signé, pas le matricule : voir
``cscom.core.security.badge_token``.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import qrcode
from qrcode.constants import ERROR_CORRECT_Q
from reportlab.lib.colors import Color, HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas

from cscom.config import paths
from cscom.constants import APP_PUBLISHER, COLOR_PRIMARY
from cscom.core.clock import local_now

# Format carte bancaire, en portrait.
BADGE_WIDTH = 54 * mm
BADGE_HEIGHT = 85.6 * mm
_CORNER = 3 * mm

# Planche : 3 × 3 badges, centrés sur la page A4.
_COLUMNS = 3
_ROWS = 3
_GAP_X = 6 * mm
_GAP_Y = 5 * mm

# Zones du badge, mesurées depuis le haut de la carte.
_HEADER = 14 * mm
_FOOTER = 6.5 * mm
_QR_SIZE = 46 * mm  # image QR, marge blanche de quatre modules comprise
_QR_BORDER_MODULES = 4

_INK = HexColor("#0F172A")
_MUTED = HexColor("#64748B")
_PRIMARY_DARK = HexColor("#08508A")
_PRIMARY_SOFT = HexColor("#E6F0F9")
_CUT_LINE = HexColor("#B8C2CF")


@dataclass(frozen=True, slots=True)
class BadgeData:
    """Ce qui est imprimé sur un badge."""

    full_name: str
    matricule: str
    badge_code: str
    service: str | None = None
    position: str | None = None
    serial: int = 1


# --- Image QR ----------------------------------------------------------------

def qr_image_bytes(code: str, *, box_size: int = 10, border: int = _QR_BORDER_MODULES) -> bytes:
    """QR code en PNG.

    Correction d'erreur au niveau Q (25 %) : un badge plastifié qui traîne dans
    une poche finit rayé, et il doit rester lisible. Le jeton est en base32
    majuscule : la bibliothèque choisit le mode alphanumérique, le plus compact,
    donc les modules les plus gros à taille égale.
    """
    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_Q,
        box_size=box_size,
        border=border,
    )
    qr.add_data(code)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")

    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def qr_pixmap(code: str, size: int = 220):
    """QR code prêt à afficher dans l'interface.

    L'import de Qt est fait ici pour que ce module reste utilisable sans
    interface graphique (génération de PDF en tâche de fond, tests).
    """
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QPixmap

    pixmap = QPixmap()
    pixmap.loadFromData(qr_image_bytes(code), "PNG")
    return pixmap.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatio,
        # Transformation rapide : le lissage rendrait les modules du QR flous,
        # donc plus difficiles à décoder.
        Qt.TransformationMode.FastTransformation,
    )


# --- Planche PDF -------------------------------------------------------------

def render_badge_sheet(
    badges: list[BadgeData],
    destination: Path | None = None,
    *,
    title: str = "Badges — CSCOM de Socoura",
) -> Path:
    """Écrit une planche de badges A4 et renvoie le chemin du fichier."""
    if not badges:
        raise ValueError("Aucun badge à imprimer.")

    paths.ensure_directories()
    target = destination or (
        paths.exports_dir() / f"badges-{local_now():%Y%m%d-%H%M%S}.pdf"
    )

    canvas = Canvas(str(target), pagesize=A4)
    canvas.setTitle(title)
    canvas.setAuthor(APP_PUBLISHER)

    page_width, page_height = A4
    per_page = _COLUMNS * _ROWS
    block_width = _COLUMNS * BADGE_WIDTH + (_COLUMNS - 1) * _GAP_X
    block_height = _ROWS * BADGE_HEIGHT + (_ROWS - 1) * _GAP_Y
    origin_x = (page_width - block_width) / 2
    top_y = page_height - (page_height - block_height) / 2
    pages = (len(badges) + per_page - 1) // per_page

    for index, badge in enumerate(badges):
        if index % per_page == 0:
            if index:
                canvas.showPage()
            _page_footer(canvas, index // per_page + 1, pages, len(badges), title)

        slot = index % per_page
        column = slot % _COLUMNS
        row = slot // _COLUMNS

        x = origin_x + column * (BADGE_WIDTH + _GAP_X)
        y = top_y - (row + 1) * BADGE_HEIGHT - row * _GAP_Y
        _draw_badge(canvas, badge, x, y)

    canvas.save()
    return target


def _page_footer(canvas: Canvas, page: int, pages: int, count: int, title: str) -> None:
    canvas.setFont("Helvetica", 6.5)
    canvas.setFillColor(_MUTED)
    canvas.drawString(
        12 * mm,
        7 * mm,
        f"{title} · {count} badge(s) · découper le long des pointillés, "
        "imprimer à 100 % (sans « ajuster à la page »)",
    )
    canvas.drawRightString(A4[0] - 12 * mm, 7 * mm, f"Page {page}/{pages}")


def _draw_badge(canvas: Canvas, badge: BadgeData, x: float, y: float) -> None:
    primary = HexColor(COLOR_PRIMARY)
    top = y + BADGE_HEIGHT

    # Tracé de découpe, coins arrondis comme une carte.
    canvas.saveState()
    canvas.setStrokeColor(_CUT_LINE)
    canvas.setLineWidth(0.35)
    canvas.setDash(2, 2)
    canvas.roundRect(x, y, BADGE_WIDTH, BADGE_HEIGHT, _CORNER, stroke=1, fill=0)
    canvas.restoreState()

    # Tout le reste est découpé à la forme de la carte.
    canvas.saveState()
    clip = canvas.beginPath()
    clip.roundRect(x, y, BADGE_WIDTH, BADGE_HEIGHT, _CORNER)
    canvas.clipPath(clip, stroke=0, fill=0)

    _draw_header(canvas, x, top, primary)
    _draw_identity(canvas, badge, x, top, primary)
    _draw_qr(canvas, badge.badge_code, x, top)
    _draw_footer(canvas, badge, x, y)

    canvas.restoreState()


def _draw_header(canvas: Canvas, x: float, top: float, primary: Color) -> None:
    canvas.setFillColor(primary)
    canvas.rect(x, top - _HEADER, BADGE_WIDTH, _HEADER, stroke=0, fill=1)

    # Une diagonale plus claire donne du relief au bandeau sans le surcharger.
    canvas.setFillColor(Color(1, 1, 1, alpha=0.10))
    path = canvas.beginPath()
    path.moveTo(x + BADGE_WIDTH * 0.58, top)
    path.lineTo(x + BADGE_WIDTH, top)
    path.lineTo(x + BADGE_WIDTH, top - _HEADER)
    path.lineTo(x + BADGE_WIDTH * 0.80, top - _HEADER)
    path.close()
    canvas.drawPath(path, stroke=0, fill=1)

    # Emblème sur pastille blanche.
    disc = 10 * mm
    disc_x = x + 3.2 * mm
    disc_y = top - _HEADER + (_HEADER - disc) / 2
    canvas.setFillColor(white)
    canvas.circle(disc_x + disc / 2, disc_y + disc / 2, disc / 2, stroke=0, fill=1)
    emblem = paths.emblem_path()
    if emblem.exists():
        inset = 1.2 * mm
        canvas.drawImage(
            str(emblem),
            disc_x + inset,
            disc_y + inset,
            width=disc - 2 * inset,
            height=disc - 2 * inset,
            mask="auto",
            preserveAspectRatio=True,
        )

    text_x = disc_x + disc + 2.4 * mm
    canvas.setFillColor(white)
    canvas.setFont("Helvetica-Bold", 8.2)
    canvas.drawString(text_x, top - 6.4 * mm, "CSCOM DE SOCOURA")
    canvas.setFont("Helvetica", 5.8)
    canvas.setFillColor(Color(1, 1, 1, alpha=0.85))
    canvas.drawString(text_x, top - 9.6 * mm, "Carte professionnelle")


def _draw_identity(canvas: Canvas, badge: BadgeData, x: float, top: float, primary) -> None:
    """Nom, fonction et service, centrés entre le bandeau et le QR."""
    centre_x = x + BADGE_WIDTH / 2
    usable = BADGE_WIDTH - 6 * mm

    name_font, name_size, name_step = "Helvetica-Bold", 10.5, 4.3 * mm
    name_lines = _fit_lines(badge.full_name.upper(), name_font, name_size, usable, 2)
    if len(name_lines) > 1:
        # Un nom sur deux lignes, un peu plus petit, pour laisser respirer le bloc.
        name_size, name_step = 9.4, 3.8 * mm
        name_lines = _fit_lines(badge.full_name.upper(), name_font, name_size, usable, 2)
    info_font, info_size = "Helvetica", 6.6

    # Hauteur du bloc, pour le centrer verticalement dans l'espace disponible.
    pill_height = 4.4 * mm if badge.position else 0
    block = len(name_lines) * name_step
    if badge.position:
        block += 1.4 * mm + pill_height
    if badge.service:
        block += 3.6 * mm

    zone_top = top - _HEADER
    zone_bottom = top - _HEADER - (BADGE_HEIGHT - _HEADER - _FOOTER - _QR_SIZE)
    cursor = zone_top - max(2.2 * mm, ((zone_top - zone_bottom) - block) / 2)

    canvas.setFillColor(_INK)
    canvas.setFont(name_font, name_size)
    for line in name_lines:
        cursor -= name_step
        canvas.drawCentredString(centre_x, cursor + 0.9 * mm, line)

    if badge.position:
        cursor -= 1.4 * mm
        text = _ellipsize(badge.position, "Helvetica-Bold", 6.6, usable - 4 * mm)
        width = stringWidth(text, "Helvetica-Bold", 6.6) + 4 * mm
        canvas.setFillColor(_PRIMARY_SOFT)
        canvas.roundRect(
            centre_x - width / 2, cursor - pill_height, width, pill_height,
            pill_height / 2, stroke=0, fill=1,
        )
        canvas.setFillColor(primary)
        canvas.setFont("Helvetica-Bold", 6.6)
        canvas.drawCentredString(centre_x, cursor - pill_height + 1.45 * mm, text)
        cursor -= pill_height

    if badge.service:
        cursor -= 3.6 * mm
        canvas.setFillColor(_MUTED)
        canvas.setFont(info_font, info_size)
        canvas.drawCentredString(
            centre_x, cursor + 0.8 * mm,
            _ellipsize(badge.service, info_font, info_size, usable),
        )


def _draw_qr(canvas: Canvas, code: str, x: float, top: float) -> None:
    qr_x = x + (BADGE_WIDTH - _QR_SIZE) / 2
    qr_y = top - BADGE_HEIGHT + _FOOTER + 0.4 * mm
    canvas.drawImage(
        ImageReader(BytesIO(qr_image_bytes(code, box_size=12))),
        qr_x,
        qr_y,
        width=_QR_SIZE,
        height=_QR_SIZE,
    )


def _draw_footer(canvas: Canvas, badge: BadgeData, x: float, y: float) -> None:
    canvas.setFillColor(_PRIMARY_DARK)
    canvas.rect(x, y, BADGE_WIDTH, _FOOTER, stroke=0, fill=1)
    canvas.setFillColor(white)
    canvas.setFont("Helvetica-Bold", 7.4)
    canvas.drawString(x + 4 * mm, y + 2.2 * mm, badge.matricule)
    canvas.setFont("Helvetica", 5.6)
    canvas.setFillColor(Color(1, 1, 1, alpha=0.8))
    canvas.drawRightString(x + BADGE_WIDTH - 4 * mm, y + 2.3 * mm, f"Badge n°{badge.serial}")


# --- Texte -------------------------------------------------------------------

def _fit_lines(text: str, font: str, size: float, width: float, max_lines: int) -> list[str]:
    """Répartit un nom sur quelques lignes sans couper les mots."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if stringWidth(candidate, font, size) <= width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        lines = [*lines[: max_lines - 1], " ".join(lines[max_lines - 1 :])]
    return [_ellipsize(line, font, size, width) for line in lines] or [text]


def _ellipsize(text: str, font: str, size: float, width: float) -> str:
    if stringWidth(text, font, size) <= width:
        return text
    while text and stringWidth(text + "…", font, size) > width:
        text = text[:-1]
    return text.rstrip() + "…"

"""Génération des badges : image QR à l'écran et planche imprimable.

Le badge est au format carte bancaire (85,6 × 54 mm), le format des pochettes
plastique et des porte-badges qu'on trouve partout. La planche en regroupe huit
par page A4 avec des repères de découpe, pour n'imprimer qu'une feuille quand on
équipe une équipe entière.

Le QR contient un jeton signé, pas le matricule : voir
``cscom.core.security.badge_token``.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import qrcode
from qrcode.constants import ERROR_CORRECT_Q
from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas

from cscom.config import paths
from cscom.constants import APP_PUBLISHER, COLOR_PRIMARY
from cscom.core.clock import local_now

# Format carte bancaire.
BADGE_WIDTH = 85.6 * mm
BADGE_HEIGHT = 54 * mm

_COLUMNS = 2
_ROWS = 4
_MARGIN_X = 15 * mm
_MARGIN_Y = 20 * mm
_GAP_X = 8 * mm
_GAP_Y = 6 * mm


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

def qr_image_bytes(code: str, *, box_size: int = 10, border: int = 2) -> bytes:
    """QR code en PNG.

    Correction d'erreur au niveau Q (25 %) : un badge plastifié qui traîne dans
    une poche finit rayé, et il doit rester lisible.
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

def render_badge_sheet(badges: list[BadgeData], destination: Path | None = None) -> Path:
    """Écrit une planche de badges A4 et renvoie le chemin du fichier."""
    if not badges:
        raise ValueError("Aucun badge à imprimer.")

    paths.ensure_directories()
    target = destination or (
        paths.exports_dir() / f"badges-{local_now():%Y%m%d-%H%M%S}.pdf"
    )

    canvas = Canvas(str(target), pagesize=A4)
    canvas.setTitle("Badges — CSCOM de Socoura")
    canvas.setAuthor(APP_PUBLISHER)

    _, page_height = A4
    per_page = _COLUMNS * _ROWS

    for index, badge in enumerate(badges):
        if index > 0 and index % per_page == 0:
            canvas.showPage()

        slot = index % per_page
        column = slot % _COLUMNS
        row = slot // _COLUMNS

        x = _MARGIN_X + column * (BADGE_WIDTH + _GAP_X)
        y = page_height - _MARGIN_Y - (row + 1) * BADGE_HEIGHT - row * _GAP_Y
        _draw_badge(canvas, badge, x, y)

    canvas.save()
    return target


def _draw_badge(canvas: Canvas, badge: BadgeData, x: float, y: float) -> None:
    primary = HexColor(COLOR_PRIMARY)

    # Repères de découpe, hors du badge lui-même.
    canvas.setStrokeColor(HexColor("#BFC8D4"))
    canvas.setLineWidth(0.3)
    canvas.setDash(2, 2)
    canvas.rect(x, y, BADGE_WIDTH, BADGE_HEIGHT)
    canvas.setDash()

    # Bandeau supérieur.
    header_height = 15 * mm
    canvas.setFillColor(primary)
    canvas.rect(x, y + BADGE_HEIGHT - header_height, BADGE_WIDTH, header_height, stroke=0, fill=1)

    emblem = paths.emblem_path()
    if emblem.exists():
        canvas.drawImage(
            str(emblem),
            x + 3 * mm,
            y + BADGE_HEIGHT - header_height + 2.5 * mm,
            width=10 * mm,
            height=10 * mm,
            mask="auto",
            preserveAspectRatio=True,
        )

    canvas.setFillColor(white)
    canvas.setFont("Helvetica-Bold", 8.5)
    canvas.drawString(x + 15.5 * mm, y + BADGE_HEIGHT - 7 * mm, "CSCOM DE SOCOURA")
    canvas.setFont("Helvetica", 6)
    canvas.drawString(x + 15.5 * mm, y + BADGE_HEIGHT - 10.5 * mm, "Carte professionnelle")

    # QR à droite.
    qr_size = 26 * mm
    qr_x = x + BADGE_WIDTH - qr_size - 4 * mm
    qr_y = y + 5 * mm

    from reportlab.lib.utils import ImageReader

    canvas.drawImage(
        ImageReader(BytesIO(qr_image_bytes(badge.badge_code, box_size=8, border=1))),
        qr_x,
        qr_y,
        width=qr_size,
        height=qr_size,
    )

    # Identité à gauche.
    text_x = x + 4 * mm
    canvas.setFillColor(HexColor("#111827"))
    canvas.setFont("Helvetica-Bold", 10.5)
    name_y = y + BADGE_HEIGHT - header_height - 7 * mm
    for line in _wrap(badge.full_name.upper(), 22)[:2]:
        canvas.drawString(text_x, name_y, line)
        name_y -= 4.6 * mm

    canvas.setFont("Helvetica", 7.5)
    canvas.setFillColor(HexColor("#4B5563"))
    detail_y = name_y - 1 * mm
    for line in (badge.position, badge.service):
        if line:
            canvas.drawString(text_x, detail_y, line[:32])
            detail_y -= 3.8 * mm

    canvas.setFont("Helvetica-Bold", 8)
    canvas.setFillColor(primary)
    canvas.drawString(text_x, y + 8 * mm, badge.matricule)

    canvas.setFont("Helvetica", 5.5)
    canvas.setFillColor(HexColor("#9CA3AF"))
    canvas.drawString(text_x, y + 4.5 * mm, f"Badge n°{badge.serial}")


def _wrap(text: str, width: int) -> list[str]:
    """Découpe un nom trop long sans couper les mots."""
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) <= width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [text]

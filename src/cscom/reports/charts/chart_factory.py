"""Graphiques : rendus une fois, réutilisés à l'écran et dans les PDF.

Matplotlib est utilisé sans interface interactive (backend ``Agg``) : on produit
des images, pas des fenêtres. La même image sert au tableau de bord et au
rapport imprimé, ce qui garantit que le papier montre exactement ce que
l'écran affichait.

Parti pris graphique : peu d'encre. Pas de grille lourde, pas de cadre, pas de
légende quand un titre suffit. Un graphique de rapport administratif doit se
lire en trois secondes.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib.figure import Figure

from cscom.config import paths
from cscom.constants import (
    COLOR_DANGER,
    COLOR_PRIMARY,
    COLOR_SUCCESS,
    COLOR_WARNING,
)
from cscom.core.clock import local_now

INK = "#111827"
MUTED = "#6B7280"
GRID = "#E3E8EF"
DPI = 150


def _figure(width: float = 9.0, height: float = 3.4) -> tuple[Figure, plt.Axes]:
    figure, axes = plt.subplots(figsize=(width, height), dpi=DPI)
    figure.patch.set_facecolor("white")
    axes.set_facecolor("white")
    for side in ("top", "right"):
        axes.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        axes.spines[side].set_color(GRID)
    axes.tick_params(colors=MUTED, labelsize=8)
    axes.yaxis.grid(True, color=GRID, linewidth=0.7)
    axes.set_axisbelow(True)
    return figure, axes


def _save(figure: Figure, name: str, destination: Path | None) -> Path:
    paths.ensure_directories()
    target = destination or (
        paths.exports_dir() / f"{name}-{local_now():%Y%m%d-%H%M%S}.png"
    )
    figure.tight_layout()
    figure.savefig(target, facecolor="white", bbox_inches="tight")
    plt.close(figure)
    return target


def attendance_trend(
    series: list[tuple[date, int, int, int]], destination: Path | None = None
) -> Path:
    """Présents, retards et absents jour par jour."""
    figure, axes = _figure()

    if not series:
        axes.text(
            0.5, 0.5, "Aucune donnée sur la période",
            ha="center", va="center", color=MUTED, fontsize=11,
            transform=axes.transAxes,
        )
        axes.set_xticks([])
        axes.set_yticks([])
        return _save(figure, "tendance-presence", destination)

    days = [item[0] for item in series]
    present = [item[1] for item in series]
    late = [item[2] for item in series]
    absent = [item[3] for item in series]

    axes.plot(days, present, color=COLOR_SUCCESS, linewidth=2.2, label="Présents")
    axes.plot(days, late, color=COLOR_WARNING, linewidth=1.8, label="Dont en retard")
    axes.plot(days, absent, color=COLOR_DANGER, linewidth=1.8, label="Absents")
    axes.fill_between(days, present, color=COLOR_SUCCESS, alpha=0.08)

    axes.set_ylabel("Agents", color=MUTED, fontsize=9)
    axes.legend(frameon=False, fontsize=8, loc="upper left", ncol=3)

    # Peu d'étiquettes de dates : sur un mois, une sur cinq suffit à situer.
    step = max(1, len(days) // 8)
    axes.set_xticks(days[::step])
    axes.set_xticklabels([f"{day:%d/%m}" for day in days[::step]], rotation=0)

    return _save(figure, "tendance-presence", destination)


def service_comparison(
    by_service: dict[str, dict[str, float]], destination: Path | None = None
) -> Path:
    """Taux de présence par service, du meilleur au moins bon."""
    figure, axes = _figure(height=max(2.4, 0.42 * max(1, len(by_service)) + 1.0))

    rates: list[tuple[str, float]] = []
    for name, values in by_service.items():
        expected = values.get("expected", 0)
        present = values.get("present", 0)
        rates.append((name, 100.0 * present / expected if expected else 0.0))

    if not rates:
        axes.text(
            0.5, 0.5, "Aucun service à comparer",
            ha="center", va="center", color=MUTED, transform=axes.transAxes,
        )
        axes.set_xticks([])
        axes.set_yticks([])
        return _save(figure, "presence-par-service", destination)

    rates.sort(key=lambda item: item[1])
    names = [item[0] for item in rates]
    values = [item[1] for item in rates]

    # Couleur porteuse de sens : on repère le service en difficulté sans lire.
    colours = [
        COLOR_DANGER if value < 70 else COLOR_WARNING if value < 85 else COLOR_SUCCESS
        for value in values
    ]

    bars = axes.barh(names, values, color=colours, height=0.6)
    axes.set_xlim(0, 105)
    axes.xaxis.grid(True, color=GRID, linewidth=0.7)
    axes.yaxis.grid(False)
    axes.set_xlabel("Taux de présence (%)", color=MUTED, fontsize=9)

    for bar, value in zip(bars, values, strict=True):
        axes.text(
            value + 1.5,
            bar.get_y() + bar.get_height() / 2,
            f"{value:.0f} %",
            va="center",
            fontsize=8,
            color=INK,
        )

    return _save(figure, "presence-par-service", destination)


def late_distribution(
    employees: list[tuple[str, int]], destination: Path | None = None
) -> Path:
    """Cumul de retard par agent, les dix premiers."""
    figure, axes = _figure(height=3.2)

    top = sorted(employees, key=lambda item: item[1], reverse=True)[:10]
    if not top or all(minutes == 0 for _, minutes in top):
        axes.text(
            0.5, 0.5, "Aucun retard sur la période",
            ha="center", va="center", color=COLOR_SUCCESS, fontsize=11,
            transform=axes.transAxes,
        )
        axes.set_xticks([])
        axes.set_yticks([])
        return _save(figure, "retards", destination)

    top.reverse()
    names = [item[0] for item in top]
    hours = [item[1] / 60 for item in top]

    axes.barh(names, hours, color=COLOR_WARNING, height=0.6)
    axes.xaxis.grid(True, color=GRID, linewidth=0.7)
    axes.yaxis.grid(False)
    axes.set_xlabel("Retard cumulé (heures)", color=MUTED, fontsize=9)

    return _save(figure, "retards", destination)


def leave_usage(
    taken: float, remaining: float, destination: Path | None = None
) -> Path:
    """Congés pris et restants, pour une fiche individuelle."""
    figure, axes = plt.subplots(figsize=(3.2, 3.2), dpi=DPI)
    figure.patch.set_facecolor("white")

    total = taken + remaining
    if total <= 0:
        axes.text(0.5, 0.5, "Aucun droit", ha="center", va="center", color=MUTED)
        axes.axis("off")
        return _save(figure, "conges", destination)

    axes.pie(
        [taken, max(0.0, remaining)],
        labels=["Pris", "Restants"],
        colors=[COLOR_PRIMARY, "#D8E5F2"],
        autopct=lambda value: f"{value * total / 100:.0f} j",
        startangle=90,
        textprops={"fontsize": 9, "color": INK},
        wedgeprops={"width": 0.42},  # anneau : plus lisible qu'un camembert plein
    )
    axes.axis("equal")
    return _save(figure, "conges", destination)


def to_pixmap(path: Path):
    """Charge un graphique pour l'affichage dans l'interface."""
    from PyQt6.QtGui import QPixmap

    pixmap = QPixmap()
    pixmap.load(str(path))
    return pixmap

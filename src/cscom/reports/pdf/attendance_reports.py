"""Rapports de présence : fiche individuelle, synthèse de période, activité du centre.

Trois documents, un seul socle graphique (``base_document``) :

* **fiche individuelle** — le détail jour par jour d'un agent, celle qu'on remet
  à quelqu'un qui conteste un décompte ;
* **synthèse de période** — un tableau récapitulatif de tout le personnel ;
* **rapport d'activité** — la vue de direction, avec les chiffres clés et les
  situations à traiter.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Spacer

from cscom.core.enums import DayStatus
from cscom.core.rules.attendance_rules import format_duration
from cscom.reports.pdf.base_document import (
    DocumentInfo,
    build,
    data_table,
    kpi_strip,
    next_reference,
    output_path,
    signature_block,
    styles,
)
from cscom.services.stats_service import CentreStats, EmployeeStats

A4_WIDTH = 178 * mm  # A4 portrait moins les marges


# --- Fiche individuelle -------------------------------------------------------

def render_employee_sheet(
    stats: EmployeeStats,
    days: list,
    period_label: str,
    *,
    sequence: int = 1,
    destination: Path | None = None,
) -> Path:
    """Fiche de présence d'un agent, jour par jour."""
    target = destination or output_path(f"fiche-presence-{stats.matricule}")
    sheet = styles()

    info = DocumentInfo(
        title="Fiche de présence individuelle",
        period=period_label,
        reference=next_reference("FP", sequence),
    )

    story: list = [
        _identity_block(stats, sheet),
        Spacer(1, 5 * mm),
        kpi_strip(
            [
                ("Taux de présence", f"{stats.attendance_rate:.0f} %"),
                ("Jours présents", str(stats.present_days)),
                ("Retards", str(stats.late_days)),
                ("Absences", str(stats.absent_unjustified)),
                ("Heures", f"{stats.worked_hours:.0f} h"),
            ],
            A4_WIDTH,
        ),
        Spacer(1, 6 * mm),
        Paragraph("Détail par journée", sheet["section"]),
        _day_table(days, sheet),
        Spacer(1, 8 * mm),
        signature_block(),
    ]
    return build(target, info, story)


def _identity_block(stats: EmployeeStats, sheet: dict) -> object:
    rows = [
        ["Agent", stats.name, "Matricule", stats.matricule],
        ["Fonction", stats.position or "—", "Service", stats.service or "—"],
    ]
    return data_table(
        rows, [26 * mm, 63 * mm, 26 * mm, 63 * mm], zebra=False, font_size=8.5
    )


def _day_table(days: list, sheet: dict) -> object:
    header = ["Date", "Arrivée", "Départ", "Travaillé", "Retard", "Situation"]
    rows: list[list] = [header]

    for row in days:
        status = DayStatus(row.day_status)
        rows.append(
            [
                _fr(row.work_date),
                row.first_in or "—",
                row.last_out or "—",
                format_duration(int(row.worked_minutes or 0)),
                format_duration(int(row.late_minutes or 0))
                if row.late_minutes
                else "—",
                status.label,
            ]
        )

    if len(rows) == 1:
        rows.append(["—", "—", "—", "—", "—", "Aucun pointage sur la période"])

    return data_table(
        rows,
        [26 * mm, 24 * mm, 24 * mm, 28 * mm, 24 * mm, 52 * mm],
        align_centre=(1, 2, 3, 4),
    )


# --- Synthèse de période ------------------------------------------------------

def render_period_summary(
    stats: CentreStats,
    period_label: str,
    *,
    service_label: str = "Tous les services",
    sequence: int = 1,
    destination: Path | None = None,
) -> Path:
    """Tableau récapitulatif de tout le personnel sur une période."""
    target = destination or output_path("synthese-presence")

    info = DocumentInfo(
        title="Synthèse de présence",
        period=f"{period_label} — {service_label}",
        reference=next_reference("SP", sequence),
        landscape_mode=True,
    )

    header = [
        "Matricule", "Agent", "Service", "Attendus", "Présents",
        "Retards", "Absences", "Congés", "Taux",
    ]
    rows: list[list] = [header]
    for line in sorted(stats.employees, key=lambda item: item.name):
        rows.append(
            [
                line.matricule,
                line.name,
                line.service or "—",
                str(line.expected_days),
                str(line.present_days),
                str(line.late_days),
                str(line.absent_unjustified),
                str(line.leave_days),
                f"{line.attendance_rate:.0f} %",
            ]
        )
    if len(rows) == 1:
        rows.append(["—"] * len(header))

    widths = [24 * mm, 52 * mm, 38 * mm, 20 * mm, 20 * mm, 20 * mm, 22 * mm, 20 * mm, 18 * mm]

    story: list = [
        kpi_strip(
            [
                ("Effectif", str(stats.headcount)),
                ("Taux de présence", f"{stats.attendance_rate:.0f} %"),
                ("Retards cumulés", format_duration(stats.total_late_minutes)),
                ("Absences non justifiées", str(stats.total_unjustified)),
                ("Jours de congé", str(stats.total_leave_days)),
            ],
            254 * mm,
        ),
        Spacer(1, 6 * mm),
        data_table(rows, widths, align_centre=(3, 4, 5, 6, 7, 8)),
        Spacer(1, 8 * mm),
        signature_block(),
    ]
    return build(target, info, story)


# --- Rapport d'activité du centre ---------------------------------------------

def render_centre_report(
    stats: CentreStats,
    period_label: str,
    *,
    charts: list[Path] | None = None,
    sequence: int = 1,
    destination: Path | None = None,
) -> Path:
    """Rapport de direction : chiffres clés, services, situations à traiter."""
    target = destination or output_path("rapport-activite")
    sheet = styles()

    info = DocumentInfo(
        title="Rapport d'activité du personnel",
        period=period_label,
        reference=next_reference("RA", sequence),
    )

    story: list = [
        kpi_strip(
            [
                ("Effectif", str(stats.headcount)),
                ("Présence", f"{stats.attendance_rate:.0f} %"),
                ("Retards", format_duration(stats.total_late_minutes)),
                ("Absences", str(stats.total_unjustified)),
            ],
            A4_WIDTH,
        ),
        Spacer(1, 6 * mm),
    ]

    if charts:
        from reportlab.platypus import Image

        story.append(Paragraph("Évolution de la présence", sheet["section"]))
        for chart in charts:
            if chart.exists():
                story.append(Image(str(chart), width=A4_WIDTH, height=64 * mm))
                story.append(Spacer(1, 4 * mm))

    story.append(Paragraph("Répartition par service", sheet["section"]))
    story.append(_service_table(stats))

    late = stats.most_late()
    if late:
        story.append(Spacer(1, 5 * mm))
        story.append(Paragraph("Retards les plus importants", sheet["section"]))
        story.append(
            data_table(
                [["Agent", "Service", "Retards", "Cumul"]]
                + [
                    [item.name, item.service or "—", str(item.late_days),
                     format_duration(item.late_minutes)]
                    for item in late
                ],
                [62 * mm, 52 * mm, 30 * mm, 34 * mm],
                align_centre=(2, 3),
            )
        )

    absent = stats.most_absent()
    if absent:
        story.append(Spacer(1, 5 * mm))
        story.append(
            Paragraph("Absences non justifiées à régulariser", sheet["section"])
        )
        story.append(
            data_table(
                [["Agent", "Service", "Jours"]]
                + [
                    [item.name, item.service or "—", str(item.absent_unjustified)]
                    for item in absent
                ],
                [76 * mm, 62 * mm, 40 * mm],
                align_centre=(2,),
            )
        )

    story.append(Spacer(1, 5 * mm))
    story.append(
        Paragraph(
            f"Demandes de congé en attente : <b>{stats.pending_leaves}</b> · "
            f"Incidents ouverts au poste de pointage : <b>{stats.open_incidents}</b>",
            sheet["body"],
        )
    )
    story.append(Spacer(1, 10 * mm))
    story.append(signature_block())
    return build(target, info, story)


def _service_table(stats: CentreStats) -> object:
    rows: list[list] = [["Service", "Effectif", "Jours attendus", "Présences", "Taux"]]
    for name, values in sorted(stats.by_service.items()):
        expected = values["expected"]
        present = values["present"]
        rate = (100.0 * present / expected) if expected else 0.0
        rows.append(
            [
                name,
                str(int(values["headcount"])),
                str(int(expected)),
                str(int(present)),
                f"{rate:.0f} %",
            ]
        )
    if len(rows) == 1:
        rows.append(["—", "0", "0", "0", "0 %"])
    return data_table(
        rows, [62 * mm, 26 * mm, 34 * mm, 30 * mm, 26 * mm], align_centre=(1, 2, 3, 4)
    )


def _fr(iso: str) -> str:
    try:
        return date.fromisoformat(iso).strftime("%d/%m/%Y")
    except (ValueError, TypeError):
        return str(iso)

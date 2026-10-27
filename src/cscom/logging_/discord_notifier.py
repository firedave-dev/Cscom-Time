"""Notifications Discord : mise en forme, file d'attente, envoi différé.

Trois exigences ont dicté ce module :

1. **Le webhook ne doit jamais bloquer l'application.** Tout part dans un fil
   séparé ; si Discord est lent ou injoignable, personne au centre ne s'en
   aperçoit.
2. **Rien ne se perd hors ligne.** Chaque message est d'abord écrit en base
   (``discord_outbox``), puis envoyé. Une coupure de trois jours se rattrape
   toute seule, avec la mention « différé » et l'heure réelle de l'événement.
3. **200 pointages par jour rendraient le salon illisible** et dépasseraient
   les limites de Discord (30 messages par minute et par webhook). Les
   pointages ordinaires sont donc **agrégés toutes les 30 minutes** (W2) ; les
   anomalies partent immédiatement.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta

import requests
from sqlalchemy import and_, insert, select, update
from sqlalchemy.engine import Connection

from cscom.core.clock import local_now, parse_iso, utc_iso
from cscom.core.enums import AuditCategory, Severity
from cscom.data import schema

# Couleurs des embeds (décision W1).
COLOUR_ARRIVAL = 0x22C55E  # vert
COLOUR_DEPARTURE = 0x3B82F6  # bleu
COLOUR_CHANGE = 0xF59E0B  # orange
COLOUR_ALERT = 0xEF4444  # rouge
COLOUR_AUTH = 0x6B7280  # gris

# Salons possibles. Un déploiement peut n'en configurer qu'un.
CHANNEL_PUNCH = "punch"
CHANNEL_CHANGE = "change"
CHANNEL_SECURITY = "security"
CHANNEL_AUTH = "auth"
CHANNEL_DEFAULT = "default"

AGGREGATION_MINUTES = 30
MAX_ATTEMPTS = 10
REQUEST_TIMEOUT = 8


def channel_for(category: AuditCategory, severity: Severity) -> str:
    """Salon de destination d'une entrée de journal."""
    if severity in (Severity.ERROR, Severity.CRITICAL):
        return CHANNEL_SECURITY
    if category is AuditCategory.SECURITY:
        return CHANNEL_SECURITY
    if category is AuditCategory.AUTH:
        return CHANNEL_AUTH
    if category is AuditCategory.PUNCH:
        return CHANNEL_PUNCH
    if category in (
        AuditCategory.CORRECTION,
        AuditCategory.EMPLOYEE,
        AuditCategory.LEAVE,
        AuditCategory.SHIFT,
        AuditCategory.CONFIG,
    ):
        return CHANNEL_CHANGE
    return CHANNEL_DEFAULT


def is_routine_punch(category: AuditCategory, action: str, severity: Severity) -> bool:
    """Pointage ordinaire, à regrouper plutôt qu'à annoncer un par un (W2).

    Un retard ou un refus n'est pas ordinaire : il part tout de suite.
    """
    if category is not AuditCategory.PUNCH:
        return False
    if severity in (Severity.WARNING, Severity.ERROR, Severity.CRITICAL):
        return False
    return action.startswith(("punch.in", "punch.out"))


def colour_for(action: str, category: AuditCategory, severity: Severity) -> int:
    if severity in (Severity.ERROR, Severity.CRITICAL):
        return COLOUR_ALERT
    if action.startswith("punch.in"):
        return COLOUR_ARRIVAL
    if action.startswith("punch.out"):
        return COLOUR_DEPARTURE
    if category is AuditCategory.AUTH:
        return COLOUR_AUTH
    if severity is Severity.WARNING:
        return COLOUR_CHANGE
    return COLOUR_CHANGE if category is not AuditCategory.PUNCH else COLOUR_ARRIVAL


@dataclass(frozen=True, slots=True)
class Embed:
    """Un message Discord prêt à poster."""

    title: str
    description: str
    colour: int
    fields: list[tuple[str, str, bool]]
    footer: str
    timestamp: str
    mention_here: bool = False

    def payload(self) -> dict:
        body: dict = {
            "embeds": [
                {
                    "title": self.title[:256],
                    "description": self.description[:4000],
                    "color": self.colour,
                    "fields": [
                        {"name": name[:256], "value": (value or "—")[:1024], "inline": inline}
                        for name, value, inline in self.fields[:25]
                    ],
                    "footer": {"text": self.footer[:2048]},
                    "timestamp": self.timestamp,
                }
            ]
        }
        if self.mention_here:
            body["content"] = "@here"
        return body


def embed_from_audit(row, *, deferred: bool = False) -> Embed:
    """Transforme une entrée du journal en message lisible.

    Le message reste en français et sans jargon : ces salons sont lus par la
    direction du centre, pas par un développeur.
    """
    category = AuditCategory(row.category)
    severity = Severity(row.severity)
    occurred = parse_iso(row.occurred_at)

    fields: list[tuple[str, str, bool]] = []
    if row.entity_label:
        fields.append(("Concerne", row.entity_label, True))
    if row.username_snapshot:
        fields.append(("Par", row.username_snapshot, True))
    if row.device_name:
        fields.append(("Poste", row.device_name, True))
    if row.justification:
        fields.append(("Justification", row.justification, False))

    if row.details_json:
        try:
            details = json.loads(row.details_json)
        except (ValueError, TypeError):
            details = {}
        if details.get("late_minutes"):
            fields.append(("Retard", f"{details['late_minutes']} min", True))

    footer = f"CSCOM de Socoura · {category.value.lower()}"
    if deferred:
        footer += " · message différé"

    return Embed(
        title=_title_for(row, severity),
        description=row.message,
        colour=colour_for(row.action, category, severity),
        fields=fields,
        footer=footer,
        timestamp=(occurred or local_now()).isoformat(),
        mention_here=severity is Severity.CRITICAL,  # W4
    )


def _title_for(row, severity: Severity) -> str:
    icons = {
        "punch.in": "🟢 Arrivée",
        "punch.out": "🔵 Départ",
        "auth.login": "⚪ Connexion",
        "auth.logout": "⚪ Déconnexion",
        "leave.approve": "🟠 Congé validé",
        "leave.reject": "🟠 Congé refusé",
        "employee.create": "🟠 Nouvel employé",
        "face.enroll": "🟠 Visage enregistré",
    }
    for prefix, label in icons.items():
        if row.action.startswith(prefix):
            return label
    if severity in (Severity.ERROR, Severity.CRITICAL):
        return "🔴 Alerte"
    if severity is Severity.WARNING:
        return "🟠 Attention"
    return "ℹ️ Information"


def aggregated_embed(rows: list, since: datetime) -> Embed:
    """Récapitulatif des pointages ordinaires (W2).

    Les noms figurent en clair : décision W3.
    """
    arrivals = [row for row in rows if row.action.startswith("punch.in")]
    departures = [row for row in rows if row.action.startswith("punch.out")]
    late = [row for row in rows if row.severity == Severity.WARNING.value]

    lines = []
    if arrivals:
        lines.append(f"**{len(arrivals)}** arrivée(s)")
    if departures:
        lines.append(f"**{len(departures)}** départ(s)")
    if late:
        lines.append(f"**{len(late)}** avec retard")

    fields: list[tuple[str, str, bool]] = []
    if arrivals:
        fields.append(("Arrivées", _names(arrivals), False))
    if departures:
        fields.append(("Départs", _names(departures), False))

    return Embed(
        title="🟢 Pointages",
        description=" · ".join(lines) or "Aucun pointage sur la période.",
        colour=COLOUR_ARRIVAL,
        fields=fields,
        footer=f"CSCOM de Socoura · depuis {since:%H:%M}",
        timestamp=local_now().isoformat(),
    )


def _names(rows: list) -> str:
    labels = [row.entity_label or row.message for row in rows[:20]]
    text = "\n".join(f"• {label}" for label in labels)
    if len(rows) > 20:
        text += f"\n… et {len(rows) - 20} autre(s)"
    return text or "—"


# --- File d'attente -----------------------------------------------------------

class DiscordQueue:
    """File locale des messages à poster. Purement locale, jamais synchronisée."""

    def enqueue(
        self, conn: Connection, embed: Embed, *, channel: str, audit_uuid: str | None = None
    ) -> None:
        conn.execute(
            insert(schema.discord_outbox),
            {
                "audit_log_uuid": audit_uuid,
                "webhook_target": channel,
                "payload_json": json.dumps(embed.payload(), ensure_ascii=False),
                "status": "PENDING",
                "attempts": 0,
                "last_error": None,
                "next_retry_at": None,
                "created_at": utc_iso(),
                "sent_at": None,
            },
        )

    def pending(self, conn: Connection, limit: int = 25) -> list:
        now = utc_iso()
        stmt = (
            select(schema.discord_outbox)
            .where(
                and_(
                    schema.discord_outbox.c.status.in_(("PENDING", "FAILED")),
                    schema.discord_outbox.c.attempts < MAX_ATTEMPTS,
                )
            )
            .order_by(schema.discord_outbox.c.id)
            .limit(limit)
        )
        rows = list(conn.execute(stmt).all())
        return [
            row
            for row in rows
            if not row.next_retry_at or row.next_retry_at <= now
        ]

    def mark_sent(self, conn: Connection, entry_id: int) -> None:
        conn.execute(
            update(schema.discord_outbox)
            .where(schema.discord_outbox.c.id == entry_id)
            .values(status="SENT", sent_at=utc_iso(), last_error=None)
        )

    def mark_failed(self, conn: Connection, entry_id: int, attempts: int, error: str) -> None:
        # Report exponentiel, plafonné à une heure.
        delay = min(3600, 60 * (2 ** min(attempts, 6)))
        status = "ABANDONED" if attempts + 1 >= MAX_ATTEMPTS else "FAILED"
        conn.execute(
            update(schema.discord_outbox)
            .where(schema.discord_outbox.c.id == entry_id)
            .values(
                status=status,
                attempts=attempts + 1,
                last_error=error[:500],
                next_retry_at=utc_iso(local_now() + timedelta(seconds=delay)),
            )
        )

    def count_pending(self, conn: Connection) -> int:
        from sqlalchemy import func

        return conn.execute(
            select(func.count())
            .select_from(schema.discord_outbox)
            .where(schema.discord_outbox.c.status.in_(("PENDING", "FAILED")))
        ).scalar_one()


# --- Envoi --------------------------------------------------------------------

def post(url: str, payload: dict, *, timeout: int = REQUEST_TIMEOUT) -> tuple[bool, str]:
    """Poste un message. Renvoie (succès, message d'erreur)."""
    if not url:
        return False, "Aucune adresse de webhook configurée."
    try:
        response = requests.post(url, json=payload, timeout=timeout)
    except requests.RequestException as exc:
        return False, str(exc)

    if response.status_code == 429:
        # Discord demande d'attendre : ce n'est pas une erreur définitive.
        return False, "Trop de messages envoyés, nouvelle tentative plus tard."
    if 200 <= response.status_code < 300:
        return True, ""
    return False, f"Discord a répondu {response.status_code}."

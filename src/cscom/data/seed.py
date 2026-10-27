"""Données initiales du centre.

Ces valeurs proviennent de ``docs/05-decisions.md``. Les listes de services et de
fonctions sont des propositions : l'interface permet d'en ajouter (option
« Autre »), d'en renommer ou d'en désactiver. Rien ici n'est figé pour l'usage,
seulement pour le démarrage.

Le semis est idempotent : relancer l'application ne duplique rien et n'écrase
aucune modification faite par l'administration.
"""

from __future__ import annotations

import uuid as uuid_module
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.engine import Connection

from cscom.constants import COLOR_PRIMARY
from cscom.core.clock import utc_iso
from cscom.core.enums import Role
from cscom.core.security.permissions import ALL_PERMISSIONS, ROLE_PERMISSIONS
from cscom.data import schema

SYSTEM_DEVICE = "system"


def _new_uuid() -> str:
    return str(uuid_module.uuid4())


def _sync_fields(now: str) -> dict[str, Any]:
    return {
        "created_at": now,
        "updated_at": now,
        "rev": 1,
        "origin_device": SYSTEM_DEVICE,
        "updated_by": None,
        "deleted_at": None,
    }


# --- Référentiels ------------------------------------------------------------

SERVICES: tuple[tuple[str, str, bool], ...] = (
    # (code, libellé, service de garde)
    ("DIR", "Direction", False),
    ("CONS", "Consultations", True),
    ("MAT", "Maternité", True),
    ("LAB", "Laboratoire", True),
    ("PHARM", "Pharmacie", False),
    ("HYG", "Hygiène & Assainissement", False),
    ("ADM", "Administration", False),
)

POSITIONS: tuple[tuple[str, str, str], ...] = (
    # (code, intitulé, catégorie)
    ("MEDCHEF", "Médecin chef", "Médical"),
    ("MED", "Médecin", "Médical"),
    ("SAGEF", "Sage-femme", "Paramédical"),
    ("INFOBS", "Infirmière obstétricienne", "Paramédical"),
    ("INF", "Infirmier", "Paramédical"),
    ("MATRONE", "Matrone", "Paramédical"),
    ("AIDESOIG", "Aide-soignant", "Paramédical"),
    ("TECHLAB", "Technicien de laboratoire", "Paramédical"),
    ("PHARMG", "Gérant de pharmacie", "Paramédical"),
    ("HYGAG", "Agent d'hygiène", "Support"),
    ("SECR", "Secrétaire", "Administratif"),
    ("COMPTA", "Comptable", "Administratif"),
    ("GARDIEN", "Gardien", "Support"),
    ("CHAUFF", "Chauffeur", "Support"),
)

# Décision C1 : droit du travail malien.
LEAVE_TYPES: tuple[dict[str, Any], ...] = (
    {
        "code": "ANNUAL",
        "label": "Congé annuel",
        "is_paid": True,
        "deducts_balance": True,
        "counts_working_days_only": True,
        "requires_document": False,
        "max_days_per_year": 30.0,
        "min_notice_days": 7,
        "color": "#0B6FB8",
        "display_order": 1,
    },
    {
        "code": "SICK",
        "label": "Congé maladie",
        "is_paid": True,
        "deducts_balance": False,
        "counts_working_days_only": False,
        "requires_document": True,
        "max_days_per_year": None,
        "min_notice_days": 0,
        "color": "#DC2626",
        "display_order": 2,
    },
    {
        "code": "MATERNITY",
        "label": "Congé de maternité",
        "is_paid": True,
        "deducts_balance": False,
        "counts_working_days_only": False,
        "requires_document": True,
        "max_days_per_year": 98.0,  # 14 semaines
        "min_notice_days": 0,
        "color": "#EC4899",
        "display_order": 3,
    },
    {
        "code": "EXCEPTIONAL",
        "label": "Congé exceptionnel (événement familial)",
        "is_paid": True,
        "deducts_balance": False,
        "counts_working_days_only": True,
        "requires_document": False,
        "max_days_per_year": 10.0,
        "min_notice_days": 0,
        "color": "#8B5CF6",
        "display_order": 4,
    },
    {
        "code": "UNPAID",
        "label": "Congé sans solde",
        "is_paid": False,
        "deducts_balance": False,
        "counts_working_days_only": False,
        "requires_document": False,
        "max_days_per_year": None,
        "min_notice_days": 7,
        "color": "#6B7280",
        "display_order": 5,
    },
    {
        "code": "RECOVERY",
        "label": "Récupération",
        "is_paid": True,
        "deducts_balance": False,
        "counts_working_days_only": True,
        "requires_document": False,
        "max_days_per_year": None,
        "min_notice_days": 0,
        "color": "#16A34A",
        "display_order": 6,
    },
)

# Décision G1.
SHIFT_TYPES: tuple[dict[str, Any], ...] = (
    {
        "code": "J",
        "label": "Garde de jour",
        "start_time": "08:00",
        "end_time": "20:00",
        "crosses_midnight": False,
        "duration_minutes": 720,
        "is_on_call": False,
        "requires_punch": True,
        "min_rest_after_min": 0,
        "color": "#F59E0B",
    },
    {
        "code": "N",
        "label": "Garde de nuit",
        "start_time": "20:00",
        "end_time": "08:00",
        "crosses_midnight": True,
        "duration_minutes": 720,
        "is_on_call": False,
        "requires_punch": True,
        "min_rest_after_min": 720,
        "color": "#4F46E5",
    },
    {
        "code": "G24",
        "label": "Garde de 24 heures",
        "start_time": "08:00",
        "end_time": "08:00",
        "crosses_midnight": True,
        "duration_minutes": 1440,
        "is_on_call": False,
        "requires_punch": True,
        "min_rest_after_min": 1440,  # repos de sécurité (décision G4)
        "color": "#DC2626",
    },
    {
        "code": "ASTR",
        "label": "Astreinte à domicile",
        "start_time": "20:00",
        "end_time": "08:00",
        "crosses_midnight": True,
        "duration_minutes": 720,
        "is_on_call": True,
        "requires_punch": False,  # pas de présence physique : pas de pointage
        "min_rest_after_min": 0,
        "color": "#0EA5E9",
    },
)

# Décisions H1/H2 : 08:00–16:00 du lundi au vendredi, samedi 08:00–12:00.
DEFAULT_SCHEDULE_DAYS: tuple[dict[str, Any], ...] = (
    {"weekday": 1, "start": "08:00", "end": "16:00", "bs": "12:30", "be": "13:30"},
    {"weekday": 2, "start": "08:00", "end": "16:00", "bs": "12:30", "be": "13:30"},
    {"weekday": 3, "start": "08:00", "end": "16:00", "bs": "12:30", "be": "13:30"},
    {"weekday": 4, "start": "08:00", "end": "16:00", "bs": "12:30", "be": "13:30"},
    {"weekday": 5, "start": "08:00", "end": "16:00", "bs": "12:30", "be": "13:30"},
    {"weekday": 6, "start": "08:00", "end": "12:00", "bs": None, "be": None},
    {"weekday": 7, "start": None, "end": None, "bs": None, "be": None},
)

# Jours fériés maliens à date fixe. Les fêtes musulmanes suivent le calendrier
# lunaire : elles sont saisies chaque année par l'administration, l'application
# ne peut pas les deviner.
FIXED_HOLIDAYS: tuple[tuple[str, str], ...] = (
    ("01-01", "Jour de l'An"),
    ("01-20", "Fête de l'Armée"),
    ("03-26", "Journée des Martyrs"),
    ("05-01", "Fête du Travail"),
    ("05-25", "Journée de l'Afrique"),
    ("09-22", "Fête de l'Indépendance"),
    ("12-25", "Noël"),
)

ALERT_RULES: tuple[dict[str, Any], ...] = (
    {
        "code": "REPEATED_LATE",
        "label": "Retards répétés",
        "threshold_value": 3.0,
        "window_days": 30,
        "severity": "WARNING",
        "notify_discord": True,
    },
    {
        "code": "UNJUSTIFIED_ABSENCE",
        "label": "Absences non justifiées",
        "threshold_value": 2.0,
        "window_days": 30,
        "severity": "CRITICAL",
        "notify_discord": True,
    },
    {
        "code": "LOW_LEAVE_BALANCE",
        "label": "Solde de congés bientôt épuisé",
        "threshold_value": 3.0,
        "window_days": 365,
        "severity": "INFO",
        "notify_discord": False,  # décision A5 : pas de Discord pour les INFO
    },
    {
        "code": "INCOMPLETE_PUNCH",
        "label": "Pointage incomplet",
        "threshold_value": 1.0,
        "window_days": 1,
        "severity": "WARNING",
        "notify_discord": True,
    },
    {
        "code": "UNRESOLVED_CONFLICT",
        "label": "Conflit de synchronisation non résolu",
        "threshold_value": 7.0,
        "window_days": 7,
        "severity": "CRITICAL",
        "notify_discord": True,
    },
)

# (clé, valeur, type, libellé, catégorie, rôle minimum)
DEFAULT_SETTINGS: tuple[tuple[str, str, str, str, str, str], ...] = (
    ("center.name", "Centre de Santé Communautaire de Socoura", "string",
     "Nom du centre", "general", "DEV"),
    ("attendance.punches_per_day", "2", "int",
     "Nombre de pointages par jour", "attendance", "DEV"),
    ("attendance.duplicate_window_min", "3", "int",
     "Délai avant d'accepter un nouveau pointage (minutes)", "attendance", "ADMIN"),
    ("attendance.window_start", "05:00", "string",
     "Heure d'ouverture du pointage", "attendance", "ADMIN"),
    ("attendance.window_end", "23:59", "string",
     "Heure de fermeture du pointage", "attendance", "ADMIN"),
    ("attendance.auto_absent_hour", "20:00", "string",
     "Heure de bascule en absence si aucun pointage", "attendance", "ADMIN"),
    ("face.threshold", "0.60", "float",
     "Seuil de reconnaissance du visage", "security", "DEV"),
    ("face.max_attempts", "3", "int",
     "Nombre d'essais de reconnaissance", "security", "DEV"),
    ("face.liveness_enabled", "1", "bool",
     "Vérifier que le visage est bien réel", "security", "DEV"),
    ("leave.carry_over_max_days", "10", "int",
     "Report maximum de congés (jours)", "leave", "ADMIN"),
    ("leave.carry_over_deadline", "03-31", "string",
     "Date limite d'utilisation du report", "leave", "ADMIN"),
    ("leave.accrual_per_month", "2.5", "float",
     "Jours de congé acquis par mois", "leave", "ADMIN"),
    ("leave.service_absence_warning_pct", "30", "int",
     "Seuil d'alerte d'effectif absent par service (%)", "leave", "ADMIN"),
    ("sync.interval_seconds", "60", "int",
     "Fréquence de synchronisation (secondes)", "sync", "DEV"),
    ("sync.enabled", "1", "bool", "Synchronisation activée", "sync", "DEV"),
    ("discord.enabled", "1", "bool", "Envoi vers Discord", "discord", "DEV"),
    ("discord.punch_batch_minutes", "30", "int",
     "Regroupement des pointages envoyés (minutes)", "discord", "DEV"),
    ("discord.webhook_default", "", "secret", "Webhook — pointages", "discord", "DEV"),
    ("discord.webhook_changes", "", "secret", "Webhook — modifications", "discord", "DEV"),
    ("discord.webhook_security", "", "secret", "Webhook — sécurité", "discord", "DEV"),
    ("discord.webhook_auth", "", "secret", "Webhook — connexions", "discord", "DEV"),
    ("ui.theme", "light", "string", "Thème de l'interface", "general", "ADMIN"),
    ("backup.retention_days", "30", "int",
     "Conservation des sauvegardes (jours)", "general", "DEV"),
    ("audit.retention_years", "3", "int",
     "Conservation du journal (années)", "security", "DEV"),
)


# --- Exécution ---------------------------------------------------------------

def _existing_codes(conn: Connection, table: Any, column: str) -> set[str]:
    return set(conn.execute(select(table.c[column])).scalars().all())


def seed_permissions(conn: Connection) -> int:
    """Écrit le catalogue de permissions et la matrice des rôles."""
    now = utc_iso()
    known = _existing_codes(conn, schema.permissions, "code")
    rows = [
        {
            "code": permission.code,
            "module": permission.module,
            "label": permission.label,
            "is_critical": permission.is_critical,
        }
        for permission in ALL_PERMISSIONS
        if permission.code not in known
    ]
    if rows:
        conn.execute(insert(schema.permissions), rows)

    existing_pairs = set(
        conn.execute(
            select(schema.role_permissions.c.role, schema.role_permissions.c.permission_code)
        ).all()
    )
    grants = [
        {"role": role.value, "permission_code": code, "granted": True, "updated_at": now}
        for role, codes in ROLE_PERMISSIONS.items()
        for code in sorted(codes)
        if (role.value, code) not in existing_pairs
    ]
    if grants:
        conn.execute(insert(schema.role_permissions), grants)
    return len(rows) + len(grants)


def seed_services(conn: Connection) -> int:
    now = utc_iso()
    known = _existing_codes(conn, schema.services, "code")
    rows = [
        {
            "uuid": _new_uuid(),
            "code": code,
            "name": name,
            "has_night_shift": night,
            "color": COLOR_PRIMARY,
            "display_order": order,
            "is_active": True,
            **_sync_fields(now),
        }
        for order, (code, name, night) in enumerate(SERVICES, start=1)
        if code not in known
    ]
    if rows:
        conn.execute(insert(schema.services), rows)
    return len(rows)


def seed_positions(conn: Connection) -> int:
    now = utc_iso()
    known = _existing_codes(conn, schema.positions, "code")
    rows = [
        {
            "uuid": _new_uuid(),
            "code": code,
            "title": title,
            "category": category,
            "is_active": True,
            **_sync_fields(now),
        }
        for code, title, category in POSITIONS
        if code not in known
    ]
    if rows:
        conn.execute(insert(schema.positions), rows)
    return len(rows)


def seed_leave_types(conn: Connection) -> int:
    now = utc_iso()
    known = _existing_codes(conn, schema.leave_types, "code")
    rows = []
    for entry in LEAVE_TYPES:
        if entry["code"] in known:
            continue
        rows.append(
            {
                "uuid": _new_uuid(),
                "max_consecutive_days": None,
                "allows_half_day": True,
                "requires_second_approval": False,  # décision C8 : un seul niveau
                "is_active": True,
                **entry,
                **_sync_fields(now),
            }
        )
    if rows:
        conn.execute(insert(schema.leave_types), rows)
    return len(rows)


def seed_shift_types(conn: Connection) -> int:
    now = utc_iso()
    known = _existing_codes(conn, schema.shift_types, "code")
    rows = [
        {"uuid": _new_uuid(), "is_active": True, **entry, **_sync_fields(now)}
        for entry in SHIFT_TYPES
        if entry["code"] not in known
    ]
    if rows:
        conn.execute(insert(schema.shift_types), rows)
    return len(rows)


def seed_default_schedule(conn: Connection) -> int:
    """Horaire administratif par défaut, rattaché à tous les services."""
    now = utc_iso()
    existing = conn.execute(
        select(schema.work_schedules.c.uuid).where(schema.work_schedules.c.is_default.is_(True))
    ).scalar_one_or_none()
    if existing:
        return 0

    schedule_uuid = _new_uuid()
    conn.execute(
        insert(schema.work_schedules),
        {
            "uuid": schedule_uuid,
            "name": "Horaire administratif",
            "description": "08h00–16h00 du lundi au vendredi, samedi 08h00–12h00.",
            "late_tolerance_min": 15,
            "early_leave_tolerance_min": 10,
            "absence_threshold_min": 240,
            "min_break_min": 60,
            "counts_overtime": False,
            "is_default": True,
            "is_active": True,
            **_sync_fields(now),
        },
    )

    day_rows = []
    for day in DEFAULT_SCHEDULE_DAYS:
        working = day["start"] is not None
        expected = 0
        if working:
            start_h, start_m = (int(part) for part in day["start"].split(":"))
            end_h, end_m = (int(part) for part in day["end"].split(":"))
            expected = (end_h * 60 + end_m) - (start_h * 60 + start_m)
            if day["bs"]:
                bs_h, bs_m = (int(part) for part in day["bs"].split(":"))
                be_h, be_m = (int(part) for part in day["be"].split(":"))
                expected -= (be_h * 60 + be_m) - (bs_h * 60 + bs_m)
        day_rows.append(
            {
                "uuid": _new_uuid(),
                "schedule_uuid": schedule_uuid,
                "weekday": day["weekday"],
                "is_working_day": working,
                "start_time": day["start"],
                "end_time": day["end"],
                "break_start": day["bs"],
                "break_end": day["be"],
                "crosses_midnight": False,
                "expected_minutes": expected,
                **_sync_fields(now),
            }
        )
    conn.execute(insert(schema.work_schedule_days), day_rows)
    return 1 + len(day_rows)


def seed_holidays(conn: Connection, year: int) -> int:
    """Jours fériés à date fixe pour l'année demandée."""
    now = utc_iso()
    known = {
        value
        for value in conn.execute(select(schema.holidays.c.holiday_date)).scalars().all()
        if value.startswith(str(year))
    }
    rows = [
        {
            "uuid": _new_uuid(),
            "holiday_date": f"{year}-{day}",
            "label": label,
            "is_recurring": True,
            "is_paid": True,
            "scope": "ALL",
            **_sync_fields(now),
        }
        for day, label in FIXED_HOLIDAYS
        if f"{year}-{day}" not in known
    ]
    if rows:
        conn.execute(insert(schema.holidays), rows)
    return len(rows)


def seed_alert_rules(conn: Connection) -> int:
    now = utc_iso()
    known = _existing_codes(conn, schema.alert_rules, "code")
    rows = [
        {"is_enabled": True, "updated_at": now, **entry}
        for entry in ALERT_RULES
        if entry["code"] not in known
    ]
    if rows:
        conn.execute(insert(schema.alert_rules), rows)
    return len(rows)


def seed_settings(conn: Connection) -> int:
    now = utc_iso()
    known = _existing_codes(conn, schema.app_settings, "key")
    rows = [
        {
            "key": key,
            "value": value,
            "value_type": value_type,
            "label": label,
            "category": category,
            "min_role": min_role,
            "is_synced": category not in ("general",),
            "updated_at": now,
            "updated_by": None,
        }
        for key, value, value_type, label, category, min_role in DEFAULT_SETTINGS
        if key not in known
    ]
    if rows:
        conn.execute(insert(schema.app_settings), rows)
    return len(rows)


def seed_all(conn: Connection, *, year: int) -> dict[str, int]:
    """Semis complet. Sûr à relancer : n'écrase jamais l'existant."""
    return {
        "permissions": seed_permissions(conn),
        "services": seed_services(conn),
        "positions": seed_positions(conn),
        "leave_types": seed_leave_types(conn),
        "shift_types": seed_shift_types(conn),
        "schedule": seed_default_schedule(conn),
        "holidays": seed_holidays(conn, year),
        "alert_rules": seed_alert_rules(conn),
        "settings": seed_settings(conn),
    }


def role_default_username(role: Role) -> str:
    """Identifiants des trois comptes de base (docs/03-mongodb-sync.md §4)."""
    return {Role.POINTAGE: "pointage", Role.ADMIN: "administration", Role.DEV: "dev"}[role]

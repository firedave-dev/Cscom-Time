"""Constantes globales de l'application.

Tout ce qui est susceptible de changer d'un déploiement à l'autre vit dans
``app_settings`` (base de données). Ce module ne contient que ce qui est figé
au niveau du code : identité de l'organisation, palette, formats.
"""

from __future__ import annotations

APP_NAME = "CSCOM Socoura"
APP_FULL_NAME = "Gestion du personnel — CSCOM de Socoura"
APP_VERSION = "1.1.0"
APP_PUBLISHER = "Centre de Santé Communautaire de Socoura"

# --- Identité officielle (docs/05-decisions.md, R2) --------------------------
# Reproduit tel quel en en-tête des documents PDF.
ORG_HEADER_LINES: tuple[str, ...] = (
    "République du Mali — Un Peuple – Un But – Une Foi",
    "Région de Mopti — Cercle de Mopti",
    "Commune de Socoura — Centre de Socoura",
)
ORG_SIGNATURE_TITLE = "Le Directeur Technique du Centre"
ORG_DOC_PREFIX = "CSCOM-S"  # numérotation N° NNN/CSCOM-S/AAAA

# --- Fuseau horaire ----------------------------------------------------------
# Le Mali est à UTC+0 toute l'année : pas de bascule heure d'été.
TIMEZONE = "Africa/Bamako"
UTC_OFFSET_MINUTES = 0

# --- Palette (dérivée de l'étoile de vie) ------------------------------------
COLOR_PRIMARY = "#0B6FB8"
COLOR_PRIMARY_DARK = "#095A96"
COLOR_PRIMARY_LIGHT = "#E7F1FA"
COLOR_SUCCESS = "#16A34A"
COLOR_WARNING = "#F59E0B"
COLOR_DANGER = "#DC2626"
COLOR_NEUTRAL = "#6B7280"

# --- Formats -----------------------------------------------------------------
MATRICULE_PREFIX = "CSC"
MATRICULE_FORMAT = "{prefix}-{year}-{seq:03d}"  # CSC-2026-014
LEAVE_REF_FORMAT = "CG-{year}-{seq:04d}"  # CG-2026-0042
DATE_FMT = "%Y-%m-%d"
TIME_FMT = "%H:%M"
DATETIME_DISPLAY_FMT = "%d/%m/%Y à %H:%M"
DATE_DISPLAY_FMT = "%d/%m/%Y"

# --- Sécurité ----------------------------------------------------------------
BADGE_TOKEN_VERSION = 1
MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_MINUTES = 15
SESSION_IDLE_TIMEOUT_MINUTES = 20  # verrouillage auto d'un poste ADMIN
MIN_PASSWORD_LENGTH = 8
MIN_JUSTIFICATION_LENGTH = 10  # aligné sur le CHECK SQL des corrections

# --- Schéma ------------------------------------------------------------------
SCHEMA_VERSION = 1

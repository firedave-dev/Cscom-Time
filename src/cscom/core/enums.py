"""Énumérations métier.

Les valeurs sont strictement alignées sur les contraintes ``CHECK`` du schéma
SQLite (docs/02-schema-sqlite.sql). Toute modification ici impose une migration.
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    """Les trois niveaux de compte (docs/03-mongodb-sync.md §5)."""

    POINTAGE = "POINTAGE"
    ADMIN = "ADMIN"
    DEV = "DEV"

    @property
    def label(self) -> str:
        return {
            Role.POINTAGE: "Chargé de pointage",
            Role.ADMIN: "Administration",
            Role.DEV: "Développeur",
        }[self]


class DeviceType(StrEnum):
    KIOSK = "KIOSK"
    ADMIN = "ADMIN"
    MIXED = "MIXED"


class EmployeeStatus(StrEnum):
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    ON_LEAVE = "ON_LEAVE"
    LEFT = "LEFT"

    @property
    def label(self) -> str:
        return {
            EmployeeStatus.ACTIVE: "En activité",
            EmployeeStatus.SUSPENDED: "Suspendu",
            EmployeeStatus.ON_LEAVE: "En congé",
            EmployeeStatus.LEFT: "Parti",
        }[self]


class ContractType(StrEnum):
    CDI = "CDI"
    CDD = "CDD"
    STAGE = "STAGE"
    VACATAIRE = "VACATAIRE"
    FONCTIONNAIRE = "FONCTIONNAIRE"
    BENEVOLE = "BENEVOLE"

    @property
    def label(self) -> str:
        return {
            ContractType.CDI: "CDI",
            ContractType.CDD: "CDD",
            ContractType.STAGE: "Stage",
            ContractType.VACATAIRE: "Vacataire",
            ContractType.FONCTIONNAIRE: "Fonctionnaire",
            ContractType.BENEVOLE: "Bénévole",
        }[self]

    @property
    def accrues_leave(self) -> bool:
        """Les stagiaires n'ont pas de solde de congés (décision D6)."""
        return self not in (ContractType.STAGE, ContractType.BENEVOLE)


class Gender(StrEnum):
    M = "M"
    F = "F"
    A = "A"  # autre / non précisé

    @property
    def label(self) -> str:
        return {Gender.M: "Masculin", Gender.F: "Féminin", Gender.A: "Non précisé"}[self]


class BadgeRevokeReason(StrEnum):
    LOST = "LOST"
    DAMAGED = "DAMAGED"
    STOLEN = "STOLEN"
    REISSUE = "REISSUE"
    DEPARTURE = "DEPARTURE"
    OTHER = "OTHER"

    @property
    def label(self) -> str:
        return {
            BadgeRevokeReason.LOST: "Badge perdu",
            BadgeRevokeReason.DAMAGED: "Badge détérioré",
            BadgeRevokeReason.STOLEN: "Badge volé",
            BadgeRevokeReason.REISSUE: "Réémission",
            BadgeRevokeReason.DEPARTURE: "Départ de l'employé",
            BadgeRevokeReason.OTHER: "Autre motif",
        }[self]


class PunchType(StrEnum):
    IN = "IN"
    OUT = "OUT"
    BREAK_OUT = "BREAK_OUT"
    BREAK_IN = "BREAK_IN"
    TEMP_OUT = "TEMP_OUT"
    RETURN = "RETURN"

    @property
    def label(self) -> str:
        return {
            PunchType.IN: "Arrivée",
            PunchType.OUT: "Départ définitif",
            PunchType.BREAK_OUT: "Début de pause",
            PunchType.BREAK_IN: "Fin de pause",
            PunchType.TEMP_OUT: "Sortie temporaire",
            PunchType.RETURN: "Retour",
        }[self]


class PunchMethod(StrEnum):
    QR_FACE = "QR_FACE"
    QR_ONLY = "QR_ONLY"
    FACE_ONLY = "FACE_ONLY"
    MANUAL = "MANUAL"
    IMPORT = "IMPORT"
    AUTO_CLOSE = "AUTO_CLOSE"


class PunchStatus(StrEnum):
    VALID = "VALID"
    REJECTED = "REJECTED"
    SUPERSEDED = "SUPERSEDED"
    CANCELLED = "CANCELLED"


class AnomalyCode(StrEnum):
    DUPLICATE = "DUPLICATE"
    MISSING_PAIR = "MISSING_PAIR"
    URGENT_EXIT = "URGENT_EXIT"
    OUT_OF_RANGE = "OUT_OF_RANGE"
    FACE_MISMATCH = "FACE_MISMATCH"
    BADGE_REVOKED = "BADGE_REVOKED"
    UNKNOWN_BADGE = "UNKNOWN_BADGE"
    LOW_SCORE = "LOW_SCORE"
    SHORT_DAY = "SHORT_DAY"
    NO_FACE_ENROLLED = "NO_FACE_ENROLLED"

    @property
    def message(self) -> str:
        """Message destiné à l'utilisateur final : jamais technique."""
        return {
            AnomalyCode.DUPLICATE: "Pointage déjà enregistré il y a quelques instants.",
            AnomalyCode.MISSING_PAIR: "Il manque un pointage sur cette journée.",
            AnomalyCode.URGENT_EXIT: "Sortie rapprochée confirmée.",
            AnomalyCode.OUT_OF_RANGE: "Pointage en dehors des heures d'ouverture.",
            AnomalyCode.FACE_MISMATCH: "Le visage ne correspond pas au badge présenté.",
            AnomalyCode.BADGE_REVOKED: "Ce badge a été désactivé.",
            AnomalyCode.UNKNOWN_BADGE: "Badge non reconnu.",
            AnomalyCode.LOW_SCORE: "Visage non reconnu de façon certaine.",
            AnomalyCode.SHORT_DAY: "Départ très peu de temps après l'arrivée.",
            AnomalyCode.NO_FACE_ENROLLED: (
                "Aucun visage enregistré pour cet employé."
            ),
        }[self]


class DayStatus(StrEnum):
    PRESENT = "PRESENT"
    LATE = "LATE"
    ABSENT_JUSTIFIED = "ABSENT_JUSTIFIED"
    ABSENT_UNJUSTIFIED = "ABSENT_UNJUSTIFIED"
    ON_LEAVE = "ON_LEAVE"
    HOLIDAY = "HOLIDAY"
    REST_DAY = "REST_DAY"
    SHIFT = "SHIFT"
    INCOMPLETE = "INCOMPLETE"
    PARTIAL = "PARTIAL"

    @property
    def label(self) -> str:
        return {
            DayStatus.PRESENT: "Présent",
            DayStatus.LATE: "En retard",
            DayStatus.ABSENT_JUSTIFIED: "Absence justifiée",
            DayStatus.ABSENT_UNJUSTIFIED: "Absence non justifiée",
            DayStatus.ON_LEAVE: "En congé",
            DayStatus.HOLIDAY: "Jour férié",
            DayStatus.REST_DAY: "Repos",
            DayStatus.SHIFT: "De garde",
            DayStatus.INCOMPLETE: "Pointage incomplet",
            DayStatus.PARTIAL: "Présence partielle",
        }[self]

    @property
    def counts_as_present(self) -> bool:
        return self in (DayStatus.PRESENT, DayStatus.LATE, DayStatus.SHIFT, DayStatus.PARTIAL)


class LeaveStatus(StrEnum):
    DRAFT = "DRAFT"
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    TAKEN = "TAKEN"

    @property
    def label(self) -> str:
        return {
            LeaveStatus.DRAFT: "Brouillon",
            LeaveStatus.PENDING: "En attente de validation",
            LeaveStatus.APPROVED: "Validé",
            LeaveStatus.REJECTED: "Refusé",
            LeaveStatus.CANCELLED: "Annulé",
            LeaveStatus.TAKEN: "Pris",
        }[self]


class LeaveLedgerEntry(StrEnum):
    ACCRUAL = "ACCRUAL"
    CARRY_OVER = "CARRY_OVER"
    TAKEN = "TAKEN"
    CANCELLED = "CANCELLED"
    ADJUSTMENT = "ADJUSTMENT"
    EXPIRY = "EXPIRY"
    INITIAL = "INITIAL"


class AbsenceDuration(StrEnum):
    FULL_DAY = "FULL_DAY"
    MORNING = "MORNING"
    AFTERNOON = "AFTERNOON"

    @property
    def days(self) -> float:
        return 1.0 if self is AbsenceDuration.FULL_DAY else 0.5


class ShiftStatus(StrEnum):
    PLANNED = "PLANNED"
    CONFIRMED = "CONFIRMED"
    DONE = "DONE"
    ABSENT = "ABSENT"
    SWAPPED = "SWAPPED"
    CANCELLED = "CANCELLED"


class IncidentType(StrEnum):
    QR_UNREADABLE = "QR_UNREADABLE"
    FACE_FAILED = "FACE_FAILED"
    BADGE_LOST = "BADGE_LOST"
    CAMERA_ERROR = "CAMERA_ERROR"
    SUSPECTED_FRAUD = "SUSPECTED_FRAUD"
    FORGOT_BADGE = "FORGOT_BADGE"
    OTHER = "OTHER"

    @property
    def label(self) -> str:
        return {
            IncidentType.QR_UNREADABLE: "Badge illisible",
            IncidentType.FACE_FAILED: "Reconnaissance du visage échouée",
            IncidentType.BADGE_LOST: "Badge perdu",
            IncidentType.CAMERA_ERROR: "Problème de caméra",
            IncidentType.SUSPECTED_FRAUD: "Tentative suspecte",
            IncidentType.FORGOT_BADGE: "Badge oublié",
            IncidentType.OTHER: "Autre",
        }[self]


class IncidentStatus(StrEnum):
    OPEN = "OPEN"
    IN_REVIEW = "IN_REVIEW"
    RESOLVED = "RESOLVED"
    DISMISSED = "DISMISSED"


class AuditCategory(StrEnum):
    AUTH = "AUTH"
    PUNCH = "PUNCH"
    EMPLOYEE = "EMPLOYEE"
    LEAVE = "LEAVE"
    SHIFT = "SHIFT"
    CORRECTION = "CORRECTION"
    REPORT = "REPORT"
    CONFIG = "CONFIG"
    SYNC = "SYNC"
    SECURITY = "SECURITY"
    SYSTEM = "SYSTEM"


class Severity(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class SyncStatus(StrEnum):
    """État affiché par l'indicateur permanent de l'interface."""

    SYNCED = "SYNCED"
    SYNCING = "SYNCING"
    OFFLINE = "OFFLINE"
    CONFLICT = "CONFLICT"
    BLOCKED = "BLOCKED"


class OutboxStatus(StrEnum):
    PENDING = "PENDING"
    IN_FLIGHT = "IN_FLIGHT"
    SENT = "SENT"
    CONFLICT = "CONFLICT"
    FAILED = "FAILED"

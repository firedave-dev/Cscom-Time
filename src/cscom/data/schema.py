"""Schéma de la base, en SQLAlchemy Core.

C'est la source de vérité du modèle de données : Alembic compare ce fichier à
l'état réel de la base pour produire les migrations. Le fichier
``docs/02-schema-sqlite.sql`` en est la version lisible, à des fins de revue.

Deux conventions structurantes, rappelées ici parce qu'elles expliquent la forme
de presque toutes les tables :

1. Toute table répliquée porte les colonnes de synchronisation (``sync_columns``)
   et a pour clé primaire un UUID, jamais un entier auto-incrémenté — deux postes
   hors ligne doivent pouvoir créer des enregistrements sans se télescoper.
2. Les tables de faits (pointages, journal des congés, journal d'audit) sont en
   ajout seul. On n'y corrige jamais une ligne : on en ajoute une qui remplace la
   précédente. C'est ce qui rend la synchronisation sans conflit et la
   traçabilité inattaquable.
"""

from __future__ import annotations

from sqlalchemy import (
    BLOB,
    Boolean,
    CheckConstraint,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)

metadata = MetaData()


def sync_columns(*, with_updated_by: bool = True) -> list[Column]:
    """Colonnes communes à toute table synchronisée."""
    columns = [
        Column("created_at", String(30), nullable=False),
        Column("updated_at", String(30), nullable=False),
        Column("rev", Integer, nullable=False, server_default="1"),
        Column("origin_device", String(64)),
    ]
    if with_updated_by:
        columns.append(Column("updated_by", String(36)))
    columns.append(Column("deleted_at", String(30)))
    return columns


def uuid_pk(name: str = "uuid") -> Column:
    return Column(name, String(36), primary_key=True)


# =============================================================================
# 1. Système
# =============================================================================

app_settings = Table(
    "app_settings",
    metadata,
    Column("key", String(80), primary_key=True),
    Column("value", Text),
    Column("value_type", String(10), nullable=False, server_default="string"),
    Column("label", Text, nullable=False),
    Column("category", String(20), nullable=False),
    Column("min_role", String(10), nullable=False, server_default="DEV"),
    Column("is_synced", Boolean, nullable=False, server_default="1"),
    Column("updated_at", String(30), nullable=False),
    Column("updated_by", String(36)),
    CheckConstraint(
        "value_type IN ('string','int','float','bool','json','secret')", name="ck_setting_type"
    ),
    CheckConstraint("min_role IN ('POINTAGE','ADMIN','DEV')", name="ck_setting_role"),
)

devices = Table(
    "devices",
    metadata,
    uuid_pk(),
    Column("name", Text, nullable=False),
    Column("device_type", String(10), nullable=False),
    Column("hostname", String(120)),
    Column("os_info", Text),
    Column("app_version", String(20)),
    Column("activated_at", String(30)),
    Column("activation_code", String(40)),
    Column("is_active", Boolean, nullable=False, server_default="1"),
    Column("last_seen_at", String(30)),
    Column("last_sync_at", String(30)),
    *sync_columns(),
    CheckConstraint("device_type IN ('KIOSK','ADMIN','MIXED')", name="ck_device_type"),
)


# =============================================================================
# 2. Comptes et permissions
# =============================================================================

users = Table(
    "users",
    metadata,
    uuid_pk(),
    Column("username", String(60), nullable=False),
    Column("password_hash", Text, nullable=False),
    Column("full_name", Text, nullable=False),
    Column("role", String(10), nullable=False),
    Column("employee_uuid", String(36), ForeignKey("employees.uuid", ondelete="SET NULL")),
    Column("email", String(120)),
    Column("phone", String(30)),
    Column("is_active", Boolean, nullable=False, server_default="1"),
    Column("must_change_password", Boolean, nullable=False, server_default="1"),
    Column("password_changed_at", String(30)),
    Column("last_login_at", String(30)),
    Column("last_login_device", String(64)),
    Column("failed_attempts", Integer, nullable=False, server_default="0"),
    Column("locked_until", String(30)),
    Column("is_system", Boolean, nullable=False, server_default="0"),
    *sync_columns(),
    CheckConstraint("role IN ('POINTAGE','ADMIN','DEV')", name="ck_user_role"),
)
Index(
    "ux_users_username",
    users.c.username,
    unique=True,
    sqlite_where=users.c.deleted_at.is_(None),
)

permissions = Table(
    "permissions",
    metadata,
    Column("code", String(50), primary_key=True),
    Column("module", String(40), nullable=False),
    Column("label", Text, nullable=False),
    Column("is_critical", Boolean, nullable=False, server_default="0"),
)

role_permissions = Table(
    "role_permissions",
    metadata,
    Column("role", String(10), primary_key=True),
    Column(
        "permission_code",
        String(50),
        ForeignKey("permissions.code", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("granted", Boolean, nullable=False, server_default="1"),
    Column("updated_at", String(30), nullable=False),
    CheckConstraint("role IN ('POINTAGE','ADMIN','DEV')", name="ck_roleperm_role"),
)

# Table locale : jamais synchronisée.
user_sessions = Table(
    "user_sessions",
    metadata,
    uuid_pk(),
    Column("user_uuid", String(36), ForeignKey("users.uuid"), nullable=False),
    Column("device_uuid", String(36), nullable=False),
    Column("started_at", String(30), nullable=False),
    Column("last_activity", String(30), nullable=False),
    Column("ended_at", String(30)),
    Column("end_reason", String(12)),
    CheckConstraint(
        "end_reason IS NULL OR end_reason IN ('LOGOUT','TIMEOUT','SHUTDOWN','FORCED')",
        name="ck_session_end",
    ),
)


# =============================================================================
# 3. Organisation et employés
# =============================================================================

services = Table(
    "services",
    metadata,
    uuid_pk(),
    Column("code", String(20), nullable=False),
    Column("name", Text, nullable=False),
    Column("head_employee_uuid", String(36)),
    Column("default_schedule_uuid", String(36)),
    Column("has_night_shift", Boolean, nullable=False, server_default="0"),
    Column("color", String(9), server_default="#0B6FB8"),
    Column("display_order", Integer, nullable=False, server_default="0"),
    Column("is_active", Boolean, nullable=False, server_default="1"),
    *sync_columns(),
)
Index(
    "ux_services_code",
    services.c.code,
    unique=True,
    sqlite_where=services.c.deleted_at.is_(None),
)

positions = Table(
    "positions",
    metadata,
    uuid_pk(),
    Column("code", String(20), nullable=False),
    Column("title", Text, nullable=False),
    Column("category", String(30)),
    Column("is_active", Boolean, nullable=False, server_default="1"),
    *sync_columns(),
)
Index(
    "ux_positions_code",
    positions.c.code,
    unique=True,
    sqlite_where=positions.c.deleted_at.is_(None),
)

employees = Table(
    "employees",
    metadata,
    uuid_pk(),
    Column("matricule", String(20), nullable=False),
    Column("last_name", String(80), nullable=False),
    Column("first_name", String(80), nullable=False),
    Column("gender", String(1)),
    Column("birth_date", String(10)),
    Column("birth_place", String(120)),
    Column("national_id", String(40)),
    Column("marital_status", String(20)),
    Column("children_count", Integer, server_default="0"),
    Column("phone", String(30)),
    Column("phone_alt", String(30)),
    Column("email", String(120)),
    Column("address", Text),
    Column("emergency_contact_name", String(120)),
    Column("emergency_contact_phone", String(30)),
    Column("service_uuid", String(36), ForeignKey("services.uuid")),
    Column("position_uuid", String(36), ForeignKey("positions.uuid")),
    Column("manager_uuid", String(36), ForeignKey("employees.uuid", ondelete="SET NULL")),
    Column("contract_type", String(15)),
    Column("hire_date", String(10), nullable=False),
    Column("contract_end_date", String(10)),
    Column("departure_date", String(10)),
    Column("departure_reason", Text),
    Column("status", String(12), nullable=False, server_default="ACTIVE"),
    Column("is_shift_worker", Boolean, nullable=False, server_default="0"),
    Column("exempt_from_punch", Boolean, nullable=False, server_default="0"),
    Column("photo_path", Text),
    Column("photo_hash", String(64)),
    Column("notes", Text),
    *sync_columns(),
    CheckConstraint("gender IS NULL OR gender IN ('M','F','A')", name="ck_emp_gender"),
    CheckConstraint(
        "status IN ('ACTIVE','SUSPENDED','ON_LEAVE','LEFT')", name="ck_emp_status"
    ),
    CheckConstraint(
        "contract_type IS NULL OR contract_type IN "
        "('CDI','CDD','STAGE','VACATAIRE','FONCTIONNAIRE','BENEVOLE')",
        name="ck_emp_contract",
    ),
)
Index(
    "ux_employees_matricule",
    employees.c.matricule,
    unique=True,
    sqlite_where=employees.c.deleted_at.is_(None),
)
Index("ix_employees_service", employees.c.service_uuid, employees.c.status)
Index("ix_employees_name", employees.c.last_name, employees.c.first_name)

employee_badges = Table(
    "employee_badges",
    metadata,
    uuid_pk(),
    Column(
        "employee_uuid",
        String(36),
        ForeignKey("employees.uuid", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("badge_code", String(60), nullable=False),
    Column("serial", Integer, nullable=False, server_default="1"),
    Column("issued_at", String(30), nullable=False),
    Column("issued_by", String(36)),
    Column("revoked_at", String(30)),
    Column("revoked_by", String(36)),
    Column("revoke_reason", String(12)),
    Column("revoke_note", Text),
    Column("is_active", Boolean, nullable=False, server_default="1"),
    Column("printed_count", Integer, nullable=False, server_default="0"),
    *sync_columns(),
    UniqueConstraint("badge_code", name="ux_badge_code"),
    CheckConstraint(
        "revoke_reason IS NULL OR revoke_reason IN "
        "('LOST','DAMAGED','STOLEN','REISSUE','DEPARTURE','OTHER')",
        name="ck_badge_reason",
    ),
)
Index(
    "ux_badge_active",
    employee_badges.c.employee_uuid,
    unique=True,
    sqlite_where=employee_badges.c.is_active.is_(True),
)

face_encodings = Table(
    "face_encodings",
    metadata,
    uuid_pk(),
    Column(
        "employee_uuid",
        String(36),
        ForeignKey("employees.uuid", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("engine", String(40), nullable=False),
    Column("model_version", String(20), nullable=False),
    Column("dimensions", Integer, nullable=False),
    Column("encoding_cipher", BLOB, nullable=False),
    Column("encoding_nonce", BLOB, nullable=False),
    Column("encoding_tag", BLOB, nullable=False),
    Column("key_id", String(20), nullable=False),
    Column("quality_score", Float),
    Column("captured_at", String(30), nullable=False),
    Column("captured_by", String(36)),
    Column("is_active", Boolean, nullable=False, server_default="1"),
    *sync_columns(),
)
Index("ix_face_employee", face_encodings.c.employee_uuid, face_encodings.c.is_active)


# =============================================================================
# 4. Horaires
# =============================================================================

work_schedules = Table(
    "work_schedules",
    metadata,
    uuid_pk(),
    Column("name", Text, nullable=False),
    Column("description", Text),
    Column("late_tolerance_min", Integer, nullable=False, server_default="15"),
    Column("early_leave_tolerance_min", Integer, nullable=False, server_default="10"),
    Column("absence_threshold_min", Integer, nullable=False, server_default="240"),
    Column("min_break_min", Integer, nullable=False, server_default="0"),
    Column("counts_overtime", Boolean, nullable=False, server_default="0"),
    Column("is_default", Boolean, nullable=False, server_default="0"),
    Column("is_active", Boolean, nullable=False, server_default="1"),
    *sync_columns(),
)

work_schedule_days = Table(
    "work_schedule_days",
    metadata,
    uuid_pk(),
    Column(
        "schedule_uuid",
        String(36),
        ForeignKey("work_schedules.uuid", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("weekday", Integer, nullable=False),
    Column("is_working_day", Boolean, nullable=False, server_default="1"),
    Column("start_time", String(5)),
    Column("end_time", String(5)),
    Column("break_start", String(5)),
    Column("break_end", String(5)),
    Column("crosses_midnight", Boolean, nullable=False, server_default="0"),
    Column("expected_minutes", Integer),
    *sync_columns(),
    UniqueConstraint("schedule_uuid", "weekday", name="ux_schedule_day"),
    CheckConstraint("weekday BETWEEN 1 AND 7", name="ck_weekday"),
)

employee_schedules = Table(
    "employee_schedules",
    metadata,
    uuid_pk(),
    Column(
        "employee_uuid",
        String(36),
        ForeignKey("employees.uuid", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("schedule_uuid", String(36), ForeignKey("work_schedules.uuid"), nullable=False),
    Column("valid_from", String(10), nullable=False),
    Column("valid_to", String(10)),
    Column("reason", Text),
    *sync_columns(),
)
Index("ix_empsched", employee_schedules.c.employee_uuid, employee_schedules.c.valid_from)

holidays = Table(
    "holidays",
    metadata,
    uuid_pk(),
    Column("holiday_date", String(10), nullable=False),
    Column("label", Text, nullable=False),
    Column("is_recurring", Boolean, nullable=False, server_default="0"),
    Column("is_paid", Boolean, nullable=False, server_default="1"),
    Column("scope", String(36), nullable=False, server_default="ALL"),
    *sync_columns(),
)
Index("ix_holidays_date", holidays.c.holiday_date)


# =============================================================================
# 5. Pointage
# =============================================================================

attendance_events = Table(
    "attendance_events",
    metadata,
    uuid_pk(),
    Column("employee_uuid", String(36), ForeignKey("employees.uuid"), nullable=False),
    Column("device_uuid", String(36), nullable=False),
    Column("work_date", String(10), nullable=False),
    Column("event_type", String(10), nullable=False),
    Column("event_time", String(30), nullable=False),
    Column("local_time", String(30), nullable=False),
    Column("method", String(12), nullable=False),
    Column("badge_uuid", String(36)),
    Column("face_score", Float),
    Column("face_threshold", Float),
    Column("liveness_passed", Boolean),
    Column("status", String(12), nullable=False, server_default="VALID"),
    Column("anomaly_code", String(20)),
    Column("anomaly_note", Text),
    Column("supersedes_uuid", String(36)),
    Column("correction_reason", Text),
    Column("created_by", String(36)),
    *sync_columns(),
    CheckConstraint(
        "event_type IN ('IN','OUT','BREAK_OUT','BREAK_IN','TEMP_OUT','RETURN')",
        name="ck_punch_type",
    ),
    CheckConstraint(
        "method IN ('QR_FACE','QR_ONLY','FACE_ONLY','MANUAL','IMPORT','AUTO_CLOSE')",
        name="ck_punch_method",
    ),
    CheckConstraint(
        "status IN ('VALID','REJECTED','SUPERSEDED','CANCELLED')", name="ck_punch_status"
    ),
    # Une correction manuelle sans justification est rejetée par la base
    # elle-même, pas seulement par l'interface.
    CheckConstraint(
        "method <> 'MANUAL' OR (correction_reason IS NOT NULL AND LENGTH(correction_reason) >= 10)",
        name="ck_punch_correction_reason",
    ),
)
Index("ix_att_emp_date", attendance_events.c.employee_uuid, attendance_events.c.work_date)
Index("ix_att_date", attendance_events.c.work_date, attendance_events.c.status)
Index("ix_att_time", attendance_events.c.event_time)

# Cache de calcul local, recalculable à tout moment : jamais synchronisé.
attendance_days = Table(
    "attendance_days",
    metadata,
    Column("employee_uuid", String(36), ForeignKey("employees.uuid"), primary_key=True),
    Column("work_date", String(10), primary_key=True),
    Column("schedule_uuid", String(36)),
    Column("expected_start", String(30)),
    Column("expected_end", String(30)),
    Column("expected_minutes", Integer, nullable=False, server_default="0"),
    Column("first_in", String(30)),
    Column("last_out", String(30)),
    Column("worked_minutes", Integer, nullable=False, server_default="0"),
    Column("break_minutes", Integer, nullable=False, server_default="0"),
    Column("late_minutes", Integer, nullable=False, server_default="0"),
    Column("early_leave_min", Integer, nullable=False, server_default="0"),
    Column("overtime_minutes", Integer, nullable=False, server_default="0"),
    Column("day_status", String(20), nullable=False),
    Column("leave_request_uuid", String(36)),
    Column("shift_uuid", String(36)),
    Column("has_anomaly", Boolean, nullable=False, server_default="0"),
    Column("anomaly_summary", Text),
    Column("computed_at", String(30), nullable=False),
)
Index("ix_days_date", attendance_days.c.work_date, attendance_days.c.day_status)

incidents = Table(
    "incidents",
    metadata,
    uuid_pk(),
    Column("device_uuid", String(36), nullable=False),
    Column("reported_by", String(36)),
    Column("employee_uuid", String(36), ForeignKey("employees.uuid")),
    Column("incident_type", String(20), nullable=False),
    Column("description", Text, nullable=False),
    Column("occurred_at", String(30), nullable=False),
    Column("status", String(12), nullable=False, server_default="OPEN"),
    Column("resolution_note", Text),
    Column("resolved_by", String(36)),
    Column("resolved_at", String(30)),
    *sync_columns(),
    CheckConstraint(
        "incident_type IN ('QR_UNREADABLE','FACE_FAILED','BADGE_LOST','CAMERA_ERROR',"
        "'SUSPECTED_FRAUD','FORGOT_BADGE','OTHER')",
        name="ck_incident_type",
    ),
    CheckConstraint(
        "status IN ('OPEN','IN_REVIEW','RESOLVED','DISMISSED')", name="ck_incident_status"
    ),
)
Index("ix_incidents_status", incidents.c.status, incidents.c.occurred_at)


# =============================================================================
# 6. Congés et absences
# =============================================================================

leave_types = Table(
    "leave_types",
    metadata,
    uuid_pk(),
    Column("code", String(20), nullable=False),
    Column("label", Text, nullable=False),
    Column("is_paid", Boolean, nullable=False, server_default="1"),
    Column("deducts_balance", Boolean, nullable=False, server_default="1"),
    Column("counts_working_days_only", Boolean, nullable=False, server_default="1"),
    Column("requires_document", Boolean, nullable=False, server_default="0"),
    Column("max_days_per_year", Float),
    Column("max_consecutive_days", Float),
    Column("min_notice_days", Integer, nullable=False, server_default="0"),
    Column("allows_half_day", Boolean, nullable=False, server_default="1"),
    Column("requires_second_approval", Boolean, nullable=False, server_default="0"),
    Column("color", String(9), server_default="#8B5CF6"),
    Column("display_order", Integer, nullable=False, server_default="0"),
    Column("is_active", Boolean, nullable=False, server_default="1"),
    *sync_columns(),
)
Index(
    "ux_leavetype_code",
    leave_types.c.code,
    unique=True,
    sqlite_where=leave_types.c.deleted_at.is_(None),
)

leave_requests = Table(
    "leave_requests",
    metadata,
    uuid_pk(),
    Column("reference", String(20), nullable=False),
    Column("employee_uuid", String(36), ForeignKey("employees.uuid"), nullable=False),
    Column("leave_type_uuid", String(36), ForeignKey("leave_types.uuid"), nullable=False),
    Column("start_date", String(10), nullable=False),
    Column("end_date", String(10), nullable=False),
    Column("start_half_day", Boolean, nullable=False, server_default="0"),
    Column("end_half_day", Boolean, nullable=False, server_default="0"),
    Column("days_count", Float, nullable=False),
    Column("reason", Text),
    Column("replacement_employee_uuid", String(36)),
    Column("status", String(12), nullable=False, server_default="PENDING"),
    Column("submitted_by", String(36)),
    Column("submitted_at", String(30)),
    Column("decided_by", String(36)),
    Column("decided_at", String(30)),
    Column("decision_comment", Text),
    Column("cancelled_by", String(36)),
    Column("cancelled_at", String(30)),
    Column("cancel_reason", Text),
    Column("document_uuid", String(36)),
    *sync_columns(),
    UniqueConstraint("reference", name="ux_leave_ref"),
    CheckConstraint(
        "status IN ('DRAFT','PENDING','APPROVED','REJECTED','CANCELLED','TAKEN')",
        name="ck_leave_status",
    ),
    CheckConstraint("end_date >= start_date", name="ck_leave_dates"),
    # Un refus sans motif écrit est impossible : l'employé a droit à une raison.
    CheckConstraint(
        "status <> 'REJECTED' OR decision_comment IS NOT NULL", name="ck_leave_reject_comment"
    ),
)
Index("ix_leave_emp", leave_requests.c.employee_uuid, leave_requests.c.start_date)
Index("ix_leave_status", leave_requests.c.status, leave_requests.c.start_date)

# Journal en ajout seul : le solde est la somme des lignes, jamais un nombre
# que deux postes pourraient écraser l'un après l'autre.
leave_ledger = Table(
    "leave_ledger",
    metadata,
    uuid_pk(),
    Column("employee_uuid", String(36), ForeignKey("employees.uuid"), nullable=False),
    Column("leave_type_uuid", String(36), ForeignKey("leave_types.uuid"), nullable=False),
    Column("period_year", Integer, nullable=False),
    Column("entry_type", String(12), nullable=False),
    Column("days_delta", Float, nullable=False),
    Column("effective_date", String(10), nullable=False),
    Column("leave_request_uuid", String(36)),
    Column("note", Text),
    Column("created_by", String(36)),
    *sync_columns(),
    CheckConstraint(
        "entry_type IN ('ACCRUAL','CARRY_OVER','TAKEN','CANCELLED',"
        "'ADJUSTMENT','EXPIRY','INITIAL')",
        name="ck_ledger_type",
    ),
    CheckConstraint(
        "entry_type <> 'ADJUSTMENT' OR (note IS NOT NULL AND LENGTH(note) >= 5)",
        name="ck_ledger_adjustment_note",
    ),
)
Index(
    "ix_ledger_emp",
    leave_ledger.c.employee_uuid,
    leave_ledger.c.leave_type_uuid,
    leave_ledger.c.period_year,
)

absences = Table(
    "absences",
    metadata,
    uuid_pk(),
    Column("employee_uuid", String(36), ForeignKey("employees.uuid"), nullable=False),
    Column("absence_date", String(10), nullable=False),
    Column("duration", String(10), nullable=False, server_default="FULL_DAY"),
    Column("is_justified", Boolean, nullable=False, server_default="0"),
    Column("justification", Text),
    Column("document_uuid", String(36)),
    Column("leave_request_uuid", String(36)),
    Column("detected_automatically", Boolean, nullable=False, server_default="1"),
    Column("justified_by", String(36)),
    Column("justified_at", String(30)),
    *sync_columns(),
    CheckConstraint(
        "duration IN ('FULL_DAY','MORNING','AFTERNOON')", name="ck_absence_duration"
    ),
    CheckConstraint(
        "is_justified = 0 OR justification IS NOT NULL", name="ck_absence_justification"
    ),
)
Index(
    "ux_absence",
    absences.c.employee_uuid,
    absences.c.absence_date,
    unique=True,
    sqlite_where=absences.c.deleted_at.is_(None),
)


# =============================================================================
# 7. Gardes
# =============================================================================

shift_types = Table(
    "shift_types",
    metadata,
    uuid_pk(),
    Column("code", String(10), nullable=False),
    Column("label", Text, nullable=False),
    Column("start_time", String(5), nullable=False),
    Column("end_time", String(5), nullable=False),
    Column("crosses_midnight", Boolean, nullable=False, server_default="0"),
    Column("duration_minutes", Integer, nullable=False),
    Column("is_on_call", Boolean, nullable=False, server_default="0"),
    Column("requires_punch", Boolean, nullable=False, server_default="1"),
    Column("min_rest_after_min", Integer, nullable=False, server_default="0"),
    Column("color", String(9), server_default="#F59E0B"),
    Column("is_active", Boolean, nullable=False, server_default="1"),
    *sync_columns(),
)
Index(
    "ux_shifttype_code",
    shift_types.c.code,
    unique=True,
    sqlite_where=shift_types.c.deleted_at.is_(None),
)

shift_assignments = Table(
    "shift_assignments",
    metadata,
    uuid_pk(),
    Column("employee_uuid", String(36), ForeignKey("employees.uuid"), nullable=False),
    Column("shift_type_uuid", String(36), ForeignKey("shift_types.uuid"), nullable=False),
    Column("service_uuid", String(36)),
    Column("shift_date", String(10), nullable=False),
    Column("start_at", String(30), nullable=False),
    Column("end_at", String(30), nullable=False),
    Column("status", String(12), nullable=False, server_default="PLANNED"),
    Column("is_replacement", Boolean, nullable=False, server_default="0"),
    Column("replaces_uuid", String(36)),
    Column("note", Text),
    Column("published_at", String(30)),
    Column("created_by", String(36)),
    *sync_columns(),
    CheckConstraint(
        "status IN ('PLANNED','CONFIRMED','DONE','ABSENT','SWAPPED','CANCELLED')",
        name="ck_shift_status",
    ),
)
Index(
    "ux_shift_slot",
    shift_assignments.c.employee_uuid,
    shift_assignments.c.shift_date,
    shift_assignments.c.shift_type_uuid,
    unique=True,
    sqlite_where=shift_assignments.c.deleted_at.is_(None),
)
Index("ix_shift_date", shift_assignments.c.shift_date, shift_assignments.c.service_uuid)

shift_swap_requests = Table(
    "shift_swap_requests",
    metadata,
    uuid_pk(),
    Column("from_shift_uuid", String(36), ForeignKey("shift_assignments.uuid"), nullable=False),
    Column("to_employee_uuid", String(36), ForeignKey("employees.uuid"), nullable=False),
    Column("reason", Text, nullable=False),
    Column("status", String(12), nullable=False, server_default="PENDING"),
    Column("decided_by", String(36)),
    Column("decided_at", String(30)),
    Column("decision_comment", Text),
    *sync_columns(),
    CheckConstraint(
        "status IN ('PENDING','APPROVED','REJECTED','CANCELLED')", name="ck_swap_status"
    ),
)


# =============================================================================
# 8. Alertes
# =============================================================================

alert_rules = Table(
    "alert_rules",
    metadata,
    Column("code", String(40), primary_key=True),
    Column("label", Text, nullable=False),
    Column("threshold_value", Float, nullable=False),
    Column("window_days", Integer, nullable=False),
    Column("severity", String(10), nullable=False),
    Column("notify_discord", Boolean, nullable=False, server_default="1"),
    Column("is_enabled", Boolean, nullable=False, server_default="1"),
    Column("updated_at", String(30), nullable=False),
    CheckConstraint("severity IN ('INFO','WARNING','CRITICAL')", name="ck_rule_severity"),
)

alerts = Table(
    "alerts",
    metadata,
    uuid_pk(),
    Column("rule_code", String(40), ForeignKey("alert_rules.code"), nullable=False),
    Column("employee_uuid", String(36)),
    Column("service_uuid", String(36)),
    Column("severity", String(10), nullable=False),
    Column("title", Text, nullable=False),
    Column("message", Text, nullable=False),
    Column("metric_value", Float),
    Column("period_start", String(10)),
    Column("period_end", String(10)),
    Column("status", String(14), nullable=False, server_default="NEW"),
    Column("acknowledged_by", String(36)),
    Column("acknowledged_at", String(30)),
    Column("action_note", Text),
    *sync_columns(),
    CheckConstraint(
        "status IN ('NEW','ACKNOWLEDGED','ACTIONED','DISMISSED')", name="ck_alert_status"
    ),
)
Index("ix_alerts_status", alerts.c.status, alerts.c.severity, alerts.c.created_at)


# =============================================================================
# 9. Pièces jointes
# =============================================================================

attachments = Table(
    "attachments",
    metadata,
    uuid_pk(),
    Column("file_name", Text, nullable=False),
    Column("mime_type", String(60)),
    Column("size_bytes", Integer),
    Column("storage_path", Text, nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("entity_type", String(30), nullable=False),
    Column("entity_uuid", String(36), nullable=False),
    Column("uploaded_by", String(36)),
    *sync_columns(),
)
Index("ix_attach_entity", attachments.c.entity_type, attachments.c.entity_uuid)


# =============================================================================
# 10. Journalisation
# =============================================================================

audit_logs = Table(
    "audit_logs",
    metadata,
    uuid_pk(),
    Column("occurred_at", String(30), nullable=False),
    Column("category", String(12), nullable=False),
    Column("action", String(50), nullable=False),
    Column("severity", String(10), nullable=False, server_default="INFO"),
    Column("user_uuid", String(36)),
    # Copies figées : le journal doit rester lisible même si le compte ou la
    # fiche concernée a disparu depuis.
    Column("username_snapshot", String(60)),
    Column("role_snapshot", String(10)),
    Column("device_uuid", String(36)),
    Column("device_name", Text),
    Column("entity_type", String(30)),
    Column("entity_uuid", String(36)),
    Column("entity_label", Text),
    Column("message", Text, nullable=False),
    Column("details_json", Text),
    Column("justification", Text),
    Column("ip_address", String(45)),
    Column("app_version", String(20)),
    *sync_columns(with_updated_by=False),
    CheckConstraint(
        "category IN ('AUTH','PUNCH','EMPLOYEE','LEAVE','SHIFT','CORRECTION',"
        "'REPORT','CONFIG','SYNC','SECURITY','SYSTEM')",
        name="ck_audit_category",
    ),
    CheckConstraint(
        "severity IN ('DEBUG','INFO','WARNING','ERROR','CRITICAL')", name="ck_audit_severity"
    ),
)
Index("ix_audit_time", audit_logs.c.occurred_at.desc())
Index("ix_audit_cat", audit_logs.c.category, audit_logs.c.severity)
Index("ix_audit_user", audit_logs.c.user_uuid)
Index("ix_audit_ent", audit_logs.c.entity_type, audit_logs.c.entity_uuid)

discord_outbox = Table(
    "discord_outbox",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("audit_log_uuid", String(36)),
    Column("webhook_target", String(20), nullable=False, server_default="default"),
    Column("payload_json", Text, nullable=False),
    Column("status", String(12), nullable=False, server_default="PENDING"),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("last_error", Text),
    Column("next_retry_at", String(30)),
    Column("created_at", String(30), nullable=False),
    Column("sent_at", String(30)),
    CheckConstraint(
        "status IN ('PENDING','SENT','FAILED','ABANDONED')", name="ck_discord_status"
    ),
)
Index("ix_discord_pending", discord_outbox.c.status, discord_outbox.c.next_retry_at)


# =============================================================================
# 11. Synchronisation
# =============================================================================

sync_outbox = Table(
    "sync_outbox",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("entity_table", String(40), nullable=False),
    Column("entity_uuid", String(36), nullable=False),
    Column("operation", String(8), nullable=False),
    Column("payload_json", Text, nullable=False),
    Column("base_rev", Integer, nullable=False),
    Column("hlc", String(60), nullable=False),
    Column("status", String(12), nullable=False, server_default="PENDING"),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("last_error", Text),
    Column("next_retry_at", String(30)),
    Column("created_at", String(30), nullable=False),
    Column("sent_at", String(30)),
    CheckConstraint("operation IN ('UPSERT','DELETE')", name="ck_outbox_op"),
    CheckConstraint(
        "status IN ('PENDING','IN_FLIGHT','SENT','CONFLICT','FAILED')", name="ck_outbox_status"
    ),
)
Index("ix_outbox_pending", sync_outbox.c.status, sync_outbox.c.id)
Index("ix_outbox_entity", sync_outbox.c.entity_table, sync_outbox.c.entity_uuid)

sync_state = Table(
    "sync_state",
    metadata,
    Column("collection", String(40), primary_key=True),
    Column("last_pull_cursor", String(1024)),
    Column("last_pull_at", String(30)),
    Column("last_push_at", String(30)),
    Column("pending_count", Integer, nullable=False, server_default="0"),
    Column("last_error", Text),
    Column("updated_at", String(30), nullable=False),
)

sync_inbox = Table(
    "sync_inbox",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("collection", String(40), nullable=False),
    Column("entity_uuid", String(36), nullable=False),
    Column("server_updated_at", String(40), nullable=False),
    Column("hlc", String(60), nullable=False),
    Column("payload_json", Text, nullable=False),
    Column("status", String(12), nullable=False, server_default="PENDING"),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("last_error", Text),
    Column("first_seen_at", String(30), nullable=False),
    Column("updated_at", String(30), nullable=False),
    UniqueConstraint(
        "collection",
        "entity_uuid",
        "server_updated_at",
        "hlc",
        name="ux_sync_inbox_version",
    ),
    CheckConstraint(
        "status IN ('PENDING','DEFERRED','APPLIED','CONFLICT','REJECTED')",
        name="ck_sync_inbox_status",
    ),
)
Index("ix_sync_inbox_pending", sync_inbox.c.status, sync_inbox.c.collection, sync_inbox.c.id)

sync_conflicts = Table(
    "sync_conflicts",
    metadata,
    uuid_pk(),
    Column("entity_table", String(40), nullable=False),
    Column("entity_uuid", String(36), nullable=False),
    Column("entity_label", Text),
    Column("local_json", Text, nullable=False),
    Column("remote_json", Text, nullable=False),
    Column("local_hlc", String(60), nullable=False),
    Column("remote_hlc", String(60), nullable=False),
    Column("conflict_fields", Text),
    Column("detected_at", String(30), nullable=False),
    Column("resolution", String(10)),
    Column("resolved_by", String(36)),
    Column("resolved_at", String(30)),
    Column("resolution_note", Text),
    CheckConstraint(
        "resolution IS NULL OR resolution IN ('LOCAL','REMOTE','MERGED','PENDING')",
        name="ck_conflict_resolution",
    ),
)
Index("ix_conflicts_pending", sync_conflicts.c.resolution)


# --- Tables purement locales, exclues de la synchronisation ------------------

LOCAL_ONLY_TABLES: frozenset[str] = frozenset(
    {
        "attendance_days",  # recalculable à partir de attendance_events
        "user_sessions",
        "sync_outbox",
        "sync_state",
        "sync_inbox",
        "sync_conflicts",
        "discord_outbox",
        "permissions",
    }
)

# Tables en ajout seul : jamais de mise à jour, donc jamais de conflit.
APPEND_ONLY_TABLES: frozenset[str] = frozenset(
    {
        "attendance_events",
        "leave_ledger",
        "audit_logs",
        "face_encodings",
        "attachments",
        "employee_schedules",
    }
)

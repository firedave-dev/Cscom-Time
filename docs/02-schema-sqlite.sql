-- =============================================================================
-- CSCOM SOCOURA — Schéma SQLite (proposition v1, à valider)
-- Convention : horodatages en UTC ISO-8601 ('YYYY-MM-DDTHH:MM:SS.sssZ')
--              dates métier en local ('YYYY-MM-DD')
--              Mali = UTC+0 toute l'année -> pas de bascule heure d'été
-- =============================================================================

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- -----------------------------------------------------------------------------
-- COLONNES DE SYNCHRONISATION (présentes sur toute table répliquée)
--   uuid           TEXT PK   identifiant global (UUIDv4) -> jamais d'AUTOINCREMENT
--   created_at     TEXT      UTC
--   updated_at     TEXT      UTC, horloge logique hybride (HLC) -> ordonnancement
--   rev            INTEGER   incrémenté à chaque écriture locale
--   origin_device  TEXT      device qui a créé l'enregistrement
--   updated_by     TEXT      users.uuid auteur de la dernière modification
--   deleted_at     TEXT      NULL = actif ; sinon tombstone (jamais de DELETE physique)
-- -----------------------------------------------------------------------------


-- =============================================================================
-- 1. SYSTÈME / INFRASTRUCTURE
-- =============================================================================

CREATE TABLE schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TEXT NOT NULL
);

CREATE TABLE app_settings (
    key             TEXT PRIMARY KEY,
    value           TEXT,
    value_type      TEXT NOT NULL DEFAULT 'string'
                    CHECK (value_type IN ('string','int','float','bool','json','secret')),
    label           TEXT NOT NULL,
    category        TEXT NOT NULL,          -- general|attendance|leave|sync|discord|security
    min_role        TEXT NOT NULL DEFAULT 'DEV'
                    CHECK (min_role IN ('POINTAGE','ADMIN','DEV')),
    is_synced       INTEGER NOT NULL DEFAULT 1,  -- 0 = réglage purement local (ex: caméra)
    updated_at      TEXT NOT NULL,
    updated_by      TEXT
);

-- Postes physiques (kiosque de pointage, poste RH, poste direction...)
CREATE TABLE devices (
    uuid            TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    device_type     TEXT NOT NULL CHECK (device_type IN ('KIOSK','ADMIN','MIXED')),
    hostname        TEXT,
    os_info         TEXT,
    app_version     TEXT,
    activated_at    TEXT,
    activation_code TEXT,
    is_active       INTEGER NOT NULL DEFAULT 1,
    last_seen_at    TEXT,
    last_sync_at    TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    rev             INTEGER NOT NULL DEFAULT 1,
    origin_device   TEXT,
    updated_by      TEXT,
    deleted_at      TEXT
);


-- =============================================================================
-- 2. COMPTES, RÔLES, PERMISSIONS
-- =============================================================================

CREATE TABLE users (
    uuid                 TEXT PRIMARY KEY,
    username             TEXT NOT NULL,
    password_hash        TEXT NOT NULL,          -- argon2id
    full_name            TEXT NOT NULL,
    role                 TEXT NOT NULL CHECK (role IN ('POINTAGE','ADMIN','DEV')),
    employee_uuid        TEXT REFERENCES employees(uuid) ON DELETE SET NULL,
    email                TEXT,
    phone                TEXT,
    is_active            INTEGER NOT NULL DEFAULT 1,
    must_change_password INTEGER NOT NULL DEFAULT 1,
    password_changed_at  TEXT,
    last_login_at        TEXT,
    last_login_device    TEXT,
    failed_attempts      INTEGER NOT NULL DEFAULT 0,
    locked_until         TEXT,
    is_system            INTEGER NOT NULL DEFAULT 0,  -- comptes bootstrap : non supprimables
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE UNIQUE INDEX ux_users_username ON users(LOWER(username)) WHERE deleted_at IS NULL;

-- Catalogue en base : permet d'ajuster la matrice sans recompiler
CREATE TABLE permissions (
    code        TEXT PRIMARY KEY,       -- ex: 'employee.create', 'attendance.correct'
    module      TEXT NOT NULL,
    label       TEXT NOT NULL,
    is_critical INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE role_permissions (
    role            TEXT NOT NULL CHECK (role IN ('POINTAGE','ADMIN','DEV')),
    permission_code TEXT NOT NULL REFERENCES permissions(code) ON DELETE CASCADE,
    granted         INTEGER NOT NULL DEFAULT 1,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (role, permission_code)
);

-- Sessions applicatives (verrouillage écran, expiration d'inactivité) — table LOCALE
CREATE TABLE user_sessions (
    uuid          TEXT PRIMARY KEY,
    user_uuid     TEXT NOT NULL REFERENCES users(uuid),
    device_uuid   TEXT NOT NULL REFERENCES devices(uuid),
    started_at    TEXT NOT NULL,
    last_activity TEXT NOT NULL,
    ended_at      TEXT,
    end_reason    TEXT CHECK (end_reason IN ('LOGOUT','TIMEOUT','SHUTDOWN','FORCED'))
);


-- =============================================================================
-- 3. ORGANISATION & EMPLOYÉS
-- =============================================================================

CREATE TABLE services (
    uuid                  TEXT PRIMARY KEY,
    code                  TEXT NOT NULL,          -- 'MAT','LAB','PHARM','ADM','CONS'
    name                  TEXT NOT NULL,          -- 'Maternité','Laboratoire'...
    head_employee_uuid    TEXT REFERENCES employees(uuid) ON DELETE SET NULL,
    default_schedule_uuid TEXT REFERENCES work_schedules(uuid) ON DELETE SET NULL,
    has_night_shift       INTEGER NOT NULL DEFAULT 0,
    color                 TEXT DEFAULT '#3B82F6',
    display_order         INTEGER NOT NULL DEFAULT 0,
    is_active             INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE UNIQUE INDEX ux_services_code ON services(code) WHERE deleted_at IS NULL;

CREATE TABLE positions (
    uuid          TEXT PRIMARY KEY,
    code          TEXT NOT NULL,
    title         TEXT NOT NULL,          -- 'Sage-femme','Infirmier','Médecin chef'...
    category      TEXT,                   -- 'Médical','Paramédical','Administratif','Support'
    is_active     INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE UNIQUE INDEX ux_positions_code ON positions(code) WHERE deleted_at IS NULL;

CREATE TABLE employees (
    uuid              TEXT PRIMARY KEY,
    matricule         TEXT NOT NULL,              -- ex: CSC-2026-014
    last_name         TEXT NOT NULL,
    first_name        TEXT NOT NULL,
    gender            TEXT CHECK (gender IN ('M','F','A')),
    birth_date        TEXT,
    birth_place       TEXT,
    national_id       TEXT,                       -- NINA
    marital_status    TEXT,
    children_count    INTEGER DEFAULT 0,

    phone             TEXT,
    phone_alt         TEXT,
    email             TEXT,
    address           TEXT,
    emergency_contact_name  TEXT,
    emergency_contact_phone TEXT,

    service_uuid      TEXT REFERENCES services(uuid),
    position_uuid     TEXT REFERENCES positions(uuid),
    manager_uuid      TEXT REFERENCES employees(uuid) ON DELETE SET NULL,
    contract_type     TEXT CHECK (contract_type IN
                        ('CDI','CDD','STAGE','VACATAIRE','FONCTIONNAIRE','BENEVOLE')),
    hire_date         TEXT NOT NULL,
    contract_end_date TEXT,
    departure_date    TEXT,
    departure_reason  TEXT,

    status            TEXT NOT NULL DEFAULT 'ACTIVE'
                      CHECK (status IN ('ACTIVE','SUSPENDED','ON_LEAVE','LEFT')),
    is_shift_worker   INTEGER NOT NULL DEFAULT 0,   -- soumis aux gardes
    exempt_from_punch INTEGER NOT NULL DEFAULT 0,   -- ex: direction non pointante

    photo_path        TEXT,                        -- fichier CHIFFRÉ dans vault/
    photo_hash        TEXT,
    notes             TEXT,

    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE UNIQUE INDEX ux_employees_matricule ON employees(matricule) WHERE deleted_at IS NULL;
CREATE INDEX ix_employees_service ON employees(service_uuid, status);
CREATE INDEX ix_employees_name    ON employees(last_name, first_name);

-- Badges QR : historisés (perte / réémission)
CREATE TABLE employee_badges (
    uuid            TEXT PRIMARY KEY,
    employee_uuid   TEXT NOT NULL REFERENCES employees(uuid) ON DELETE CASCADE,
    badge_code      TEXT NOT NULL,          -- payload QR = base32(uuid|serial|HMAC-SHA256)
    serial          INTEGER NOT NULL DEFAULT 1,
    issued_at       TEXT NOT NULL,
    issued_by       TEXT REFERENCES users(uuid),
    revoked_at      TEXT,
    revoked_by      TEXT REFERENCES users(uuid),
    revoke_reason   TEXT CHECK (revoke_reason IN
                      ('LOST','DAMAGED','STOLEN','REISSUE','DEPARTURE','OTHER')),
    revoke_note     TEXT,
    is_active       INTEGER NOT NULL DEFAULT 1,
    printed_count   INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE UNIQUE INDEX ux_badge_code   ON employee_badges(badge_code);
CREATE UNIQUE INDEX ux_badge_active ON employee_badges(employee_uuid) WHERE is_active = 1;

-- Encodages faciaux : BLOB CHIFFRÉ AES-256-GCM, jamais en clair
CREATE TABLE face_encodings (
    uuid              TEXT PRIMARY KEY,
    employee_uuid     TEXT NOT NULL REFERENCES employees(uuid) ON DELETE CASCADE,
    engine            TEXT NOT NULL,          -- 'insightface_buffalo_s' | 'dlib_resnet_v1'
    model_version     TEXT NOT NULL,
    dimensions        INTEGER NOT NULL,       -- 128 (dlib) | 512 (insightface)
    encoding_cipher   BLOB NOT NULL,
    encoding_nonce    BLOB NOT NULL,
    encoding_tag      BLOB NOT NULL,
    key_id            TEXT NOT NULL,          -- 'local:v1' | 'org:v1' (pour la sync)
    quality_score     REAL,
    captured_at       TEXT NOT NULL,
    captured_by       TEXT REFERENCES users(uuid),
    is_active         INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE INDEX ix_face_employee ON face_encodings(employee_uuid, is_active);


-- =============================================================================
-- 4. HORAIRES DE TRAVAIL
-- =============================================================================

CREATE TABLE work_schedules (
    uuid                      TEXT PRIMARY KEY,
    name                      TEXT NOT NULL,    -- 'Horaire administratif','Garde 24h'
    description               TEXT,
    late_tolerance_min        INTEGER NOT NULL DEFAULT 15,
    early_leave_tolerance_min INTEGER NOT NULL DEFAULT 10,
    absence_threshold_min     INTEGER NOT NULL DEFAULT 240,  -- retard > seuil = absence
    min_break_min             INTEGER NOT NULL DEFAULT 0,
    counts_overtime           INTEGER NOT NULL DEFAULT 0,
    is_default                INTEGER NOT NULL DEFAULT 0,
    is_active                 INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);

CREATE TABLE work_schedule_days (
    uuid             TEXT PRIMARY KEY,
    schedule_uuid    TEXT NOT NULL REFERENCES work_schedules(uuid) ON DELETE CASCADE,
    weekday          INTEGER NOT NULL CHECK (weekday BETWEEN 1 AND 7),  -- 1 = lundi
    is_working_day   INTEGER NOT NULL DEFAULT 1,
    start_time       TEXT,       -- 'HH:MM'
    end_time         TEXT,
    break_start      TEXT,
    break_end        TEXT,
    crosses_midnight INTEGER NOT NULL DEFAULT 0,
    expected_minutes INTEGER,    -- calculé, stocké pour audit
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE UNIQUE INDEX ux_schedule_day ON work_schedule_days(schedule_uuid, weekday);

-- Affectation historisée (un employé peut changer d'horaire dans le temps)
CREATE TABLE employee_schedules (
    uuid          TEXT PRIMARY KEY,
    employee_uuid TEXT NOT NULL REFERENCES employees(uuid) ON DELETE CASCADE,
    schedule_uuid TEXT NOT NULL REFERENCES work_schedules(uuid),
    valid_from    TEXT NOT NULL,
    valid_to      TEXT,                 -- NULL = en cours
    reason        TEXT,
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE INDEX ix_empsched ON employee_schedules(employee_uuid, valid_from);

CREATE TABLE holidays (
    uuid          TEXT PRIMARY KEY,
    holiday_date  TEXT NOT NULL,        -- 'YYYY-MM-DD'
    label         TEXT NOT NULL,
    is_recurring  INTEGER NOT NULL DEFAULT 0,   -- ex: 22 septembre
    is_paid       INTEGER NOT NULL DEFAULT 1,
    scope         TEXT NOT NULL DEFAULT 'ALL',  -- 'ALL' ou uuid de service
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE INDEX ix_holidays_date ON holidays(holiday_date);


-- =============================================================================
-- 5. POINTAGE
-- =============================================================================

-- Table APPEND-ONLY : jamais d'UPDATE d'un pointage.
-- Une correction crée un NOUVEL événement qui annule/remplace l'original
-- -> aucun conflit de synchronisation possible sur cette table.
CREATE TABLE attendance_events (
    uuid              TEXT PRIMARY KEY,
    employee_uuid     TEXT NOT NULL REFERENCES employees(uuid),
    device_uuid       TEXT NOT NULL REFERENCES devices(uuid),
    work_date         TEXT NOT NULL,        -- journée de rattachement (gère les gardes de nuit)
    event_type        TEXT NOT NULL CHECK (
        event_type IN ('IN','OUT','BREAK_OUT','BREAK_IN','TEMP_OUT','RETURN')
    ),
    event_time        TEXT NOT NULL,        -- UTC
    local_time        TEXT NOT NULL,        -- affichage, dénormalisé volontairement

    method            TEXT NOT NULL CHECK (method IN
                        ('QR_FACE','QR_ONLY','FACE_ONLY','MANUAL','IMPORT','AUTO_CLOSE')),
    badge_uuid        TEXT REFERENCES employee_badges(uuid),
    face_score        REAL,
    face_threshold    REAL,
    liveness_passed   INTEGER,

    status            TEXT NOT NULL DEFAULT 'VALID'
                      CHECK (status IN ('VALID','REJECTED','SUPERSEDED','CANCELLED')),
    anomaly_code      TEXT,   -- DUPLICATE|MISSING_PAIR|OUT_OF_RANGE|FACE_MISMATCH
                              -- |BADGE_REVOKED|UNKNOWN_BADGE|LOW_SCORE|NULL
    anomaly_note      TEXT,

    supersedes_uuid   TEXT REFERENCES attendance_events(uuid),
    correction_reason TEXT,                 -- OBLIGATOIRE si method='MANUAL'
    created_by        TEXT REFERENCES users(uuid),

    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT,

    CHECK (method <> 'MANUAL' OR (correction_reason IS NOT NULL AND LENGTH(correction_reason) >= 10))
);
CREATE INDEX ix_att_emp_date ON attendance_events(employee_uuid, work_date);
CREATE INDEX ix_att_date     ON attendance_events(work_date, status);
CREATE INDEX ix_att_time     ON attendance_events(event_time);
CREATE INDEX ix_att_anomaly  ON attendance_events(anomaly_code) WHERE anomaly_code IS NOT NULL;

-- Agrégat journalier RECALCULÉ (cache local, jamais synchronisé -> pas de conflit)
CREATE TABLE attendance_days (
    employee_uuid      TEXT NOT NULL REFERENCES employees(uuid),
    work_date          TEXT NOT NULL,
    schedule_uuid      TEXT REFERENCES work_schedules(uuid),
    expected_start     TEXT,
    expected_end       TEXT,
    expected_minutes   INTEGER NOT NULL DEFAULT 0,
    first_in           TEXT,
    last_out           TEXT,
    worked_minutes     INTEGER NOT NULL DEFAULT 0,
    break_minutes      INTEGER NOT NULL DEFAULT 0,
    late_minutes       INTEGER NOT NULL DEFAULT 0,
    early_leave_min    INTEGER NOT NULL DEFAULT 0,
    overtime_minutes   INTEGER NOT NULL DEFAULT 0,
    day_status         TEXT NOT NULL CHECK (day_status IN
                         ('PRESENT','LATE','ABSENT_JUSTIFIED','ABSENT_UNJUSTIFIED',
                          'ON_LEAVE','HOLIDAY','REST_DAY','SHIFT','INCOMPLETE','PARTIAL')),
    leave_request_uuid TEXT REFERENCES leave_requests(uuid),
    shift_uuid         TEXT REFERENCES shift_assignments(uuid),
    has_anomaly        INTEGER NOT NULL DEFAULT 0,
    anomaly_summary    TEXT,
    computed_at        TEXT NOT NULL,
    PRIMARY KEY (employee_uuid, work_date)
);
CREATE INDEX ix_days_date ON attendance_days(work_date, day_status);

-- Incidents signalés par le chargé de pointage (remontée vers l'administration)
CREATE TABLE incidents (
    uuid            TEXT PRIMARY KEY,
    device_uuid     TEXT NOT NULL REFERENCES devices(uuid),
    reported_by     TEXT REFERENCES users(uuid),
    employee_uuid   TEXT REFERENCES employees(uuid),   -- si identifié
    incident_type   TEXT NOT NULL CHECK (incident_type IN
                      ('QR_UNREADABLE','FACE_FAILED','BADGE_LOST','CAMERA_ERROR',
                       'SUSPECTED_FRAUD','FORGOT_BADGE','OTHER')),
    description     TEXT NOT NULL,
    occurred_at     TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'OPEN'
                    CHECK (status IN ('OPEN','IN_REVIEW','RESOLVED','DISMISSED')),
    resolution_note TEXT,
    resolved_by     TEXT REFERENCES users(uuid),
    resolved_at     TEXT,
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE INDEX ix_incidents_status ON incidents(status, occurred_at);


-- =============================================================================
-- 6. CONGÉS & ABSENCES
-- =============================================================================

CREATE TABLE leave_types (
    uuid                     TEXT PRIMARY KEY,
    code                     TEXT NOT NULL,   -- ANNUAL|SICK|MATERNITY|EXCEPTIONAL|UNPAID
    label                    TEXT NOT NULL,
    is_paid                  INTEGER NOT NULL DEFAULT 1,
    deducts_balance          INTEGER NOT NULL DEFAULT 1,
    counts_working_days_only INTEGER NOT NULL DEFAULT 1,  -- ouvrables vs calendaires
    requires_document        INTEGER NOT NULL DEFAULT 0,
    max_days_per_year        REAL,
    max_consecutive_days     REAL,
    min_notice_days          INTEGER NOT NULL DEFAULT 0,
    allows_half_day          INTEGER NOT NULL DEFAULT 1,
    requires_second_approval INTEGER NOT NULL DEFAULT 0,
    color                    TEXT DEFAULT '#8B5CF6',
    display_order            INTEGER NOT NULL DEFAULT 0,
    is_active                INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE UNIQUE INDEX ux_leavetype_code ON leave_types(code) WHERE deleted_at IS NULL;

CREATE TABLE leave_requests (
    uuid              TEXT PRIMARY KEY,
    reference         TEXT NOT NULL,        -- 'CG-2026-0042' pour les courriers papier
    employee_uuid     TEXT NOT NULL REFERENCES employees(uuid),
    leave_type_uuid   TEXT NOT NULL REFERENCES leave_types(uuid),
    start_date        TEXT NOT NULL,
    end_date          TEXT NOT NULL,
    start_half_day    INTEGER NOT NULL DEFAULT 0,   -- démarre l'après-midi
    end_half_day      INTEGER NOT NULL DEFAULT 0,   -- finit le matin
    days_count        REAL NOT NULL,                -- calculé (ouvrables ou calendaires)
    reason            TEXT,
    replacement_employee_uuid TEXT REFERENCES employees(uuid),

    status            TEXT NOT NULL DEFAULT 'PENDING'
                      CHECK (status IN ('DRAFT','PENDING','APPROVED','REJECTED','CANCELLED','TAKEN')),
    submitted_by      TEXT REFERENCES users(uuid),
    submitted_at      TEXT,
    decided_by        TEXT REFERENCES users(uuid),
    decided_at        TEXT,
    decision_comment  TEXT,
    cancelled_by      TEXT REFERENCES users(uuid),
    cancelled_at      TEXT,
    cancel_reason     TEXT,
    document_uuid     TEXT REFERENCES attachments(uuid),

    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT,

    CHECK (end_date >= start_date),
    CHECK (status <> 'REJECTED' OR decision_comment IS NOT NULL)
);
CREATE UNIQUE INDEX ux_leave_ref    ON leave_requests(reference);
CREATE INDEX        ix_leave_emp    ON leave_requests(employee_uuid, start_date);
CREATE INDEX        ix_leave_status ON leave_requests(status, start_date);

-- LEDGER APPEND-ONLY : le solde n'est JAMAIS stocké comme un nombre modifiable.
-- Il est la SOMME des lignes -> aucun conflit de synchronisation possible.
CREATE TABLE leave_ledger (
    uuid               TEXT PRIMARY KEY,
    employee_uuid      TEXT NOT NULL REFERENCES employees(uuid),
    leave_type_uuid    TEXT NOT NULL REFERENCES leave_types(uuid),
    period_year        INTEGER NOT NULL,
    entry_type         TEXT NOT NULL CHECK (entry_type IN
                         ('ACCRUAL','CARRY_OVER','TAKEN','CANCELLED','ADJUSTMENT','EXPIRY','INITIAL')),
    days_delta         REAL NOT NULL,        -- + crédit / - débit
    effective_date     TEXT NOT NULL,
    leave_request_uuid TEXT REFERENCES leave_requests(uuid),
    note               TEXT,
    created_by         TEXT REFERENCES users(uuid),
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT,
    CHECK (entry_type <> 'ADJUSTMENT' OR (note IS NOT NULL AND LENGTH(note) >= 5))
);
CREATE INDEX ix_ledger_emp ON leave_ledger(employee_uuid, leave_type_uuid, period_year);

CREATE VIEW v_leave_balances AS
SELECT employee_uuid, leave_type_uuid, period_year,
       ROUND(SUM(days_delta), 2) AS balance_days,
       ROUND(SUM(CASE WHEN days_delta > 0 THEN days_delta ELSE 0 END), 2) AS credited_days,
       ROUND(-SUM(CASE WHEN days_delta < 0 THEN days_delta ELSE 0 END), 2) AS used_days
FROM leave_ledger
WHERE deleted_at IS NULL
GROUP BY employee_uuid, leave_type_uuid, period_year;

-- Absences constatées (non couvertes par un congé validé)
CREATE TABLE absences (
    uuid               TEXT PRIMARY KEY,
    employee_uuid      TEXT NOT NULL REFERENCES employees(uuid),
    absence_date       TEXT NOT NULL,
    duration           TEXT NOT NULL DEFAULT 'FULL_DAY'
                       CHECK (duration IN ('FULL_DAY','MORNING','AFTERNOON')),
    is_justified       INTEGER NOT NULL DEFAULT 0,
    justification      TEXT,
    document_uuid      TEXT REFERENCES attachments(uuid),
    leave_request_uuid TEXT REFERENCES leave_requests(uuid),  -- régularisation a posteriori
    detected_automatically INTEGER NOT NULL DEFAULT 1,
    justified_by       TEXT REFERENCES users(uuid),
    justified_at       TEXT,
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT,
    CHECK (is_justified = 0 OR justification IS NOT NULL)
);
CREATE UNIQUE INDEX ux_absence ON absences(employee_uuid, absence_date) WHERE deleted_at IS NULL;


-- =============================================================================
-- 7. GARDES / ASTREINTES
-- =============================================================================

CREATE TABLE shift_types (
    uuid               TEXT PRIMARY KEY,
    code               TEXT NOT NULL,        -- 'J','N','G24','ASTR'
    label              TEXT NOT NULL,        -- 'Jour','Nuit','Garde 24h','Astreinte'
    start_time         TEXT NOT NULL,
    end_time           TEXT NOT NULL,
    crosses_midnight   INTEGER NOT NULL DEFAULT 0,
    duration_minutes   INTEGER NOT NULL,
    is_on_call         INTEGER NOT NULL DEFAULT 0,   -- astreinte : pas de présence physique
    requires_punch     INTEGER NOT NULL DEFAULT 1,
    min_rest_after_min INTEGER NOT NULL DEFAULT 0,   -- repos de sécurité
    color              TEXT DEFAULT '#F59E0B',
    is_active          INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE UNIQUE INDEX ux_shifttype_code ON shift_types(code) WHERE deleted_at IS NULL;

CREATE TABLE shift_assignments (
    uuid            TEXT PRIMARY KEY,
    employee_uuid   TEXT NOT NULL REFERENCES employees(uuid),
    shift_type_uuid TEXT NOT NULL REFERENCES shift_types(uuid),
    service_uuid    TEXT REFERENCES services(uuid),
    shift_date      TEXT NOT NULL,
    start_at        TEXT NOT NULL,        -- UTC calculé
    end_at          TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'PLANNED'
                    CHECK (status IN ('PLANNED','CONFIRMED','DONE','ABSENT','SWAPPED','CANCELLED')),
    is_replacement  INTEGER NOT NULL DEFAULT 0,
    replaces_uuid   TEXT REFERENCES shift_assignments(uuid),
    note            TEXT,
    published_at    TEXT,                 -- planning figé/publié
    created_by      TEXT REFERENCES users(uuid),
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE UNIQUE INDEX ux_shift_slot ON shift_assignments(employee_uuid, shift_date, shift_type_uuid)
    WHERE deleted_at IS NULL;
CREATE INDEX ix_shift_date ON shift_assignments(shift_date, service_uuid);

CREATE TABLE shift_swap_requests (
    uuid             TEXT PRIMARY KEY,
    from_shift_uuid  TEXT NOT NULL REFERENCES shift_assignments(uuid),
    to_employee_uuid TEXT NOT NULL REFERENCES employees(uuid),
    reason           TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'PENDING'
                     CHECK (status IN ('PENDING','APPROVED','REJECTED','CANCELLED')),
    decided_by       TEXT REFERENCES users(uuid),
    decided_at       TEXT,
    decision_comment TEXT,
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);


-- =============================================================================
-- 8. ALERTES
-- =============================================================================

CREATE TABLE alert_rules (
    code            TEXT PRIMARY KEY,   -- REPEATED_LATE|UNJUSTIFIED_ABSENCE|LOW_BALANCE...
    label           TEXT NOT NULL,
    threshold_value REAL NOT NULL,
    window_days     INTEGER NOT NULL,
    severity        TEXT NOT NULL CHECK (severity IN ('INFO','WARNING','CRITICAL')),
    notify_discord  INTEGER NOT NULL DEFAULT 1,
    is_enabled      INTEGER NOT NULL DEFAULT 1,
    updated_at      TEXT NOT NULL
);

CREATE TABLE alerts (
    uuid            TEXT PRIMARY KEY,
    rule_code       TEXT NOT NULL REFERENCES alert_rules(code),
    employee_uuid   TEXT REFERENCES employees(uuid),
    service_uuid    TEXT REFERENCES services(uuid),
    severity        TEXT NOT NULL,
    title           TEXT NOT NULL,
    message         TEXT NOT NULL,
    metric_value    REAL,
    period_start    TEXT,
    period_end      TEXT,
    status          TEXT NOT NULL DEFAULT 'NEW'
                    CHECK (status IN ('NEW','ACKNOWLEDGED','ACTIONED','DISMISSED')),
    acknowledged_by TEXT REFERENCES users(uuid),
    acknowledged_at TEXT,
    action_note     TEXT,
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE INDEX ix_alerts_status ON alerts(status, severity, created_at);


-- =============================================================================
-- 9. PIÈCES JOINTES
-- =============================================================================

CREATE TABLE attachments (
    uuid         TEXT PRIMARY KEY,
    file_name    TEXT NOT NULL,
    mime_type    TEXT,
    size_bytes   INTEGER,
    storage_path TEXT NOT NULL,      -- chiffré dans vault/
    sha256       TEXT NOT NULL,
    entity_type  TEXT NOT NULL,      -- leave_request|absence|employee|incident
    entity_uuid  TEXT NOT NULL,
    uploaded_by  TEXT REFERENCES users(uuid),
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, updated_by TEXT, deleted_at TEXT
);
CREATE INDEX ix_attach_entity ON attachments(entity_type, entity_uuid);


-- =============================================================================
-- 10. JOURNALISATION & DISCORD
-- =============================================================================

-- APPEND-ONLY, jamais modifié (purge > 3 ans réservée au compte DEV)
CREATE TABLE audit_logs (
    uuid              TEXT PRIMARY KEY,
    occurred_at       TEXT NOT NULL,        -- UTC
    category          TEXT NOT NULL CHECK (category IN
                        ('AUTH','PUNCH','EMPLOYEE','LEAVE','SHIFT','CORRECTION',
                         'REPORT','CONFIG','SYNC','SECURITY','SYSTEM')),
    action            TEXT NOT NULL,        -- 'user.login','punch.in','leave.approve'...
    severity          TEXT NOT NULL DEFAULT 'INFO'
                      CHECK (severity IN ('DEBUG','INFO','WARNING','ERROR','CRITICAL')),
    user_uuid         TEXT REFERENCES users(uuid),
    username_snapshot TEXT,                 -- figé : lisible même si le compte disparaît
    role_snapshot     TEXT,
    device_uuid       TEXT,
    device_name       TEXT,
    entity_type       TEXT,
    entity_uuid       TEXT,
    entity_label      TEXT,                 -- 'DIARRA Aminata (CSC-2026-014)'
    message           TEXT NOT NULL,        -- lisible par un humain, en français
    details_json      TEXT,                 -- {"before": {...}, "after": {...}}
    justification     TEXT,                 -- obligatoire si category='CORRECTION'
    ip_address        TEXT,
    app_version       TEXT,
    created_at    TEXT NOT NULL, updated_at TEXT NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
    origin_device TEXT, deleted_at TEXT
);
CREATE INDEX ix_audit_time ON audit_logs(occurred_at DESC);
CREATE INDEX ix_audit_cat  ON audit_logs(category, severity, occurred_at DESC);
CREATE INDEX ix_audit_user ON audit_logs(user_uuid, occurred_at DESC);
CREATE INDEX ix_audit_ent  ON audit_logs(entity_type, entity_uuid);

-- File d'attente Discord : purement locale, jamais synchronisée
CREATE TABLE discord_outbox (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    audit_log_uuid TEXT REFERENCES audit_logs(uuid),
    webhook_target TEXT NOT NULL DEFAULT 'default',   -- permet plusieurs salons
    payload_json   TEXT NOT NULL,        -- embed Discord prêt à poster
    status         TEXT NOT NULL DEFAULT 'PENDING'
                   CHECK (status IN ('PENDING','SENT','FAILED','ABANDONED')),
    attempts       INTEGER NOT NULL DEFAULT 0,
    last_error     TEXT,
    next_retry_at  TEXT,
    created_at     TEXT NOT NULL,
    sent_at        TEXT
);
CREATE INDEX ix_discord_pending ON discord_outbox(status, next_retry_at);


-- =============================================================================
-- 11. SYNCHRONISATION
-- =============================================================================

-- Outbox : alimentée automatiquement par base_repo à chaque écriture
CREATE TABLE sync_outbox (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_table  TEXT NOT NULL,
    entity_uuid   TEXT NOT NULL,
    operation     TEXT NOT NULL CHECK (operation IN ('UPSERT','DELETE')),
    payload_json  TEXT NOT NULL,
    base_rev      INTEGER NOT NULL,
    hlc           TEXT NOT NULL,        -- horloge logique hybride
    status        TEXT NOT NULL DEFAULT 'PENDING'
                  CHECK (status IN ('PENDING','IN_FLIGHT','SENT','CONFLICT','FAILED')),
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    next_retry_at TEXT,
    created_at    TEXT NOT NULL,
    sent_at       TEXT
);
CREATE INDEX ix_outbox_pending ON sync_outbox(status, id);
CREATE INDEX ix_outbox_entity  ON sync_outbox(entity_table, entity_uuid);

-- Curseur de pull par collection
CREATE TABLE sync_state (
    collection       TEXT PRIMARY KEY,
    last_pull_cursor TEXT,               -- serverUpdatedAt du dernier document reçu
    last_pull_at     TEXT,
    last_push_at     TEXT,
    pending_count    INTEGER NOT NULL DEFAULT 0,
    last_error       TEXT,
    updated_at       TEXT NOT NULL
);

-- Conflits nécessitant un arbitrage humain
CREATE TABLE sync_conflicts (
    uuid            TEXT PRIMARY KEY,
    entity_table    TEXT NOT NULL,
    entity_uuid     TEXT NOT NULL,
    entity_label    TEXT,
    local_json      TEXT NOT NULL,
    remote_json     TEXT NOT NULL,
    local_hlc       TEXT NOT NULL,
    remote_hlc      TEXT NOT NULL,
    conflict_fields TEXT,                 -- JSON: ["status","decided_by"]
    detected_at     TEXT NOT NULL,
    resolution      TEXT CHECK (resolution IN ('LOCAL','REMOTE','MERGED','PENDING')),
    resolved_by     TEXT REFERENCES users(uuid),
    resolved_at     TEXT,
    resolution_note TEXT
);
CREATE INDEX ix_conflicts_pending ON sync_conflicts(resolution)
    WHERE resolution IS NULL OR resolution = 'PENDING';

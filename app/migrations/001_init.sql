-- PMS initial schema: normalized relational model, foreign keys, soft deletes.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    full_name     TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('admin','clinician','reception')),
    password_hash TEXT NOT NULL,
    salt          TEXT NOT NULL,
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS patients (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    external_id      TEXT,                    -- id in the source system (e.g. health.patients.patient_id)
    mrn              TEXT UNIQUE,             -- medical record number
    first_name       TEXT,
    last_name        TEXT,
    dob              TEXT,                    -- ISO date
    sex              TEXT CHECK (sex IN ('male','female','other','unknown') OR sex IS NULL),
    phone            TEXT,
    email            TEXT,
    address          TEXT,
    blood_group      TEXT,
    allergies        TEXT,
    primary_provider TEXT,
    insurance        TEXT,
    notes            TEXT,
    synthetic        INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now')),
    deleted_at       TEXT                     -- soft delete
);
CREATE INDEX IF NOT EXISTS idx_patients_name   ON patients(last_name, first_name);
CREATE INDEX IF NOT EXISTS idx_patients_dob    ON patients(dob);
CREATE INDEX IF NOT EXISTS idx_patients_ext    ON patients(external_id);

CREATE TABLE IF NOT EXISTS encounters (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id      INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    external_id     TEXT,
    encounter_type  TEXT CHECK (encounter_type IN ('outpatient','inpatient','emergency','telehealth','wellness','ed') OR encounter_type IS NULL),
    status          TEXT NOT NULL DEFAULT 'finished' CHECK (status IN ('scheduled','in_progress','finished','cancelled','no_show')),
    started_at      TEXT,
    ended_at        TEXT,
    provider        TEXT,
    department      TEXT,
    reason          TEXT,
    notes           TEXT,
    readmission_of  INTEGER REFERENCES encounters(id) ON DELETE SET NULL,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    deleted_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_encounters_patient ON encounters(patient_id);
CREATE INDEX IF NOT EXISTS idx_encounters_started ON encounters(started_at);
CREATE INDEX IF NOT EXISTS idx_encounters_type    ON encounters(encounter_type);

CREATE TABLE IF NOT EXISTS diagnoses (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id   INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    encounter_id INTEGER REFERENCES encounters(id) ON DELETE SET NULL,
    code         TEXT,                     -- ICD-10
    description  TEXT,
    diagnosed_on TEXT,
    recorded_by  TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    deleted_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_diagnoses_patient ON diagnoses(patient_id);

CREATE TABLE IF NOT EXISTS medications (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id   INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    encounter_id INTEGER REFERENCES encounters(id) ON DELETE SET NULL,
    external_id  TEXT,
    name         TEXT,
    dosage       TEXT,
    frequency    TEXT,
    started_on   TEXT,
    ended_on     TEXT,
    status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','completed','stopped')),
    prescriber   TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    deleted_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_medications_patient ON medications(patient_id);

CREATE TABLE IF NOT EXISTS appointments (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id    INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    external_id   TEXT,
    provider      TEXT,
    department    TEXT,
    scheduled_at  TEXT NOT NULL,           -- ISO datetime
    duration_min  INTEGER DEFAULT 30,
    reason        TEXT,
    status        TEXT NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled','checked_in','completed','cancelled','no_show')),
    checked_in_at TEXT,
    seen_at       TEXT,
    wait_minutes  INTEGER,
    notes         TEXT,
    created_by    TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    deleted_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_appointments_patient ON appointments(patient_id);
CREATE INDEX IF NOT EXISTS idx_appointments_when    ON appointments(scheduled_at);
CREATE INDEX IF NOT EXISTS idx_appointments_status  ON appointments(status);

CREATE TABLE IF NOT EXISTS lab_results (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id   INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    encounter_id INTEGER REFERENCES encounters(id) ON DELETE SET NULL,
    external_id  TEXT,
    test_name    TEXT,
    test_code    TEXT,
    value        REAL,
    value_text   TEXT,
    unit         TEXT,
    ref_low      REAL,
    ref_high     REAL,
    collected_at TEXT,
    resulted_at  TEXT,
    status       TEXT NOT NULL DEFAULT 'final' CHECK (status IN ('preliminary','final','amended')),
    abnormal     INTEGER,                  -- 1 abnormal / 0 normal / NULL unknown
    note         TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    deleted_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_labs_patient ON lab_results(patient_id);

CREATE TABLE IF NOT EXISTS attachments (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id   INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    encounter_id INTEGER REFERENCES encounters(id) ON DELETE SET NULL,
    filename     TEXT NOT NULL,
    stored_path  TEXT NOT NULL,
    mime         TEXT,
    size_bytes   INTEGER,
    uploaded_by  TEXT,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    deleted_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_attachments_patient ON attachments(patient_id);

-- Data-quality queue: rows that failed (or warned) validation on import.
CREATE TABLE IF NOT EXISTS quarantine (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id      TEXT,
    source        TEXT,
    entity        TEXT NOT NULL,
    row_index     INTEGER,
    raw_json      TEXT NOT NULL,
    issues_json   TEXT NOT NULL,
    severity      TEXT NOT NULL DEFAULT 'error' CHECK (severity IN ('warning','error')),
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','resolved','rejected')),
    resolution    TEXT,
    resolved_by   TEXT,
    resolved_at   TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_quarantine_status ON quarantine(status, severity);

CREATE TABLE IF NOT EXISTS import_batches (
    id          TEXT PRIMARY KEY,
    source      TEXT NOT NULL,
    format      TEXT,
    mode        TEXT NOT NULL DEFAULT 'real' CHECK (mode IN ('real','synthetic')),
    total_rows  INTEGER DEFAULT 0,
    ok_rows     INTEGER DEFAULT 0,
    quarantined INTEGER DEFAULT 0,
    warnings    INTEGER DEFAULT 0,
    imported_by TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,   -- create|update|delete|restore|login|logout|import|quarantine|chat|settings
    entity     TEXT NOT NULL,
    entity_id  INTEGER,
    field      TEXT,
    old_value  TEXT,
    new_value  TEXT,
    detail     TEXT,
    at         TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_log(entity, entity_id);
CREATE INDEX IF NOT EXISTS idx_audit_at     ON audit_log(at);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
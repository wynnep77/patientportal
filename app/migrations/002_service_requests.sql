-- Patient-initiated service requests (portal) with a staff review workflow.
CREATE TABLE IF NOT EXISTS service_requests (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    patient_id     INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    request_type   TEXT NOT NULL CHECK (request_type IN
                     ('appointment','refill','lab_test','document','transport','other')),
    title          TEXT NOT NULL,
    details        TEXT,
    preferred_date TEXT,                       -- ISO date, optional
    preferred_time TEXT,                       -- HH:MM, optional
    status         TEXT NOT NULL DEFAULT 'pending' CHECK (status IN
                     ('pending','accepted','scheduled','fulfilled','rejected','cancelled')),
    staff_note     TEXT,
    reviewed_by    TEXT,
    reviewed_at    TEXT,
    appointment_id INTEGER REFERENCES appointments(id) ON DELETE SET NULL,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at     TEXT NOT NULL DEFAULT (datetime('now')),
    deleted_at     TEXT                        -- soft delete
);
CREATE INDEX IF NOT EXISTS idx_requests_patient ON service_requests(patient_id);
CREATE INDEX IF NOT EXISTS idx_requests_status  ON service_requests(status);
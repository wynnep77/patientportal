-- Patient invoices for the billing workflow (sample data is seeded by scripts/seed.py).
-- Stored statuses are unpaid / partial / paid; "overdue" is derived
-- (unpaid or partial with due_at in the past) and never stored.
CREATE TABLE IF NOT EXISTS invoices (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_number  TEXT UNIQUE NOT NULL,
    patient_id      INTEGER NOT NULL REFERENCES patients(id) ON DELETE CASCADE,
    description     TEXT,
    issued_at       TEXT NOT NULL,               -- ISO date
    due_at          TEXT NOT NULL,               -- ISO date
    amount_eur      REAL NOT NULL CHECK (amount_eur >= 0),
    amount_paid_eur REAL NOT NULL DEFAULT 0 CHECK (amount_paid_eur >= 0),
    status          TEXT NOT NULL DEFAULT 'unpaid' CHECK (status IN ('unpaid','partial','paid')),
    paid_at         TEXT,
    notes           TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now')),
    deleted_at      TEXT                         -- soft delete
);
CREATE INDEX IF NOT EXISTS idx_invoices_patient ON invoices(patient_id);
CREATE INDEX IF NOT EXISTS idx_invoices_status  ON invoices(status);
CREATE INDEX IF NOT EXISTS idx_invoices_due     ON invoices(due_at);
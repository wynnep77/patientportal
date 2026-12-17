#!/usr/bin/env python3
"""Seed the PMS: run migrations, import seed_export/*.csv through the normal
ingestion pipeline (validation + quarantine included), and create demo users.

Usage:
  python scripts/seed.py             # migrate + import (skips import if data exists) + users
  python scripts/seed.py --if-empty  # only import when the patients table is empty
  python scripts/seed.py --reset     # delete the DB file first, then full seed
"""
import argparse
import random
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import DB_PATH, get_conn, run_migrations  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app import filesource, ingest  # noqa: E402

SEED_DIR = Path(__file__).resolve().parent.parent / "seed_export"
IMPORT_ORDER = ["patients.csv", "encounters.csv", "ed_encounters.csv", "diagnoses.csv",
                "appointments.csv", "medications.csv", "labs_synthetic.csv"]

DEMO_USERS = [
    ("admin", "Pat Admin", "admin", "admin123"),
    ("drchen", "Dr. Sarah Chen", "clinician", "clin123"),
    ("recep", "Rory Reception", "reception", "rec123"),
]

# A fixed sample patient used by the portal "Patient" demo login (MRN + DOB).
# Keep mrn/dob in sync with DEMO_PATIENT in static/portal.js.
DEMO_PATIENT = {
    "mrn": "DEMO-0001",
    "first_name": "Demo",
    "last_name": "Patient",
    "dob": "1985-03-15",
    "sex": "unknown",
    "synthetic": 1,
}


def ensure_users():
    conn = get_conn()
    try:
        for username, full_name, role, password in DEMO_USERS:
            exists = conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone()
            if exists:
                continue
            pw_hash, salt = hash_password(password)
            conn.execute(
                "INSERT INTO users (username, full_name, role, password_hash, salt) VALUES (?,?,?,?,?)",
                (username, full_name, role, pw_hash, salt),
            )
            print(f"  user created: {username} / {password} ({role})")
        conn.commit()
    finally:
        conn.close()


def ensure_demo_patient() -> int:
    """Create the fixed sample patient (idempotent); returns its id."""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id FROM patients WHERE mrn = ?", (DEMO_PATIENT["mrn"],)).fetchone()
        if row:
            return row["id"]
        cur = conn.execute(
            "INSERT INTO patients (mrn, first_name, last_name, dob, sex, synthetic) "
            "VALUES (?,?,?,?,?,?)",
            (DEMO_PATIENT["mrn"], DEMO_PATIENT["first_name"], DEMO_PATIENT["last_name"],
             DEMO_PATIENT["dob"], DEMO_PATIENT["sex"], DEMO_PATIENT["synthetic"]),
        )
        conn.commit()
        print(f"  demo patient created: {DEMO_PATIENT['mrn']} "
              f"({DEMO_PATIENT['first_name']} {DEMO_PATIENT['last_name']}, "
              f"DOB {DEMO_PATIENT['dob']})")
        return cur.lastrowid
    finally:
        conn.close()


# One sample pending request so the demo patient's portal (and the staff
# Requests queue) aren't empty on a fresh deploy.
DEMO_REQUEST = {
    "request_type": "appointment",
    "title": "Annual check-up",
    "details": "Would like to book a routine annual check-up with my GP.",
}


def ensure_demo_request(patient_id: int):
    """Seed one sample pending request for the demo patient (idempotent)."""
    conn = get_conn()
    try:
        exists = conn.execute(
            "SELECT 1 FROM service_requests WHERE patient_id = ? AND title = ?",
            (patient_id, DEMO_REQUEST["title"])).fetchone()
        if exists:
            return
        conn.execute(
            "INSERT INTO service_requests (patient_id, request_type, title, details, status) "
            "VALUES (?,?,?,?, 'pending')",
            (patient_id, DEMO_REQUEST["request_type"], DEMO_REQUEST["title"],
             DEMO_REQUEST["details"]),
        )
        conn.commit()
        print(f"  demo request created for patient #{patient_id}: {DEMO_REQUEST['title']}")
    finally:
        conn.close()


def patient_count() -> int:
    conn = get_conn()
    try:
        return conn.execute("SELECT COUNT(*) FROM patients").fetchone()[0]
    finally:
        conn.close()


BILLING_DESCRIPTIONS = ["Consultation", "Physiotherapy session", "Blood work",
                        "X-ray imaging", "Vaccination", "Dressing change",
                        "ECG", "Specialist review", "Physio assessment"]


def ensure_billing():
    """Generate deterministic sample invoices for the billing demo (idempotent).

    Roughly 30% of patients end up with no invoices at all; the rest get 1-3
    invoices in a mix of paid / unpaid / partially paid, some of them past
    their due date (overdue is derived, never stored). The demo patient gets
    a fixed representative set (paid, unpaid upcoming, overdue) so the portal
    shows every interesting status.
    """
    conn = get_conn()
    try:
        if conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]:
            print("  billing: invoices already present, skipped")
            return
        patients = [dict(r) for r in conn.execute(
            "SELECT id, mrn FROM patients WHERE deleted_at IS NULL ORDER BY id")]
        if not patients:
            return
        rng = random.Random(20261216)
        today = date.today()
        state = {"seq": 0, "created": 0}

        def issue(patient_id, kind, amount, issued_ago, due_in):
            state["seq"] += 1
            issued = today - timedelta(days=issued_ago)
            due = issued + timedelta(days=due_in)
            number = f"INV-{issued.year}-{state['seq']:05d}"
            paid, status, paid_at = 0.0, "unpaid", None
            if kind == "paid":
                status, paid = "paid", amount
                paid_at = (issued + timedelta(days=max(1, min(20, due_in - 1)))).isoformat()
            elif kind == "partial":
                status = "partial"
                paid = round(amount * rng.uniform(0.25, 0.6), 2)
            conn.execute(
                "INSERT INTO invoices (invoice_number, patient_id, description, issued_at, "
                "due_at, amount_eur, amount_paid_eur, status, paid_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (number, patient_id, rng.choice(BILLING_DESCRIPTIONS), issued.isoformat(),
                 due.isoformat(), amount, paid, status, paid_at))
            state["created"] += 1

        for p in patients:
            if p["mrn"] == DEMO_PATIENT["mrn"]:
                issue(p["id"], "paid", 120.00, 52, 21)      # settled last month
                issue(p["id"], "open", 85.00, 6, 21)        # unpaid, due in ~2 weeks
                issue(p["id"], "open", 210.00, 64, 21)      # overdue
                continue
            if rng.random() < 0.30:
                continue                                    # no bill at all
            for _ in range(rng.choices((1, 2, 3), weights=(5, 3, 2))[0]):
                amount = round(rng.uniform(40, 450), 2)
                kind = rng.choices(("paid", "open", "partial"), weights=(4, 4, 2))[0]
                if kind == "paid":
                    issue(p["id"], "paid", amount, rng.randint(30, 120), 21)
                elif kind == "open":
                    if rng.random() < 0.45:
                        issue(p["id"], "open", amount, rng.randint(40, 90), 21)          # overdue
                    else:
                        issue(p["id"], "open", amount, rng.randint(3, 25), rng.randint(21, 30))  # upcoming
                else:
                    issue(p["id"], "partial", amount, rng.randint(20, 70), 21)
        conn.commit()
        print(f"  billing: generated {state['created']} sample invoices "
              f"across {len(patients)} patients")
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--if-empty", action="store_true", help="skip import when patients exist")
    parser.add_argument("--reset", action="store_true", help="delete the database file first")
    parser.add_argument("--skip-import", action="store_true")
    args = parser.parse_args()

    if args.reset and DB_PATH.exists():
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(DB_PATH) + suffix)
            if p.exists():
                p.unlink()
        print(f"Removed {DB_PATH}")

    print("Running migrations…")
    applied = run_migrations()
    print(f"  migrations applied: {applied or '(none, up to date)'}")

    ensure_users()
    demo_pid = ensure_demo_patient()
    ensure_demo_request(demo_pid)

    if args.skip_import:
        ensure_billing()
        return

    if args.if_empty and patient_count() > 0:
        print(f"Database already has {patient_count()} patients; skipping import (--if-empty).")
        ensure_billing()
        return

    if not SEED_DIR.exists() or not any(SEED_DIR.glob("*.csv")):
        sys.exit(f"No seed files in {SEED_DIR}. Run scripts/export_health.py first "
                 "(it exports the health schema from Postgres).")

    total = {"imported": 0, "quarantined": 0, "warnings": 0}
    for name in IMPORT_ORDER:
        path = SEED_DIR / name
        if not path.exists():
            print(f"  !! missing {name}, skipped")
            continue
        content = path.read_bytes()
        rows_by_entity, fmt = filesource.parse_upload(name, content)
        summary = ingest.ingest_rows(rows_by_entity, name, fmt, "real", "seed")
        total["imported"] += summary["imported"]
        total["quarantined"] += summary["quarantined"]
        total["warnings"] += summary["warnings"]
        per = ", ".join(f"{e}={s['imported']}" for e, s in summary["per_entity"].items() if s["total"])
        print(f"  {name}: imported={summary['imported']} quarantined={summary['quarantined']} "
              f"warnings={summary['warnings']} ({per})")

    ensure_billing()

    print(f"\nSeed complete: {total['imported']} rows imported, {total['quarantined']} quarantined, "
          f"{total['warnings']} warnings.")
    print("Demo logins: admin/admin123 · drchen/clin123 · recep/rec123")


if __name__ == "__main__":
    main()
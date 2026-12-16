#!/usr/bin/env python3
"""Seed the PMS: run migrations, import seed_export/*.csv through the normal
ingestion pipeline (validation + quarantine included), and create demo users.

Usage:
  python scripts/seed.py             # migrate + import (skips import if data exists) + users
  python scripts/seed.py --if-empty  # only import when the patients table is empty
  python scripts/seed.py --reset     # delete the DB file first, then full seed
"""
import argparse
import sys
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
        return

    if args.if_empty and patient_count() > 0:
        print(f"Database already has {patient_count()} patients; skipping import (--if-empty).")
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

    print(f"\nSeed complete: {total['imported']} rows imported, {total['quarantined']} quarantined, "
          f"{total['warnings']} warnings.")
    print("Demo logins: admin/admin123 · drchen/clin123 · recep/rec123")


if __name__ == "__main__":
    main()
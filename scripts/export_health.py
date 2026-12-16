#!/usr/bin/env python3
"""Export the lab Postgres `health` schema (Emerald Health sample) into CSV files
under seed_export/ that the PMS importer can ingest.

Run this where DATABASE_URL points at the lab Postgres (i.e. inside the lab pod).
Outputs: patients.csv, appointments.csv, encounters.csv, ed_encounters.csv,
         diagnoses.csv, medications.csv, labs_synthetic.csv, dirty_sample.csv
"""
import csv
import os
import random
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

OUT_DIR = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "seed_export"
SCHEMA = os.environ.get("PMS_HEALTH_SCHEMA", "health")

TS = "to_char({col} at time zone 'UTC', 'YYYY-MM-DD\"T\"HH24:MI')"


def write_csv(name: str, rows: list[dict], fieldnames: list[str]):
    path = OUT_DIR / name
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(f"  {name}: {len(rows)} rows")


def main():
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        sys.exit("DATABASE_URL is not set")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    conn = psycopg.connect(dsn, row_factory=dict_row)
    exists = conn.execute(
        "SELECT 1 FROM information_schema.schemata WHERE schema_name=%s", (SCHEMA,)).fetchone()
    if not exists:
        sys.exit(f"Schema '{SCHEMA}' not found. Load the healthcare sample first (Data Upload tab).")

    print(f"Exporting {SCHEMA} schema -> {OUT_DIR}")

    patients = conn.execute(f"""
        SELECT patient_id AS external_id, mrn, first_name, last_name, sex,
               to_char(date_of_birth, 'YYYY-MM-DD') AS dob,
               phone, email,
               trim(concat_ws(', ', nullif(address_line1,''), nullif(address_line2,''),
                              nullif(town,''), nullif(county,''), nullif(eircode,''))) AS address,
               blood_type AS blood_group,
               nullif(allergies,'') AS allergies,
               nullif(gp_practice,'') AS primary_provider,
               CASE WHEN medical_card AND private_insurance THEN 'Medical card + private'
                    WHEN medical_card THEN 'Medical card'
                    WHEN private_insurance THEN 'Private insurance'
                    ELSE 'None' END AS insurance
        FROM {SCHEMA}.patients ORDER BY patient_id
    """).fetchall()
    write_csv("patients.csv", patients,
              ["external_id", "mrn", "first_name", "last_name", "sex", "dob", "phone", "email",
               "address", "blood_group", "allergies", "primary_provider", "insurance"])

    appointments = conn.execute(f"""
        SELECT a.appointment_id AS external_id, a.patient_id AS patient,
               nullif(trim(concat_ws(' ', nullif(c.title,''), c.first_name, c.last_name)),'') AS provider,
               s.name AS department,
               {TS.format(col='a.scheduled_at')} AS scheduled_at,
               a.duration_min, a.reason, a.status,
               {TS.format(col='a.checked_in_at')} AS checked_in_at,
               {TS.format(col='a.seen_at')} AS seen_at,
               a.wait_minutes,
               'Channel: ' || a.type AS notes
        FROM {SCHEMA}.appointments a
        LEFT JOIN {SCHEMA}.clinicians c ON c.clinician_id = a.clinician_id
        LEFT JOIN {SCHEMA}.specialties s ON s.code = a.specialty_code
        ORDER BY a.appointment_id
    """).fetchall()
    write_csv("appointments.csv", appointments,
              ["external_id", "patient", "provider", "department", "scheduled_at", "duration_min",
               "reason", "status", "checked_in_at", "seen_at", "wait_minutes", "notes"])

    admissions = conn.execute(f"""
        SELECT ad.admission_id AS external_id, ad.patient_id AS patient,
               CASE WHEN ad.admission_type = 'Emergency' THEN 'emergency' ELSE 'inpatient' END AS encounter_type,
               CASE WHEN ad.discharged_at IS NULL THEN 'in_progress' ELSE 'finished' END AS status,
               {TS.format(col='ad.admitted_at')} AS started_at,
               {TS.format(col='ad.discharged_at')} AS ended_at,
               nullif(trim(concat_ws(' ', nullif(cl.title,''), cl.first_name, cl.last_name)),'') AS provider,
               w.name AS department,
               nullif(ad.diagnosis,'') AS reason,
               concat_ws(' | ', nullif(ad.admission_type,''), 'source: ' || nullif(ad.source,''),
                         'LOS days: ' || coalesce(ad.length_of_stay_days::text, '-'),
                         'discharge: ' || nullif(ad.discharge_destination,'')) AS notes
        FROM {SCHEMA}.admissions ad
        LEFT JOIN {SCHEMA}.clinicians cl ON cl.clinician_id = ad.consultant_id
        LEFT JOIN {SCHEMA}.wards w ON w.ward_id = ad.ward_id
        ORDER BY ad.admission_id
    """).fetchall()
    write_csv("encounters.csv", admissions,
              ["external_id", "patient", "encounter_type", "status", "started_at", "ended_at",
               "provider", "department", "reason", "notes"])

    diagnoses = conn.execute(f"""
        SELECT ad.admission_id AS encounter, ad.patient_id AS patient,
               ad.diagnosis_code AS code, nullif(ad.diagnosis,'') AS description,
               to_char(ad.admitted_at::date, 'YYYY-MM-DD') AS diagnosed_on,
               nullif(trim(concat_ws(' ', nullif(cl.title,''), cl.first_name, cl.last_name)),'') AS recorded_by
        FROM {SCHEMA}.admissions ad
        LEFT JOIN {SCHEMA}.clinicians cl ON cl.clinician_id = ad.consultant_id
        WHERE ad.diagnosis_code IS NOT NULL
        ORDER BY ad.admission_id
    """).fetchall()
    write_csv("diagnoses.csv", diagnoses,
              ["encounter", "patient", "code", "description", "diagnosed_on", "recorded_by"])

    ed = conn.execute(f"""
        SELECT 'ED-' || o.line_no AS external_id,
               o.fields->>'patient' AS patient,
               'emergency' AS encounter_type,
               CASE WHEN o.fields->>'outcome' = 'left-before-seen' THEN 'no_show' ELSE 'finished' END AS status,
               to_char(o.logged_at - make_interval(mins => coalesce((o.fields->>'total_min')::int, 0)),
                       'YYYY-MM-DD"T"HH24:MI') AS started_at,
               to_char(o.logged_at, 'YYYY-MM-DD"T"HH24:MI') AS ended_at,
               nullif(o.fields->>'clinician','') AS provider,
               'Emergency Department' AS department,
               latest.complaint AS reason,
               concat_ws(' | ', 'ED visit', 'outcome: ' || coalesce(o.fields->>'outcome','-'),
                         'wait_min: ' || coalesce(latest.wait_min,'-'),
                         'MTS: ' || coalesce(latest.mts,'-'),
                         'mode: ' || coalesce(o.fields->>'mode','-')) AS notes
        FROM {SCHEMA}.ed_triage o
        LEFT JOIN LATERAL (
            SELECT e.fields->>'complaint' AS complaint,
                   e.fields->>'mts_category' AS mts,
                   e.fields->>'wait_min' AS wait_min
            FROM {SCHEMA}.ed_triage e
            WHERE e.fields->>'patient' = o.fields->>'patient'
              AND (e.fields ? 'complaint' OR e.fields ? 'mts_category')
              AND e.logged_at <= o.logged_at
            ORDER BY e.logged_at DESC, e.line_no DESC LIMIT 1
        ) latest ON true
        WHERE o.fields ? 'outcome'
        ORDER BY o.line_no
    """).fetchall()
    write_csv("ed_encounters.csv", ed,
              ["external_id", "patient", "encounter_type", "status", "started_at", "ended_at",
               "provider", "department", "reason", "notes"])

    meds = conn.execute(f"""
        SELECT p.prescription_id AS external_id, p.patient_id AS patient,
               m.name, p.dose AS dosage, p.frequency,
               to_char(p.issued_at::date, 'YYYY-MM-DD') AS started_on,
               to_char((p.issued_at + make_interval(days => coalesce(p.days,0)))::date, 'YYYY-MM-DD') AS ended_on,
               CASE WHEN p.dispensed_at IS NULL THEN 'active' ELSE 'completed' END AS status,
               nullif(trim(concat_ws(' ', nullif(cl.title,''), cl.first_name, cl.last_name)),'') AS prescriber
        FROM {SCHEMA}.prescriptions p
        LEFT JOIN {SCHEMA}.medicines m ON m.code = p.medicine_code
        LEFT JOIN {SCHEMA}.clinicians cl ON cl.clinician_id = p.clinician_id
        ORDER BY p.prescription_id
    """).fetchall()
    write_csv("medications.csv", meds,
              ["external_id", "patient", "name", "dosage", "frequency", "started_on", "ended_on",
               "status", "prescriber"])

    # --- synthetic lab results (the health sample has no labs; generated for demo/chat) ---
    rng = random.Random(20261216)
    # (name, code, ref_low, ref_high, unit, applies_to_sex) — None sex = both
    panels = [
        ("Hemoglobin", "HGB", 13.5, 17.5, "g/dL", "M"),
        ("Hemoglobin", "HGB", 11.5, 15.5, "g/dL", "F"),
        ("White cell count", "WBC", 4.0, 11.0, "10^9/L", None),
        ("Platelets", "PLT", 150, 400, "10^9/L", None),
        ("Creatinine", "CRE", 60, 110, "umol/L", "M"),
        ("Creatinine", "CRE", 45, 90, "umol/L", "F"),
        ("Sodium", "NA", 135, 145, "mmol/L", None),
        ("Potassium", "K", 3.5, 5.0, "mmol/L", None),
        ("HbA1c", "HBA1C", 4.0, 5.6, "%", None),
        ("Total cholesterol", "CHOL", 0.0, 5.0, "mmol/L", None),
        ("LDL cholesterol", "LDL", 0.0, 3.0, "mmol/L", None),
        ("HDL cholesterol", "HDL", 1.0, 2.0, "mmol/L", None),
        ("Triglycerides", "TG", 0.0, 1.5, "mmol/L", None),
        ("TSH", "TSH", 0.4, 4.0, "mIU/L", None),
        ("Vitamin D", "VITD", 75, 250, "nmol/L", None),
    ]
    lab_rows = []
    pick = rng.sample(patients, min(140, len(patients)))
    lid = 0
    for p in pick:
        psex = "F" if str(p.get("sex", "")).upper() == "F" else "M"
        tests = [t for t in panels if t[5] in (None, psex)]
        for (name, code, lo, hi, unit, _sx) in rng.sample(tests, k=min(8, len(tests))):
            lid += 1
            abnormal = rng.random() < 0.18
            if abnormal:
                span = max(hi - lo, 0.1)
                if rng.random() < 0.5:
                    value = round(max(0.0, lo - span * rng.uniform(0.05, 0.6)), 1)
                else:
                    value = round(hi + span * rng.uniform(0.05, 0.8), 1) if lo == 0.0 \
                        else round(hi + span * rng.uniform(0.05, 0.6), 1)
            else:
                value = round(rng.uniform(lo, hi), 1) if hi > lo else round(rng.uniform(0.5, 4.0), 1)
            month = rng.randint(1, 12)
            day = rng.randint(1, 28)
            collected = f"2026-{month:02d}-{day:02d}T{rng.randint(8, 15):02d}:{rng.choice(['00', '15', '30', '45'])}"
            lab_rows.append({
                "external_id": f"LAB-{lid:05d}", "patient": p["mrn"], "test_name": name,
                "test_code": code, "value": value, "unit": unit, "ref_low": lo, "ref_high": hi,
                "collected_at": collected,
                "resulted_at": f"2026-{month:02d}-{day:02d}T16:00",
                "status": "final", "note": "Synthetic demo result",
            })
    write_csv("labs_synthetic.csv", lab_rows,
              ["external_id", "patient", "test_name", "test_code", "value", "unit", "ref_low",
               "ref_high", "collected_at", "resulted_at", "status", "note"])

    # --- intentionally dirty file for the quarantine demo ---
    first_mrn = patients[0]["mrn"] if patients else "MRN-000001"
    dirty = [
        {"mrn": "", "first_name": "Missing", "last_name": "MRN", "dob": "1980-05-04", "sex": "M",
         "phone": "+353 87 111 2233", "email": "missing.mrn@example.ie", "address": "1 Test Lane, Dublin"},
        {"mrn": "MRN-D002", "first_name": "Invalid", "last_name": "Date", "dob": "2023-02-30", "sex": "F",
         "phone": "+353 87 222 3344", "email": "invalid.date@example.ie"},
        {"mrn": "MRN-D003", "first_name": "Future", "last_name": "Patient", "dob": "2030-01-01", "sex": "M",
         "phone": "+353 87 333 4455", "email": "future@example.ie"},
        {"mrn": first_mrn, "first_name": "Duplicate", "last_name": "MRN", "dob": "1970-01-01", "sex": "F",
         "phone": "+353 87 444 5566", "email": "dup@example.ie"},
        {"mrn": "MRN-D005", "first_name": "Bad", "last_name": "Email", "dob": "1985-03-15", "sex": "M",
         "phone": "+353 87 555 6677", "email": "bad-email-at example.com"},
        {"mrn": "MRN-D006", "first_name": "", "last_name": "", "dob": "", "sex": "", "phone": "", "email": ""},
        {"mrn": "MRN-D007", "first_name": "Xor", "last_name": "Terrence", "dob": "1992-07-21", "sex": "X",
         "phone": "not-a-phone", "email": "xor.terrence@example.ie"},
        {"mrn": "MRN-D008", "first_name": "Valid", "last_name": "Example", "dob": "1968-11-02", "sex": "F",
         "phone": "+353 87 777 8899", "email": "valid.example@example.ie", "address": "7 Clean St, Cork",
         "blood_group": "O+", "allergies": "None known"},
    ]
    write_csv("dirty_sample.csv", dirty,
              ["mrn", "first_name", "last_name", "dob", "sex", "phone", "email", "address",
               "blood_group", "allergies"])

    conn.close()
    print("Done. Next: python scripts/seed.py")


if __name__ == "__main__":
    main()
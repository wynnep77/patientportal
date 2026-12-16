import json
import random
import uuid
from datetime import date, datetime, timedelta, timezone

from .db import audit, get_conn
from .sanitize import (
    clean_text,
    normalize_sex,
    parse_date,
    parse_datetime,
    parse_float,
    plausible_dob,
    valid_email,
    valid_phone,
)

PATIENT_FIELDS = (
    "external_id", "mrn", "first_name", "last_name", "dob", "sex", "phone", "email",
    "address", "blood_group", "allergies", "primary_provider", "insurance", "notes",
)
ENCOUNTER_FIELDS = (
    "external_id", "patient", "encounter_type", "status", "started_at", "ended_at",
    "provider", "department", "reason", "notes",
)
DIAGNOSIS_FIELDS = ("patient", "encounter", "code", "description", "diagnosed_on", "recorded_by")
MEDICATION_FIELDS = (
    "external_id", "patient", "encounter", "name", "dosage", "frequency",
    "started_on", "ended_on", "status", "prescriber",
)
APPOINTMENT_FIELDS = (
    "external_id", "patient", "provider", "department", "scheduled_at", "duration_min",
    "reason", "status", "checked_in_at", "seen_at", "wait_minutes", "notes",
)
LAB_FIELDS = (
    "external_id", "patient", "encounter", "test_name", "test_code", "value", "value_text",
    "unit", "ref_low", "ref_high", "collected_at", "resulted_at", "status", "note",
)

APPT_STATUS_MAP = {
    "booked": "scheduled", "scheduled": "scheduled", "planned": "scheduled",
    "waiting list": "scheduled", "waitlist": "scheduled", "proposed": "scheduled",
    "checked_in": "checked_in", "checked-in": "checked_in", "arrived": "checked_in",
    "completed": "completed", "seen": "completed", "finished": "completed", "fulfilled": "completed",
    "cancelled": "cancelled", "canceled": "cancelled", "cancelled_hosp": "cancelled",
    "cancelled by patient": "cancelled", "cancelled by hospital": "cancelled",
    "entered-in-error": "cancelled",
    "no_show": "no_show", "no-show": "no_show", "dna": "no_show", "did not attend": "no_show",
}
ENC_STATUS_MAP = {
    "scheduled": "scheduled", "planned": "scheduled", "booked": "scheduled", "reserved": "scheduled",
    "in_progress": "in_progress", "in-progress": "in_progress", "admitted": "in_progress",
    "arrived": "in_progress", "triaged": "in_progress", "onleave": "in_progress", "on-leave": "in_progress",
    "finished": "finished", "completed": "finished", "discharged": "finished", "closed": "finished",
    "cancelled": "cancelled", "canceled": "cancelled",
    "no_show": "no_show", "left-before-seen": "no_show", "lwbs": "no_show",
    "transferred": "finished", "unknown": "finished",
}
ENC_TYPE_MAP = {
    "outpatient": "outpatient", "clinic": "outpatient", "op": "outpatient", "gp": "outpatient",
    "inpatient": "inpatient", "admission": "inpatient", "ward": "inpatient", "elective": "inpatient",
    "maternity": "inpatient", "emergency": "emergency", "ed": "emergency", "a&e": "emergency",
    "emergency department": "emergency",
    "telehealth": "telehealth", "virtual": "telehealth", "wellness": "wellness",
    "preventive": "wellness", "screening": "wellness",
}
MED_STATUS_MAP = {"active": "active", "on-hold": "active", "paused": "active",
                  "completed": "completed", "discontinued": "stopped", "stopped": "stopped",
                  "entered-in-error": "stopped", "draft": "active", "unknown": "active"}

SYN_FIRST = ["Aria", "Blake", "Cora", "Dane", "Elara", "Finn", "Gaia", "Hugo", "Iris", "Jasper",
             "Kaia", "Lior", "Mira", "Nolan", "Oren", "Petra", "Quinn", "Rhea", "Soren", "Talia",
             "Ulric", "Vera", "Wren", "Xander", "Yara", "Zane"]
SYN_LAST = ["Ashford", "Brightwater", "Coldwell", "Dunmore", "Eastwood", "Fairclough", "Glenroy",
            "Holloway", "Ingleside", "Jarrow", "Kingsley", "Larkspur", "Merrow", "Northfield",
            "Oakhart", "Pemberton", "Quillon", "Ravensworth", "Stonebridge", "Thornbury",
            "Underhill", "Vane", "Westbrook", "Xaysavath", "Yardley"]


class ImportRejected(Exception):
    def __init__(self, issues):
        self.issues = issues
        super().__init__("row rejected: " + "; ".join(i["message"] for i in issues))


def _issue(field, code, message, severity="error"):
    return {"field": field, "code": code, "message": message, "severity": severity}


def _has_error(issues):
    return any(i["severity"] == "error" for i in issues)


def _severity(issues):
    if _has_error(issues):
        return "error"
    return "warning" if issues else None


def _quarantine_insert(conn, batch_id, source, entity, row_index, raw, issues, severity,
                       status="pending", resolution=None, resolved_by=None):
    conn.execute(
        "INSERT INTO quarantine (batch_id, source, entity, row_index, raw_json, issues_json, "
        "severity, status, resolution, resolved_by, resolved_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (batch_id, source, entity, row_index, json.dumps(raw, default=str),
         json.dumps(issues, default=str), severity, status, resolution, resolved_by,
         datetime.now(timezone.utc).isoformat(timespec="seconds") if status != "pending" else None),
    )


def _patient_resolver(conn, batch_map):
    def resolve(ref):
        if ref is None:
            return None
        ref = str(ref).strip()
        if not ref:
            return None
        if ref in batch_map["by_ext"]:
            return batch_map["by_ext"][ref]
        if ref in batch_map["by_mrn"]:
            return batch_map["by_mrn"][ref]
        row = conn.execute(
            "SELECT id FROM patients WHERE deleted_at IS NULL AND (external_id = ? OR mrn = ?)",
            (ref, ref),
        ).fetchone()
        if row:
            return row["id"]
        if ref.isdigit():
            row = conn.execute(
                "SELECT id FROM patients WHERE deleted_at IS NULL AND id = ?", (int(ref),)
            ).fetchone()
            if row:
                return row["id"]
        return None
    return resolve


def validate_patient(row, conn, batch_mrns):
    issues = []
    mrn = clean_text(row.get("mrn"), 64)
    first = clean_text(row.get("first_name"), 120)
    last = clean_text(row.get("last_name"), 120)
    ext = clean_text(row.get("external_id"), 64)

    if not mrn and not ext:
        issues.append(_issue("mrn", "missing_mrn", "Row has no MRN or external patient id"))
    if not first and not last:
        issues.append(_issue("first_name", "missing_name", "Row has no patient name"))

    dob_raw = row.get("dob")
    dob = parse_date(dob_raw)
    if dob_raw and not dob:
        issues.append(_issue("dob", "invalid_dob", f"Unparseable date of birth: {dob_raw!r}"))
    elif dob:
        ok, code = plausible_dob(dob)
        if not ok:
            issues.append(_issue("dob", code, f"Implausible date of birth: {dob}"))

    sex_raw = row.get("sex")
    sex = normalize_sex(sex_raw)
    if sex_raw and sex == "unknown" and str(sex_raw).strip().lower() not in ("other", "u", "n/a", "unknown", ""):
        issues.append(_issue("sex", "invalid_sex", f"Unrecognized sex {sex_raw!r}; stored as unknown", "warning"))

    email = clean_text(row.get("email"), 254)
    if email and not valid_email(email):
        issues.append(_issue("email", "invalid_email", f"Malformed email: {email}", "warning"))
    phone = clean_text(row.get("phone"), 40)
    if phone and not valid_phone(phone):
        issues.append(_issue("phone", "invalid_phone", f"Malformed phone: {phone}", "warning"))

    if mrn:
        if mrn in batch_mrns:
            issues.append(_issue("mrn", "duplicate_mrn", f"MRN {mrn} appears twice in this import"))
        else:
            existing = conn.execute(
                "SELECT id FROM patients WHERE mrn = ? AND deleted_at IS NULL", (mrn,)
            ).fetchone()
            if existing:
                issues.append(_issue("mrn", "duplicate_mrn_existing",
                                     f"MRN {mrn} already belongs to patient #{existing['id']}"))
        already_flagged = any(i["code"] in ("duplicate_mrn", "duplicate_mrn_existing", "missing_mrn")
                              for i in issues)
        if not already_flagged and last and first and dob:
            twin = conn.execute(
                "SELECT id FROM patients WHERE deleted_at IS NULL AND COALESCE(mrn,'') != ? "
                "AND lower(last_name)=lower(?) AND lower(first_name)=lower(?) AND dob = ?",
                (mrn or "", last, first, dob),
            ).fetchone()
            if twin:
                issues.append(_issue("mrn", "possible_duplicate",
                                     f"Name+DOB matches existing patient #{twin['id']}", "warning"))

    clean = {
        "external_id": ext, "mrn": mrn, "first_name": first, "last_name": last, "dob": dob,
        "sex": sex, "phone": phone, "email": email,
        "address": clean_text(row.get("address"), 400),
        "blood_group": clean_text(row.get("blood_group"), 12),
        "allergies": clean_text(row.get("allergies"), 1000),
        "primary_provider": clean_text(row.get("primary_provider"), 200),
        "insurance": clean_text(row.get("insurance"), 200),
        "notes": clean_text(row.get("notes"), 4000),
    }
    return clean, issues


def apply_synthetic_identity(clean, rng, used_names):
    for _ in range(50):
        name = f"{rng.choice(SYN_FIRST)} {rng.choice(SYN_LAST)}"
        if name not in used_names:
            break
    used_names.add(name)
    first, last = name.split(" ", 1)
    clean["first_name"], clean["last_name"] = first, last
    if clean.get("dob"):
        try:
            d = date.fromisoformat(clean["dob"])
            shift = rng.randint(-3650, 3650)
            nd = d + timedelta(days=shift)
            if nd.year < 1905 or nd > date.today() - timedelta(days=1):
                nd = date.today() - timedelta(days=rng.randint(365, 365 * 70))
            clean["dob"] = nd.isoformat()
        except ValueError:
            pass
    clean["phone"] = f"+353 8{rng.randint(0, 9)} {rng.randint(100, 999)} {rng.randint(1000, 9999)}"
    handle = (first + last).lower()
    clean["email"] = f"{handle}.{rng.randint(10, 99)}@synthetic.example"
    clean["address"] = f"{rng.randint(1, 200)} Synthetic Way, Demo Town"
    clean["synthetic"] = 1
    return clean


def validate_child(entity, row, conn, resolve_patient, batch_encounters):
    issues = []
    ref = row.get("patient")
    patient_id = resolve_patient(ref)
    if patient_id is None:
        issues.append(_issue("patient", "unresolved_patient",
                             f"Cannot resolve patient reference {ref!r}"))
    clean = {"patient_id": patient_id}

    if entity == "encounters":
        ctype = row.get("encounter_type")
        ctype_norm = ENC_TYPE_MAP.get(str(ctype).strip().lower()) if ctype else None
        if ctype and not ctype_norm:
            issues.append(_issue("encounter_type", "invalid_type",
                                 f"Unknown encounter type {ctype!r}", "warning"))
        started = parse_datetime(row.get("started_at"))
        if row.get("started_at") and not started:
            issues.append(_issue("started_at", "invalid_datetime",
                                 f"Unparseable start {row.get('started_at')!r}"))
        ended = parse_datetime(row.get("ended_at"))
        if row.get("ended_at") and not ended:
            issues.append(_issue("ended_at", "invalid_datetime",
                                 f"Unparseable end {row.get('ended_at')!r}"))
        if started and ended and ended < started:
            issues.append(_issue("ended_at", "invalid_date_range", "End precedes start"))
        status = ENC_STATUS_MAP.get(str(row.get("status", "")).strip().lower(), "finished")
        if row.get("status") and status == "finished" and str(row.get("status")).strip().lower() not in ENC_STATUS_MAP:
            issues.append(_issue("status", "invalid_status",
                                 f"Unknown status {row.get('status')!r}; stored as finished", "warning"))
        clean.update({
            "external_id": clean_text(row.get("external_id"), 64),
            "encounter_type": ctype_norm, "status": status,
            "started_at": started, "ended_at": ended,
            "provider": clean_text(row.get("provider"), 200),
            "department": clean_text(row.get("department"), 200),
            "reason": clean_text(row.get("reason"), 1000),
            "notes": clean_text(row.get("notes"), 4000),
        })
    elif entity == "appointments":
        scheduled = parse_datetime(row.get("scheduled_at"))
        if not scheduled:
            issues.append(_issue("scheduled_at", "missing_datetime",
                                 "Appointment needs a parseable scheduled_at"))
        status = APPT_STATUS_MAP.get(str(row.get("status", "")).strip().lower(), "scheduled")
        if row.get("status") and status not in APPT_STATUS_MAP.values():
            status = "scheduled"
            issues.append(_issue("status", "invalid_status",
                                 f"Unknown status {row.get('status')!r}; stored as scheduled", "warning"))
        duration = parse_float(row.get("duration_min"))
        if duration is not None and not (0 < duration <= 480):
            issues.append(_issue("duration_min", "invalid_duration",
                                 f"Implausible duration {duration}", "warning"))
            duration = 30
        clean.update({
            "external_id": clean_text(row.get("external_id"), 64),
            "provider": clean_text(row.get("provider"), 200),
            "department": clean_text(row.get("department"), 200),
            "scheduled_at": scheduled,
            "duration_min": int(duration) if duration else 30,
            "reason": clean_text(row.get("reason"), 1000),
            "status": status,
            "checked_in_at": parse_datetime(row.get("checked_in_at")),
            "seen_at": parse_datetime(row.get("seen_at")),
            "wait_minutes": int(parse_float(row.get("wait_minutes"))) if parse_float(row.get("wait_minutes")) is not None else None,
            "notes": clean_text(row.get("notes"), 4000),
        })
    elif entity == "diagnoses":
        clean.update({
            "encounter_id": _resolve_encounter(row.get("encounter"), batch_encounters),
            "code": clean_text(row.get("code"), 32),
            "description": clean_text(row.get("description"), 500),
            "diagnosed_on": parse_date(row.get("diagnosed_on")),
            "recorded_by": clean_text(row.get("recorded_by"), 200),
        })
        if not clean["code"] and not clean["description"]:
            issues.append(_issue("code", "missing_diagnosis", "Diagnosis has neither code nor description", "warning"))
    elif entity == "medications":
        status = MED_STATUS_MAP.get(str(row.get("status", "")).strip().lower(), "active")
        started = parse_date(row.get("started_on"))
        ended = parse_date(row.get("ended_on"))
        if started and ended and ended < started:
            issues.append(_issue("ended_on", "invalid_date_range", "End precedes start"))
        name = clean_text(row.get("name"), 300)
        if not name:
            issues.append(_issue("name", "missing_medication", "Medication has no name"))
        clean.update({
            "external_id": clean_text(row.get("external_id"), 64),
            "encounter_id": _resolve_encounter(row.get("encounter"), batch_encounters),
            "name": name,
            "dosage": clean_text(row.get("dosage"), 200),
            "frequency": clean_text(row.get("frequency"), 200),
            "started_on": started, "ended_on": ended, "status": status,
            "prescriber": clean_text(row.get("prescriber"), 200),
        })
    elif entity == "lab_results":
        value = parse_float(row.get("value"))
        ref_low = parse_float(row.get("ref_low"))
        ref_high = parse_float(row.get("ref_high"))
        if ref_low is not None and ref_high is not None and ref_low >= ref_high:
            issues.append(_issue("ref_high", "invalid_reference_range",
                                 "ref_high <= ref_low", "warning"))
            ref_high = None
        abnormal = None
        if value is not None and ref_low is not None and ref_high is not None:
            abnormal = 0 if ref_low <= value <= ref_high else 1
        test_name = clean_text(row.get("test_name"), 300)
        if not test_name and row.get("value") is None and not row.get("value_text"):
            issues.append(_issue("test_name", "missing_test", "Lab result has no test name or value", "warning"))
        clean.update({
            "external_id": clean_text(row.get("external_id"), 64),
            "encounter_id": _resolve_encounter(row.get("encounter"), batch_encounters),
            "test_name": test_name,
            "test_code": clean_text(row.get("test_code"), 64),
            "value": value,
            "value_text": clean_text(row.get("value_text"), 500),
            "unit": clean_text(row.get("unit"), 60),
            "ref_low": ref_low, "ref_high": ref_high,
            "collected_at": parse_datetime(row.get("collected_at")),
            "resulted_at": parse_datetime(row.get("resulted_at")),
            "status": {"preliminary": "preliminary", "final": "final", "amended": "amended",
                       "corrected": "amended"}.get(str(row.get("status", "")).strip().lower(), "final"),
            "abnormal": abnormal,
            "note": clean_text(row.get("note"), 2000),
        })
    return clean, issues


def _resolve_encounter(ref, batch_encounters):
    if ref is None:
        return None
    ref = str(ref).strip()
    if ref in batch_encounters:
        return batch_encounters[ref]
    if ref.isdigit():
        return int(ref)
    return None


ENTITY_ORDER = ("patients", "encounters", "appointments", "diagnoses", "medications", "lab_results")
FIELDSETS = {
    "patients": PATIENT_FIELDS, "encounters": ENCOUNTER_FIELDS, "diagnoses": DIAGNOSIS_FIELDS,
    "medications": MEDICATION_FIELDS, "appointments": APPOINTMENT_FIELDS, "lab_results": LAB_FIELDS,
}


def ingest_rows(rows_by_entity: dict, source: str, fmt: str, mode: str, actor: str) -> dict:
    """Validate and store normalized rows. rows_by_entity: {entity: [row dicts]}."""
    conn = get_conn()
    batch_id = uuid.uuid4().hex[:12]
    summary = {"batch_id": batch_id, "source": source, "format": fmt, "mode": mode,
               "total_rows": 0, "imported": 0, "quarantined": 0, "warnings": 0, "per_entity": {}}
    try:
        rng = random.Random(f"pms-synthetic-{batch_id}")
        used_names = set()
        batch_mrns = set()
        batch_map = {"by_ext": {}, "by_mrn": {}}
        batch_encounters = {}

        for entity in ENTITY_ORDER:
            rows = rows_by_entity.get(entity) or []
            stats = {"total": len(rows), "imported": 0, "quarantined": 0, "warnings": 0}
            summary["total_rows"] += len(rows)

            for idx, raw in enumerate(rows):
                row = {k: raw.get(k) for k in FIELDSETS[entity] if k in raw}
                if entity == "patients":
                    clean, issues = validate_patient(row, conn, batch_mrns)
                    sev = _severity(issues)
                    if sev == "error":
                        _quarantine_insert(conn, batch_id, source, entity, idx, raw, issues, "error")
                        stats["quarantined"] += 1
                        continue
                    if clean.get("mrn"):
                        batch_mrns.add(clean["mrn"])
                    if mode == "synthetic":
                        clean = apply_synthetic_identity(clean, rng, used_names)
                    cur = conn.execute(
                        "INSERT INTO patients (external_id, mrn, first_name, last_name, dob, sex, phone, "
                        "email, address, blood_group, allergies, primary_provider, insurance, notes, synthetic) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (clean["external_id"], clean["mrn"], clean["first_name"], clean["last_name"],
                         clean["dob"], clean["sex"], clean["phone"], clean["email"], clean["address"],
                         clean["blood_group"], clean["allergies"], clean["primary_provider"],
                         clean["insurance"], clean["notes"], clean.get("synthetic", 0)),
                    )
                    pid = cur.lastrowid
                    if clean["external_id"]:
                        batch_map["by_ext"][str(clean["external_id"])] = pid
                    if clean["mrn"]:
                        batch_map["by_mrn"][clean["mrn"]] = pid
                    stats["imported"] += 1
                    if issues:
                        stats["warnings"] += 1
                        _quarantine_insert(conn, batch_id, source, entity, idx, raw, issues,
                                           "warning", status="resolved",
                                           resolution="imported_with_warnings", resolved_by="system")
                    continue

                resolve_patient = _patient_resolver(conn, batch_map)
                clean, issues = validate_child(entity, row, conn, resolve_patient, batch_encounters)
                sev = _severity(issues)
                if sev == "error":
                    _quarantine_insert(conn, batch_id, source, entity, idx, raw, issues, "error")
                    stats["quarantined"] += 1
                    continue
                pid = _insert_child(conn, entity, clean)
                if entity == "encounters" and pid:
                    key_ext = clean.get("external_id")
                    if key_ext:
                        batch_encounters[str(key_ext)] = pid
                    batch_encounters[str(pid)] = pid
                stats["imported"] += 1
                if issues:
                    stats["warnings"] += 1
                    _quarantine_insert(conn, batch_id, source, entity, idx, raw, issues,
                                       "warning", status="resolved",
                                       resolution="imported_with_warnings", resolved_by="system")

            summary["per_entity"][entity] = stats
            summary["imported"] += stats["imported"]
            summary["quarantined"] += stats["quarantined"]
            summary["warnings"] += stats["warnings"]

        _link_readmissions(conn)
        conn.execute(
            "INSERT INTO import_batches (id, source, format, mode, total_rows, ok_rows, quarantined, warnings, imported_by) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (batch_id, source, fmt, mode, summary["total_rows"], summary["imported"],
             summary["quarantined"], summary["warnings"], actor),
        )
        audit(conn, actor, "import", "import_batch", None,
              detail=json.dumps({k: summary[k] for k in ("source", "format", "mode", "total_rows",
                                                          "imported", "quarantined", "warnings")}))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return summary


def _insert_child(conn, entity, clean):
    if entity == "encounters":
        cur = conn.execute(
            "INSERT INTO encounters (patient_id, external_id, encounter_type, status, started_at, ended_at, "
            "provider, department, reason, notes) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (clean["patient_id"], clean["external_id"], clean["encounter_type"], clean["status"],
             clean["started_at"], clean["ended_at"], clean["provider"], clean["department"],
             clean["reason"], clean["notes"]),
        )
        return cur.lastrowid
    if entity == "appointments":
        cur = conn.execute(
            "INSERT INTO appointments (patient_id, external_id, provider, department, scheduled_at, "
            "duration_min, reason, status, checked_in_at, seen_at, wait_minutes, notes, created_by) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (clean["patient_id"], clean["external_id"], clean["provider"], clean["department"],
             clean["scheduled_at"], clean["duration_min"], clean["reason"], clean["status"],
             clean["checked_in_at"], clean["seen_at"], clean["wait_minutes"], clean["notes"], "import"),
        )
        return cur.lastrowid
    if entity == "diagnoses":
        cur = conn.execute(
            "INSERT INTO diagnoses (patient_id, encounter_id, code, description, diagnosed_on, recorded_by) "
            "VALUES (?,?,?,?,?,?)",
            (clean["patient_id"], clean["encounter_id"], clean["code"], clean["description"],
             clean["diagnosed_on"], clean["recorded_by"]),
        )
        return cur.lastrowid
    if entity == "medications":
        cur = conn.execute(
            "INSERT INTO medications (patient_id, encounter_id, external_id, name, dosage, frequency, "
            "started_on, ended_on, status, prescriber) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (clean["patient_id"], clean["encounter_id"], clean["external_id"], clean["name"],
             clean["dosage"], clean["frequency"], clean["started_on"], clean["ended_on"],
             clean["status"], clean["prescriber"]),
        )
        return cur.lastrowid
    if entity == "lab_results":
        cur = conn.execute(
            "INSERT INTO lab_results (patient_id, encounter_id, external_id, test_name, test_code, value, "
            "value_text, unit, ref_low, ref_high, collected_at, resulted_at, status, abnormal, note) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (clean["patient_id"], clean["encounter_id"], clean["external_id"], clean["test_name"],
             clean["test_code"], clean["value"], clean["value_text"], clean["unit"], clean["ref_low"],
             clean["ref_high"], clean["collected_at"], clean["resulted_at"], clean["status"],
             clean["abnormal"], clean["note"]),
        )
        return cur.lastrowid
    return None


def _link_readmissions(conn):
    rows = conn.execute(
        "SELECT id, patient_id, started_at, ended_at, readmission_of, encounter_type FROM encounters "
        "WHERE deleted_at IS NULL AND encounter_type IN ('inpatient','emergency') "
        "AND started_at IS NOT NULL ORDER BY patient_id, started_at"
    ).fetchall()
    by_patient = {}
    for r in rows:
        by_patient.setdefault(r["patient_id"], []).append(r)
    for pid, encs in by_patient.items():
        for prev, cur in zip(encs, encs[1:]):
            if cur["encounter_type"] != "inpatient":
                continue
            if not prev["ended_at"] or not cur["started_at"] or cur["readmission_of"] is not None:
                continue
            try:
                gap = (datetime.fromisoformat(cur["started_at"])
                       - datetime.fromisoformat(prev["ended_at"])).total_seconds() / 86400
            except ValueError:
                continue
            if 0 <= gap <= 30:
                conn.execute("UPDATE encounters SET readmission_of = ? WHERE id = ?", (prev["id"], cur["id"]))


def resolve_quarantine(qid: int, actor: str, action: str, corrections: dict | None = None) -> dict:
    conn = get_conn()
    try:
        q = conn.execute("SELECT * FROM quarantine WHERE id = ?", (qid,)).fetchone()
        if q is None:
            raise ValueError("Quarantine item not found")
        if q["status"] != "pending":
            raise ValueError(f"Item already {q['status']}")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if action == "dismiss":
            conn.execute(
                "UPDATE quarantine SET status='rejected', resolution='dismissed', resolved_by=?, resolved_at=? WHERE id=?",
                (actor, now, qid),
            )
            audit(conn, actor, "quarantine", "quarantine", qid, detail="dismissed")
            conn.commit()
            return {"id": qid, "status": "rejected"}

        raw = json.loads(q["raw_json"])
        if corrections:
            raw.update(corrections)
        entity = q["entity"]
        if entity == "patients":
            clean, issues = validate_patient({k: raw.get(k) for k in PATIENT_FIELDS}, conn, set())
            if _has_error(issues):
                raise ImportRejected(issues)
            if clean.get("synthetic") is None:
                clean["synthetic"] = 0
            cur = conn.execute(
                "INSERT INTO patients (external_id, mrn, first_name, last_name, dob, sex, phone, email, "
                "address, blood_group, allergies, primary_provider, insurance, notes, synthetic) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (clean["external_id"], clean["mrn"], clean["first_name"], clean["last_name"], clean["dob"],
                 clean["sex"], clean["phone"], clean["email"], clean["address"], clean["blood_group"],
                 clean["allergies"], clean["primary_provider"], clean["insurance"], clean["notes"],
                 clean.get("synthetic", 0)),
            )
            pid = cur.lastrowid
            audit(conn, actor, "create", "patient", pid, detail=f"from quarantine #{qid}")
            conn.execute(
                "UPDATE quarantine SET status='resolved', resolution='imported', resolved_by=?, resolved_at=? WHERE id=?",
                (actor, now, qid),
            )
            conn.commit()
            return {"id": qid, "status": "resolved", "patient_id": pid}

        resolve_patient = _patient_resolver(conn, {"by_ext": {}, "by_mrn": {}})
        clean, issues = validate_child(entity, {k: raw.get(k) for k in FIELDSETS[entity]}, conn,
                                       resolve_patient, {})
        if _has_error(issues):
            raise ImportRejected(issues)
        pid = _insert_child(conn, entity, clean)
        conn.execute(
            "UPDATE quarantine SET status='resolved', resolution='imported', resolved_by=?, resolved_at=? WHERE id=?",
            (actor, now, qid),
        )
        audit(conn, actor, "create", entity, pid, detail=f"from quarantine #{qid}")
        conn.commit()
        return {"id": qid, "status": "resolved", entity: pid}
    finally:
        conn.close()
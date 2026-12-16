import json
import uuid

import pytest

from app import ingest
from app.ingest import SYN_FIRST, SYN_LAST
from conftest import db_conn


def _ingest(rows, mode="real", source="test.csv"):
    return ingest.ingest_rows(rows, source, "csv", mode, "tester")


def _mrn(tag):
    return f"MRN-{tag}{uuid.uuid4().hex[:6].upper()}"


def _latest_quarantine(status="pending"):
    with db_conn() as c:
        q = c.execute("SELECT * FROM quarantine WHERE status = ? ORDER BY id DESC LIMIT 1",
                      (status,)).fetchone()
    return dict(q) if q else None


def test_clean_patient_imported():
    mrn = _mrn("C")
    s = _ingest({"patients": [{"mrn": mrn, "first_name": "Clara", "last_name": "Clear",
                               "dob": "1970-03-09", "sex": "F", "email": "clara@example.com"}]})
    assert s["imported"] == 1 and s["quarantined"] == 0 and s["warnings"] == 0
    with db_conn() as c:
        row = c.execute("SELECT * FROM patients WHERE mrn = ?", (mrn,)).fetchone()
    assert row["sex"] == "female"
    assert row["dob"] == "1970-03-09"


def test_error_rows_quarantined_with_codes():
    s = _ingest({"patients": [{"first_name": "", "last_name": "", "dob": "31-31-2020"}]})
    assert s["quarantined"] == 1 and s["imported"] == 0
    q = _latest_quarantine()
    codes = {i["code"] for i in json.loads(q["issues_json"])}
    assert {"missing_mrn", "missing_name", "invalid_dob"} <= codes
    assert q["severity"] == "error"


def test_future_dob_quarantined():
    s = _ingest({"patients": [{"mrn": _mrn("F"), "first_name": "Fut", "last_name": "Ureredo",
                               "dob": "2099-01-01"}]})
    assert s["quarantined"] == 1


def test_duplicate_mrn_existing_and_in_batch():
    mrn = _mrn("D")
    assert _ingest({"patients": [{"mrn": mrn, "first_name": "Dup", "last_name": "One"}]})["imported"] == 1
    s2 = _ingest({"patients": [{"mrn": mrn, "first_name": "Dup", "last_name": "Two"}]})
    assert s2["quarantined"] == 1
    q = _latest_quarantine()
    assert any(i["code"] == "duplicate_mrn_existing" for i in json.loads(q["issues_json"]))

    m = _mrn("B")
    s3 = _ingest({"patients": [{"mrn": m, "first_name": "Batch", "last_name": "One"},
                               {"mrn": m, "first_name": "Batch", "last_name": "Two"}]})
    assert s3["imported"] == 1 and s3["quarantined"] == 1
    q = _latest_quarantine()
    assert any(i["code"] == "duplicate_mrn" for i in json.loads(q["issues_json"]))


def test_warning_row_imported_and_recorded():
    s = _ingest({"patients": [{"mrn": _mrn("W"), "first_name": "Wan", "last_name": "Ingrid",
                               "email": "not-an-email"}]})
    assert s["imported"] == 1 and s["warnings"] == 1 and s["quarantined"] == 0
    q = _latest_quarantine(status="resolved")
    assert q["resolution"] == "imported_with_warnings"
    assert any(i["code"] == "invalid_email" for i in json.loads(q["issues_json"]))


def test_child_unresolved_patient_quarantined():
    s = _ingest({"encounters": [{"patient": "MRN-DOES-NOT-EXIST", "encounter_type": "outpatient",
                                 "started_at": "2026-01-01T09:00"}]})
    assert s["quarantined"] == 1
    q = _latest_quarantine()
    assert any(i["code"] == "unresolved_patient" for i in json.loads(q["issues_json"]))


def test_encounter_type_and_status_normalised():
    mrn = _mrn("E")
    s = _ingest({"patients": [{"mrn": mrn, "first_name": "Enc", "last_name": "Tory"}],
                 "encounters": [{"patient": mrn, "encounter_type": "A&E", "status": "discharged",
                                 "started_at": "2026-01-01T09:00", "ended_at": "2026-01-01T13:00"}]})
    assert s["per_entity"]["encounters"]["imported"] == 1
    with db_conn() as c:
        e = c.execute("SELECT * FROM encounters ORDER BY id DESC LIMIT 1").fetchone()
    assert e["encounter_type"] == "emergency"
    assert e["status"] == "finished"


def test_encounter_end_before_start_quarantined():
    mrn = _mrn("X")
    s = _ingest({"patients": [{"mrn": mrn, "first_name": "End", "last_name": "Before"}],
                 "encounters": [{"patient": mrn, "started_at": "2026-01-02T09:00",
                                 "ended_at": "2026-01-01T09:00"}]})
    assert s["per_entity"]["encounters"]["quarantined"] == 1


def test_appointment_status_dna_mapped():
    mrn = _mrn("A")
    s = _ingest({"patients": [{"mrn": mrn, "first_name": "Ap", "last_name": "Point"}],
                 "appointments": [{"patient": mrn, "scheduled_at": "2026-01-05T09:00", "status": "DNA"}]})
    assert s["per_entity"]["appointments"]["imported"] == 1
    with db_conn() as c:
        a = c.execute("SELECT * FROM appointments ORDER BY id DESC LIMIT 1").fetchone()
    assert a["status"] == "no_show"


def test_appointment_missing_datetime_quarantined():
    mrn = _mrn("M")
    s = _ingest({"patients": [{"mrn": mrn, "first_name": "No", "last_name": "When"}],
                 "appointments": [{"patient": mrn, "scheduled_at": ""}]})
    assert s["per_entity"]["appointments"]["quarantined"] == 1


def test_medication_without_name_quarantined():
    mrn = _mrn("P")
    s = _ingest({"patients": [{"mrn": mrn, "first_name": "Med", "last_name": "Less"}],
                 "medications": [{"patient": mrn, "name": ""}]})
    assert s["per_entity"]["medications"]["quarantined"] == 1
    q = _latest_quarantine()
    assert any(i["code"] == "missing_medication" for i in json.loads(q["issues_json"]))


def test_diagnosis_without_code_or_description_warns():
    mrn = _mrn("G")
    s = _ingest({"patients": [{"mrn": mrn, "first_name": "Dia", "last_name": "Gnosis"}],
                 "diagnoses": [{"patient": mrn, "code": "", "description": ""}]})
    assert s["per_entity"]["diagnoses"]["imported"] == 1
    assert s["per_entity"]["diagnoses"]["warnings"] == 1


def test_lab_abnormal_and_reference_range_warning():
    mrn = _mrn("L")
    s = _ingest({"patients": [{"mrn": mrn, "first_name": "Lab", "last_name": "Rat"}],
                 "lab_results": [
                     {"patient": mrn, "test_name": "Hemoglobin", "value": 9.0,
                      "ref_low": 13.5, "ref_high": 17.5},
                     {"patient": mrn, "test_name": "Glucose", "value": 5.0,
                      "ref_low": 8.0, "ref_high": 3.0},
                 ]})
    assert s["per_entity"]["lab_results"]["warnings"] == 1
    with db_conn() as c:
        rows = {r["test_name"]: dict(r) for r in c.execute(
            "SELECT * FROM lab_results WHERE patient_id = (SELECT id FROM patients WHERE mrn = ?)",
            (mrn,)).fetchall()}
    assert rows["Hemoglobin"]["abnormal"] == 1
    assert rows["Glucose"]["abnormal"] is None
    assert rows["Glucose"]["ref_high"] is None


def test_synthetic_mode_replaces_identity():
    mrn = _mrn("S")
    s = _ingest({"patients": [{"mrn": mrn, "first_name": "Realname", "last_name": "Realson",
                               "dob": "1985-03-15", "email": "real@x.example", "phone": "+353123456789"}]},
                mode="synthetic")
    assert s["imported"] == 1 and s["mode"] == "synthetic"
    with db_conn() as c:
        row = c.execute("SELECT * FROM patients WHERE mrn = ?", (mrn,)).fetchone()
    assert row["synthetic"] == 1
    assert row["first_name"] in SYN_FIRST
    assert row["last_name"] in SYN_LAST
    assert row["email"].endswith("@synthetic.example")
    assert row["phone"].startswith("+353 8")
    assert "Synthetic Way" in row["address"]


def test_readmission_linking():
    tag = uuid.uuid4().hex[:6].upper()
    ma, mb, mc = f"MRN-RA{tag}", f"MRN-RB{tag}", f"MRN-RC{tag}"
    s = _ingest({"patients": [
        {"mrn": ma, "first_name": "Ra", "last_name": "One"},
        {"mrn": mb, "first_name": "Rb", "last_name": "Two"},
        {"mrn": mc, "first_name": "Rc", "last_name": "Three"},
    ], "encounters": [
        {"patient": ma, "encounter_type": "inpatient", "started_at": "2026-01-01T08:00",
         "ended_at": "2026-01-05T10:00"},
        {"patient": ma, "encounter_type": "inpatient", "started_at": "2026-01-20T09:00",
         "ended_at": "2026-01-25T10:00"},
        {"patient": mb, "encounter_type": "inpatient", "started_at": "2026-01-01T08:00",
         "ended_at": "2026-01-02T10:00"},
        {"patient": mb, "encounter_type": "inpatient", "started_at": "2026-03-01T08:00",
         "ended_at": "2026-03-02T10:00"},
        {"patient": mc, "encounter_type": "emergency", "started_at": "2026-01-01T08:00",
         "ended_at": "2026-01-01T12:00"},
        {"patient": mc, "encounter_type": "inpatient", "started_at": "2026-01-05T08:00",
         "ended_at": "2026-01-06T10:00"},
    ]})
    assert s["imported"] == 9
    with db_conn() as c:
        encs = {}
        for r in c.execute("SELECT p.mrn, e.id, e.encounter_type, e.started_at, e.readmission_of "
                           "FROM encounters e JOIN patients p ON p.id = e.patient_id "
                           "WHERE p.mrn IN (?,?,?)", (ma, mb, mc)):
            encs.setdefault(r["mrn"], []).append(dict(r))
    ra = sorted(encs[ma], key=lambda e: e["started_at"])
    assert ra[1]["readmission_of"] == ra[0]["id"]        # 15-day gap -> linked
    rb = sorted(encs[mb], key=lambda e: e["started_at"])
    assert rb[1]["readmission_of"] is None               # 57-day gap -> not linked
    rc = sorted(encs[mc], key=lambda e: e["started_at"])
    assert rc[1]["readmission_of"] == rc[0]["id"]        # ED -> inpatient within 4 days -> linked


def test_import_batch_recorded():
    s = _ingest({"patients": [{"mrn": _mrn("I"), "first_name": "Batch", "last_name": "Record"}]})
    with db_conn() as c:
        row = c.execute("SELECT * FROM import_batches WHERE id = ?", (s["batch_id"],)).fetchone()
    assert row is not None
    assert row["imported_by"] == "tester" and row["mode"] == "real"


def test_resolve_quarantine_dismiss_and_fix():
    s = _ingest({"patients": [{"first_name": "", "last_name": ""}]})
    assert s["quarantined"] == 1
    q = _latest_quarantine()
    assert ingest.resolve_quarantine(q["id"], "tester", "dismiss")["status"] == "rejected"
    with pytest.raises(ValueError):
        ingest.resolve_quarantine(q["id"], "tester", "dismiss")  # already rejected

    mrn = _mrn("FX")
    s2 = _ingest({"patients": [{"mrn": mrn, "first_name": "", "last_name": ""}]})
    assert s2["quarantined"] == 1
    q2 = _latest_quarantine()
    res = ingest.resolve_quarantine(q2["id"], "tester", "import",
                                    {"first_name": "Rescued", "last_name": "Patient"})
    assert res["status"] == "resolved" and res.get("patient_id")
    with db_conn() as c:
        row = c.execute("SELECT * FROM patients WHERE mrn = ?", (mrn,)).fetchone()
    assert row["first_name"] == "Rescued"

    s3 = _ingest({"patients": [{"first_name": "", "last_name": ""}]})
    q3 = _latest_quarantine()
    with pytest.raises(ingest.ImportRejected):
        ingest.resolve_quarantine(q3["id"], "tester", "import", {"dob": "1980-01-01"})
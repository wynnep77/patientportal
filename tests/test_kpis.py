import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.kpis import compute_kpis

ROOT = Path(__file__).resolve().parent.parent


def _mem_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    for path in sorted((ROOT / "app" / "migrations").glob("*.sql")):
        conn.executescript(path.read_text())
    return conn


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M")


def test_compute_kpis_controlled_dataset():
    conn = _mem_conn()
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    conn.execute("INSERT INTO patients (mrn, first_name, last_name, dob, sex, phone, email, address) "
                 "VALUES ('K1','A','One','1980-01-01','male','111','a@b.com','addr1')")
    conn.execute("INSERT INTO patients (mrn, first_name, last_name, dob, sex, address) "
                 "VALUES ('K2','B','Two','1981-01-01','unknown','addr2')")
    conn.execute("INSERT INTO patients (mrn, first_name, last_name) VALUES ('K3','C','Three')")
    conn.commit()
    p1, p2, p3 = (conn.execute("SELECT id FROM patients WHERE mrn = ?", (m,)).fetchone()[0]
                  for m in ("K1", "K2", "K3"))

    for i in range(7):  # completed history
        conn.execute("INSERT INTO appointments (patient_id, scheduled_at, status) VALUES (?,?, 'completed')",
                     (p1, _iso(now - timedelta(days=30 + i))))
    for i in range(2):  # cancelled excluded from the denominator
        conn.execute("INSERT INTO appointments (patient_id, scheduled_at, status) VALUES (?,?, 'cancelled')",
                     (p1, _iso(now - timedelta(days=20 + i))))
    conn.execute("INSERT INTO appointments (patient_id, scheduled_at, status) VALUES (?,?,'no_show')",
                 (p1, _iso(now - timedelta(days=10))))
    conn.execute("INSERT INTO appointments (patient_id, scheduled_at, status) VALUES (?,?,'scheduled')",
                 (p1, _iso(now + timedelta(days=2))))

    conn.execute("INSERT INTO encounters (patient_id, encounter_type, status, started_at, ended_at) "
                 "VALUES (?, 'inpatient','in_progress',?,?)",
                 (p1, _iso(now - timedelta(days=10)), _iso(now - timedelta(days=2))))
    conn.execute("INSERT INTO encounters (patient_id, encounter_type, status, started_at) "
                 "VALUES (?, 'emergency','finished',?)", (p2, _iso(now - timedelta(days=5))))
    conn.execute("INSERT INTO encounters (patient_id, encounter_type, status, started_at, ended_at, readmission_of) "
                 "VALUES (?, 'inpatient','finished',?,?,1)",
                 (p2, _iso(now - timedelta(days=100)), _iso(now - timedelta(days=95))))

    conn.execute("INSERT INTO lab_results (patient_id, test_name, abnormal) VALUES (?, 'Hb', 1)", (p1,))
    conn.execute("INSERT INTO lab_results (patient_id, test_name, abnormal) VALUES (?, 'Hb', 1)", (p2,))
    conn.execute("INSERT INTO lab_results (patient_id, test_name, abnormal) VALUES (?, 'Hb', 0)", (p3,))
    conn.execute("INSERT INTO medications (patient_id, name, status) VALUES (?, 'Med A', 'active')", (p1,))
    conn.execute("INSERT INTO medications (patient_id, name, status) VALUES (?, 'Med B', 'completed')", (p2,))
    conn.commit()

    k = compute_kpis(conn)
    assert k["total_patients"] == 3
    assert k["appointment_total"] == 11 and k["no_show_count"] == 1
    assert k["no_show_rate_pct"] == 11.1               # 1 / (11 - 2 cancelled)
    assert k["active_90d"] == 2                        # p1 + p2 (ED 5d ago); p3 inactive
    assert k["readmissions_total"] == 1
    assert k["readmissions_90d"] == 0                  # started 100d ago
    assert k["readmission_patients"] == 1
    assert k["ed_visits_30d"] == 1 and k["ed_visits_365d"] == 1
    assert k["inpatients_now"] == 1
    assert k["upcoming_7d"] == 1
    assert k["abnormal_labs"] == 2
    assert k["active_medications"] == 1
    # missing cells: p2 -> sex/phone/email (3); p3 -> dob/sex/phone/email/address (5) => 8/15
    assert k["missing_fields"] == {"dob": 1, "sex": 2, "phone": 2, "email": 2, "address": 1}
    assert k["missing_field_rate_pct"] == 53.3


def test_compute_kpis_empty_db():
    k = compute_kpis(_mem_conn())
    assert k["total_patients"] == 0
    assert k["no_show_rate_pct"] == 0.0
    assert k["missing_field_rate_pct"] == 0.0
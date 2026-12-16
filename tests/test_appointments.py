from conftest import future_dt, login, make_patient


def _book(client, pid, **over):
    payload = {"patient_id": pid, "scheduled_at": future_dt(days=3), "provider": "Dr Books",
               "department": "OPD", "reason": "checkup", "duration_min": 60}
    payload.update(over)
    return client.post("/api/appointments", json=payload)


def test_appointment_defaults(admin):
    pid = make_patient(admin)["id"]
    r = _book(admin, pid, provider=None, scheduled_at=future_dt(days=5))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "scheduled"
    assert body["duration_min"] == 60
    assert body["scheduled_at"].startswith(future_dt(days=5)[:10])


def test_appointment_requires_valid_time(admin):
    pid = make_patient(admin)["id"]
    r = admin.post("/api/appointments", json={"patient_id": pid})
    assert r.status_code == 422 and "scheduled_at" in r.json()["detail"]["fields"]
    r = admin.post("/api/appointments", json={"patient_id": pid, "scheduled_at": "sometime soon"})
    assert r.status_code == 422


def test_unknown_patient_rejected(admin):
    r = admin.post("/api/appointments", json={"patient_id": 999999, "scheduled_at": future_dt(days=2)})
    assert r.status_code == 422 and "patient_id" in r.json()["detail"]["fields"]


def test_provider_double_booking_conflict(admin):
    pid = make_patient(admin)["id"]
    when = future_dt(days=3, hour=10)
    r1 = _book(admin, pid, provider="Dr Busy", scheduled_at=when)
    assert r1.status_code == 201
    r2 = _book(admin, pid, provider="Dr Busy", scheduled_at=future_dt(days=3, hour=10, minute=30))
    assert r2.status_code == 409
    assert "Dr Busy" in r2.json()["detail"]["message"]
    # a different provider at the same time is fine
    assert _book(admin, pid, provider="Dr Relaxed", scheduled_at=when).status_code == 201
    # cancelling frees the slot
    aid = r1.json()["id"]
    assert admin.post(f"/api/appointments/{aid}/status", json={"status": "cancelled"}).status_code == 200
    r3 = _book(admin, pid, provider="Dr Busy", scheduled_at=future_dt(days=3, hour=10, minute=30))
    assert r3.status_code == 201


def test_status_transitions(admin):
    pid = make_patient(admin)["id"]
    aid = _book(admin, pid, provider=None).json()["id"]
    assert admin.post(f"/api/appointments/{aid}/status", json={"status": "checked_in"}).status_code == 200
    row = next(a for a in admin.get("/api/appointments", params={"patient_id": pid}).json()["items"]
               if a["id"] == aid)
    assert row["status"] == "checked_in" and row["checked_in_at"]
    assert admin.post(f"/api/appointments/{aid}/status", json={"status": "completed"}).status_code == 200
    row = next(a for a in admin.get("/api/appointments", params={"patient_id": pid}).json()["items"]
               if a["id"] == aid)
    assert row["seen_at"]
    assert admin.post(f"/api/appointments/{aid}/status", json={"status": "bogus"}).status_code == 422
    assert admin.post("/api/appointments/999999/status", json={"status": "cancelled"}).status_code == 404


def test_reception_can_book(reception, client):
    pid = make_patient(client)["id"]
    login(reception, "recep", "rec123")
    assert _book(reception, pid, provider=None).status_code == 201


def test_encounter_date_range_validation(admin):
    pid = make_patient(admin)["id"]
    r = admin.post("/api/encounters", json={"patient_id": pid, "encounter_type": "inpatient",
                                            "started_at": "2026-01-02T08:00", "ended_at": "2026-01-01T08:00"})
    assert r.status_code == 422 and "ended_at" in r.json()["detail"]["fields"]
    r = admin.post("/api/encounters", json={"patient_id": pid, "encounter_type": "inpatient",
                                            "started_at": "2026-01-01T08:00", "ended_at": "2026-01-02T08:00"})
    assert r.status_code == 201


def test_lab_reference_range_and_abnormal_flag(admin):
    pid = make_patient(admin)["id"]
    r = admin.post("/api/lab_results", json={"patient_id": pid, "test_name": "Hemoglobin", "value": 9.0,
                                             "ref_low": 13.5, "ref_high": 17.5, "unit": "g/dL"})
    assert r.status_code == 201 and r.json()["abnormal"] == 1
    r = admin.post("/api/lab_results", json={"patient_id": pid, "test_name": "Glucose", "value": 5.5,
                                             "ref_low": 4.0, "ref_high": 6.0})
    assert r.status_code == 201 and r.json()["abnormal"] == 0
    r = admin.post("/api/lab_results", json={"patient_id": pid, "test_name": "Bad", "value": 1.0,
                                             "ref_low": 10.0, "ref_high": 5.0})
    assert r.status_code == 422 and "ref_high" in r.json()["detail"]["fields"]
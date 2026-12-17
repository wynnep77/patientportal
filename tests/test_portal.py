import pytest
from fastapi.testclient import TestClient

from datetime import date, timedelta

import app.main as main_mod
from app.main import app
from conftest import db_conn, future_dt, login, make_patient

DOB = "1980-05-20"


@pytest.fixture(autouse=True)
def _reset_portal_rate_limit():
    main_mod._verify_attempts.clear()
    yield
    main_mod._verify_attempts.clear()


def _verify(client, mrn, dob=DOB):
    return client.post("/api/portal/verify", json={"mrn": mrn, "dob": dob})


def _portal_patient(client, **overrides):
    """Create a patient (staff session) and open a portal session for them."""
    p = make_patient(client, **overrides)
    r = _verify(client, p["mrn"], p.get("dob") or DOB)
    assert r.status_code == 200, r.text
    return p


def test_portal_page_served(client):
    r = client.get("/portal")
    assert r.status_code == 200
    assert "Patient Portal" in r.text


def test_verify_wrong_credentials(client):
    p = make_patient(client)
    assert _verify(client, p["mrn"], "1999-01-01").status_code == 401
    assert _verify(client, "MRN-NOPE-1", DOB).status_code == 401
    assert _verify(client, "", "").status_code == 401


def test_verify_sets_portal_session_and_me(client):
    p = _portal_patient(client)
    me = client.get("/api/portal/me").json()
    assert me["patient"]["id"] == p["id"]
    assert me["patient"]["mrn"] == p["mrn"]


def test_portal_session_isolated_from_staff(client):
    p = _portal_patient(client)
    # staff cookie still works alongside the portal cookie
    assert client.get("/api/patients").status_code == 200
    # a portal-only session cannot reach staff endpoints
    with TestClient(app) as c2:
        assert _verify(c2, p["mrn"]).status_code == 200
        assert c2.get("/api/patients").status_code == 401
        assert c2.get("/api/requests").status_code == 401
        assert c2.post("/api/portal/requests",
                       json={"request_type": "other", "title": "x"}).status_code == 201


def test_portal_logout(client):
    _portal_patient(client)
    assert client.post("/api/portal/logout").status_code == 200
    assert client.get("/api/portal/me").status_code == 401


def test_create_and_list_own_requests(client):
    p = _portal_patient(client)
    r = client.post("/api/portal/requests", json={
        "request_type": "appointment", "title": "Knee pain review",
        "details": "Hurting since Tuesday", "preferred_date": "2027-01-15",
        "preferred_time": "10:30"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "pending" and body["patient_id"] == p["id"]
    assert body["preferred_time"] == "10:30"
    items = client.get("/api/portal/requests").json()["items"]
    assert any(i["id"] == body["id"] for i in items)


def test_request_validation(client):
    _portal_patient(client)
    assert client.post("/api/portal/requests",
                       json={"request_type": "teleport", "title": "x"}).status_code == 422
    assert client.post("/api/portal/requests",
                       json={"request_type": "other", "title": "   "}).status_code == 422
    assert client.post("/api/portal/requests",
                       json={"request_type": "other", "title": "x",
                             "preferred_time": "25:00"}).status_code == 422
    assert client.post("/api/portal/requests",
                       json={"request_type": "other", "title": "x",
                             "preferred_date": "not-a-date"}).status_code == 422
    assert client.post("/api/portal/requests",
                       json={"request_type": "other", "title": "x",
                             "preferred_date": "2020-01-01"}).status_code == 422


def test_staff_review_flow(client):
    _portal_patient(client)
    rid = client.post("/api/portal/requests",
                      json={"request_type": "refill", "title": "Refill: Ramipril"}).json()["id"]
    lst = client.get("/api/requests", params={"status": "pending"}).json()
    assert any(i["id"] == rid for i in lst["items"])
    assert client.post(f"/api/requests/{rid}/review",
                       json={"action": "accept"}).json()["status"] == "accepted"
    assert client.post(f"/api/requests/{rid}/review",
                       json={"action": "accept"}).status_code == 409
    assert client.post(f"/api/requests/{rid}/review",
                       json={"action": "fulfill"}).json()["status"] == "fulfilled"
    assert client.post(f"/api/requests/{rid}/review",
                       json={"action": "fulfill"}).status_code == 409
    assert client.post("/api/requests/999999/review",
                       json={"action": "accept"}).status_code == 404


def test_staff_reject_with_note(client):
    _portal_patient(client)
    rid = client.post("/api/portal/requests",
                      json={"request_type": "document", "title": "Fit note"}).json()["id"]
    r = client.post(f"/api/requests/{rid}/review",
                    json={"action": "reject", "note": "Contact your GP instead"})
    assert r.json()["status"] == "rejected"
    item = client.get("/api/requests", params={"rtype": "document"}).json()["items"][0]
    assert item["staff_note"] == "Contact your GP instead"


def test_schedule_appointment_request(client):
    p = _portal_patient(client)
    rid = client.post("/api/portal/requests", json={
        "request_type": "appointment", "title": "Check-up",
        "preferred_date": "2027-02-01"}).json()["id"]
    r = client.post(f"/api/requests/{rid}/schedule", json={
        "scheduled_at": future_dt(days=5, hour=11), "provider": "Dr Sched",
        "duration_min": 30})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "scheduled" and body["appointment_id"]
    with db_conn() as c:
        appt = c.execute("SELECT * FROM appointments WHERE id = ?",
                         (body["appointment_id"],)).fetchone()
        req = c.execute("SELECT * FROM service_requests WHERE id = ?", (rid,)).fetchone()
    assert appt["patient_id"] == p["id"] and appt["status"] == "scheduled"
    assert appt["created_by"].startswith("request:")
    assert req["status"] == "scheduled" and req["appointment_id"] == body["appointment_id"]
    # a scheduled request can no longer be scheduled again
    assert client.post(f"/api/requests/{rid}/schedule",
                       json={"scheduled_at": future_dt(days=6)}).status_code == 409


def test_schedule_non_appointment_rejected(client):
    _portal_patient(client)
    rid = client.post("/api/portal/requests",
                      json={"request_type": "refill", "title": "Refill"}).json()["id"]
    r = client.post(f"/api/requests/{rid}/schedule",
                    json={"scheduled_at": future_dt(days=5)})
    assert r.status_code == 422


def test_provider_conflict_on_request_schedule(client):
    p = _portal_patient(client)
    when = future_dt(days=5, hour=11)
    assert client.post("/api/appointments", json={
        "patient_id": p["id"], "provider": "Dr Portal",
        "scheduled_at": when, "duration_min": 60}).status_code == 201
    rid = client.post("/api/portal/requests",
                      json={"request_type": "appointment", "title": "Follow-up"}).json()["id"]
    r = client.post(f"/api/requests/{rid}/schedule", json={
        "scheduled_at": future_dt(days=5, hour=11, minute=15),
        "provider": "Dr Portal", "duration_min": 30})
    assert r.status_code == 409
    assert "Dr Portal" in r.json()["detail"]["message"]


def test_patient_cannot_cancel_foreign_request(client):
    p1 = _portal_patient(client)
    rid = client.post("/api/portal/requests",
                      json={"request_type": "other", "title": "Mine"}).json()["id"]
    p2 = make_patient(client, last_name=f"Other{p1['id']}")  # staff session again
    with TestClient(app) as c2:
        assert _verify(c2, p2["mrn"]).status_code == 200
        assert c2.post(f"/api/portal/requests/{rid}/cancel").status_code == 404
    # owner can cancel their own
    assert client.post(f"/api/portal/requests/{rid}/cancel").json()["status"] == "cancelled"


def test_cancel_rules(client):
    _portal_patient(client)
    rid = client.post("/api/portal/requests",
                      json={"request_type": "other", "title": "Doomed"}).json()["id"]
    client.post(f"/api/requests/{rid}/review", json={"action": "accept"})
    assert client.post(f"/api/portal/requests/{rid}/cancel").json()["status"] == "cancelled"
    assert client.post(f"/api/portal/requests/{rid}/cancel").status_code == 409


def test_verify_rate_limited(client):
    p = make_patient(client)
    for _ in range(main_mod.VERIFY_MAX_ATTEMPTS):
        assert _verify(client, p["mrn"], "1999-01-01").status_code == 401
    assert _verify(client, p["mrn"], "1999-01-01").status_code == 429


def test_all_staff_roles_can_review(reception, client):
    p = _portal_patient(client)
    login(reception, "recep", "rec123")
    rid = client.post("/api/portal/requests",
                      json={"request_type": "transport", "title": "Ride to clinic"}).json()["id"]
    assert reception.get("/api/requests").status_code == 200
    assert reception.post(f"/api/requests/{rid}/review",
                          json={"action": "accept"}).status_code == 200


def test_kpi_counts_pending_requests(client):
    _portal_patient(client)
    client.post("/api/portal/requests",
                json={"request_type": "other", "title": "Counted"})
    k = client.get("/api/kpis").json()
    assert k["pending_requests"] >= 1

# ---------- portal chat assistant ----------

def _chat(client, message):
    return client.post("/api/portal/chat", json={"message": message, "history": []})


def test_portal_chat_requires_auth(client):
    # no portal session -> 401 (staff login alone is not enough)
    assert _chat(client, "hello").status_code == 401


def test_portal_chat_rejects_empty(client):
    _portal_patient(client)
    assert _chat(client, "   ").status_code == 422


def test_portal_chat_lists_services(client):
    _portal_patient(client)
    r = _chat(client, "What services can I request?")
    assert r.status_code == 200
    body = r.json()
    assert body["engine"] == "fallback"
    svc = next(rc for rc in body["receipts"] if rc.get("tool") == "list_services")
    assert svc["ok"] is True
    assert any(s["type"] == "appointment" for s in svc["services"])
    assert "appointment" in body["reply"].lower()


def test_portal_chat_creates_request(client):
    p = _portal_patient(client)
    r = _chat(client, "I need a repeat prescription")
    assert r.status_code == 200
    body = r.json()
    create = next(rc for rc in body["receipts"] if rc.get("tool") == "create_request")
    assert create["ok"] is True and create["request_type"] == "refill"
    # the request is visible in the patient's own list
    items = client.get("/api/portal/requests").json()["items"]
    assert any(it["id"] == create["request_id"] and it["status"] == "pending" for it in items)


def test_portal_chat_cancels_own_request(client):
    _portal_patient(client)
    rid = client.post("/api/portal/requests",
                      json={"request_type": "other", "title": "To be cancelled"}).json()["id"]
    r = _chat(client, f"cancel request #{rid}")
    assert r.status_code == 200
    cancel = next(rc for rc in r.json()["receipts"] if rc.get("tool") == "cancel_request")
    assert cancel["ok"] is True and cancel["status"] == "cancelled"
    items = client.get("/api/portal/requests").json()["items"]
    assert next(it for it in items if it["id"] == rid)["status"] == "cancelled"


def test_portal_chat_cannot_cancel_other_patients_request(client):
    a = _portal_patient(client, mrn="MRN-AAAA-1")
    a_rid = client.post("/api/portal/requests",
                        json={"request_type": "other", "title": "A's request"}).json()["id"]
    # a separate portal session for patient B
    with TestClient(app) as c2:
        b = make_patient(c2, mrn="MRN-BBBB-2")
        assert _verify(c2, b["mrn"]).status_code == 200
        r = c2.post("/api/portal/chat", json={"message": f"cancel request #{a_rid}"})
        assert r.status_code == 200
        cancel = next(rc for rc in r.json()["receipts"] if rc.get("tool") == "cancel_request")
        assert cancel["ok"] is False
    # A's request is untouched
    items = client.get("/api/portal/requests").json()["items"]
    assert next(it for it in items if it["id"] == a_rid)["status"] == "pending"


def test_chat_validator_rejects_past_date():
    from app import portal_chat as pc
    _, _, _, _, _, errors = pc._validate_request(
        {"request_type": "appointment", "title": "Physio", "preferred_date": "2020-01-01"})
    assert "preferred_date" in errors
    future = (date.today() + timedelta(days=7)).isoformat()
    _, _, _, pref, _, errors2 = pc._validate_request(
        {"request_type": "appointment", "title": "Physio", "preferred_date": future})
    assert not errors2 and pref == future
    with db_conn() as c:
        r = pc.act_create_request(c, {"id": 1, "mrn": "X", "first_name": "a", "last_name": "b"},
                                  {"request_type": "appointment", "title": "Past",
                                   "preferred_date": "2020-01-01"})
    assert r["ok"] is False and "preferred_date" in r["fields"]


def _book_appt(client, pid, days=5):
    r = client.post("/api/appointments", json={"patient_id": pid, "scheduled_at": future_dt(days=days)})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_portal_cancel_appointment(client):
    p = make_patient(client)
    aid = _book_appt(client, p["id"])
    assert _verify(client, p["mrn"]).status_code == 200
    c = client.post(f"/api/portal/appointments/{aid}/cancel")
    assert c.status_code == 200 and c.json() == {"ok": True, "id": aid, "status": "cancelled"}
    me = client.get("/api/portal/me").json()
    assert all(a["id"] != aid for a in me["upcoming_appointments"])
    assert client.post(f"/api/portal/appointments/{aid}/cancel").status_code == 409


def test_portal_cancel_appointment_requires_auth(client):
    assert client.post("/api/portal/appointments/1/cancel").status_code == 401


def test_portal_cancel_appointment_other_patient_gets_404(client):
    a = _portal_patient(client, mrn="MRN-AAAA-7")
    aid = _book_appt(client, a["id"])
    with TestClient(app) as c2:
        b = make_patient(c2, mrn="MRN-BBBB-8")
        assert _verify(c2, b["mrn"]).status_code == 200
        assert c2.post(f"/api/portal/appointments/{aid}/cancel").status_code == 404


def test_portal_chat_cancels_appointment(client):
    p = make_patient(client)
    aid = _book_appt(client, p["id"])
    assert _verify(client, p["mrn"]).status_code == 200
    body = _chat(client, f"cancel appointment #{aid}").json()
    rc = next(x for x in body["receipts"] if x.get("tool") == "cancel_appointment")
    assert rc["ok"] is True
    me = client.get("/api/portal/me").json()
    assert all(a["id"] != aid for a in me["upcoming_appointments"])


def test_chat_cancel_appointment_wrong_patient(client):
    from app import portal_chat as pc
    p = make_patient(client)
    aid = _book_appt(client, p["id"])
    with db_conn() as c:
        res = pc.act_cancel_appointment(c, {"id": 999999, "mrn": "X", "first_name": "y", "last_name": "z"},
                                        {"appointment_id": aid})
    assert res["ok"] is False and "don't have" in res["error"]

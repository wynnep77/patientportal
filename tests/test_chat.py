import uuid

from app import chat
from conftest import db_conn, future_dt, make_patient

USER = {"id": 1, "username": "admin", "full_name": "Pat Admin", "role": "admin"}


def test_llm_disabled_for_tests():
    assert chat.LLM_API_KEY == ""


def test_extract_json():
    assert chat.extract_json('{"reply": "hi", "actions": []}') == {"reply": "hi", "actions": []}
    assert chat.extract_json('```json\n{"reply": "yo"}\n```') == {"reply": "yo"}
    embedded = 'Sure thing! {"reply": "ok", "actions": [{"tool": "find_patient", "query": "x"}]} bye'
    obj = chat.extract_json(embedded)
    assert obj["reply"] == "ok"
    assert obj["actions"][0]["tool"] == "find_patient"
    assert chat.extract_json("no json at all") is None
    assert chat.extract_json("[1, 2, 3]") is None
    assert chat.extract_json("") is None


def test_fallback_greeting():
    res = chat.chat_turn(USER, "hello there")
    assert res["engine"] == "fallback"
    assert "Care Assist" in res["reply"]


def test_fallback_cancel_appointment(admin):
    pid = make_patient(admin)["id"]
    r = admin.post("/api/appointments", json={"patient_id": pid, "scheduled_at": future_dt(days=2)})
    aid = r.json()["id"]
    res = chat.chat_turn(USER, f"please cancel appointment {aid}")
    assert res["receipts"][0]["ok"] is True
    with db_conn() as c:
        row = c.execute("SELECT status FROM appointments WHERE id = ?", (aid,)).fetchone()
    assert row["status"] == "cancelled"


def test_fallback_cancel_missing():
    res = chat.chat_turn(USER, "cancel appointment 999999")
    assert "couldn't cancel" in res["reply"]


def test_fallback_lab_explanation(admin):
    last = f"Labby{uuid.uuid4().hex[:6]}"
    pid = make_patient(admin, first_name="Lola", last_name=last)["id"]
    admin.post("/api/lab_results", json={"patient_id": pid, "test_name": "Hemoglobin", "value": 8.9,
                                         "ref_low": 13.5, "ref_high": 17.5, "unit": "g/dL"})
    admin.post("/api/lab_results", json={"patient_id": pid, "test_name": "Glucose", "value": 5.4,
                                         "ref_low": 4.0, "ref_high": 6.0, "unit": "mmol/L"})
    res = chat.chat_turn(USER, f"labs for {last}")
    assert res["engine"] == "fallback"
    reply = res["reply"]
    assert "ABNORMAL" in reply
    assert "anaemia" in reply                      # glossary line for hemoglobin
    assert "not a diagnosis" in reply
    assert "Hemoglobin" in reply and "Glucose" in reply


def test_execute_actions_unknown_tool_and_cap():
    with db_conn() as c:
        receipts = chat.execute_actions(c, USER, [{"tool": "teleport"}], False)
    assert receipts[0]["ok"] is False
    assert "Unknown" in receipts[0]["error"]

    with db_conn() as c:
        receipts = chat.execute_actions(c, USER, [{"tool": "find_patient", "query": "zzz-none-xyz"}] * 7, False)
    assert len(receipts) == 6  # capped at six actions per turn


def test_book_appointment_action(admin):
    last = f"Bookable{uuid.uuid4().hex[:6]}"
    make_patient(admin, last_name=last)
    with db_conn() as c:
        res = chat.act_book_appointment(c, USER, {"patient": last, "datetime": future_dt(days=4),
                                                  "reason": "chat test", "duration_min": 30}, False)
    assert res["ok"] is True and res["appointment_id"]
    with db_conn() as c:
        row = c.execute("SELECT * FROM appointments WHERE id = ?", (res["appointment_id"],)).fetchone()
    assert row["created_by"] == "chat:admin"
    assert row["status"] == "scheduled"


def test_book_appointment_past_rejected(admin):
    last = f"Pastbook{uuid.uuid4().hex[:6]}"
    make_patient(admin, last_name=last)
    with db_conn() as c:
        res = chat.act_book_appointment(c, USER, {"patient": last, "datetime": "2020-01-01T10:00"}, False)
    assert res["ok"] is False
    assert "past" in res["error"]


def test_ambiguous_patient_blocks_booking(admin):
    shared = f"Samey{uuid.uuid4().hex[:6]}"
    make_patient(admin, first_name="Twin", last_name=shared, mrn=f"MRN-TW1{uuid.uuid4().hex[:4].upper()}")
    make_patient(admin, first_name="Twin", last_name=shared, mrn=f"MRN-TW2{uuid.uuid4().hex[:4].upper()}")
    with db_conn() as c:
        found = chat.act_find_patient(c, USER, {"query": shared}, False)
        assert len(found["matches"]) >= 2
        res = chat.act_book_appointment(c, USER, {"patient": shared, "datetime": future_dt(days=4)}, False)
    assert res["ok"] is False
    assert "Multiple patients match" in res["error"]
    assert len(res["candidates"]) >= 2


def test_chat_endpoint_validation(reception):
    assert reception.post("/api/chat", json={"message": "   "}).status_code == 422
    r = reception.post("/api/chat", json={"message": "hi",
                                          "history": [{"role": "user", "content": "earlier"}]})
    assert r.status_code == 200
    body = r.json()
    assert body["engine"] == "fallback"
    assert body["reply"]
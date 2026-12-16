import json
import uuid

from conftest import login, make_patient


def test_user_lifecycle(admin):
    r = admin.post("/api/users", json={"username": "tmpadmin", "full_name": "Tmp Admin",
                                       "role": "admin", "password": "strongpass1"})
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    assert login(admin, "tmpadmin", "strongpass1")["role"] == "admin"

    assert admin.post("/api/users", json={"username": "weakpass", "full_name": "W", "role": "admin",
                                          "password": "short"}).status_code == 422
    assert admin.post("/api/users", json={"username": "Bad Name!", "full_name": "B", "role": "admin",
                                          "password": "strongpass1"}).status_code == 422
    assert admin.post("/api/users", json={"username": "tmpadmin", "full_name": "Dup", "role": "admin",
                                          "password": "strongpass1"}).status_code == 409
    assert admin.post("/api/users", json={"username": "rogue", "full_name": "R", "role": "superuser",
                                          "password": "strongpass1"}).status_code == 422

    login(admin, "admin", "admin123")  # back to admin: tmpadmin cannot deactivate himself
    assert admin.put(f"/api/users/{uid}", json={"active": False}).status_code == 200
    assert admin.post("/api/login", json={"username": "tmpadmin",
                                          "password": "strongpass1"}).status_code == 401

    me = login(admin, "admin", "admin123")
    assert admin.put(f"/api/users/{me['id']}", json={"active": False}).status_code == 422


def test_user_management_requires_admin(reception):
    assert reception.get("/api/users").status_code == 403
    assert reception.post("/api/users", json={"username": "sneaky", "full_name": "S", "role": "admin",
                                              "password": "strongpass1"}).status_code == 403


def test_exports_csv_and_json(admin):
    r = admin.get("/api/export/patients.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    assert "mrn" in r.text.splitlines()[0]

    data = json.loads(admin.get("/api/export/patients.json").text)
    assert isinstance(data, list) and len(data) >= 1

    assert admin.get("/api/export/appointments.csv").status_code == 200
    assert admin.get("/api/export/lab_results.json").status_code == 200
    assert admin.get("/api/export/bogus.csv").status_code == 404
    assert admin.get("/api/export/patients.xml").status_code == 404


def test_export_respects_deidentified_mode(admin):
    last = f"Expmask{uuid.uuid4().hex[:6]}"
    make_patient(admin, first_name="Zephyr", last_name=last)
    assert "Zephyr" in admin.get("/api/export/patients.csv").text

    admin.put("/api/settings", json={"deidentified_mode": True})
    try:
        r = admin.get("/api/export/patients.csv")
        assert "Zephyr" not in r.text
        assert "****" in r.text
    finally:
        admin.put("/api/settings", json={"deidentified_mode": False})
    assert "Zephyr" in admin.get("/api/export/patients.csv").text
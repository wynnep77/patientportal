import uuid

from conftest import login, make_patient


def test_health_endpoints_are_open(client):
    assert client.get("/api/healthz").json() == {"status": "ok"}
    assert client.get("/api/readyz").status_code == 200


def test_unauthenticated_gets_401(client):
    assert client.get("/api/patients").status_code == 401
    assert client.get("/api/kpis").status_code == 401
    assert client.get("/api/me").status_code == 401


def test_login_wrong_password(client):
    assert client.post("/api/login", json={"username": "admin", "password": "wrong"}).status_code == 401
    assert client.post("/api/login", json={"username": "nobody", "password": "x"}).status_code == 401


def test_clinician_cannot_write_patients(clinician):
    r = clinician.post("/api/patients", json={"first_name": "No", "last_name": "Permission"})
    assert r.status_code == 403


def test_reception_role_boundaries(reception, client):
    pid = make_patient(client)["id"]  # switches session to admin
    login(reception, "recep", "rec123")
    assert reception.get("/api/patients").status_code == 200
    assert reception.post("/api/patients", json={"first_name": "Recep", "last_name": "Can"}).status_code == 201
    assert reception.post("/api/diagnoses", json={"patient_id": pid, "code": "X1"}).status_code == 403
    assert reception.get("/api/audit").status_code == 403
    assert reception.get("/api/settings").status_code == 403
    assert reception.put("/api/settings", json={"deidentified_mode": True}).status_code == 403


def test_clinician_clinical_access(clinician, client):
    pid = make_patient(client)["id"]
    login(clinician, "drchen", "clin123")
    assert clinician.get("/api/diagnoses", params={"patient_id": pid}).status_code == 200
    r = clinician.post("/api/diagnoses", json={"patient_id": pid, "code": "E11.9",
                                               "description": "Type 2 diabetes", "diagnosed_on": "2026-01-15"})
    assert r.status_code == 201, r.text
    assert clinician.get("/api/audit").status_code == 403
    # clinician may read but not delete patients
    assert clinician.delete(f"/api/patients/{pid}").status_code == 403


def test_create_patient_validation(admin):
    r = admin.post("/api/patients", json={"first_name": None, "last_name": None})
    assert r.status_code == 422 and "first_name" in r.json()["detail"]["fields"]
    r = admin.post("/api/patients", json={"first_name": "A", "last_name": "B", "dob": "not-a-date"})
    assert r.status_code == 422 and "dob" in r.json()["detail"]["fields"]
    r = admin.post("/api/patients", json={"first_name": "A", "last_name": "B", "email": "bad"})
    assert r.status_code == 422 and "email" in r.json()["detail"]["fields"]
    r = admin.post("/api/patients", json={"first_name": "A", "last_name": "B", "sex": "banana"})
    assert r.status_code == 422 and "sex" in r.json()["detail"]["fields"]


def test_duplicate_mrn_rejected(admin):
    make_patient(admin, mrn="MRN-DUP-1")
    r = admin.post("/api/patients", json={"first_name": "X", "last_name": "Y", "mrn": "MRN-DUP-1"})
    assert r.status_code == 422
    assert "mrn" in r.json()["detail"]["fields"]


def test_auto_mrn_generated(admin):
    p = make_patient(admin, mrn=None)
    assert p["mrn"].startswith("MRN-")


def test_update_records_audit_trail(admin):
    p = make_patient(admin)
    new_phone = "+353 85 999 8888"
    r = admin.put(f"/api/patients/{p['id']}", json={"first_name": p["first_name"],
                                                    "last_name": p["last_name"], "phone": new_phone})
    assert r.status_code == 200 and r.json()["phone"] == new_phone
    rows = admin.get("/api/audit", params={"entity": "patient", "entity_id": p["id"]}).json()["items"]
    assert any(row["field"] == "phone" and row["new_value"] == new_phone for row in rows)


def test_soft_delete_and_restore(admin):
    p = make_patient(admin)
    assert admin.delete(f"/api/patients/{p['id']}").status_code == 200
    assert admin.get(f"/api/patients/{p['id']}").status_code == 404
    assert admin.post(f"/api/patients/{p['id']}/restore").status_code == 200
    assert admin.get(f"/api/patients/{p['id']}").status_code == 200


def test_search_and_pagination(admin):
    surname = f"Searchable{uuid.uuid4().hex[:6]}"
    make_patient(admin, last_name=surname + "a")
    make_patient(admin, last_name=surname + "b")
    body = admin.get("/api/patients", params={"q": surname}).json()
    assert body["total"] >= 2
    names = {item["last_name"] for item in body["items"]}
    assert surname + "a" in names and surname + "b" in names
    page2 = admin.get("/api/patients", params={"q": surname, "size": 1, "page": 2}).json()
    assert len(page2["items"]) == 1


def test_documents_upload_download_delete(admin):
    p = make_patient(admin)
    r = admin.post(f"/api/patients/{p['id']}/documents",
                   files={"file": ("note.txt", b"hello records", "text/plain")})
    assert r.status_code == 201, r.text
    did = r.json()["id"]
    listing = admin.get(f"/api/patients/{p['id']}/documents").json()["items"]
    assert any(d["filename"] == "note.txt" for d in listing)
    d = admin.get(f"/api/documents/{did}/download")
    assert d.status_code == 200 and d.content == b"hello records"
    r = admin.post(f"/api/patients/{p['id']}/documents",
                   files={"file": ("bad.exe", b"MZ", "application/octet-stream")})
    assert r.status_code == 415
    assert admin.delete(f"/api/documents/{did}").status_code == 200
    assert admin.get(f"/api/documents/{did}/download").status_code == 404
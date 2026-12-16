import uuid

from conftest import db_conn

CSV = ("mrn,first_name,last_name,dob,sex,email\n"
       "MRN-API1,Clean,Row,1975-06-15,F,clean.row@example.com\n"
       "MRN-API2,,,1980-01-01,M,\n"
       "MRN-API3,Warn,Email,1982-02-02,F,not-an-email\n")


def _upload(client, content: bytes, filename="dirty.csv", mode="real"):
    return client.post("/api/imports",
                       files={"file": (filename, content, "text/csv")},
                       data={"mode": mode})


def _pending_item(client, mrn):
    items = client.get("/api/quarantine", params={"status": "pending"}).json()["items"]
    return next(i for i in items if i["raw"].get("mrn") == mrn)


def test_import_end_to_end(admin):
    r = _upload(admin, CSV.encode())
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["total_rows"] == 3
    assert s["imported"] == 2 and s["quarantined"] == 1 and s["warnings"] == 1
    assert s["per_entity"]["patients"]["quarantined"] == 1

    item = _pending_item(admin, "MRN-API2")
    assert any(i["code"] == "missing_name" for i in item["issues"])

    r = admin.post(f"/api/quarantine/{item['id']}/resolve", json={"action": "dismiss"})
    assert r.json()["status"] == "rejected"

    batches = admin.get("/api/imports").json()["items"]
    assert any(b["id"] == s["batch_id"] for b in batches)


def test_import_resolve_with_corrections(admin):
    mrn = f"MRN-FX{uuid.uuid4().hex[:6].upper()}"
    r = _upload(admin, f"mrn,first_name,last_name,dob\n{mrn},,,1980-01-01\n".encode(),
                filename="fix.csv")
    assert r.json()["quarantined"] == 1
    item = _pending_item(admin, mrn)
    r = admin.post(f"/api/quarantine/{item['id']}/resolve",
                   json={"action": "import", "corrections": {"first_name": "Fixed", "last_name": "Up"}})
    assert r.status_code == 200 and r.json()["status"] == "resolved"
    with db_conn() as c:
        row = c.execute("SELECT * FROM patients WHERE mrn = ?", (mrn,)).fetchone()
    assert row["first_name"] == "Fixed"


def test_import_resolve_still_invalid(admin):
    r = _upload(admin, b"mrn,first_name,last_name\nMRN-BAD1,,\n", filename="bad.csv")
    assert r.json()["quarantined"] == 1
    item = _pending_item(admin, "MRN-BAD1")
    r = admin.post(f"/api/quarantine/{item['id']}/resolve",
                   json={"action": "import", "corrections": {"dob": "1980-01-01"}})
    assert r.status_code == 422
    assert r.json()["detail"]["message"] == "Still invalid"


def test_import_resolve_bad_action(admin):
    _upload(admin, b"mrn,first_name,last_name\nMRN-BAD2,,\n", filename="bad2.csv")
    item = _pending_item(admin, "MRN-BAD2")
    assert admin.post(f"/api/quarantine/{item['id']}/resolve",
                      json={"action": "explode"}).status_code == 422


def test_import_requires_admin(reception):
    assert _upload(reception, CSV.encode()).status_code == 403


def test_import_bad_mode(admin):
    assert _upload(admin, CSV.encode(), mode="bogus").status_code == 422


def test_import_unparseable_or_empty(admin):
    assert _upload(admin, b"foo,bar,baz\n1,2,3\n", filename="junk.csv").status_code == 400
    assert _upload(admin, b"", filename="empty.csv").status_code == 400


def test_import_synthetic_mode(admin):
    mrn = f"MRN-SY{uuid.uuid4().hex[:6].upper()}"
    r = _upload(admin, f"mrn,first_name,last_name,dob,email\n{mrn},Real,Name,1985-03-15,real@x.com\n".encode(),
                filename="syn.csv", mode="synthetic")
    assert r.status_code == 200 and r.json()["mode"] == "synthetic"
    with db_conn() as c:
        row = c.execute("SELECT * FROM patients WHERE mrn = ?", (mrn,)).fetchone()
    assert row["synthetic"] == 1
    assert row["email"].endswith("@synthetic.example")
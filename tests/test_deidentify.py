import uuid

from app.deidentify import is_deidentified, mask_mrn, patient_out, pseudonym_for
from conftest import db_conn, make_patient


def test_pseudonym_is_deterministic():
    a = pseudonym_for(42)
    assert a == pseudonym_for(42)
    first, last = a.split(" ", 1)
    assert first and last


def test_mask_mrn():
    assert mask_mrn("MRN-12345678") == "****5678"
    assert mask_mrn("12") == "****"
    assert mask_mrn(None) is None
    assert mask_mrn("") == ""


def test_patient_out_masking():
    row = {"id": 7, "mrn": "MRN-ABC12345", "first_name": "Real", "last_name": "Person",
           "dob": "1980-05-20", "phone": "+353 87 123 4567", "email": "real@person.com",
           "address": "1 Main Street", "sex": "female"}
    plain = patient_out(row, False)
    assert plain["first_name"] == "Real"
    assert "masked" not in plain

    masked = patient_out(row, True)
    pseudo = pseudonym_for(7)
    assert masked["first_name"] == pseudo.split(" ")[0]
    assert masked["last_name"] == pseudo.split(" ", 1)[1]
    assert masked["mrn"] == "****2345"
    assert masked["dob"] == "1980" and masked["dob_approx"] is True
    assert masked["phone"] == "*** *** 67"
    assert masked["email"] == "***@***.example"
    assert masked["address"] == "[redacted]"
    assert masked["masked"] is True
    assert isinstance(masked["age"], int)


def test_is_deidentified_flag_default_off():
    with db_conn() as c:
        assert is_deidentified(c) is False


def test_api_masking_toggle(admin):
    last = f"Maskme{uuid.uuid4().hex[:6]}"
    p = make_patient(admin, first_name="Mask", last_name=last,
                     mrn=f"MRN-MK{uuid.uuid4().hex[:6].upper()}")
    item = admin.get("/api/patients", params={"q": last}).json()["items"][0]
    assert item["first_name"] == "Mask"
    assert not item.get("masked")

    r = admin.put("/api/settings", json={"deidentified_mode": True})
    assert r.json()["deidentified_mode"] is True
    try:
        body = admin.get(f"/api/patients/{p['id']}").json()
        assert body["masked"] is True
        assert body["mrn"].startswith("****")
        assert body["dob"] == p["dob"][:4]
        assert body["first_name"] != "Mask"
        # search still works against real data; output stays masked
        found = admin.get("/api/patients", params={"q": last}).json()
        assert found["total"] >= 1
        assert all(item["masked"] for item in found["items"])
    finally:
        admin.put("/api/settings", json={"deidentified_mode": False})

    body = admin.get(f"/api/patients/{p['id']}").json()
    assert "masked" not in body
    assert body["first_name"] == "Mask"
import uuid
from datetime import date, timedelta

from fastapi.testclient import TestClient

from app.main import app
from conftest import db_conn, make_patient

DOB = "1980-05-20"


def _add_invoice(pid, kind, amount, issued_ago, due_in):
    """Insert a sample invoice directly. kind: paid | open | partial.
    An 'open' invoice whose due date has passed reads as overdue (derived)."""
    issued = date.today() - timedelta(days=issued_ago)
    due = issued + timedelta(days=due_in)
    number = f"INV-T{uuid.uuid4().hex[:10].upper()}"
    paid, status, paid_at = 0.0, "unpaid", None
    if kind == "paid":
        status, paid = "paid", amount
        paid_at = (issued + timedelta(days=1)).isoformat()
    elif kind == "partial":
        status, paid = "partial", round(amount * 0.4, 2)
    with db_conn() as c:
        c.execute(
            "INSERT INTO invoices (invoice_number, patient_id, description, issued_at, "
            "due_at, amount_eur, amount_paid_eur, status, paid_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (number, pid, "Consultation", issued.isoformat(), due.isoformat(),
             amount, paid, status, paid_at))
        c.commit()
    return number


def _first_invoice_id(client, pid):
    d = client.get(f"/api/invoices?patient_id={pid}").json()
    assert d["total"] >= 1
    return d["items"][0]["id"]


def test_staff_list_invoices(admin):
    p = make_patient(admin)
    n1 = _add_invoice(p["id"], "paid", 100.0, 40, 21)     # settled
    n2 = _add_invoice(p["id"], "open", 50.0, 5, 21)       # unpaid, due in the future
    n3 = _add_invoice(p["id"], "open", 75.0, 60, 21)      # unpaid, past due -> overdue
    d = admin.get(f"/api/invoices?patient_id={p['id']}").json()
    assert d["total"] == 3
    by = {i["invoice_number"]: i for i in d["items"]}
    assert by[n1]["status"] == "paid" and by[n1]["outstanding_eur"] == 0.0
    assert by[n2]["status"] == "unpaid" and by[n2]["is_overdue"] is False
    assert by[n2]["outstanding_eur"] == 50.0
    assert by[n3]["is_overdue"] is True and by[n3]["outstanding_eur"] == 75.0
    assert d["items"][0]["patient_name"] and d["items"][0]["patient_mrn"] == p["mrn"]
    assert "outstanding_eur" in d["summary"] and "overdue_count" in d["summary"]


def test_staff_invoice_filters(admin):
    p = make_patient(admin)
    n_paid = _add_invoice(p["id"], "paid", 100.0, 40, 21)
    _add_invoice(p["id"], "open", 50.0, 5, 21)
    n_over = _add_invoice(p["id"], "open", 75.0, 60, 21)
    base = f"/api/invoices?patient_id={p['id']}"
    paid = admin.get(base + "&status=paid").json()
    assert [i["invoice_number"] for i in paid["items"]] == [n_paid]
    over = admin.get(base + "&status=overdue").json()
    assert [i["invoice_number"] for i in over["items"]] == [n_over]
    unpaid = admin.get(base + "&status=unpaid").json()
    assert unpaid["total"] == 2  # both stored unpaid; one is overdue by date
    q = admin.get(f"/api/invoices?q={p['mrn']}").json()
    assert q["total"] == 3


def test_invoice_pay_full(admin):
    p = make_patient(admin)
    _add_invoice(p["id"], "open", 200.0, 5, 21)
    iid = _first_invoice_id(admin, p["id"])
    r = admin.post(f"/api/invoices/{iid}/pay")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "paid" and body["amount_paid_eur"] == 200.0
    assert body["outstanding_eur"] == 0.0
    assert admin.post(f"/api/invoices/{iid}/pay").status_code == 409


def test_invoice_pay_partial(admin):
    p = make_patient(admin)
    _add_invoice(p["id"], "open", 200.0, 5, 21)
    iid = _first_invoice_id(admin, p["id"])
    r = admin.post(f"/api/invoices/{iid}/pay?amount=50")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "partial" and body["amount_paid_eur"] == 50.0
    assert body["outstanding_eur"] == 150.0
    assert admin.post(f"/api/invoices/{iid}/pay?amount=0").status_code == 422
    r2 = admin.post(f"/api/invoices/{iid}/pay?amount=150")
    assert r2.json()["status"] == "paid" and r2.json()["outstanding_eur"] == 0.0
    assert admin.post(f"/api/invoices/{iid}/pay").status_code == 409


def test_invoice_pay_requires_billing_role(clinician):
    with TestClient(app) as c_admin:
        p = make_patient(c_admin)
    _add_invoice(p["id"], "open", 100.0, 5, 21)
    iid = clinician.get(f"/api/invoices?patient_id={p['id']}").json()["items"][0]["id"]
    assert clinician.get("/api/invoices").status_code == 200      # viewing allowed for all roles
    assert clinician.post(f"/api/invoices/{iid}/pay").status_code == 403


def test_portal_invoices_scoped(client):
    a = make_patient(client)
    _add_invoice(a["id"], "open", 30.0, 5, 21)     # unpaid
    _add_invoice(a["id"], "paid", 40.0, 40, 21)    # paid
    assert client.post("/api/portal/verify", json={"mrn": a["mrn"], "dob": DOB}).status_code == 200
    with TestClient(app) as c2:
        b = make_patient(c2)
        _add_invoice(b["id"], "open", 60.0, 60, 21)  # overdue
        assert c2.post("/api/portal/verify", json={"mrn": b["mrn"], "dob": DOB}).status_code == 200
        da = client.get("/api/portal/invoices").json()
        db = c2.get("/api/portal/invoices").json()
    assert da["total"] == 2
    assert all(i["patient_id"] == a["id"] for i in da["items"])
    assert da["outstanding_eur"] == 30.0 and da["overdue_count"] == 0
    assert db["total"] == 1
    assert db["items"][0]["is_overdue"] is True
    assert db["outstanding_eur"] == 60.0 and db["overdue_count"] == 1


def test_portal_invoices_requires_auth(client):
    assert client.get("/api/portal/invoices").status_code == 401
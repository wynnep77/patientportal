import csv
import io
import json
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, date, timezone
from pathlib import Path

from fastapi import (Body, Depends, FastAPI, File, Form, HTTPException, Query, Request, Response,
                     UploadFile)
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import chat as chat_mod
from . import filesource, ingest
from . import portal_chat as portal_chat_mod
from .auth import (COOKIE_NAME, PATIENT_COOKIE_NAME, get_current_patient, get_current_user,
                   hash_password, make_patient_token, make_token, require_roles, verify_password)
from .db import (BASE_DIR, DATA_DIR, UPLOAD_DIR, audit, get_conn, get_setting, run_migrations,
                 set_setting)
from .deidentify import deidentify_dataset, is_deidentified, patient_out
from .ingest import ImportRejected
from .kpis import compute_kpis
from .sanitize import (age_from_dob, clean_text, parse_date, parse_datetime, parse_float,
                       valid_email, valid_phone)


@asynccontextmanager
async def lifespan(app: FastAPI):
    run_migrations()
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(title="Patient Management System", version="1.0.0", lifespan=lifespan)
STATIC_DIR = BASE_DIR / "static"
ALL_ROLES = ("admin", "clinician", "reception")
UPLOAD_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".txt", ".csv", ".json", ".doc", ".docx",
               ".xls", ".xlsx", ".rtf", ".md"}
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _deid(conn) -> bool:
    return is_deidentified(conn)


# ---------- auth ----------

class LoginIn(BaseModel):
    username: str
    password: str


@app.post("/api/login")
def login(body: LoginIn, response: Response):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM users WHERE username = ? AND active = 1", (body.username.strip(),)).fetchone()
        if row is None or not verify_password(body.password, row["password_hash"], row["salt"]):
            raise HTTPException(status_code=401, detail="Invalid username or password")
        audit(conn, row["username"], "login", "user", row["id"])
        conn.commit()
        user = {"id": row["id"], "username": row["username"], "full_name": row["full_name"],
                "role": row["role"]}
    finally:
        conn.close()
    response.set_cookie(COOKIE_NAME, make_token(user["id"]), max_age=7 * 86400,
                        httponly=True, samesite="lax")
    return {**user, "deidentified_mode": False}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    try:
        user = get_current_user(request)
        conn = get_conn()
        audit(conn, user["username"], "logout", "user", user["id"])
        conn.commit()
        conn.close()
    except HTTPException:
        pass
    response.delete_cookie(COOKIE_NAME)
    return {"ok": True}


@app.get("/api/me")
def me(request: Request):
    user = get_current_user(request)
    conn = get_conn()
    try:
        return {**user, "deidentified_mode": _deid(conn)}
    finally:
        conn.close()


@app.get("/api/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/api/readyz")
def readyz():
    try:
        conn = get_conn()
        conn.execute("SELECT COUNT(*) FROM patients").fetchone()
        conn.close()
        return {"status": "ready"}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"not ready: {exc}")


# ---------- patients ----------

def _patient_row(conn, pid: int):
    row = conn.execute("SELECT * FROM patients WHERE id = ? AND deleted_at IS NULL", (pid,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Patient not found")
    return row


PATIENT_LIST_SQL = """
SELECT p.*,
  (SELECT MAX(x) FROM (
     SELECT e.started_at AS x FROM encounters e
       WHERE e.patient_id = p.id AND e.deleted_at IS NULL AND e.started_at IS NOT NULL
     UNION ALL
     SELECT a2.scheduled_at AS x FROM appointments a2
       WHERE a2.patient_id = p.id AND a2.deleted_at IS NULL AND a2.scheduled_at IS NOT NULL
   )) AS last_activity,
  (SELECT MIN(a3.scheduled_at) FROM appointments a3
     WHERE a3.patient_id = p.id AND a3.deleted_at IS NULL
       AND a3.status IN ('scheduled','checked_in') AND a3.scheduled_at >= ?) AS next_appointment
FROM patients p
WHERE p.deleted_at IS NULL
"""


@app.get("/api/patients")
def list_patients(request: Request, q: str = "", sex: str = "", page: int = 1, size: int = 25,
                  sort: str = "name"):
    user = get_current_user(request)
    size = max(1, min(200, size))
    page = max(1, page)
    conn = get_conn()
    try:
        deid = _deid(conn)
        where = ["p.deleted_at IS NULL"]
        args: list = [ _now()[:10] ]
        if q.strip():
            like = f"%{q.strip().lower()}%"
            where.append("(lower(p.first_name) LIKE ? OR lower(p.last_name) LIKE ? OR "
                         "lower(p.mrn) LIKE ? OR lower(p.phone) LIKE ? OR lower(p.email) LIKE ?)")
            args += [like] * 5
        if sex:
            where.append("p.sex = ?")
            args.append(sex.lower())
        clause = " AND ".join(where)
        total = conn.execute(f"SELECT COUNT(*) FROM patients p WHERE {clause}", args[1:] or []).fetchone()[0]
        order = {"name": "p.last_name, p.first_name", "dob": "p.dob", "created": "p.created_at"}.get(sort, "p.last_name, p.first_name")
        rows = conn.execute(
            f"{PATIENT_LIST_SQL.replace('WHERE p.deleted_at IS NULL', 'WHERE ' + clause)} "
            f"ORDER BY {order} LIMIT ? OFFSET ?",
            args + [size, (page - 1) * size]).fetchall()
        items = []
        for r in rows:
            d = patient_out(r, deid)
            d["last_activity"] = r["last_activity"]
            d["next_appointment"] = r["next_appointment"]
            items.append(d)
        return {"items": items, "total": total, "page": page, "size": size}
    finally:
        conn.close()


@app.get("/api/patients/{pid}")
def get_patient(pid: int, request: Request):
    user = get_current_user(request)
    conn = get_conn()
    try:
        row = _patient_row(conn, pid)
        deid = _deid(conn)
        out = patient_out(row, deid)
        counts = {
            "encounters": conn.execute("SELECT COUNT(*) FROM encounters WHERE patient_id=? AND deleted_at IS NULL", (pid,)).fetchone()[0],
            "diagnoses": conn.execute("SELECT COUNT(*) FROM diagnoses WHERE patient_id=? AND deleted_at IS NULL", (pid,)).fetchone()[0],
            "medications": conn.execute("SELECT COUNT(*) FROM medications WHERE patient_id=? AND deleted_at IS NULL", (pid,)).fetchone()[0],
            "appointments": conn.execute("SELECT COUNT(*) FROM appointments WHERE patient_id=? AND deleted_at IS NULL", (pid,)).fetchone()[0],
            "lab_results": conn.execute("SELECT COUNT(*) FROM lab_results WHERE patient_id=? AND deleted_at IS NULL", (pid,)).fetchone()[0],
            "attachments": conn.execute("SELECT COUNT(*) FROM attachments WHERE patient_id=? AND deleted_at IS NULL", (pid,)).fetchone()[0],
        }
        out["counts"] = counts
        return out
    finally:
        conn.close()


class PatientIn(BaseModel):
    mrn: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    dob: str | None = None
    sex: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None
    blood_group: str | None = None
    allergies: str | None = None
    primary_provider: str | None = None
    insurance: str | None = None
    notes: str | None = None


def _validate_patient_payload(body: PatientIn, conn, pid: int | None = None) -> tuple[dict, dict]:
    errors: dict = {}
    data = body.model_dump()
    for k, v in list(data.items()):
        if isinstance(v, str):
            data[k] = clean_text(v, 4000)
    if not data.get("first_name") and not data.get("last_name"):
        errors["first_name"] = "First or last name is required"
    if data.get("dob"):
        parsed = parse_date(data["dob"])
        if parsed is None:
            errors["dob"] = "Invalid date (use YYYY-MM-DD)"
        else:
            data["dob"] = parsed
    else:
        data["dob"] = None
    if data.get("sex") and data["sex"].lower() not in ("male", "female", "other", "unknown", "m", "f"):
        errors["sex"] = "Sex must be male/female/other/unknown"
    data["sex"] = {"m": "male", "f": "female"}.get((data.get("sex") or "").lower(), data.get("sex"))
    if data.get("email") and not valid_email(data["email"]):
        errors["email"] = "Invalid email address"
    if data.get("phone") and not valid_phone(data["phone"]):
        errors["phone"] = "Invalid phone number"
    mrn = data.get("mrn")
    if mrn:
        dup = conn.execute("SELECT id FROM patients WHERE mrn=? AND deleted_at IS NULL AND id != ?",
                           (mrn, pid or -1)).fetchone()
        if dup:
            errors["mrn"] = f"MRN already used by patient #{dup['id']}"
    if errors:
        raise HTTPException(status_code=422, detail={"message": "Validation failed", "fields": errors})
    return data, errors


@app.post("/api/patients", status_code=201)
def create_patient(body: PatientIn, request: Request):
    user = require_roles("admin", "reception")(request)
    conn = get_conn()
    try:
        data, _ = _validate_patient_payload(body, conn)
        mrn = data.get("mrn") or f"MRN-{uuid.uuid4().hex[:8].upper()}"
        cur = conn.execute(
            "INSERT INTO patients (mrn, first_name, last_name, dob, sex, phone, email, address, "
            "blood_group, allergies, primary_provider, insurance, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (mrn, data["first_name"], data["last_name"], data["dob"], data.get("sex") or "unknown",
             data.get("phone"), data.get("email"), data.get("address"), data.get("blood_group"),
             data.get("allergies"), data.get("primary_provider"), data.get("insurance"), data.get("notes")))
        pid = cur.lastrowid
        audit(conn, user["username"], "create", "patient", pid,
              detail=json.dumps({k: v for k, v in data.items() if v}, default=str))
        conn.commit()
        row = _patient_row(conn, pid)
        return patient_out(row, _deid(conn))
    finally:
        conn.close()


@app.put("/api/patients/{pid}")
def update_patient(pid: int, body: PatientIn, request: Request):
    user = require_roles("admin", "reception")(request)
    conn = get_conn()
    try:
        old = _patient_row(conn, pid)
        data, _ = _validate_patient_payload(body, conn, pid=pid)
        changes = {}
        updates = []
        for field in ("mrn", "first_name", "last_name", "dob", "sex", "phone", "email", "address",
                      "blood_group", "allergies", "primary_provider", "insurance", "notes"):
            new = data.get(field)
            oldval = old[field]
            if (new or None) != (oldval or None):
                changes[field] = (oldval, new)
                updates.append(f"{field} = ?")
        if not updates:
            return patient_out(old, _deid(conn))
        conn.execute(f"UPDATE patients SET {', '.join(updates)}, updated_at = ? WHERE id = ?",
                     [* [data[f.split(' =')[0]] for f in updates], _now(), pid])
        audit(conn, user["username"], "update", "patient", pid, changes=changes)
        conn.commit()
        return patient_out(_patient_row(conn, pid), _deid(conn))
    finally:
        conn.close()


@app.delete("/api/patients/{pid}")
def delete_patient(pid: int, request: Request):
    user = require_roles("admin")(request)
    conn = get_conn()
    try:
        old = _patient_row(conn, pid)
        conn.execute("UPDATE patients SET deleted_at = ? WHERE id = ?", (_now(), pid))
        audit(conn, user["username"], "delete", "patient", pid, detail="soft delete")
        conn.commit()
        return {"ok": True, "deleted": pid, "name": f"{old['first_name']} {old['last_name']}"}
    finally:
        conn.close()


@app.post("/api/patients/{pid}/restore")
def restore_patient(pid: int, request: Request):
    user = require_roles("admin")(request)
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM patients WHERE id = ?", (pid,)).fetchone()
        if row is None or row["deleted_at"] is None:
            raise HTTPException(status_code=404, detail="No deleted patient with that id")
        conn.execute("UPDATE patients SET deleted_at = NULL WHERE id = ?", (pid,))
        audit(conn, user["username"], "restore", "patient", pid)
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@app.get("/api/patients/{pid}/history")
def patient_history(pid: int, request: Request, limit: int = 100):
    get_current_user(request)
    conn = get_conn()
    try:
        _patient_row(conn, pid)
        rows = conn.execute(
            "SELECT * FROM audit_log WHERE entity='patient' AND entity_id=? ORDER BY at DESC, id DESC LIMIT ?",
            (pid, min(500, limit))).fetchall()
        return {"items": [dict(r) for r in rows]}
    finally:
        conn.close()


# ---------- generic child entities ----------

ENTITY_CONFIGS = {
    "encounters": {
        "table": "encounters",
        "write_roles": ("admin", "clinician"),
        "text_fields": {"external_id": 64, "provider": 200, "department": 200, "reason": 1000, "notes": 4000},
        "enum_fields": {
            "encounter_type": ("outpatient", "inpatient", "emergency", "telehealth", "wellness", "ed"),
            "status": ("scheduled", "in_progress", "finished", "cancelled", "no_show"),
        },
        "date_fields": ("started_at", "ended_at"),
        "datetime_fields": (),
        "order_by": "COALESCE(started_at,'') DESC, id DESC",
        "default_status": "finished",
    },
    "diagnoses": {
        "table": "diagnoses",
        "write_roles": ("admin", "clinician"),
        "text_fields": {"code": 32, "description": 500, "recorded_by": 200},
        "enum_fields": {},
        "date_fields": ("diagnosed_on",),
        "datetime_fields": (),
        "order_by": "COALESCE(diagnosed_on,'') DESC, id DESC",
    },
    "medications": {
        "table": "medications",
        "write_roles": ("admin", "clinician"),
        "text_fields": {"external_id": 64, "name": 300, "dosage": 200, "frequency": 200, "prescriber": 200},
        "enum_fields": {"status": ("active", "completed", "stopped")},
        "date_fields": ("started_on", "ended_on"),
        "datetime_fields": (),
        "order_by": "COALESCE(started_on,'') DESC, id DESC",
        "default_status": "active",
    },
    "lab_results": {
        "table": "lab_results",
        "write_roles": ("admin", "clinician"),
        "text_fields": {"external_id": 64, "test_name": 300, "test_code": 64, "value_text": 500,
                        "unit": 60, "note": 2000},
        "enum_fields": {"status": ("preliminary", "final", "amended")},
        "date_fields": (),
        "datetime_fields": ("collected_at", "resulted_at"),
        "float_fields": ("value", "ref_low", "ref_high"),
        "order_by": "COALESCE(resulted_at, collected_at,'') DESC, id DESC",
        "default_status": "final",
    },
    "appointments": {
        "table": "appointments",
        "write_roles": ALL_ROLES,
        "text_fields": {"external_id": 64, "provider": 200, "department": 200, "reason": 1000, "notes": 4000},
        "enum_fields": {"status": ("scheduled", "checked_in", "completed", "cancelled", "no_show")},
        "date_fields": (),
        "datetime_fields": ("scheduled_at", "checked_in_at", "seen_at"),
        "int_fields": ("duration_min", "wait_minutes"),
        "order_by": "scheduled_at DESC, id DESC",
        "default_status": "scheduled",
    },
}


def _clean_child_payload(entity: str, payload: dict, conn, pid: int | None = None) -> dict:
    cfg = ENTITY_CONFIGS[entity]
    errors: dict = {}
    data: dict = {}
    patient_id = payload.get("patient_id")
    if not isinstance(patient_id, int) or patient_id <= 0:
        errors["patient_id"] = "patient_id (integer) is required"
    else:
        p = conn.execute("SELECT id FROM patients WHERE id=? AND deleted_at IS NULL", (patient_id,)).fetchone()
        if p is None:
            errors["patient_id"] = f"Patient #{patient_id} not found"
        else:
            data["patient_id"] = patient_id
    for field, maxlen in cfg.get("text_fields", {}).items():
        if field in payload:
            data[field] = clean_text(payload[field], maxlen)
    for field, allowed in cfg.get("enum_fields", {}).items():
        if field in payload and payload[field] is not None:
            val = str(payload[field]).strip().lower()
            if val not in allowed:
                errors[field] = f"Must be one of: {', '.join(allowed)}"
            else:
                data[field] = val
    for field in cfg.get("date_fields", ()):
        if field in payload:
            raw = payload[field]
            if raw in (None, ""):
                data[field] = None
            else:
                parsed = parse_date(raw)
                if parsed is None:
                    errors[field] = "Invalid date (use YYYY-MM-DD)"
                else:
                    data[field] = parsed
    for field in cfg.get("datetime_fields", ()):
        if field in payload:
            raw = payload[field]
            if raw in (None, ""):
                data[field] = None
            else:
                parsed = parse_datetime(raw)
                if parsed is None:
                    errors[field] = "Invalid datetime (use YYYY-MM-DDTHH:MM)"
                else:
                    data[field] = parsed
    for field in cfg.get("float_fields", ()):
        if field in payload:
            data[field] = parse_float(payload[field]) if payload[field] not in (None, "") else None
    for field in cfg.get("int_fields", ()):
        if field in payload:
            try:
                data[field] = int(payload[field]) if payload[field] not in (None, "") else None
            except (TypeError, ValueError):
                errors[field] = "Must be an integer"
    if "encounter_id" in payload:
        eid = payload["encounter_id"]
        if eid in (None, ""):
            data["encounter_id"] = None
        else:
            try:
                eid = int(eid)
            except (TypeError, ValueError):
                errors["encounter_id"] = "Must be an integer"
            else:
                enc = conn.execute("SELECT id FROM encounters WHERE id=? AND deleted_at IS NULL", (eid,)).fetchone()
                if enc is None:
                    errors["encounter_id"] = f"Encounter #{eid} not found"
                else:
                    data["encounter_id"] = eid
    if errors:
        raise HTTPException(status_code=422, detail={"message": "Validation failed", "fields": errors})
    if entity == "lab_results":
        v, lo, hi = data.get("value"), data.get("ref_low"), data.get("ref_high")
        if lo is not None and hi is not None and lo >= hi:
            errors["ref_high"] = "ref_high must be greater than ref_low"
        if errors:
            raise HTTPException(status_code=422, detail={"message": "Validation failed", "fields": errors})
        data["abnormal"] = None
        if v is not None and lo is not None and hi is not None:
            data["abnormal"] = 0 if lo <= v <= hi else 1
    if entity == "appointments":
        if not data.get("scheduled_at"):
            errors["scheduled_at"] = "scheduled_at is required (YYYY-MM-DDTHH:MM)"
            raise HTTPException(status_code=422, detail={"message": "Validation failed", "fields": errors})
        if "duration_min" not in data or data.get("duration_min") is None:
            data["duration_min"] = 30
    if entity == "encounters" and data.get("started_at") and data.get("ended_at") \
            and data["ended_at"] < data["started_at"]:
        raise HTTPException(status_code=422,
                            detail={"message": "Validation failed",
                                    "fields": {"ended_at": "End precedes start"}})
    return data


def _check_appt_conflicts(conn, provider, scheduled_at, duration_min, exclude_id=None):
    """True interval overlap against the provider's other scheduled appointments,
    with a 10-minute changeover buffer on each side."""
    if not provider or not scheduled_at:
        return None
    sql = ("SELECT id, scheduled_at, duration_min, provider FROM appointments "
           "WHERE deleted_at IS NULL AND status IN ('scheduled','checked_in') "
           "AND lower(provider) = lower(?) "
           "AND datetime(scheduled_at) < datetime(?, ?) "
           "AND datetime(scheduled_at, '+' || COALESCE(duration_min, 30) || ' minutes') > datetime(?, ?)")
    args = [provider, scheduled_at, f"+{int(duration_min or 30) + 10} minutes",
            scheduled_at, "-10 minutes"]
    if exclude_id:
        sql += " AND id != ?"
        args.append(exclude_id)
    row = conn.execute(sql, args).fetchone()
    return dict(row) if row else None


def _list_entity(entity: str, params: dict, conn, deid: bool):
    cfg = ENTITY_CONFIGS[entity]
    where = ["t.deleted_at IS NULL"]
    args: list = []
    if params.get("patient_id"):
        where.append("t.patient_id = ?")
        args.append(int(params["patient_id"]))
    if params.get("status") and "status" in cfg["enum_fields"]:
        where.append("t.status = ?")
        args.append(str(params["status"]).lower())
    if entity == "appointments":
        if params.get("from"):
            where.append("t.scheduled_at >= ?")
            args.append(parse_datetime(str(params["from"])) or params["from"])
        if params.get("to"):
            where.append("t.scheduled_at <= ?")
            args.append(parse_datetime(str(params["to"])) or params["to"])
        if params.get("provider"):
            where.append("lower(t.provider) LIKE ?")
            args.append(f"%{str(params['provider']).lower()}%")
        if params.get("date"):
            d = parse_date(str(params["date"]))
            if d:
                where.append("date(t.scheduled_at) = ?")
                args.append(d)
    if params.get("q"):
        like = f"%{str(params['q']).lower()}%"
        cols = {"encounters": ("t.reason", "t.provider", "t.department"),
                "diagnoses": ("t.code", "t.description"),
                "medications": ("t.name",),
                "lab_results": ("t.test_name", "t.test_code"),
                "appointments": ("t.reason", "t.provider", "t.department")}[entity]
        where.append("(" + " OR ".join(f"lower({c}) LIKE ?" for c in cols) + ")")
        args += [like] * len(cols)
    limit = max(1, min(500, int(params.get("limit") or 100)))
    offset = max(0, int(params.get("offset") or 0))
    sql = (f"SELECT t.* FROM {cfg['table']} t WHERE {' AND '.join(where)} "
           f"ORDER BY {cfg['order_by']} LIMIT ? OFFSET ?")
    rows = conn.execute(sql, args + [limit, offset]).fetchall()
    total = conn.execute(f"SELECT COUNT(*) FROM {cfg['table']} t WHERE {' AND '.join(where)}", args).fetchone()[0]
    items = []
    for r in rows:
        d = dict(r)
        if entity == "lab_results" and deid:
            pass
        p = conn.execute("SELECT first_name, last_name, mrn FROM patients WHERE id = ?",
                         (d.get("patient_id"),)).fetchone()
        if p:
            pd = patient_out(p, deid)
            d["patient_name"] = f"{pd['first_name']} {pd['last_name']}"
            d["patient_mrn"] = pd["mrn"]
        items.append(d)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


def _register_entity_routes(entity: str):
    cfg = ENTITY_CONFIGS[entity]
    table = cfg["table"]

    @app.get(f"/api/{entity}")
    def _list(request: Request, patient_id: int = 0, status: str = "", q: str = "",
              limit: int = 100, offset: int = 0, date: str = "",
              date_from: str = Query("", alias="from"), date_to: str = Query("", alias="to"),
              provider: str = ""):
        get_current_user(request)
        conn = get_conn()
        try:
            params = {"patient_id": patient_id or None, "status": status, "q": q,
                      "limit": limit, "offset": offset, "date": date,
                      "from": date_from, "to": date_to, "provider": provider}
            return _list_entity(entity, params, conn, _deid(conn))
        finally:
            conn.close()

    @app.post(f"/api/{entity}", status_code=201)
    def _create(request: Request, payload: dict = Body(...)):
        user = require_roles(*cfg["write_roles"])(request)
        conn = get_conn()
        try:
            data = _clean_child_payload(entity, payload, conn)
            if entity == "appointments":
                conflict = _check_appt_conflicts(conn, data.get("provider"), data.get("scheduled_at"),
                                                 data.get("duration_min"))
                if conflict and (data.get("status") or cfg.get("default_status")) in ("scheduled", "checked_in"):
                    raise HTTPException(status_code=409, detail={
                        "message": f"{conflict['provider']} already has an appointment at {conflict['scheduled_at']}",
                        "conflict": conflict})
            cols = ["patient_id"] + [k for k in data if k != "patient_id"]
            values = [data[c] for c in cols]
            if "status" not in data and cfg.get("default_status"):
                cols.append("status")
                values.append(cfg["default_status"])
            if entity == "appointments":
                cols.append("created_by")
                values.append(user["username"])
            conn.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", values)
            rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            audit(conn, user["username"], "create", entity, rid,
                  detail=json.dumps({k: str(v) for k, v in data.items()}, default=str))
            conn.commit()
            row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (rid,)).fetchone()
            return dict(row)
        finally:
            conn.close()

    @app.put(f"/api/{entity}/{{rid}}")
    def _update(rid: int, request: Request, payload: dict = Body(...)):
        user = require_roles(*cfg["write_roles"])(request)
        conn = get_conn()
        try:
            old = conn.execute(f"SELECT * FROM {table} WHERE id = ? AND deleted_at IS NULL", (rid,)).fetchone()
            if old is None:
                raise HTTPException(status_code=404, detail=f"{entity} #{rid} not found")
            data = _clean_child_payload(entity, {**dict(old), **payload}, conn)
            if entity == "appointments":
                status = data.get("status") or old["status"]
                if status in ("scheduled", "checked_in"):
                    conflict = _check_appt_conflicts(conn, data.get("provider"), data.get("scheduled_at"),
                                                     data.get("duration_min"), exclude_id=rid)
                    if conflict:
                        raise HTTPException(status_code=409, detail={
                            "message": f"{conflict['provider']} already has an appointment at {conflict['scheduled_at']}",
                            "conflict": conflict})
            changes = {}
            updates = []
            for field, val in data.items():
                if field == "patient_id":
                    continue
                oldval = old[field] if field in old.keys() else None
                if (val or None) != (oldval or None):
                    changes[field] = (oldval, val)
                    updates.append(f"{field} = ?")
            if entity == "appointments" and updates:
                conn.execute(f"UPDATE {table} SET updated_at = ? WHERE id = ?", (_now(), rid))
            if updates:
                if entity == "lab_results" and ("value" in data or "ref_low" in data or "ref_high" in data):
                    changes["abnormal"] = (old["abnormal"], data.get("abnormal"))
                    updates.append("abnormal = ?")
                conn.execute(f"UPDATE {table} SET {', '.join(updates)} WHERE id = ?",
                             [* [data[f.split(' =')[0]] for f in updates], rid])
                audit(conn, user["username"], "update", entity, rid, changes=changes)
                conn.commit()
            row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (rid,)).fetchone()
            return dict(row)
        finally:
            conn.close()

    @app.delete(f"/api/{entity}/{{rid}}")
    def _delete(rid: int, request: Request):
        user = require_roles(*cfg["write_roles"])(request)
        conn = get_conn()
        try:
            old = conn.execute(f"SELECT * FROM {table} WHERE id = ? AND deleted_at IS NULL", (rid,)).fetchone()
            if old is None:
                raise HTTPException(status_code=404, detail=f"{entity} #{rid} not found")
            conn.execute(f"UPDATE {table} SET deleted_at = ? WHERE id = ?", (_now(), rid))
            audit(conn, user["username"], "delete", entity, rid, detail="soft delete")
            conn.commit()
            return {"ok": True, "deleted": rid}
        finally:
            conn.close()


for _entity in ENTITY_CONFIGS:
    _register_entity_routes(_entity)


@app.post("/api/appointments/{aid}/status")
def set_appointment_status(aid: int, request: Request, payload: dict = Body(...)):
    user = get_current_user(request)
    status = str(payload.get("status", "")).strip().lower()
    if status not in ("scheduled", "checked_in", "completed", "cancelled", "no_show"):
        raise HTTPException(status_code=422, detail="Invalid status")
    conn = get_conn()
    try:
        old = conn.execute("SELECT * FROM appointments WHERE id=? AND deleted_at IS NULL", (aid,)).fetchone()
        if old is None:
            raise HTTPException(status_code=404, detail="Appointment not found")
        updates = ["status = ?", "updated_at = ?"]
        values = [status, _now()]
        if status == "checked_in" and not old["checked_in_at"]:
            updates.append("checked_in_at = ?")
            values.append(_now()[:16].replace(" ", "T"))
        if status == "completed" and not old["seen_at"]:
            updates.append("seen_at = ?")
            values.append(_now()[:16].replace(" ", "T"))
        conn.execute(f"UPDATE appointments SET {', '.join(updates)} WHERE id = ?", [*values, aid])
        audit(conn, user["username"], "update", "appointment", aid,
              changes={"status": (old["status"], status)})
        conn.commit()
        return {"ok": True, "id": aid, "status": status}
    finally:
        conn.close()


# ---------- documents ----------

@app.post("/api/patients/{pid}/documents", status_code=201)
async def upload_document(pid: int, request: Request, file: UploadFile = File(...)):
    user = get_current_user(request)
    conn = get_conn()
    try:
        p = conn.execute("SELECT id FROM patients WHERE id=? AND deleted_at IS NULL", (pid,)).fetchone()
        if p is None:
            raise HTTPException(status_code=404, detail="Patient not found")
        content = await file.read()
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="File exceeds 20 MB limit")
        name = clean_text(file.filename, 200) or "upload"
        ext = Path(name).suffix.lower()
        if ext not in UPLOAD_EXTS:
            raise HTTPException(status_code=415, detail=f"File type {ext or '(none)'} not allowed")
        stored = f"{uuid.uuid4().hex}{ext}"
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        (UPLOAD_DIR / stored).write_bytes(content)
        cur = conn.execute(
            "INSERT INTO attachments (patient_id, filename, stored_path, mime, size_bytes, uploaded_by) "
            "VALUES (?,?,?,?,?,?)",
            (pid, name, f"uploads/{stored}", file.content_type, len(content), user["username"]))
        audit(conn, user["username"], "create", "attachment", cur.lastrowid,
              detail=f"uploaded {name} for patient #{pid}")
        conn.commit()
        return {"id": cur.lastrowid, "filename": name, "size": len(content)}
    finally:
        conn.close()


@app.get("/api/patients/{pid}/documents")
def list_documents(pid: int, request: Request):
    get_current_user(request)
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, filename, mime, size_bytes, uploaded_by, created_at FROM attachments "
            "WHERE patient_id=? AND deleted_at IS NULL ORDER BY created_at DESC", (pid,)).fetchall()
        return {"items": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.get("/api/documents/{did}/download")
def download_document(did: int, request: Request):
    get_current_user(request)
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM attachments WHERE id=? AND deleted_at IS NULL", (did,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Document not found")
        path = DATA_DIR / row["stored_path"]
        if not path.resolve().is_relative_to(DATA_DIR.resolve()) or not path.exists():
            raise HTTPException(status_code=404, detail="File missing on disk")
        return FileResponse(str(path), filename=row["filename"], media_type=row["mime"] or "application/octet-stream")
    finally:
        conn.close()


@app.delete("/api/documents/{did}")
def delete_document(did: int, request: Request):
    user = require_roles("admin", "clinician")(request)
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM attachments WHERE id=? AND deleted_at IS NULL", (did,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Document not found")
        conn.execute("UPDATE attachments SET deleted_at=? WHERE id=?", (_now(), did))
        audit(conn, user["username"], "delete", "attachment", did, detail="soft delete")
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


# ---------- imports & quarantine ----------

@app.post("/api/imports")
async def run_import(request: Request, file: UploadFile = File(...), mode: str = Form("real")):
    user = require_roles("admin")(request)
    if mode not in ("real", "synthetic"):
        raise HTTPException(status_code=422, detail="mode must be 'real' or 'synthetic'")
    content = await file.read()
    if len(content) > 60 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="File too large (60 MB max)")
    try:
        rows_by_entity, fmt = filesource.parse_upload(file.filename or "upload.csv", content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not parse file: {exc}")
    if not any(rows_by_entity.values()):
        raise HTTPException(status_code=400, detail="No recognizable records found in file")
    try:
        summary = ingest.ingest_rows(rows_by_entity, file.filename or "upload", fmt, mode, user["username"])
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Import failed: {exc}")
    return summary


@app.get("/api/imports")
def list_imports(request: Request, limit: int = 50):
    get_current_user(request)
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM import_batches ORDER BY created_at DESC, id DESC LIMIT ?",
                            (min(200, limit),)).fetchall()
        return {"items": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.get("/api/quarantine")
def list_quarantine(request: Request, status: str = "pending", severity: str = "",
                    entity: str = "", limit: int = 100):
    get_current_user(request)
    conn = get_conn()
    try:
        where = ["1=1"]
        args: list = []
        if status:
            where.append("status = ?")
            args.append(status)
        if severity:
            where.append("severity = ?")
            args.append(severity)
        if entity:
            where.append("entity = ?")
            args.append(entity)
        rows = conn.execute(
            f"SELECT * FROM quarantine WHERE {' AND '.join(where)} "
            f"ORDER BY created_at DESC, id DESC LIMIT ?", args + [min(500, limit)]).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            d["raw"] = json.loads(d.pop("raw_json"))
            d["issues"] = json.loads(d.pop("issues_json"))
            items.append(d)
        counts = {s: conn.execute("SELECT COUNT(*) FROM quarantine WHERE status=?", (s,)).fetchone()[0]
                  for s in ("pending", "resolved", "rejected")}
        return {"items": items, "counts": counts}
    finally:
        conn.close()


@app.post("/api/quarantine/{qid}/resolve")
def resolve_quarantine_item(qid: int, request: Request, payload: dict = Body(...)):
    user = require_roles("admin")(request)
    action = str(payload.get("action", "")).lower()
    if action not in ("import", "dismiss"):
        raise HTTPException(status_code=422, detail="action must be 'import' or 'dismiss'")
    corrections = payload.get("corrections")
    if corrections is not None and not isinstance(corrections, dict):
        raise HTTPException(status_code=422, detail="corrections must be an object")
    try:
        return ingest.resolve_quarantine(qid, user["username"], action, corrections)
    except ImportRejected as exc:
        raise HTTPException(status_code=422, detail={"message": "Still invalid", "fields_issues": exc.issues})
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


# ---------- audit ----------

@app.get("/api/audit")
def list_audit(request: Request, entity: str = "", entity_id: int = 0, actor: str = "",
               action: str = "", limit: int = 100, offset: int = 0):
    require_roles("admin")(request)
    conn = get_conn()
    try:
        where = ["1=1"]
        args: list = []
        if entity:
            where.append("entity = ?")
            args.append(entity)
        if entity_id:
            where.append("entity_id = ?")
            args.append(entity_id)
        if actor:
            where.append("actor = ?")
            args.append(actor)
        if action:
            where.append("action = ?")
            args.append(action)
        clause = " AND ".join(where)
        total = conn.execute(f"SELECT COUNT(*) FROM audit_log WHERE {clause}", args).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM audit_log WHERE {clause} ORDER BY at DESC, id DESC LIMIT ? OFFSET ?",
            args + [min(500, int(limit)), max(0, int(offset))]).fetchall()
        return {"items": [dict(r) for r in rows], "total": total}
    finally:
        conn.close()


# ---------- dashboard / kpis ----------

@app.get("/api/kpis")
def kpis(request: Request):
    get_current_user(request)
    conn = get_conn()
    try:
        return compute_kpis(conn)
    finally:
        conn.close()


# ---------- settings ----------

@app.get("/api/settings/public")
def settings_public(request: Request):
    get_current_user(request)
    conn = get_conn()
    try:
        return {"deidentified_mode": _deid(conn)}
    finally:
        conn.close()


@app.get("/api/settings")
def get_settings(request: Request):
    require_roles("admin")(request)
    conn = get_conn()
    try:
        return {"deidentified_mode": _deid(conn),
                "llm_enabled": bool(chat_mod.LLM_API_KEY),
                "llm_model": chat_mod.LLM_MODEL if chat_mod.LLM_API_KEY else None}
    finally:
        conn.close()


class SettingsIn(BaseModel):
    deidentified_mode: bool | None = None


@app.put("/api/settings")
def update_settings(body: SettingsIn, request: Request):
    user = require_roles("admin")(request)
    conn = get_conn()
    try:
        if body.deidentified_mode is not None:
            old = get_setting(conn, "deidentified_mode", "0")
            set_setting(conn, "deidentified_mode", "1" if body.deidentified_mode else "0")
            audit(conn, user["username"], "settings", "settings", None,
                  changes={"deidentified_mode": (old, "1" if body.deidentified_mode else "0")})
            conn.commit()
        return {"deidentified_mode": _deid(conn)}
    finally:
        conn.close()


@app.post("/api/settings/deidentify")
def deidentify_now(request: Request):
    user = require_roles("admin")(request)
    result = deidentify_dataset(user["username"])
    return result


# ---------- users ----------

@app.get("/api/users")
def list_users(request: Request):
    require_roles("admin")(request)
    conn = get_conn()
    try:
        rows = conn.execute("SELECT id, username, full_name, role, active, created_at FROM users ORDER BY id").fetchall()
        return {"items": [dict(r) for r in rows]}
    finally:
        conn.close()


class UserIn(BaseModel):
    username: str
    full_name: str
    role: str
    password: str | None = None


@app.post("/api/users", status_code=201)
def create_user(body: UserIn, request: Request):
    user = require_roles("admin")(request)
    if body.role not in ALL_ROLES:
        raise HTTPException(status_code=422, detail="role must be admin/clinician/reception")
    if not body.password or len(body.password) < 8:
        raise HTTPException(status_code=422, detail="password must be at least 8 characters")
    username = clean_text(body.username, 60)
    if not username or not re.match(r"^[a-z0-9._-]+$", username.lower()):
        raise HTTPException(status_code=422, detail="username must be lowercase letters/digits/._-")
    conn = get_conn()
    try:
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username.lower(),)).fetchone():
            raise HTTPException(status_code=409, detail="Username already exists")
        pw_hash, salt = hash_password(body.password)
        cur = conn.execute(
            "INSERT INTO users (username, full_name, role, password_hash, salt) VALUES (?,?,?,?,?)",
            (username.lower(), clean_text(body.full_name, 200), body.role, pw_hash, salt))
        audit(conn, user["username"], "create", "user", cur.lastrowid,
              detail=f"created {username} ({body.role})")
        conn.commit()
        return {"id": cur.lastrowid, "username": username, "role": body.role}
    finally:
        conn.close()


class UserUpdateIn(BaseModel):
    full_name: str | None = None
    role: str | None = None
    active: bool | None = None
    password: str | None = None


@app.put("/api/users/{uid}")
def update_user(uid: int, body: UserUpdateIn, request: Request):
    user = require_roles("admin")(request)
    if uid == user["id"] and body.active is False:
        raise HTTPException(status_code=422, detail="You cannot deactivate yourself")
    conn = get_conn()
    try:
        old = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if old is None:
            raise HTTPException(status_code=404, detail="User not found")
        changes = {}
        updates, values = [], []
        if body.full_name is not None:
            changes["full_name"] = (old["full_name"], body.full_name)
            updates.append("full_name = ?")
            values.append(clean_text(body.full_name, 200))
        if body.role is not None:
            if body.role not in ALL_ROLES:
                raise HTTPException(status_code=422, detail="Invalid role")
            changes["role"] = (old["role"], body.role)
            updates.append("role = ?")
            values.append(body.role)
        if body.active is not None:
            changes["active"] = (old["active"], int(body.active))
            updates.append("active = ?")
            values.append(int(body.active))
        if body.password:
            if len(body.password) < 8:
                raise HTTPException(status_code=422, detail="password must be at least 8 characters")
            pw_hash, salt = hash_password(body.password)
            updates.extend(["password_hash = ?", "salt = ?"])
            values.extend([pw_hash, salt])
            changes["password"] = ("(hidden)", "(reset)")
        if updates:
            conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", [*values, uid])
            audit(conn, user["username"], "update", "user", uid, changes=changes)
            conn.commit()
        return {"ok": True}
    finally:
        conn.close()


# ---------- exports ----------

EXPORT_SQL = {
    "patients": ("SELECT mrn, first_name, last_name, dob, sex, phone, email, address, blood_group, "
                 "allergies, primary_provider, insurance, created_at FROM patients "
                 "WHERE deleted_at IS NULL ORDER BY last_name, first_name", None),
    "appointments": ("SELECT a.id, p.mrn, p.first_name, p.last_name, a.provider, a.department, "
                     "a.scheduled_at, a.duration_min, a.reason, a.status FROM appointments a "
                     "JOIN patients p ON p.id=a.patient_id WHERE a.deleted_at IS NULL "
                     "ORDER BY a.scheduled_at DESC", None),
    "encounters": ("SELECT e.id, p.mrn, p.first_name, p.last_name, e.encounter_type, e.status, "
                   "e.started_at, e.ended_at, e.provider, e.department, e.reason FROM encounters e "
                   "JOIN patients p ON p.id=e.patient_id WHERE e.deleted_at IS NULL "
                   "ORDER BY e.started_at DESC", None),
    "diagnoses": ("SELECT d.id, p.mrn, d.code, d.description, d.diagnosed_on FROM diagnoses d "
                  "JOIN patients p ON p.id=d.patient_id WHERE d.deleted_at IS NULL ORDER BY d.id DESC", None),
    "medications": ("SELECT m.id, p.mrn, m.name, m.dosage, m.frequency, m.started_on, m.ended_on, "
                    "m.status, m.prescriber FROM medications m JOIN patients p ON p.id=m.patient_id "
                    "WHERE m.deleted_at IS NULL ORDER BY m.id DESC", None),
    "lab_results": ("SELECT l.id, p.mrn, l.test_name, l.value, l.unit, l.ref_low, l.ref_high, l.abnormal, "
                    "l.collected_at, l.resulted_at, l.status FROM lab_results l "
                    "JOIN patients p ON p.id=l.patient_id WHERE l.deleted_at IS NULL ORDER BY l.id DESC", None),
}


@app.get("/api/export/{entity}.{fmt}")
def export_entity(entity: str, fmt: str, request: Request):
    get_current_user(request)
    if entity not in EXPORT_SQL or fmt not in ("csv", "json"):
        raise HTTPException(status_code=404, detail="Unknown export")
    conn = get_conn()
    try:
        deid = _deid(conn)
        sql, _ = EXPORT_SQL[entity]
        rows = [dict(r) for r in conn.execute(sql).fetchall()]
        if entity == "patients" and deid:
            masked = []
            for r in rows:
                full = conn.execute("SELECT * FROM patients WHERE mrn IS ? AND deleted_at IS NULL",
                                    (r.get("mrn"),)).fetchone()
                if full:
                    po = patient_out(full, True)
                    r = {**r, "first_name": po["first_name"], "last_name": po["last_name"],
                         "mrn": po["mrn"], "dob": po["dob"], "phone": po["phone"],
                         "email": po["email"], "address": po["address"]}
                masked.append(r)
            rows = masked
        stamp = _now()[:10]
        if fmt == "json":
            body = json.dumps(rows, indent=2, default=str)
            media = "application/json"
        else:
            buf = io.StringIO()
            if rows:
                writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
                writer.writeheader()
                writer.writerows(rows)
            else:
                buf.write("")
            body = buf.getvalue()
            media = "text/csv"
        filename = f"pms_{entity}_{stamp}.{fmt}"
        return Response(content=body, media_type=media,
                        headers={"Content-Disposition": f'attachment; filename="{filename}"'})
    finally:
        conn.close()


# ---------- chat ----------

class ChatIn(BaseModel):
    message: str
    history: list[dict] = []


@app.post("/api/chat")
def chat(body: ChatIn, request: Request):
    user = get_current_user(request)
    if not body.message or not body.message.strip():
        raise HTTPException(status_code=422, detail="Empty message")
    result = chat_mod.chat_turn(user, body.message, body.history)
    conn = get_conn()
    try:
        audit(conn, user["username"], "chat", "chat", None,
              detail=json.dumps({"message": body.message[:500],
                                 "actions": [r.get("tool") for r in result.get("receipts", [])],
                                 "engine": result.get("engine")})[:2000])
        conn.commit()
    finally:
        conn.close()
    return result


# ---------- patient portal (patients request services) ----------

PORTAL_REQUEST_TYPES = ("appointment", "refill", "lab_test", "document", "transport", "other")
PORTAL_STATUSES = ("pending", "accepted", "scheduled", "fulfilled", "rejected", "cancelled")
_verify_attempts: dict[str, list[float]] = {}
VERIFY_WINDOW_SECONDS = 300
VERIFY_MAX_ATTEMPTS = 10


def _portal_rate_ok(key: str) -> bool:
    """Simple in-memory throttle for portal verification (brute-force protection)."""
    now = time.time()
    hits = [t for t in _verify_attempts.get(key, []) if now - t < VERIFY_WINDOW_SECONDS]
    hits.append(now)
    _verify_attempts[key] = hits
    return len(hits) <= VERIFY_MAX_ATTEMPTS


class PortalVerifyIn(BaseModel):
    mrn: str
    dob: str


@app.post("/api/portal/verify")
def portal_verify(body: PortalVerifyIn, request: Request, response: Response):
    key = request.client.host if request.client else "unknown"
    if not _portal_rate_ok(key):
        raise HTTPException(status_code=429,
                            detail="Too many verification attempts; please try again later")
    mrn = clean_text(body.mrn, 64)
    dob = parse_date(body.dob)
    conn = get_conn()
    try:
        if not mrn or not dob:
            raise HTTPException(status_code=401, detail="MRN and date of birth are required")
        row = conn.execute(
            "SELECT * FROM patients WHERE mrn = ? AND deleted_at IS NULL", (mrn,)).fetchone()
        if row is None or not row["dob"] or row["dob"] != dob:
            raise HTTPException(status_code=401,
                                detail="MRN and date of birth do not match our records")
        deid = _deid(conn)
        audit(conn, f"patient:{row['id']}", "portal_login", "patient", row["id"])
        conn.commit()
    finally:
        conn.close()
    response.set_cookie(PATIENT_COOKIE_NAME, make_patient_token(row["id"]),
                        max_age=12 * 3600, httponly=True, samesite="lax")
    return {"id": row["id"], "mrn": row["mrn"], "first_name": row["first_name"],
            "last_name": row["last_name"], "deidentified_mode": deid}


@app.post("/api/portal/logout")
def portal_logout(response: Response):
    response.delete_cookie(PATIENT_COOKIE_NAME)
    return {"ok": True}


@app.get("/api/portal/me")
def portal_me(request: Request):
    patient = get_current_patient(request)
    conn = get_conn()
    try:
        pid = patient["id"]
        upcoming = conn.execute(
            "SELECT id, scheduled_at, provider, department, reason, status FROM appointments "
            "WHERE patient_id = ? AND deleted_at IS NULL AND status IN ('scheduled','checked_in') "
            "ORDER BY scheduled_at LIMIT 10", (pid,)).fetchall()
        return {
            "patient": patient,
            "deidentified_mode": _deid(conn),
            "upcoming_appointments": [dict(a) for a in upcoming],
            "open_requests": conn.execute(
                "SELECT COUNT(*) FROM service_requests WHERE patient_id = ? AND deleted_at IS NULL "
                "AND status IN ('pending','accepted')", (pid,)).fetchone()[0],
        }
    finally:
        conn.close()


class PortalRequestIn(BaseModel):
    request_type: str
    title: str
    details: str | None = None
    preferred_date: str | None = None
    preferred_time: str | None = None


@app.post("/api/portal/requests", status_code=201)
def portal_create_request(body: PortalRequestIn, request: Request):
    patient = get_current_patient(request)
    errors: dict = {}
    rtype = str(body.request_type or "").strip().lower()
    if rtype not in PORTAL_REQUEST_TYPES:
        errors["request_type"] = f"Must be one of: {', '.join(PORTAL_REQUEST_TYPES)}"
    title = clean_text(body.title, 200)
    if not title:
        errors["title"] = "Please describe your request in a few words"
    details = clean_text(body.details, 2000)
    pref_date = parse_date(body.preferred_date) if body.preferred_date else None
    if body.preferred_date and not pref_date:
        errors["preferred_date"] = "Invalid date (use YYYY-MM-DD)"
    elif pref_date and pref_date < date.today().isoformat():
        errors["preferred_date"] = "Preferred date must be today or later"
    pref_time = None
    if body.preferred_time:
        m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", str(body.preferred_time).strip())
        if not m:
            errors["preferred_time"] = "Invalid time (use HH:MM)"
        else:
            pref_time = f"{int(m.group(1)):02d}:{m.group(2)}"
    if errors:
        raise HTTPException(status_code=422, detail={"message": "Validation failed", "fields": errors})
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO service_requests (patient_id, request_type, title, details, "
            "preferred_date, preferred_time) VALUES (?,?,?,?,?,?)",
            (patient["id"], rtype, title, details, pref_date, pref_time))
        rid = cur.lastrowid
        audit(conn, f"patient:{patient['id']}", "create", "service_request", rid,
              detail=json.dumps({"type": rtype, "title": title}, default=str))
        conn.commit()
        row = conn.execute("SELECT * FROM service_requests WHERE id = ?", (rid,)).fetchone()
        return dict(row)
    finally:
        conn.close()


@app.get("/api/portal/requests")
def portal_list_requests(request: Request, limit: int = 50):
    patient = get_current_patient(request)
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM service_requests WHERE patient_id = ? AND deleted_at IS NULL "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (patient["id"], min(200, max(1, limit)))).fetchall()
        return {"items": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.post("/api/portal/requests/{rid}/cancel")
def portal_cancel_request(rid: int, request: Request):
    patient = get_current_patient(request)
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM service_requests WHERE id = ? AND patient_id = ? AND deleted_at IS NULL",
            (rid, patient["id"])).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Request not found")
        if row["status"] not in ("pending", "accepted"):
            raise HTTPException(status_code=409,
                                detail=f"A {row['status']} request can no longer be cancelled")
        conn.execute("UPDATE service_requests SET status = 'cancelled', updated_at = ? WHERE id = ?",
                     (_now(), rid))
        audit(conn, f"patient:{patient['id']}", "cancel", "service_request", rid)
        conn.commit()
        return {"ok": True, "id": rid, "status": "cancelled"}
    finally:
        conn.close()


@app.post("/api/portal/appointments/{aid}/cancel")
def portal_cancel_appointment(aid: int, request: Request):
    patient = get_current_patient(request)
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM appointments WHERE id = ? AND patient_id = ? AND deleted_at IS NULL",
            (aid, patient["id"])).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Appointment not found")
        if row["status"] != "scheduled":
            raise HTTPException(status_code=409,
                                detail=f"A {row['status']} appointment can no longer be cancelled")
        conn.execute("UPDATE appointments SET status = 'cancelled', updated_at = ? WHERE id = ?",
                     (_now(), aid))
        audit(conn, f"patient:{patient['id']}", "cancel", "appointment", aid)
        conn.commit()
        return {"ok": True, "id": aid, "status": "cancelled"}
    finally:
        conn.close()


@app.get("/api/portal/invoices")
def portal_list_invoices(request: Request, limit: int = 50):
    patient = get_current_patient(request)
    conn = get_conn()
    try:
        pid = patient["id"]
        today = date.today().isoformat()
        rows = conn.execute(
            "SELECT * FROM invoices WHERE patient_id = ? AND deleted_at IS NULL "
            "ORDER BY issued_at DESC, id DESC LIMIT ?",
            (pid, min(200, max(1, limit)))).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            d["outstanding_eur"] = round(max(0.0, d["amount_eur"] - d["amount_paid_eur"]), 2)
            d["is_overdue"] = d["status"] in ("unpaid", "partial") and (d["due_at"] or "") < today
            items.append(d)
        outstanding = round(sum(i["outstanding_eur"] for i in items), 2)
        overdue_count = sum(1 for i in items if i["is_overdue"])
        return {"items": items, "total": len(items),
                "outstanding_eur": outstanding, "overdue_count": overdue_count}
    finally:
        conn.close()


@app.post("/api/portal/chat")
def portal_chat(body: ChatIn, request: Request):
    patient = get_current_patient(request)
    if not body.message or not body.message.strip():
        raise HTTPException(status_code=422, detail="Empty message")
    result = portal_chat_mod.portal_chat_turn(patient, body.message, body.history)
    conn = get_conn()
    try:
        audit(conn, f"patient:{patient['id']}", "chat", "chat", None,
              detail=json.dumps({"message": body.message[:500],
                                 "actions": [r.get("tool") for r in result.get("receipts", [])],
                                 "engine": result.get("engine")})[:2000])
        conn.commit()
    finally:
        conn.close()
    return result


# ---------- service requests (staff review queue) ----------

class RequestReviewIn(BaseModel):
    action: str
    note: str | None = None


class RequestScheduleIn(BaseModel):
    scheduled_at: str
    provider: str | None = None
    duration_min: int | None = None
    reason: str | None = None


@app.get("/api/requests")
def list_service_requests(request: Request, status: str = "", rtype: str = "",
                          patient_id: int = 0, limit: int = 100, offset: int = 0):
    get_current_user(request)
    conn = get_conn()
    try:
        deid = _deid(conn)
        where = ["t.deleted_at IS NULL"]
        args: list = []
        if status:
            where.append("t.status = ?")
            args.append(status.lower())
        if rtype:
            where.append("t.request_type = ?")
            args.append(rtype.lower())
        if patient_id:
            where.append("t.patient_id = ?")
            args.append(patient_id)
        clause = " AND ".join(where)
        total = conn.execute(
            f"SELECT COUNT(*) FROM service_requests t WHERE {clause}", args).fetchone()[0]
        rows = conn.execute(
            f"SELECT t.* FROM service_requests t WHERE {clause} "
            f"ORDER BY (t.status = 'pending') DESC, t.created_at DESC, t.id DESC "
            f"LIMIT ? OFFSET ?",
            args + [min(500, max(1, limit)), max(0, offset)]).fetchall()
        items = []
        for r in rows:
            d = dict(r)
            p = conn.execute("SELECT * FROM patients WHERE id = ?", (d["patient_id"],)).fetchone()
            if p:
                pd = patient_out(p, deid)
                d["patient_name"] = f"{pd['first_name']} {pd['last_name']}"
                d["patient_mrn"] = pd["mrn"]
            items.append(d)
        return {"items": items, "total": total}
    finally:
        conn.close()


def _get_request_or_404(conn, rid: int):
    row = conn.execute("SELECT * FROM service_requests WHERE id = ? AND deleted_at IS NULL",
                       (rid,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Request not found")
    return row


@app.post("/api/requests/{rid}/review")
def review_service_request(rid: int, body: RequestReviewIn, request: Request):
    user = require_roles(*ALL_ROLES)(request)
    action = str(body.action or "").strip().lower()
    if action not in ("accept", "reject", "fulfill"):
        raise HTTPException(status_code=422, detail="action must be accept/reject/fulfill")
    note = clean_text(body.note, 1000)
    conn = get_conn()
    try:
        row = _get_request_or_404(conn, rid)
        cur = row["status"]
        if action == "accept":
            if cur != "pending":
                raise HTTPException(status_code=409, detail=f"Only pending requests can be accepted (this is {cur})")
            new = "accepted"
        elif action == "reject":
            if cur not in ("pending", "accepted"):
                raise HTTPException(status_code=409, detail=f"A {cur} request cannot be rejected")
            new = "rejected"
        else:  # fulfill
            if cur not in ("accepted", "scheduled"):
                raise HTTPException(status_code=409, detail=f"A {cur} request cannot be fulfilled")
            new = "fulfilled"
        conn.execute(
            "UPDATE service_requests SET status = ?, staff_note = ?, reviewed_by = ?, "
            "reviewed_at = ?, updated_at = ? WHERE id = ?",
            (new, note, user["username"], _now(), _now(), rid))
        audit(conn, user["username"], "review", "service_request", rid,
              changes={"status": (cur, new)}, detail=note)
        conn.commit()
        return {"ok": True, "id": rid, "status": new}
    finally:
        conn.close()


@app.post("/api/requests/{rid}/schedule")
def schedule_service_request(rid: int, body: RequestScheduleIn, request: Request):
    """Turn an appointment request into a real appointment."""
    user = require_roles(*ALL_ROLES)(request)
    conn = get_conn()
    try:
        row = _get_request_or_404(conn, rid)
        if row["request_type"] != "appointment":
            raise HTTPException(status_code=422, detail="Only appointment requests can be scheduled")
        if row["status"] not in ("pending", "accepted"):
            raise HTTPException(status_code=409, detail=f"A {row['status']} request cannot be scheduled")
        when = parse_datetime(body.scheduled_at)
        if not when:
            raise HTTPException(status_code=422, detail="scheduled_at is required (YYYY-MM-DDTHH:MM)")
        duration = int(body.duration_min) if body.duration_min else 30
        provider = clean_text(body.provider, 200)
        conflict = _check_appt_conflicts(conn, provider, when, duration)
        if conflict:
            raise HTTPException(status_code=409, detail={
                "message": f"{conflict['provider']} already has an appointment at {conflict['scheduled_at']}",
                "conflict": conflict})
        cur = conn.execute(
            "INSERT INTO appointments (patient_id, provider, scheduled_at, duration_min, reason, "
            "status, created_by) VALUES (?,?,?,?,?, 'scheduled', ?)",
            (row["patient_id"], provider, when, duration,
             clean_text(body.reason, 1000) or row["title"], f"request:{user['username']}"))
        aid = cur.lastrowid
        conn.execute(
            "UPDATE service_requests SET status = 'scheduled', appointment_id = ?, reviewed_by = ?, "
            "reviewed_at = ?, updated_at = ? WHERE id = ?",
            (aid, user["username"], _now(), _now(), rid))
        audit(conn, user["username"], "schedule", "service_request", rid,
              detail=f"appointment #{aid} at {when} from request '{row['title']}'")
        conn.commit()
        return {"ok": True, "id": rid, "status": "scheduled", "appointment_id": aid,
                "scheduled_at": when}
    finally:
        conn.close()


# ---------------- Billing / invoices ----------------

BILLING_ROLES = ("admin", "reception")


def _invoice_out(d: dict, today: str) -> dict:
    d["outstanding_eur"] = round(max(0.0, d["amount_eur"] - d["amount_paid_eur"]), 2)
    d["is_overdue"] = d["status"] in ("unpaid", "partial") and (d["due_at"] or "") < today
    return d


@app.get("/api/invoices")
def list_invoices(request: Request, status: str = "", q: str = "", patient_id: int = 0,
                  limit: int = 100, offset: int = 0):
    get_current_user(request)
    conn = get_conn()
    try:
        deid = _deid(conn)
        today = date.today().isoformat()
        where = ["t.deleted_at IS NULL"]
        args: list = []
        if status == "overdue":
            where.append("t.status IN ('unpaid','partial') AND t.due_at < ?")
            args.append(today)
        elif status in ("unpaid", "partial", "paid"):
            where.append("t.status = ?")
            args.append(status)
        if patient_id:
            where.append("t.patient_id = ?")
            args.append(patient_id)
        if q:
            like = f"%{q}%"
            where.append("(t.invoice_number LIKE ? OR IFNULL(t.description, '') LIKE ? "
                         "OR p.first_name LIKE ? OR p.last_name LIKE ? OR p.mrn LIKE ?)")
            args += [like] * 5
        clause = " AND ".join(where)
        total = conn.execute(
            f"SELECT COUNT(*) FROM invoices t JOIN patients p ON p.id = t.patient_id "
            f"WHERE {clause}", args).fetchone()[0]
        rows = conn.execute(
            f"SELECT t.* FROM invoices t JOIN patients p ON p.id = t.patient_id WHERE {clause} "
            f"ORDER BY (t.status != 'paid') DESC, t.due_at DESC, t.id DESC "
            f"LIMIT ? OFFSET ?",
            args + [min(500, max(1, limit)), max(0, offset)]).fetchall()
        items = []
        for r in rows:
            d = _invoice_out(dict(r), today)
            p = conn.execute("SELECT * FROM patients WHERE id = ?", (d["patient_id"],)).fetchone()
            if p:
                pd = patient_out(p, deid)
                d["patient_name"] = f"{pd['first_name']} {pd['last_name']}"
                d["patient_mrn"] = pd["mrn"]
            items.append(d)
        s = conn.execute(
            "SELECT COALESCE(SUM(amount_eur - amount_paid_eur), 0) AS outstanding, "
            "SUM(CASE WHEN status IN ('unpaid','partial') AND due_at < ? THEN 1 ELSE 0 END) AS overdue_count, "
            "SUM(CASE WHEN status = 'paid' THEN 1 ELSE 0 END) AS paid_count "
            "FROM invoices WHERE deleted_at IS NULL", (today,)).fetchone()
        summary = {"outstanding_eur": round(float(s["outstanding"] or 0), 2),
                   "overdue_count": int(s["overdue_count"] or 0),
                   "paid_count": int(s["paid_count"] or 0)}
        return {"items": items, "total": total, "summary": summary}
    finally:
        conn.close()


@app.post("/api/invoices/{iid}/pay")
def pay_invoice(iid: int, request: Request, amount: float | None = None):
    user = require_roles(*BILLING_ROLES)(request)
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM invoices WHERE id = ? AND deleted_at IS NULL",
                           (iid,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Invoice not found")
        if row["status"] == "paid":
            raise HTTPException(status_code=409, detail="Invoice is already paid")
        outstanding = round(row["amount_eur"] - row["amount_paid_eur"], 2)
        if amount is None or amount >= outstanding:
            pay, new_status = outstanding, "paid"
        else:
            pay, new_status = round(amount, 2), "partial"
        if pay <= 0:
            raise HTTPException(status_code=422, detail="Payment amount must be positive")
        new_paid = round(row["amount_paid_eur"] + pay, 2)
        paid_at = _now() if new_status == "paid" else row["paid_at"]
        conn.execute(
            "UPDATE invoices SET amount_paid_eur = ?, status = ?, paid_at = ?, updated_at = ? "
            "WHERE id = ?", (new_paid, new_status, paid_at, _now(), iid))
        audit(conn, user["username"], "pay", "invoice", iid,
              changes={"status": (row["status"], new_status)},
              detail=f"paid EUR {pay:.2f} of invoice {row['invoice_number']}")
        conn.commit()
        return {"ok": True, "id": iid, "status": new_status,
                "amount_paid_eur": new_paid,
                "outstanding_eur": round(row["amount_eur"] - new_paid, 2)}
    finally:
        conn.close()


# ---------- static frontend ----------

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/portal")
@app.get("/portal/")
def portal_page():
    return FileResponse(str(STATIC_DIR / "portal.html"))
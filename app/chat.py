import json
import os
import re
from datetime import datetime, timedelta, timezone

import httpx

from .db import audit, get_conn
from .deidentify import is_deidentified, patient_out, pseudonym_for
from .sanitize import clean_text, parse_datetime

LLM_BASE_URL = os.environ.get("PMS_LLM_BASE_URL", "https://model.delllabs.local/api/qwen36/v1")
LLM_MODEL = os.environ.get("PMS_LLM_MODEL", "Qwen/Qwen3.6-35B-A3B")
LLM_API_KEY = os.environ.get("MODEL_API_KEY", "")
LLM_TIMEOUT = float(os.environ.get("PMS_LLM_TIMEOUT", "75"))
LLM_MAX_TOKENS = int(os.environ.get("PMS_LLM_MAX_TOKENS", "3000"))
# The Qwen3 reasoning model can ramble (30k+ chars of chain-of-thought), which
# exhausts max_tokens and yields a null content field — the assistant would then
# silently fall back. Disable thinking by default for fast, reliable JSON; set
# PMS_LLM_THINKING=true to re-enable reasoning.
LLM_THINKING = os.environ.get("PMS_LLM_THINKING", "false").strip().lower() in ("1", "true", "yes", "on")

SYSTEM_PROMPT = """You are "Care Assist", the scheduling and results assistant inside a Patient Management System (PMS) for a hospital group.
You help clinic staff (reception, clinicians, admins) to:
- find patients
- book, reschedule, cancel and list appointments
- retrieve lab/test results and explain them in plain language

Respond ONLY with one JSON object, no markdown fences, shaped exactly like:
{"reply": "<short message to the user; empty string if you must call tools first>", "actions": [ ...zero or more... ]}

Available actions (call them in order; you will receive their results):
{"tool": "find_patient", "query": "<name fragment or MRN>"}
{"tool": "list_appointments", "patient": "<name fragment or MRN, optional>", "date": "<YYYY-MM-DD | today | upcoming, optional>", "status": "<optional>"}
{"tool": "book_appointment", "patient": "<name fragment or MRN>", "provider": "<clinician name, optional>", "datetime": "<YYYY-MM-DDTHH:MM 24h>", "reason": "<short>", "duration_min": <int, default 30>}
{"tool": "reschedule_appointment", "appointment_id": <int>, "datetime": "<YYYY-MM-DDTHH:MM>"}
{"tool": "cancel_appointment", "appointment_id": <int>, "reason": "<optional>"}
{"tool": "get_labs", "patient": "<name fragment or MRN>", "test": "<optional test-name filter>"}

Rules:
- Resolve patients with find_patient first when the name is not obviously unique; if several candidates come back, ask the user to pick (put the candidates in your reply).
- If a booking lacks a date/time, propose the next sensible weekday slot (09:00-16:30) and say you assumed it, OR ask — prefer asking when the user mentioned "next week" style vagueness.
- Never invent patient data, IDs or results. Only rely on tool observations.
- When explaining labs: state value, unit, reference range, whether it is in range, and one plain-language sentence per abnormal result. Add: "This is informational, not a diagnosis — please review with the treating clinician."
- Keep replies under 110 words. Be warm, concise, professional.
- If the request is outside scheduling/labs/patients, politely say what you can help with.
"""

LAB_GLOSSARY = {
    "hemoglobin": "carries oxygen in blood; low values suggest anaemia.",
    "wbc": "white blood cells; high values can signal infection or inflammation.",
    "platelets": "help blood clotting; abnormal levels affect bleeding or clotting risk.",
    "glucose": "blood sugar; high values may indicate diabetes or pre-diabetes.",
    "hba1c": "average blood sugar over ~3 months; >=6.5% suggests diabetes.",
    "ldl": "'bad' cholesterol; high levels raise cardiovascular risk.",
    "hdl": "'good' cholesterol; higher is generally protective.",
    "cholesterol": "blood fat; elevated totals increase cardiovascular risk.",
    "triglycerides": "blood fat; high levels link to metabolic and cardiac risk.",
    "creatinine": "kidney waste product; high values suggest reduced kidney function.",
    "egfr": "estimated glomerular filtration rate; a kidney-function measure — lower numbers mean weaker filtration.",
    "tsh": "thyroid hormone regulator; high suggests underactive thyroid, low suggests overactive.",
    "vitamin d": "bone health vitamin; low levels are very common and usually treatable.",
    "inr": "blood thickness measure for people on warfarin; target range is set by the clinic.",
    "bilirubin": "liver/blood marker; high values can indicate liver or bile-duct problems.",
    "alt": "liver enzyme; high values suggest liver inflammation.",
    "ast": "liver/muscle enzyme; high values suggest tissue or liver stress.",
    "sodium": "main blood salt; abnormal levels affect nerves, heart and hydration.",
    "potassium": "blood electrolyte critical for heart rhythm; both high and low are urgent.",
    "crp": "inflammation marker; high values indicate active inflammation or infection.",
}


def call_llm(messages: list[dict], timeout: float | None = None) -> str | None:
    if not LLM_API_KEY:
        return None
    try:
        resp = httpx.post(
            f"{LLM_BASE_URL.rstrip('/')}/chat/completions",
            headers={"x-api-key": LLM_API_KEY, "Authorization": f"Bearer {LLM_API_KEY}"},
            json={"model": LLM_MODEL, "messages": messages, "temperature": 0.2,
                  "max_tokens": LLM_MAX_TOKENS,
                  "chat_template_kwargs": {"enable_thinking": LLM_THINKING}},
            timeout=timeout or LLM_TIMEOUT,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]
    except Exception:
        return None


def extract_json(text: str) -> dict | None:
    if not text:
        return None
    text = text.strip()
    for candidate in (text,):
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except (json.JSONDecodeError, ValueError):
            pass
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                return obj
        except (json.JSONDecodeError, ValueError):
            pass
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start:i + 1])
                        if isinstance(obj, dict) and ("actions" in obj or "reply" in obj or "tool" in obj):
                            return obj
                    except (json.JSONDecodeError, ValueError):
                        pass
                    break
        start = text.find("{", start + 1)
    return None


def _resolve_patients(conn, query: str, limit: int = 5) -> list[dict]:
    q = f"%{query.strip().lower()}%"
    rows = conn.execute(
        "SELECT * FROM patients WHERE deleted_at IS NULL AND ("
        "lower(mrn) = lower(?) OR lower(first_name) || ' ' || lower(last_name) LIKE ? "
        "OR lower(last_name) LIKE ? OR lower(first_name) LIKE ?) "
        "ORDER BY last_name, first_name LIMIT ?",
        (query.strip(), q, q, q, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def _patient_brief(conn, row: dict, deid: bool) -> dict:
    out = patient_out(row, deid)
    for k in ("dob", "phone", "email", "address", "allergies", "notes", "insurance", "created_at", "updated_at"):
        out.pop(k, None)
    return out


def act_find_patient(conn, user, params, deid) -> dict:
    query = clean_text(params.get("query"), 120)
    if not query:
        return {"ok": False, "error": "find_patient needs a query"}
    matches = _resolve_patients(conn, query)
    if not matches:
        return {"ok": True, "matches": [], "note": "No patient matched that query."}
    return {"ok": True, "matches": [_patient_brief(conn, m, deid) for m in matches]}


def act_list_appointments(conn, user, params, deid) -> dict:
    sql = ("SELECT a.*, p.first_name, p.last_name, p.mrn, p.id AS pid FROM appointments a "
           "JOIN patients p ON p.id = a.patient_id "
           "WHERE a.deleted_at IS NULL AND p.deleted_at IS NULL")
    args = []
    if params.get("patient"):
        matches = _resolve_patients(conn, str(params["patient"]), limit=1)
        if not matches:
            return {"ok": True, "appointments": [], "note": "No patient matched."}
        sql += " AND a.patient_id = ?"
        args.append(matches[0]["id"])
    if params.get("status"):
        sql += " AND a.status = ?"
        args.append(str(params["status"]).strip().lower())
    date_filter = str(params.get("date") or "").strip().lower()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if date_filter == "today":
        sql += " AND date(a.scheduled_at) = date('now')"
    elif date_filter == "upcoming" or not date_filter:
        sql += " AND a.scheduled_at >= ?"
        args.append(now.strftime("%Y-%m-%dT%H:%M"))
    else:
        d = parse_datetime(date_filter + "T00:00") if re.match(r"^\d{4}-\d{2}-\d{2}$", date_filter) else None
        if d:
            sql += " AND date(a.scheduled_at) = ?"
            args.append(d)
    sql += " ORDER BY a.scheduled_at DESC LIMIT 20" if date_filter in ("", "upcoming") else \
           " ORDER BY a.scheduled_at LIMIT 20"
    rows = conn.execute(sql, args).fetchall()
    appts = []
    for r in rows:
        d = dict(r)
        p = {"id": d.pop("pid"), "first_name": d.pop("first_name"), "last_name": d.pop("last_name"), "mrn": d.pop("mrn")}
        d["patient"] = _patient_brief(conn, p, deid)
        for k in ("created_at", "updated_at", "notes", "checked_in_at", "seen_at", "external_id", "created_by"):
            d.pop(k, None)
        appts.append(d)
    return {"ok": True, "appointments": appts}


def _find_or_none(conn, params, deid):
    if params.get("patient_id"):
        row = conn.execute("SELECT * FROM patients WHERE id=? AND deleted_at IS NULL",
                           (int(params["patient_id"]),)).fetchone()
        return (dict(row), None) if row else (None, {"ok": False, "error": "patient not found"})
    query = clean_text(params.get("patient"), 120)
    if not query:
        return None, {"ok": False, "error": "need a patient name/MRN or patient_id"}
    matches = _resolve_patients(conn, query)
    if len(matches) == 1:
        return matches[0], None
    if not matches:
        return None, {"ok": False, "error": f"No patient matches {query!r}"}
    return None, {"ok": False, "error": "Multiple patients match; ask the user to choose",
                  "candidates": [_patient_brief(conn, m, deid) for m in matches]}


def act_book_appointment(conn, user, params, deid) -> dict:
    patient, err = _find_or_none(conn, params, deid)
    if err:
        return err
    dt = parse_datetime(params.get("datetime"))
    if not dt:
        return {"ok": False, "error": f"Unparseable datetime {params.get('datetime')!r}; use YYYY-MM-DDTHH:MM"}
    when = datetime.fromisoformat(dt)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if when < now - timedelta(minutes=15):
        return {"ok": False, "error": "Cannot book in the past; pick a future slot"}
    duration = params.get("duration_min") or 30
    try:
        duration = max(5, min(480, int(duration)))
    except (TypeError, ValueError):
        duration = 30
    provider = clean_text(params.get("provider"), 200)
    if provider:
        conflicts = conn.execute(
            "SELECT scheduled_at, duration_min, provider FROM appointments "
            "WHERE deleted_at IS NULL AND status IN ('scheduled','checked_in') "
            "AND lower(provider) = lower(?) "
            "AND datetime(scheduled_at) < datetime(?, ?) "
            "AND datetime(scheduled_at, '+' || COALESCE(duration_min, 30) || ' minutes') > datetime(?, ?)",
            (provider, dt, f"+{int(duration) + 10} minutes", dt, "-10 minutes")).fetchall()
        if conflicts:
            c = conflicts[0]
            return {"ok": False, "error": f"{provider} already has an appointment at {c['scheduled_at']}",
                    "conflict": dict(c)}
    cur = conn.execute(
        "INSERT INTO appointments (patient_id, provider, scheduled_at, duration_min, reason, status, created_by) "
        "VALUES (?,?,?,?,?, 'scheduled', ?)",
        (patient["id"], provider, dt, duration, clean_text(params.get("reason"), 500),
         f"chat:{user['username']}"),
    )
    audit(conn, user["username"], "create", "appointment", cur.lastrowid,
          detail=f"booked via chat: {json.dumps(params, default=str)}")
    conn.commit()
    pinfo = patient_out(patient, deid)
    return {"ok": True, "appointment_id": cur.lastrowid,
            "patient": f"{pinfo['first_name']} {pinfo['last_name']}",
            "scheduled_at": dt, "provider": provider, "duration_min": duration}


def _get_appointment(conn, params):
    aid = params.get("appointment_id")
    if aid is None:
        return None, {"ok": False, "error": "appointment_id required"}
    row = conn.execute(
        "SELECT a.*, p.first_name, p.last_name FROM appointments a JOIN patients p ON p.id=a.patient_id "
        "WHERE a.id=? AND a.deleted_at IS NULL", (int(aid),)).fetchone()
    return (dict(row) if row else None), ({} if row else {"ok": False, "error": f"No appointment #{aid}"})


def act_reschedule_appointment(conn, user, params, deid) -> dict:
    appt, err = _get_appointment(conn, params)
    if not appt:
        return err
    if appt["status"] not in ("scheduled", "checked_in"):
        return {"ok": False, "error": f"Appointment is {appt['status']}; cannot reschedule"}
    dt = parse_datetime(params.get("datetime"))
    if not dt:
        return {"ok": False, "error": "Unparseable new datetime"}
    old = appt["scheduled_at"]
    conn.execute("UPDATE appointments SET scheduled_at=?, updated_at=? WHERE id=?",
                 (dt, datetime.now(timezone.utc).isoformat(timespec="seconds"), appt["id"]))
    audit(conn, user["username"], "update", "appointment", appt["id"],
          changes={"scheduled_at": (old, dt)}, detail="rescheduled via chat")
    conn.commit()
    return {"ok": True, "appointment_id": appt["id"], "old": old, "new": dt}


def act_cancel_appointment(conn, user, params, deid) -> dict:
    appt, err = _get_appointment(conn, params)
    if not appt:
        return err
    if appt["status"] in ("cancelled", "completed"):
        return {"ok": False, "error": f"Appointment is already {appt['status']}"}
    reason = clean_text(params.get("reason"), 500)
    conn.execute("UPDATE appointments SET status='cancelled', notes=?, updated_at=? WHERE id=?",
                 (reason or appt["notes"], datetime.now(timezone.utc).isoformat(timespec="seconds"), appt["id"]))
    audit(conn, user["username"], "update", "appointment", appt["id"],
          changes={"status": (appt["status"], "cancelled")}, detail="cancelled via chat")
    conn.commit()
    return {"ok": True, "appointment_id": appt["id"], "cancelled": True}


def act_get_labs(conn, user, params, deid) -> dict:
    patient, err = _find_or_none(conn, params, deid)
    if err:
        return err
    sql = ("SELECT test_name, test_code, value, value_text, unit, ref_low, ref_high, abnormal, "
           "collected_at, resulted_at, status, note FROM lab_results "
           "WHERE patient_id=? AND deleted_at IS NULL")
    args = [patient["id"]]
    if params.get("test"):
        sql += " AND lower(test_name) LIKE ?"
        args.append(f"%{str(params['test']).strip().lower()}%")
    sql += " ORDER BY COALESCE(resulted_at, collected_at) DESC LIMIT 25"
    rows = conn.execute(sql, args).fetchall()
    pinfo = patient_out(patient, deid)
    return {"ok": True,
            "patient": f"{pinfo['first_name']} {pinfo['last_name']}",
            "patient_id": patient["id"],
            "results": [dict(r) for r in rows]}


ACTIONS = {
    "find_patient": act_find_patient,
    "list_appointments": act_list_appointments,
    "book_appointment": act_book_appointment,
    "reschedule_appointment": act_reschedule_appointment,
    "cancel_appointment": act_cancel_appointment,
    "get_labs": act_get_labs,
}


def execute_actions(conn, user, actions: list, deid: bool) -> list[dict]:
    receipts = []
    for action in (actions or [])[:6]:
        if not isinstance(action, dict) or action.get("tool") not in ACTIONS:
            receipts.append({"ok": False, "error": f"Unknown or malformed action: {action!r}"})
            continue
        try:
            result = ACTIONS[action["tool"]](conn, user, action, deid)
        except Exception as exc:
            result = {"ok": False, "error": f"Action failed: {exc}"}
        result.setdefault("tool", action["tool"])
        receipts.append(result)
    return receipts


def build_context(conn, user) -> str:
    deid = is_deidentified(conn)
    total = conn.execute("SELECT COUNT(*) FROM patients WHERE deleted_at IS NULL").fetchone()[0]
    upcoming = conn.execute(
        "SELECT COUNT(*) FROM appointments WHERE deleted_at IS NULL AND status IN ('scheduled','checked_in') "
        "AND scheduled_at >= datetime('now')").fetchone()[0]
    abnormal = conn.execute("SELECT COUNT(*) FROM lab_results WHERE deleted_at IS NULL AND abnormal=1").fetchone()[0]
    lines = [
        f"Today is {datetime.now():%A, %B %d, %Y}. Resolve relative dates ('next Tuesday', 'tomorrow') "
        "against this date — never invent dates.",
        f"Staff member: {user['full_name']} (role: {user['role']}).",
        f"Database: {total} patients, {upcoming} upcoming appointments, {abnormal} abnormal lab results on file.",
    ]
    if deid:
        lines.append("De-identified mode is ON: patient names shown are stable pseudonyms; never try to reveal real identities.")
    lines.append("Use tools to look things up; do not guess patient data.")
    return "\n".join(lines)


def _explain_lab_template(result: dict) -> str:
    lines = [f"Lab results for {result.get('patient', 'patient')} (informational, not a diagnosis):"]
    for r in result.get("results", [])[:10]:
        name = r.get("test_name") or "test"
        if r.get("value") is not None:
            rng = ""
            if r.get("ref_low") is not None and r.get("ref_high") is not None:
                rng = f" (reference {r['ref_low']}–{r['ref_high']} {r.get('unit') or ''})"
            state = "ABNORMAL" if r.get("abnormal") == 1 else ("normal" if r.get("abnormal") == 0 else "")
            lines.append(f"- {name}: {r['value']} {r.get('unit') or ''}{rng} {state}".strip())
            gloss = next((v for k, v in LAB_GLOSSARY.items() if k in name.lower()), None)
            if gloss and r.get("abnormal") == 1:
                lines.append(f"  {name.capitalize()}: {gloss}")
        elif r.get("value_text"):
            lines.append(f"- {name}: {r['value_text']}")
    if len(lines) == 1:
        lines.append("No results on file for this patient" + ("" if not result.get("results") else "."))
    lines.append("Please review with the treating clinician.")
    return "\n".join(lines)


def fallback_turn(conn, user, message: str, deid: bool) -> dict:
    """Rule-based assistant used when the LLM is unavailable or unparseable."""
    msg = message.lower()
    receipts = []
    reply = None

    m = re.search(r"(?:book|schedule|make)\b.*?(?:with\s+(?:dr\.?\s+)?[\w'\-]+)?", msg)
    if ("book" in msg or "schedule" in msg or "appointment" in msg) and re.search(r"\d{4}-\d{2}-\d{2}|\d{1,2}:\d{2}", msg):
        receipts.append({"tool": "note", "ok": False,
                         "error": "Automatic booking fallback needs an explicit patient, date and time; "
                                  "the AI assistant is currently unavailable."})
        reply = ("I can help with scheduling, but my language model is unavailable right now, so I can't "
                 "parse free-text bookings. Please use the Appointments page, or retry in a moment.")
    elif "cancel" in msg:
        mid = re.search(r"#?(\d{1,7})", msg)
        if mid:
            receipts = execute_actions(conn, user, [{"tool": "cancel_appointment",
                                                      "appointment_id": int(mid.group(1))}], deid)
            r0 = receipts[0]
            reply = (f"Cancelled appointment #{mid.group(1)}." if r0.get("ok")
                     else f"I couldn't cancel that: {r0.get('error')}")
        else:
            reply = "Which appointment should I cancel? Give me its number (e.g. 'cancel appointment 123')."
    elif any(k in msg for k in ("lab", "result", "blood", "test")):
        name_m = re.search(r"(?:for|results? of|labs? for)\s+([a-z'\-\. ]{3,60})", msg)
        if name_m:
            receipts = execute_actions(conn, user, [{"tool": "get_labs", "patient": name_m.group(1).strip()}], deid)
            r0 = receipts[0]
            reply = _explain_lab_template(r0) if r0.get("ok") else f"I couldn't fetch labs: {r0.get('error')}"
        else:
            reply = "Which patient's results should I explain? Give me a name or MRN."
    elif "appointment" in msg or "schedule" in msg:
        receipts = execute_actions(conn, user, [{"tool": "list_appointments", "date": "upcoming"}], deid)
        r0 = receipts[0] if receipts else {}
        appts = r0.get("appointments", [])
        if appts:
            lines = [f"Upcoming appointments ({len(appts)}):"]
            for a in appts[:8]:
                p = a.get("patient", {})
                lines.append(f"- #{a['id']} {p.get('first_name','')} {p.get('last_name','')} — "
                             f"{a['scheduled_at']} with {a.get('provider') or 'any'} ({a['status']})")
            reply = "\n".join(lines)
        else:
            reply = "No upcoming appointments on file."
    else:
        reply = ("Hi! I'm Care Assist. I can book, reschedule, cancel or list appointments, find patients, "
                 "and explain lab results. What do you need?")
    return {"reply": reply, "receipts": receipts, "engine": "fallback"}


def chat_turn(user: dict, message: str, history: list | None = None) -> dict:
    message = clean_text(message, 4000) or ""
    conn = get_conn()
    try:
        deid = is_deidentified(conn)
        clean_history = []
        for h in (history or [])[-6:]:
            role = h.get("role") if h.get("role") in ("user", "assistant") else "user"
            content = clean_text(h.get("content"), 4000)
            if content:
                clean_history.append({"role": role, "content": content})

        # The model API requires a single leading system message, so fold the
        # static prompt and the live user context into one.
        system_content = SYSTEM_PROMPT + "\n\n--- Current context ---\n" + build_context(conn, user)

        messages = [
            {"role": "system", "content": system_content},
            *clean_history,
            {"role": "user", "content": message},
        ]

        # Multi-round tool loop: after each round the model sees the tool results
        # and may call more tools or write the final reply (max 3 rounds).
        all_receipts: list[dict] = []
        final_reply = ""
        for round_no in range(3):
            raw = call_llm(messages, timeout=75 if round_no == 0 else 45)
            parsed = extract_json(raw) if raw else None
            if parsed is None:
                if round_no == 0 and not all_receipts:
                    result = fallback_turn(conn, user, message, deid)
                    result["llm_error"] = bool(raw)
                    return result
                break
            actions = [a for a in (parsed.get("actions") or []) if isinstance(a, dict)]
            receipts = execute_actions(conn, user, actions, deid) if actions else []
            all_receipts.extend(receipts)
            reply = clean_text(parsed.get("reply"), 4000) or ""
            if not actions:
                final_reply = reply or final_reply
                break
            problems = [r for r in receipts if not r.get("ok")]
            hint = ("\nSome actions failed — explain briefly what went wrong." if problems else
                    "\nContinue if more actions are needed, otherwise write the final short reply "
                    "to the user now (JSON with reply and empty actions).")
            messages = [*messages,
                        {"role": "assistant", "content": json.dumps({"reply": reply, "actions": actions})},
                        {"role": "user", "content": "Tool results: " + json.dumps(receipts, default=str) + hint}]

        problems = [r for r in all_receipts if not r.get("ok")]
        if not final_reply:
            if all_receipts and not problems:
                final_reply = _summarize_receipts(all_receipts)
            elif problems:
                err_texts = [r.get("error", "failed") for r in problems]
                final_reply = "I couldn't complete that: " + "; ".join(err_texts)[:400]
            else:
                final_reply = ("I can help with appointments, lab results and finding patients. "
                               "What do you need?")
        return {"reply": final_reply, "receipts": all_receipts, "engine": "llm"}
    finally:
        conn.close()


def _summarize_receipts(receipts: list[dict]) -> str:
    parts = []
    for r in receipts:
        tool = r.get("tool")
        if tool == "book_appointment" and r.get("ok"):
            parts.append(f"Booked {r['patient']} for {r['scheduled_at']}"
                         + (f" with {r['provider']}" if r.get("provider") else "") + ".")
        elif tool == "cancel_appointment" and r.get("ok"):
            parts.append(f"Cancelled appointment #{r['appointment_id']}.")
        elif tool == "reschedule_appointment" and r.get("ok"):
            parts.append(f"Moved appointment #{r['appointment_id']} to {r['new']}.")
        elif tool == "get_labs" and r.get("ok"):
            parts.append(_explain_lab_template(r))
    return " ".join(parts) if parts else "Done."
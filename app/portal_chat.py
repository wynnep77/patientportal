"""Patient-portal chat assistant.

A patient-facing companion to the staff "Care Assist" chat. It helps a signed-in
patient with the services they can request, submitting and tracking those
requests, cancelling a pending one, viewing their upcoming appointments, and
answering general questions about using the portal.

Every tool is scoped to the authenticated patient — the assistant can never see
or act on another patient's records (the patient id always comes from the
session, never from the model). It reuses the LLM plumbing in ``app.chat`` and
falls back to a rule-based engine when no model is configured or the model
output can't be parsed.
"""
import json
import re
from datetime import date

from .chat import call_llm, extract_json
from .db import audit, get_conn
from .deidentify import is_deidentified
from .sanitize import clean_text, parse_date

# Service catalogue — the portal's request types and their plain-language help.
SERVICES = {
    "appointment": "Request an appointment — check-up, follow-up, vaccination, smear, etc.",
    "refill": "Request a repeat prescription or medication refill.",
    "lab_test": "Request a blood or other laboratory test.",
    "document": "Request a medical document — fit note, referral letter, medical report, or a letter for your employer or insurer.",
    "transport": "Request assisted transport to or from an appointment.",
    "other": "Something else — describe it and we'll route it to the right team.",
}
REQUEST_TYPES = tuple(SERVICES)

PATIENT_SYSTEM_PROMPT = """You are "Care Assist", the friendly assistant built into a hospital group's patient portal.
You are talking to ONE signed-in patient. You help them with:
- the services they can request (appointments, prescription refills, lab tests, documents, transport, other)
- submitting a new service request
- checking the status of their existing requests, and cancelling a pending one
- seeing their upcoming appointments, and cancelling one they can no longer attend
- general questions about using the portal and about the clinic's services

Respond ONLY with one JSON object, no markdown fences, shaped exactly like:
{"reply": "<short message to the patient; empty string if you must call tools first>", "actions": [ ...zero or more... ]}

Available actions (call them in order; you will receive their results):
{"tool": "list_services"}
{"tool": "create_request", "request_type": "one of: appointment, refill, lab_test, document, transport, other", "title": "<short summary>", "details": "<optional extra info>", "preferred_date": "<YYYY-MM-DD, optional>", "preferred_time": "<HH:MM, optional>"}
{"tool": "list_my_requests"}
{"tool": "cancel_request", "request_id": <int>}
{"tool": "my_appointments"}
{"tool": "cancel_appointment", "appointment_id": <int>}

Rules:
- Every action applies to THIS patient only. You never see, discuss, or act on anyone else's records.
- Never invent request IDs, appointment times, prices, or clinic policies. Only rely on tool results.
- To submit a request you need a request_type and a short title. If the intent is clear, call create_request; if the type is genuinely ambiguous, ask one short clarifying question first.
- Dates: the current date is given in the context — resolve relative dates ("next Tuesday", "tomorrow") against it and pass the resolved YYYY-MM-DD as preferred_date. Never guess a date. If the patient asks for a date in the past, ask for a future date instead.
- A request is a request, not a confirmed booking — do not promise a specific appointment slot; say the team will confirm.
- Cancelling: patients often say "appointment" when they mean a pending service request. The context lists this patient's open requests and upcoming appointments with their ids — it is current, so you can usually act on it directly. If exactly ONE record matches what the patient named (e.g. they say "physio" and only one open request is physio-related, or they say "appointment" but have no upcoming appointments), call cancel_request / cancel_appointment with that id in the SAME turn — do NOT ask for confirmation when the match is unique. Call list_my_requests / my_appointments first only if the conversation may have changed the data or nothing in the context matches. Only ask which one when TWO OR MORE records match equally well. Never cancel a record the patient did not name.
  Example — patient: "cancel my physio appointment"; context shows open requests #2 "Physio appointment for back pain" (pending) and #1 "Annual check-up" (pending), no upcoming appointments → call {"tool": "cancel_request", "request_id": 2} now and reply: "Done — I've cancelled your physiotherapy request #2. Your Annual check-up request is still open."
- You cannot book or confirm appointment slots yourself. If the patient wants to schedule or reschedule something, say the care team confirms slots, offer to submit an appointment request, and call create_request once they agree (or immediately if their intent is already explicit).
- Medical/general questions: give safe, general information only. Never diagnose or advise treatment. For anything clinical, tell them to contact their clinic or GP. For clinic specifics you don't have (opening hours, costs, wait times), say you don't know and point them to reception.
- Keep replies under 110 words. Warm, concise, professional. You may use the patient's first name.
"""


def build_context(conn, patient: dict) -> str:
    pid = patient["id"]
    open_rows = conn.execute(
        "SELECT id, request_type, title, status, preferred_date FROM service_requests "
        "WHERE patient_id=? AND deleted_at IS NULL AND status IN ('pending','accepted') "
        "ORDER BY id DESC LIMIT 10", (pid,)).fetchall()
    appt_rows = conn.execute(
        "SELECT id, scheduled_at, provider, status FROM appointments "
        "WHERE patient_id=? AND deleted_at IS NULL AND status IN ('scheduled','checked_in') "
        "ORDER BY scheduled_at LIMIT 10", (pid,)).fetchall()
    lines = [
        f"Today is {date.today():%A, %B %d, %Y}. Resolve relative dates ('next Tuesday', 'tomorrow') "
        "against this date — never invent dates.",
        f"You are speaking with {patient.get('first_name', '')} {patient.get('last_name', '')} "
        f"(MRN {patient.get('mrn', '')}).".strip(),
        f"They have {len(open_rows)} open request(s) and {len(appt_rows)} upcoming appointment(s).",
    ]
    if open_rows:
        lines.append("Open requests (#id · type · title · status · preferred date):")
        lines.extend(
            f"  #{r['id']} · {r['request_type']} · {r['title']} · {r['status']}"
            + (f" · {r['preferred_date']}" if r["preferred_date"] else "")
            for r in open_rows)
    if appt_rows:
        lines.append("Upcoming appointments (#id · when · provider · status):")
        lines.extend(
            f"  #{r['id']} · {r['scheduled_at']} · {r['provider'] or 'TBC'} · {r['status']}"
            for r in appt_rows)
    lines.append("Services they can request: " + "; ".join(f"{k} = {v}" for k, v in SERVICES.items()))
    lines.append("Act only on this patient's own account. Use tools to read real data; never guess. "
                 "The lists above are current as of this message — you may act on them directly "
                 "(e.g. cancel by id); re-list with tools only if the conversation may have changed things.")
    if is_deidentified(conn):
        lines.append("De-identified mode is ON; refer to the patient generically and never try to reveal real identities.")
    return "\n".join(lines)


# ---------------- patient-scoped tools ----------------

def _validate_request(params: dict):
    rtype = str(params.get("request_type") or "").strip().lower()
    errors: dict = {}
    if rtype not in SERVICES:
        errors["request_type"] = f"Must be one of: {', '.join(SERVICES)}"
    title = clean_text(params.get("title"), 200)
    if not title:
        errors["title"] = "A short title/summary is required"
    details = clean_text(params.get("details"), 2000) or None
    pref_date = None
    if params.get("preferred_date"):
        pref_date = parse_date(str(params["preferred_date"]))
        if not pref_date:
            errors["preferred_date"] = "Invalid date (use YYYY-MM-DD)"
        elif pref_date < date.today().isoformat():
            errors["preferred_date"] = "Preferred date is in the past — choose today or a later date"
    pref_time = None
    if params.get("preferred_time"):
        m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", str(params["preferred_time"]).strip())
        if not m:
            errors["preferred_time"] = "Invalid time (use HH:MM)"
        else:
            pref_time = f"{int(m.group(1)):02d}:{m.group(2)}"
    return rtype, title, details, pref_date, pref_time, errors


def act_list_services(conn, patient, params):
    return {"ok": True,
            "services": [{"type": k, "description": v} for k, v in SERVICES.items()]}


def act_create_request(conn, patient, params):
    rtype, title, details, pref_date, pref_time, errors = _validate_request(params)
    if errors:
        return {"ok": False, "error": "Validation failed", "fields": errors}
    cur = conn.execute(
        "INSERT INTO service_requests (patient_id, request_type, title, details, "
        "preferred_date, preferred_time) VALUES (?,?,?,?,?,?)",
        (patient["id"], rtype, title, details, pref_date, pref_time))
    rid = cur.lastrowid
    audit(conn, f"patient:{patient['id']}", "create", "service_request", rid,
          detail=f"created via portal chat: {json.dumps(params, default=str)}")
    conn.commit()
    row = conn.execute("SELECT status FROM service_requests WHERE id=?", (rid,)).fetchone()
    return {"ok": True, "request_id": rid, "request_type": rtype, "title": title,
            "status": row["status"], "preferred_date": pref_date, "preferred_time": pref_time}


def act_list_my_requests(conn, patient, params):
    rows = conn.execute(
        "SELECT id, request_type, title, status, preferred_date, preferred_time, created_at, staff_note "
        "FROM service_requests WHERE patient_id=? AND deleted_at IS NULL "
        "ORDER BY created_at DESC, id DESC LIMIT 20", (patient["id"],)).fetchall()
    return {"ok": True, "requests": [dict(r) for r in rows]}


def act_cancel_request(conn, patient, params):
    rid = params.get("request_id")
    if rid is None:
        return {"ok": False, "error": "request_id is required"}
    try:
        rid = int(rid)
    except (TypeError, ValueError):
        return {"ok": False, "error": "request_id must be a number"}
    row = conn.execute(
        "SELECT id, status FROM service_requests WHERE id=? AND patient_id=? AND deleted_at IS NULL",
        (rid, patient["id"])).fetchone()
    if row is None:
        return {"ok": False, "error": "You don't have a request with that number"}
    if row["status"] not in ("pending", "accepted"):
        return {"ok": False, "error": f"That request is already {row['status']} and can't be cancelled"}
    conn.execute("UPDATE service_requests SET status='cancelled', updated_at=datetime('now') WHERE id=?",
                 (row["id"],))
    audit(conn, f"patient:{patient['id']}", "cancel", "service_request", row["id"],
          detail="cancelled via portal chat")
    conn.commit()
    return {"ok": True, "request_id": row["id"], "status": "cancelled"}


def act_cancel_appointment(conn, patient, params):
    aid = params.get("appointment_id")
    if aid is None:
        return {"ok": False, "error": "appointment_id is required"}
    try:
        aid = int(aid)
    except (TypeError, ValueError):
        return {"ok": False, "error": "appointment_id must be a number"}
    row = conn.execute(
        "SELECT id, scheduled_at, status FROM appointments WHERE id=? AND patient_id=? AND deleted_at IS NULL",
        (aid, patient["id"])).fetchone()
    if row is None:
        return {"ok": False, "error": "You don't have an appointment with that number"}
    if row["status"] != "scheduled":
        return {"ok": False, "error": f"That appointment is {row['status']} and can't be cancelled"}
    conn.execute("UPDATE appointments SET status='cancelled', updated_at=datetime('now') WHERE id=?",
                 (row["id"],))
    audit(conn, f"patient:{patient['id']}", "cancel", "appointment", row["id"],
          detail="cancelled via portal chat")
    conn.commit()
    return {"ok": True, "appointment_id": row["id"], "scheduled_at": row["scheduled_at"],
            "status": "cancelled"}


def act_my_appointments(conn, patient, params):
    rows = conn.execute(
        "SELECT id, scheduled_at, provider, department, reason, status FROM appointments "
        "WHERE patient_id=? AND deleted_at IS NULL AND status IN ('scheduled','checked_in') "
        "ORDER BY scheduled_at LIMIT 10", (patient["id"],)).fetchall()
    return {"ok": True, "appointments": [dict(r) for r in rows]}


ACTIONS = {
    "list_services": act_list_services,
    "create_request": act_create_request,
    "list_my_requests": act_list_my_requests,
    "cancel_request": act_cancel_request,
    "my_appointments": act_my_appointments,
    "cancel_appointment": act_cancel_appointment,
}


def execute_actions(conn, patient, actions: list) -> list[dict]:
    receipts = []
    for action in (actions or [])[:6]:
        if not isinstance(action, dict) or action.get("tool") not in ACTIONS:
            receipts.append({"ok": False, "error": f"Unknown or malformed action: {action!r}"})
            continue
        try:
            result = ACTIONS[action["tool"]](conn, patient, action)
        except Exception as exc:
            result = {"ok": False, "error": f"Action failed: {exc}"}
        result.setdefault("tool", action["tool"])
        receipts.append(result)
    return receipts


# ---------------- rule-based fallback (no LLM / unparseable output) ----------------

_TYPE_HINTS = [
    ("refill", r"refill|repeat prescription|prescription|medicat|meds|pills"),
    ("lab_test", r"blood test|lab test|laborator|blood work|\blabs?\b|blood sample"),
    ("document", r"fit note|sick note|referral letter|medical report|report|letter|document|certificate|evidence|employer|insurance"),
    ("transport", r"transport|lift|ride|taxi|travel|journey|ambulance|wheelchair access"),
    ("appointment", r"appointment|book|booking|schedule|check-?up|vaccination|immunis|smear|see (?:a|the)? ?(?:doc|doctor|gp)|consult"),
]

_FAQ = [
    (r"how (?:long|soon)|wait|turnaround|when.*review|review.*when",
     "The care team reviews requests as soon they can; you'll see the status change right here in the portal. "
     "For a specific timeframe, please check with reception."),
    (r"\bstatus\b|statuses|what does .*mean|pending|accepted|fulfilled|rejected",
     "Statuses: pending = awaiting review · accepted = approved · scheduled = an appointment is being arranged · "
     "fulfilled = completed · rejected = declined (see the staff note) · cancelled = cancelled."),
    (r"cancel",
     "You can cancel a request while it's still pending or accepted — use the Cancel button under it in "
     "'My requests', or tell me the request number and I'll do it."),
    (r"how (?:do|can) i|use (?:this|the) portal|what can you do|help me get started",
     "You can ask me to submit a request (e.g. \"I need a repeat prescription\"), check your requests or "
     "appointments, or cancel a pending request. The form on the page does the same thing."),
    (r"opening hours|open hours|when are you open|contact|phone|email|address|cost|price|how much|fee",
     "I don't have live details for hours, costs or contact — please check the clinic website or call "
     "reception. I can help with service requests and your appointments."),
    (r"emergency|urgent|999|life.threatening|chest pain|serious",
     "If this is an emergency, please call your local emergency number or go to the nearest emergency "
     "department right away. I can only help with routine requests and portal questions."),
]


def _detect_type(msg: str):
    for rtype, pattern in _TYPE_HINTS:
        if re.search(pattern, msg):
            return rtype
    return None


def _summarize(receipts: list[dict]) -> str:
    parts = []
    for r in receipts:
        tool = r.get("tool")
        if tool == "create_request" and r.get("ok"):
            parts.append(f"Submitted your {r['request_type']} request “{r['title']}” "
                         f"(status: {r['status']}). The care team will review it.")
        elif tool == "cancel_request" and r.get("ok"):
            parts.append(f"Cancelled request #{r['request_id']}.")
        elif tool == "list_my_requests" and r.get("ok"):
            parts.append(f"You have {len(r.get('requests', []))} request(s) on file.")
        elif tool == "my_appointments" and r.get("ok"):
            parts.append(f"You have {len(r.get('appointments', []))} upcoming appointment(s).")
        elif tool == "list_services" and r.get("ok"):
            parts.append("Here are the services you can request.")
    return " ".join(parts) if parts else "Done."


def fallback_turn(conn, patient, message: str) -> dict:
    msg = (message or "").lower()
    receipts: list[dict] = []
    first = (patient.get("first_name") or "").strip()
    hi = f"Hi {first}" if first else "Hi"

    # Cancel a specific appointment by number.
    m = re.search(r"(?:cancel|call off)\b[^.;!?]*\bappointment[^.;!?]*?#?\s*(\d{1,7})", msg)
    if m:
        receipts = execute_actions(conn, patient, [{"tool": "cancel_appointment",
                                                     "appointment_id": int(m.group(1))}])
        r0 = receipts[0]
        reply = (f"Done — I've cancelled your appointment of {r0['scheduled_at']}." if r0.get("ok")
                 else f"I couldn't cancel that: {r0.get('error')}")
        return {"reply": reply, "receipts": receipts, "engine": "fallback"}

    # Cancel a specific request by number.
    m = re.search(r"(?:cancel|call off)\b.*?#?\s*(\d{1,7})", msg)
    if m and ("cancel" in msg or "call off" in msg):
        receipts = execute_actions(conn, patient, [{"tool": "cancel_request",
                                                     "request_id": int(m.group(1))}])
        r0 = receipts[0]
        reply = (f"Done — I've cancelled request #{r0['request_id']}." if r0.get("ok")
                 else f"I couldn't cancel that: {r0.get('error')}")
        return {"reply": reply, "receipts": receipts, "engine": "fallback"}

    # Submit a request when a service type is clearly implied.
    if re.search(r"\b(request|want|need|book|order|ask for|get me|some help with|apply)\b", msg):
        rtype = _detect_type(msg)
        if rtype and rtype != "other":
            title = clean_text(message, 200) or f"{rtype.replace('_', ' ')} request"
            receipts = execute_actions(conn, patient,
                                       [{"tool": "create_request", "request_type": rtype, "title": title}])
            r0 = receipts[0]
            if r0.get("ok"):
                return {"reply": f"Sure — I've submitted your {rtype.replace('_', ' ')} request "
                                 f"“{r0['title']}”. The care team will review it and you can track it below.",
                        "receipts": receipts, "engine": "fallback"}

    if any(k in msg for k in ("service", "what can", "help with", "options", "available")) and \
            not re.search(r"cancel|status|appointment", msg):
        receipts = execute_actions(conn, patient, [{"tool": "list_services"}])
        svcs = receipts[0].get("services", [])
        reply = ("Here's what you can request through the portal:\n" +
                 "\n".join(f"• {s['type'].replace('_', ' ')}: {s['description']}" for s in svcs) +
                 "\nTell me what you need and I'll submit it, or use the form.")
        return {"reply": reply, "receipts": receipts, "engine": "fallback"}

    if "appointment" in msg and re.search(r"my|upcoming|when|next|do i have", msg):
        receipts = execute_actions(conn, patient, [{"tool": "my_appointments"}])
        appts = receipts[0].get("appointments", [])
        if appts:
            lines = ["Your upcoming appointments:"]
            for a in appts[:8]:
                lines.append(f"• {a['scheduled_at']} — {a.get('provider') or 'clinician to be confirmed'}"
                             f"{(' · ' + a['reason']) if a.get('reason') else ''} ({a['status']})")
            reply = "\n".join(lines)
        else:
            reply = "You have no upcoming appointments. Want me to help you request one?"
        return {"reply": reply, "receipts": receipts, "engine": "fallback"}

    if re.search(r"my request|request status|status of|track|have i .*request|outstanding", msg):
        receipts = execute_actions(conn, patient, [{"tool": "list_my_requests"}])
        reqs = receipts[0].get("requests", [])
        if reqs:
            lines = ["Your requests:"]
            for r in reqs[:8]:
                lines.append(f"• #{r['id']} {r['title']} — {r['status']}"
                             + (f" (note: {r['staff_note']})" if r.get("staff_note") else ""))
            reply = "\n".join(lines)
        else:
            reply = "You haven't submitted any requests yet. I can help you start one."
        return {"reply": reply, "receipts": receipts, "engine": "fallback"}

    for pattern, answer in _FAQ:
        if re.search(pattern, msg):
            return {"reply": answer, "receipts": [], "engine": "fallback"}

    if re.search(r"\b(hi|hello|hey|good (?:morning|afternoon|evening))\b", msg):
        reply = (f"{hi}! I'm Care Assist. I can help you request services (appointments, refills, lab tests, "
                 "documents, transport), track or cancel your requests, and answer questions about the portal. "
                 "What do you need?")
        return {"reply": reply, "receipts": [], "engine": "fallback"}

    reply = (f"{hi}! I can help you request services — appointments, prescription refills, lab tests, "
             "documents or transport — and check, track or cancel your requests. For medical advice please "
             "contact your clinic or GP. What would you like to do?")
    return {"reply": reply, "receipts": receipts, "engine": "fallback"}


def portal_chat_turn(patient: dict, message: str, history: list | None = None) -> dict:
    message = clean_text(message, 4000) or ""
    conn = get_conn()
    try:
        clean_history = []
        for h in (history or [])[-6:]:
            role = h.get("role") if h.get("role") in ("user", "assistant") else "user"
            content = clean_text(h.get("content"), 4000)
            if content:
                clean_history.append({"role": role, "content": content})

        # The model API requires a single leading system message, so fold the
        # static prompt and the live patient context into one.
        system_content = PATIENT_SYSTEM_PROMPT + "\n\n--- Current context ---\n" + build_context(conn, patient)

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
                    result = fallback_turn(conn, patient, message)
                    result["llm_error"] = bool(raw)
                    return result
                break
            actions = [a for a in (parsed.get("actions") or []) if isinstance(a, dict)]
            receipts = execute_actions(conn, patient, actions) if actions else []
            all_receipts.extend(receipts)
            reply = clean_text(parsed.get("reply"), 4000) or ""
            if not actions:
                final_reply = reply or final_reply
                break
            problems = [r for r in receipts if not r.get("ok")]
            hint = ("\nSome actions failed — explain briefly what went wrong." if problems else
                    "\nContinue if more actions are needed, otherwise write the final short reply "
                    "to the patient now (JSON with reply and empty actions).")
            messages = [*messages,
                        {"role": "assistant", "content": json.dumps({"reply": reply, "actions": actions})},
                        {"role": "user", "content": "Tool results: " + json.dumps(receipts, default=str) + hint}]

        problems = [r for r in all_receipts if not r.get("ok")]
        if not final_reply:
            if all_receipts and not problems:
                final_reply = _summarize(all_receipts)
            elif problems:
                err_texts = [r.get("error", "failed") for r in problems]
                final_reply = "I couldn't complete that: " + "; ".join(err_texts)[:400]
            else:
                final_reply = ("I'm here to help — ask me to request a service, check your requests "
                               "or appointments, or cancel a pending request.")
        return {"reply": final_reply, "receipts": all_receipts, "engine": "llm"}
    finally:
        conn.close()
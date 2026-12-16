import csv
import io
import json
import re

FHIR_ENTITY = {
    "Patient": "patients",
    "Encounter": "encounters",
    "Condition": "diagnoses",
    "MedicationRequest": "medications",
    "Appointment": "appointments",
    "Observation": "lab_results",
    "DiagnosticReport": "lab_results",
}

ALIASES = {
    "patients": {
        "external_id": ["external_id", "patient_id", "patient_number", "record_number", "chart_number",
                        "account_number", "source_id", "eid"],
        "mrn": ["mrn", "medical_record_number", "medical_record_no", "mrn_number", "hospital_number",
                "patient_mrn"],
        "first_name": ["first_name", "firstname", "given", "given_name", "first", "forename", "givenname"],
        "last_name": ["last_name", "lastname", "family", "family_name", "last", "surname", "familyname"],
        "dob": ["dob", "date_of_birth", "birth_date", "birthdate", "born", "dateofbirth", "dob_iso"],
        "sex": ["sex", "gender", "administrative_gender", "gender_type"],
        "phone": ["phone", "phone_number", "telephone", "mobile", "cell", "contact_number", "tel", "msisdn"],
        "email": ["email", "email_address", "e_mail", "mail"],
        "address": ["address", "street", "street_address", "address_line", "address_line1", "addr",
                    "residential_address", "home_address"],
        "blood_group": ["blood_group", "blood_type", "blood", "abohg"],
        "allergies": ["allergies", "allergy", "allergies_notes", "known_allergies"],
        "primary_provider": ["primary_provider", "provider", "primary_care_provider", "pcp", "gp",
                             "gp_practice", "attending", "family_doctor"],
        "insurance": ["insurance", "insurance_provider", "payer", "payor", "coverage", "medical_card"],
        "notes": ["notes", "note", "comment", "comments", "remark"],
    },
    "encounters": {
        "external_id": ["external_id", "encounter_id", "episode_id", "admission_id", "visit_id", "source_id"],
        "patient": ["patient", "patient_id", "patient_mrn", "mrn", "subject", "subject_id", "patient_ref"],
        "encounter_type": ["encounter_type", "type", "class", "visit_type", "admission_type", "category",
                           "service_type"],
        "status": ["status", "encounter_status", "state"],
        "started_at": ["started_at", "start", "admission_date", "admit_date", "arrival", "start_datetime",
                       "admitted_at", "seen_at", "visit_date", "date"],
        "ended_at": ["ended_at", "end", "discharge_date", "discharged_at", "end_datetime", "departure",
                     "finished_at"],
        "provider": ["provider", "clinician", "consultant", "doctor", "attending", "practitioner", "physician"],
        "department": ["department", "ward", "specialty", "clinic", "unit", "location"],
        "reason": ["reason", "reason_for_visit", "complaint", "chief_complaint", "presentation"],
        "notes": ["notes", "note", "comment", "comments"],
    },
    "diagnoses": {
        "patient": ["patient", "patient_id", "patient_mrn", "mrn", "subject"],
        "encounter": ["encounter", "encounter_id", "episode_id", "admission_id", "visit_id"],
        "code": ["code", "icd10", "icd", "icd_10", "diagnosis_code", "dx_code", "snomed", "read_code"],
        "description": ["description", "diagnosis", "name", "condition", "dx", "diagnosis_name", "label"],
        "diagnosed_on": ["diagnosed_on", "date", "diagnosis_date", "onset", "onset_date", "recorded_date",
                         "diagnosed_at"],
        "recorded_by": ["recorded_by", "clinician", "doctor", "provider"],
    },
    "medications": {
        "external_id": ["external_id", "prescription_id", "medication_id", "source_id", "rx_id"],
        "patient": ["patient", "patient_id", "patient_mrn", "mrn", "subject"],
        "encounter": ["encounter", "encounter_id", "appointment_id", "visit_id"],
        "name": ["name", "medication", "medicine", "drug", "medication_name", "drug_name"],
        "dosage": ["dosage", "dose", "dose_text", "strength", "amount"],
        "frequency": ["frequency", "freq", "sig", "directions", "regimen"],
        "started_on": ["started_on", "start_date", "issued_at", "issued_on", "prescribed_on", "date"],
        "ended_on": ["ended_on", "end_date", "stop_date", "ended_at"],
        "status": ["status", "med_status"],
        "prescriber": ["prescriber", "clinician", "doctor", "issued_by", "provider"],
    },
    "appointments": {
        "external_id": ["external_id", "appointment_id", "appt_id", "booking_id", "source_id"],
        "patient": ["patient", "patient_id", "patient_mrn", "mrn", "subject"],
        "provider": ["provider", "clinician", "doctor", "practitioner", "staff", "clinician_name"],
        "department": ["department", "specialty", "clinic", "service", "type_department"],
        "scheduled_at": ["scheduled_at", "date", "time", "appointment_date", "start", "starts_at",
                         "scheduled", "slot", "datetime"],
        "duration_min": ["duration_min", "duration", "length_min", "slot_minutes", "duration_minutes"],
        "reason": ["reason", "reason_for_visit", "complaint", "presentation", "visit_reason"],
        "status": ["status", "appt_status", "appointment_status"],
        "checked_in_at": ["checked_in_at", "checkin", "check_in", "checked_in"],
        "seen_at": ["seen_at", "seen", "consulted_at"],
        "wait_minutes": ["wait_minutes", "wait_min", "waiting_time", "wait"],
        "notes": ["notes", "note", "comment", "comments"],
    },
    "lab_results": {
        "external_id": ["external_id", "result_id", "lab_id", "observation_id", "source_id"],
        "patient": ["patient", "patient_id", "patient_mrn", "mrn", "subject"],
        "encounter": ["encounter", "encounter_id", "visit_id", "admission_id"],
        "test_name": ["test_name", "test", "analyte", "analyte_name", "panel", "name", "lab_test", "observation"],
        "test_code": ["test_code", "code", "loinc", "obs_code"],
        "value": ["value", "result", "value_numeric", "numeric_value"],
        "value_text": ["value_text", "result_text", "interpretation_text", "text_value"],
        "unit": ["unit", "units"],
        "ref_low": ["ref_low", "reference_low", "low", "lower_limit", "ref_range_low"],
        "ref_high": ["ref_high", "reference_high", "high", "upper_limit", "ref_range_high"],
        "collected_at": ["collected_at", "collected", "collected_on", "sample_date", "collection_date"],
        "resulted_at": ["resulted_at", "resulted", "result_date", "reported_at", "date"],
        "status": ["status", "result_status"],
        "note": ["note", "notes", "comment", "comments"],
    },
}

ENTITY_JSON_KEYS = {
    "patients": ["patients", "patient"], "encounters": ["encounters", "encounter", "admissions", "admission"],
    "diagnoses": ["diagnoses", "diagnosis", "conditions", "condition"],
    "medications": ["medications", "medication", "prescriptions", "prescription", "drugs"],
    "appointments": ["appointments", "appointment", "bookings"],
    "lab_results": ["lab_results", "labs", "results", "observations", "laboratory"],
}

ENTITY_SINGULAR_MAP = {
    "patient": "patients", "encounter": "encounters", "admission": "encounters",
    "diagnosis": "diagnoses", "condition": "diagnoses", "medication": "medications",
    "prescription": "medications", "drug": "medications", "appointment": "appointments",
    "booking": "appointments", "lab_result": "lab_results", "lab": "lab_results",
    "result": "lab_results", "observation": "lab_results",
}


def normalize_entity(name) -> str | None:
    n = str(name or "").strip().lower().replace(" ", "_").replace("-", "_")
    if n in ENTITY_JSON_KEYS:
        return n
    return ENTITY_SINGULAR_MAP.get(n)

SUBSTRING_RULES = [
    ("dob", ("birth",)), ("email", ("e_mail", "email")), ("phone", ("phone", "tel", "mobile", "cell")),
    ("mrn", ("mrn", "record_number", "chart_number")), ("scheduled_at", ("scheduled", "appointment_date")),
]


def _norm_header(h: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(h).strip().lower()).strip("_")


def map_headers(headers, entity):
    aliases = ALIASES[entity]
    reverse = {}
    for canon, alts in aliases.items():
        for a in alts:
            reverse[a] = canon
    mapping = {}
    unmatched = []
    for h in headers:
        n = _norm_header(h)
        if n in reverse:
            mapping[h] = reverse[n]
            continue
        hit = None
        for canon, keys in SUBSTRING_RULES:
            if canon in aliases and any(k in n for k in keys):
                hit = canon
                break
        if hit:
            mapping[h] = hit
        else:
            unmatched.append(h)
    return mapping, unmatched


def infer_entity(headers):
    scores = {}
    for entity in ALIASES:
        mapping, _ = map_headers(headers, entity)
        scores[entity] = len(set(mapping.values()))
    best = max(scores, key=lambda e: scores[e])
    return (best, scores[best]) if scores[best] >= 2 else (None, 0)


def parse_csv(content: bytes):
    text = content.decode("utf-8-sig", errors="replace")
    sample = text[:8192]
    delim = ","
    try:
        delim = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        pass
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    if not reader.fieldnames:
        raise ValueError("CSV has no header row")
    entity, score = infer_entity(reader.fieldnames)
    if entity is None:
        raise ValueError(
            "Could not infer entity type from CSV headers: " + ", ".join(reader.fieldnames[:12])
        )
    mapping, _ = map_headers(reader.fieldnames, entity)
    rows = []
    for raw in reader:
        row = {}
        for h, v in raw.items():
            if h is None:
                continue
            canon = mapping.get(h)
            if canon and isinstance(v, str):
                row[canon] = v
        if any(v not in (None, "") for v in row.values()):
            rows.append(row)
    return entity, rows


def _fhir_ref(value):
    if not value:
        return None, None
    if isinstance(value, dict):
        ref = value.get("reference") or ""
        display = value.get("display")
        identifier = value.get("identifier") or {}
        ident_val = identifier.get("value") if isinstance(identifier, dict) else None
        tail = ref.split("/")[-1] if ref else None
        return tail or ident_val or display, display
    return str(value), None


def _fhir_patient_row(res):
    row = {"external_id": res.get("id")}
    for ident in res.get("identifier", []) or []:
        coding = (ident.get("type", {}) or {}).get("coding", []) or []
        systems = " ".join(str(c.get("system", "")) + " " + str(c.get("code", "")) for c in coding)
        if "mrn" in (ident.get("type", {}).get("text", "") + systems).lower() or "MRN" in str(ident.get("value", "")):
            row["mrn"] = ident.get("value")
            break
    if "mrn" not in row:
        idents = res.get("identifier", []) or []
        if idents:
            row["mrn"] = idents[0].get("value")
    names = res.get("name", []) or []
    if names:
        preferred = next((n for n in names if n.get("use") == "official"), names[0])
        given = preferred.get("given") or []
        row["first_name"] = given[0] if given else None
        row["last_name"] = preferred.get("family")
    row["dob"] = res.get("birthDate")
    row["sex"] = res.get("gender")
    for t in res.get("telecom", []) or []:
        sysm = str(t.get("system", "")).lower()
        if sysm == "email" and not row.get("email"):
            row["email"] = t.get("value")
        elif sysm in ("phone", "mobile") and not row.get("phone"):
            row["phone"] = t.get("value")
    addrs = res.get("address", []) or []
    if addrs:
        a = addrs[0]
        parts = list(a.get("line", []) or []) + [a.get("city"), a.get("state"), a.get("postalCode")]
        row["address"] = ", ".join(str(p) for p in parts if p)
    return row


def _fhir_encounter_row(res):
    row = {"external_id": res.get("id")}
    pid, _ = _fhir_ref(res.get("subject"))
    row["patient"] = pid
    period = res.get("period", {}) or {}
    row["started_at"] = period.get("start")
    row["ended_at"] = period.get("end")
    row["status"] = res.get("status")
    types = res.get("type", []) or []
    if types:
        row["encounter_type"] = (types[0].get("text")
                                 or ((types[0].get("coding") or [{}])[0].get("display")))
    reasons = res.get("reasonCode", []) or []
    if reasons:
        row["reason"] = reasons[0].get("text") or ((reasons[0].get("coding") or [{}])[0].get("display"))
    prac = res.get("participant", []) or []
    if prac:
        row["provider"] = (prac[0].get("individual", {}) or {}).get("display")
    loc = res.get("location", []) or []
    if loc:
        row["department"] = (loc[0].get("location", {}) or {}).get("display")
    return row


def _fhir_condition_row(res):
    row = {"external_id": res.get("id")}
    pid, _ = _fhir_ref(res.get("subject"))
    row["patient"] = pid
    eid, _ = _fhir_ref(res.get("encounter"))
    row["encounter"] = eid
    code = res.get("code", {}) or {}
    coding = (code.get("coding") or [{}])
    row["code"] = coding[0].get("code") if coding else None
    row["description"] = code.get("text") or (coding[0].get("display") if coding else None)
    row["diagnosed_on"] = res.get("recordedDate") or (res.get("onset") or {}).get("dateTime") or res.get("onsetDateTime")
    row["recorded_by"] = (res.get("asserter", {}) or {}).get("display")
    return row


def _fhir_medrow(res):
    row = {"external_id": res.get("id")}
    pid, _ = _fhir_ref(res.get("subject"))
    row["patient"] = pid
    eid, _ = _fhir_ref(res.get("encounter") or res.get("request"))
    row["encounter"] = eid
    med = res.get("medicationCodeableConcept", {}) or {}
    coding = (med.get("coding") or [{}])
    row["name"] = med.get("text") or (coding[0].get("display") if coding else None)
    doses = res.get("dosageInstruction", []) or []
    if doses:
        row["dosage"] = doses[0].get("text")
        timing = doses[0].get("timing", {}) or {}
        row["frequency"] = (timing.get("code", {}) or {}).get("text")
    row["started_on"] = res.get("authoredOn") or res.get("occurrenceDateTime")
    row["status"] = res.get("status")
    row["prescriber"] = (res.get("requester", {}) or {}).get("display")
    return row


def _fhir_appointment_row(res):
    row = {"external_id": res.get("id")}
    pid, _ = _fhir_ref(res.get("subject") if isinstance(res.get("subject"), dict) else
                       (res.get("participant", [{}])[0].get("actor") if res.get("participant") else None))
    row["patient"] = pid
    row["scheduled_at"] = res.get("start") or res.get("slot", [{}])[0].get("start") if res.get("slot") else res.get("start")
    row["status"] = res.get("status")
    reasons = res.get("reasonReference", []) or res.get("reasonCode", []) or []
    if reasons:
        r0 = reasons[0]
        row["reason"] = r0.get("text") if isinstance(r0, dict) else None
        if not row["reason"] and isinstance(r0, dict):
            row["reason"] = (r0.get("display") or (r0.get("coding") or [{}])[0].get("display"))
    svc = res.get("serviceType", []) or []
    if svc:
        row["department"] = svc[0].get("text") or ((svc[0].get("coding") or [{}])[0].get("display"))
    for p in res.get("participant", []) or []:
        if (p.get("actor", {}) or {}).get("reference", "").startswith("Practitioner") or p.get("required") == "required":
            row["provider"] = (p.get("actor", {}) or {}).get("display")
            break
    start, end = res.get("start"), res.get("end")
    if start and end:
        try:
            from datetime import datetime
            s = datetime.fromisoformat(str(start).replace("Z", "+00:00"))
            e = datetime.fromisoformat(str(end).replace("Z", "+00:00"))
            row["duration_min"] = max(5, int((e - s).total_seconds() // 60))
        except ValueError:
            pass
    return row


def _fhir_observation_row(res):
    row = {"external_id": res.get("id")}
    pid, _ = _fhir_ref(res.get("subject"))
    row["patient"] = pid
    eid, _ = _fhir_ref(res.get("encounter"))
    row["encounter"] = eid
    code = res.get("code", {}) or {}
    coding = (code.get("coding") or [{}])
    row["test_name"] = code.get("text") or (coding[0].get("display") if coding else None)
    row["test_code"] = coding[0].get("code") if coding else None
    for key in ("valueQuantity", "valueString", "valueCodeableConcept", "valueBoolean", "valueInteger"):
        v = res.get(key)
        if v is None:
            continue
        if key == "valueQuantity":
            row["value"] = v.get("value")
            row["unit"] = v.get("unit")
        elif key == "valueString":
            row["value_text"] = v
        elif key == "valueCodeableConcept":
            row["value_text"] = v.get("text") or ((v.get("coding") or [{}])[0].get("display"))
        else:
            row["value_text"] = str(v)
        break
    refs = res.get("referenceRange", []) or []
    if refs:
        r = refs[0]
        for side, dst in (("low", "ref_low"), ("high", "ref_high")):
            part = r.get(side)
            if isinstance(part, dict):
                row[dst] = part.get("value") if part.get("value") is not None else part.get("text")
    row["collected_at"] = (res.get("effectiveDateTime")
                           or (res.get("effectivePeriod", {}) or {}).get("start"))
    row["resulted_at"] = res.get("issued")
    row["status"] = res.get("status")
    interps = res.get("interpretation", []) or []
    if interps:
        row["note"] = interps[0].get("text") or ((interps[0].get("coding") or [{}])[0].get("display"))
    return row


_FHIR_ROW_FN = {
    "Patient": _fhir_patient_row, "Encounter": _fhir_encounter_row, "Condition": _fhir_condition_row,
    "MedicationRequest": _fhir_medrow, "Appointment": _fhir_appointment_row,
    "Observation": _fhir_observation_row, "DiagnosticReport": _fhir_observation_row,
}


def parse_fhir_bundle(obj):
    rows_by_entity = {}
    entries = obj.get("entry", []) if isinstance(obj, dict) else []
    for entry in entries:
        res = entry.get("resource", {}) if isinstance(entry, dict) else {}
        rtype = res.get("resourceType")
        fn = _FHIR_ROW_FN.get(rtype)
        if not fn:
            continue
        entity = FHIR_ENTITY[rtype]
        rows_by_entity.setdefault(entity, []).append(fn(res))
    return rows_by_entity


def _infer_entity_from_item(item):
    keys = [_norm_header(k) for k in item.keys()]
    entity, score = infer_entity(keys)
    return entity


def parse_json(content: bytes):
    obj = json.loads(content.decode("utf-8-sig", errors="replace"))
    if isinstance(obj, dict) and obj.get("resourceType") == "Bundle":
        return parse_fhir_bundle(obj), "fhir"
    if isinstance(obj, list):
        if obj and isinstance(obj[0], dict) and obj[0].get("resourceType"):
            return parse_fhir_bundle({"entry": [{"resource": r} for r in obj]}), "fhir"
        if obj and isinstance(obj[0], dict) and ("entity" in obj[0] or "record_type" in obj[0]):
            grouped = {}
            for item in obj:
                ent = normalize_entity(item.get("entity") or item.get("record_type"))
                if ent:
                    grouped.setdefault(ent, []).append(
                        {k: v for k, v in item.items() if k not in ("entity", "record_type")})
            return grouped, "json"
        entity = _infer_entity_from_item(obj[0]) if obj and isinstance(obj[0], dict) else None
        if entity is None:
            raise ValueError("Cannot infer record type from JSON list; add an \"entity\" field per record")
        return {entity: obj}, "json"
    if isinstance(obj, dict):
        grouped = {}
        for key, val in obj.items():
            lk = _norm_header(key)
            entity = None
            for ent, keys in ENTITY_JSON_KEYS.items():
                if lk in keys:
                    entity = ent
                    break
            if entity and isinstance(val, list):
                grouped[entity] = val
        if not grouped:
            raise ValueError("JSON object has no recognizable entity keys "
                             "(patients/encounters/diagnoses/medications/appointments/lab_results)")
        return grouped, "json"
    raise ValueError("Unsupported JSON structure")


def parse_jsonl(content: bytes):
    rows_by_entity = {}
    fmt = "jsonl"
    for line in content.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        item = json.loads(line)
        if isinstance(item, dict) and item.get("resourceType"):
            parsed = parse_fhir_bundle({"entry": [{"resource": item}]})
            for ent, rows in parsed.items():
                rows_by_entity.setdefault(ent, []).extend(rows)
            fmt = "fhir"
        elif isinstance(item, dict) and (item.get("entity") or item.get("record_type")):
            ent = normalize_entity(item.get("entity") or item.get("record_type"))
            if ent:
                rows_by_entity.setdefault(ent, []).append(
                    {k: v for k, v in item.items() if k not in ("entity", "record_type")})
                fmt = "json"
        else:
            entity = _infer_entity_from_item(item) if isinstance(item, dict) else None
            if entity:
                rows_by_entity.setdefault(entity, []).append(item)
                fmt = "json"
    if not rows_by_entity:
        raise ValueError("No recognizable records in JSONL")
    return rows_by_entity, fmt


def parse_upload(filename: str, content: bytes):
    name = (filename or "").lower()
    if not content:
        raise ValueError("Empty file")
    stripped = content.lstrip()[:1]
    looks_json = name.endswith((".json", ".jsonl", ".ndjson")) or stripped in (b"{", b"[")
    if looks_json:
        try:
            if name.endswith((".jsonl", ".ndjson")):
                return parse_jsonl(content)
            return parse_json(content)
        except (json.JSONDecodeError, ValueError):
            if name.endswith(".json"):
                raise
            return _csv_fallback(content)
    return _csv_fallback(content)


def _csv_fallback(content):
    entity, rows = parse_csv(content)
    return {entity: rows}, "csv"
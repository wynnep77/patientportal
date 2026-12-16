from datetime import datetime, timedelta, timezone


def compute_kpis(conn) -> dict:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    today = now.date()
    d90 = (now - timedelta(days=90)).strftime("%Y-%m-%d")
    d30 = (now - timedelta(days=30)).strftime("%Y-%m-%d")
    d365 = (now - timedelta(days=365)).strftime("%Y-%m-%d")
    week_ahead = (now + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M")

    def scalar(sql, params=()):
        row = conn.execute(sql, params).fetchone()
        return row[0] if row else 0

    total_patients = scalar("SELECT COUNT(*) FROM patients WHERE deleted_at IS NULL")

    active_90d = scalar(
        "SELECT COUNT(DISTINCT patient_id) FROM ("
        "  SELECT patient_id FROM encounters WHERE deleted_at IS NULL AND started_at >= ?"
        "  UNION ALL"
        "  SELECT patient_id FROM appointments WHERE deleted_at IS NULL AND scheduled_at >= ?"
        ")", (d90, d90 + "T00:00"))

    readmissions_total = scalar(
        "SELECT COUNT(*) FROM encounters WHERE deleted_at IS NULL AND readmission_of IS NOT NULL")
    readmissions_90d = scalar(
        "SELECT COUNT(*) FROM encounters WHERE deleted_at IS NULL AND readmission_of IS NOT NULL "
        "AND started_at >= ?", (d90,))
    readmission_patients = scalar(
        "SELECT COUNT(DISTINCT patient_id) FROM encounters WHERE deleted_at IS NULL "
        "AND readmission_of IS NOT NULL")

    appt_total = scalar("SELECT COUNT(*) FROM appointments WHERE deleted_at IS NULL")
    appt_cancelled = scalar("SELECT COUNT(*) FROM appointments WHERE deleted_at IS NULL AND status='cancelled'")
    appt_noshow = scalar("SELECT COUNT(*) FROM appointments WHERE deleted_at IS NULL AND status='no_show'")
    no_show_rate = round(100.0 * appt_noshow / (appt_total - appt_cancelled), 1) if appt_total > appt_cancelled else 0.0

    missing = {}
    for field in ("dob", "sex", "phone", "email", "address"):
        if field == "sex":
            missing[field] = scalar(
                "SELECT COUNT(*) FROM patients WHERE deleted_at IS NULL "
                "AND (sex IS NULL OR sex = 'unknown' OR sex = '')")
        else:
            missing[field] = scalar(
                f"SELECT COUNT(*) FROM patients WHERE deleted_at IS NULL "
                f"AND ({field} IS NULL OR {field} = '')")
    cells = total_patients * len(missing)
    missing_field_rate = round(100.0 * sum(missing.values()) / cells, 1) if cells else 0.0

    ed_visits_30d = scalar(
        "SELECT COUNT(*) FROM encounters WHERE deleted_at IS NULL AND encounter_type='emergency' "
        "AND started_at >= ?", (d30,))
    ed_visits_365d = scalar(
        "SELECT COUNT(*) FROM encounters WHERE deleted_at IS NULL AND encounter_type='emergency' "
        "AND started_at >= ?", (d365,))
    inpatients_now = scalar(
        "SELECT COUNT(*) FROM encounters WHERE deleted_at IS NULL AND status='in_progress' "
        "AND encounter_type IN ('inpatient','emergency')")
    upcoming_7d = scalar(
        "SELECT COUNT(*) FROM appointments WHERE deleted_at IS NULL AND status IN ('scheduled','checked_in') "
        "AND scheduled_at >= ? AND scheduled_at <= ?", (now.strftime("%Y-%m-%dT%H:%M"), week_ahead))
    abnormal_labs = scalar("SELECT COUNT(*) FROM lab_results WHERE deleted_at IS NULL AND abnormal=1")
    pending_quarantine = scalar("SELECT COUNT(*) FROM quarantine WHERE status='pending'")
    pending_requests = scalar(
        "SELECT COUNT(*) FROM service_requests WHERE deleted_at IS NULL AND status='pending'")
    active_medications = scalar(
        "SELECT COUNT(*) FROM medications WHERE deleted_at IS NULL AND status='active'")

    return {
        "total_patients": total_patients,
        "active_90d": active_90d,
        "readmissions_total": readmissions_total,
        "readmissions_90d": readmissions_90d,
        "readmission_patients": readmission_patients,
        "no_show_rate_pct": no_show_rate,
        "no_show_count": appt_noshow,
        "appointment_total": appt_total,
        "missing_field_rate_pct": missing_field_rate,
        "missing_fields": missing,
        "ed_visits_30d": ed_visits_30d,
        "ed_visits_365d": ed_visits_365d,
        "inpatients_now": inpatients_now,
        "upcoming_7d": upcoming_7d,
        "abnormal_labs": abnormal_labs,
        "pending_quarantine": pending_quarantine,
        "pending_requests": pending_requests,
        "active_medications": active_medications,
        "computed_at": now.isoformat(timespec="seconds"),
    }
import hashlib
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .db import DB_PATH, DATA_DIR, audit, get_conn
from .sanitize import age_from_dob

PSEUDO_FIRST = ["Aria", "Blake", "Cora", "Dane", "Elara", "Finn", "Gaia", "Hugo", "Iris", "Jasper",
                "Kaia", "Lior", "Mira", "Nolan", "Oren", "Petra", "Quinn", "Rhea", "Soren", "Talia",
                "Bodhi", "Clementine", "Dorian", "Evelyn", "Freya", "Gideon", "Harlow", "Ivo",
                "Juniper", "Kellan", "Lyra", "Maddock", "Nadia", "Orion", "Phoebe", "Rowan"]
PSEUDO_LAST = ["Ashford", "Brightwater", "Coldwell", "Dunmore", "Eastwood", "Fairclough", "Glenroy",
               "Holloway", "Ingleside", "Jarrow", "Kingsley", "Larkspur", "Merrow", "Northfield",
               "Oakhart", "Pemberton", "Quillon", "Ravensworth", "Stonebridge", "Thornbury",
               "Underhill", "Vane", "Westbrook", "Whitfield", "Yardley", "Zarate", "Amherst",
               "Blackwood", "Carlisle", "Davenport"]


def pseudonym_for(patient_id: int) -> str:
    digest = hashlib.sha256(f"pms-deidentified-{patient_id}".encode()).hexdigest()
    first = PSEUDO_FIRST[int(digest[:8], 16) % len(PSEUDO_FIRST)]
    last = PSEUDO_LAST[int(digest[8:16], 16) % len(PSEUDO_LAST)]
    return f"{first} {last}"


def is_deidentified(conn) -> bool:
    row = conn.execute("SELECT value FROM settings WHERE key='deidentified_mode'").fetchone()
    return bool(row and row["value"] == "1")


def mask_mrn(mrn: str | None) -> str | None:
    if not mrn:
        return mrn
    if len(mrn) <= 4:
        return "****"
    return f"****{mrn[-4:]}"


def patient_out(row, deid: bool) -> dict:
    """Serialize a patient row; apply PII masking when de-identified mode is on."""
    d = dict(row)
    d["age"] = age_from_dob(d.get("dob"))
    if not deid:
        return d
    pseudo = pseudonym_for(d["id"])
    first, last = pseudo.split(" ", 1)
    d["first_name"] = first
    d["last_name"] = last
    d["mrn"] = mask_mrn(d.get("mrn"))
    if d.get("dob"):
        d["dob"] = d["dob"][:4]
        d["dob_approx"] = True
    else:
        d["dob_approx"] = False
    d["phone"] = "*** *** " + (d["phone"][-2:] if d.get("phone") else "--")
    d["email"] = "***@***.example" if d.get("email") else None
    d["address"] = "[redacted]" if d.get("address") else None
    d["masked"] = True
    return d


def deidentify_dataset(actor: str) -> dict:
    """Destructive, reversible-with-backup: rewrite patient PII into stable pseudonyms."""
    conn = get_conn()
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        backup_dir = DATA_DIR / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = backup_dir / f"pre_deidentify_{ts}.db"
        shutil.copy2(str(DB_PATH), str(backup_path))

        rows = conn.execute("SELECT id, dob FROM patients WHERE deleted_at IS NULL").fetchall()
        count = 0
        for r in rows:
            pseudo = pseudonym_for(r["id"])
            first, last = pseudo.split(" ", 1)
            year = (r["dob"] or "")[:4] or "1950"
            conn.execute(
                "UPDATE patients SET first_name=?, last_name=?, dob=?, phone=NULL, email=NULL, "
                "address=NULL, synthetic=1, updated_at=? WHERE id=?",
                (first, last, f"{year}-01-01",
                 datetime.now(timezone.utc).isoformat(timespec="seconds"), r["id"]),
            )
            count += 1
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('deidentified_mode','1') "
            "ON CONFLICT(key) DO UPDATE SET value='1'")
        audit(conn, actor, "settings", "settings", None,
              detail=f"deidentified dataset: {count} patients pseudonymized; backup {backup_path.name}")
        conn.commit()
        return {"patients_modified": count, "backup": str(backup_path)}
    finally:
        conn.close()
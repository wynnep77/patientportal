import os
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("PMS_DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = Path(os.environ.get("PMS_DB", str(DATA_DIR / "pms.db")))
UPLOAD_DIR = DATA_DIR / "uploads"
SEED_DIR = BASE_DIR / "seed"


def get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def run_migrations() -> list[str]:
    applied_now: list[str] = []
    conn = get_conn()
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version TEXT PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT (datetime('now')))"
        )
        applied = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations")}
        mig_dir = Path(__file__).resolve().parent / "migrations"
        for path in sorted(mig_dir.glob("*.sql")):
            version = path.stem
            if version in applied:
                continue
            conn.executescript(path.read_text())
            conn.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))
            applied_now.append(version)
        conn.commit()
    finally:
        conn.close()
    return applied_now


def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def audit(
    conn: sqlite3.Connection,
    actor: str,
    action: str,
    entity: str,
    entity_id: int | None = None,
    changes: dict | None = None,
    detail: str | None = None,
) -> None:
    if changes:
        for field, (old, new) in changes.items():
            conn.execute(
                "INSERT INTO audit_log (actor, action, entity, entity_id, field, old_value, new_value, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (actor, action, entity, entity_id, field, _sv(old), _sv(new), detail),
            )
    else:
        conn.execute(
            "INSERT INTO audit_log (actor, action, entity, entity_id, detail) VALUES (?, ?, ?, ?, ?)",
            (actor, action, entity, entity_id, detail),
        )


def _sv(v) -> str | None:
    if v is None:
        return None
    s = str(v)
    return s[:2000]
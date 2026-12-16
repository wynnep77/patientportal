import os
import sqlite3
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

# --- must happen BEFORE any app import: db.py binds DATA_DIR/DB_PATH at import time ---
ROOT = Path(__file__).resolve().parent.parent
_TMP_DATA = tempfile.mkdtemp(prefix="pms-test-data-")
os.environ["PMS_DATA_DIR"] = _TMP_DATA
os.environ.pop("PMS_DB", None)
os.environ["MODEL_API_KEY"] = ""  # keep the chat assistant on its offline fallback engine
os.environ.setdefault("PMS_LLM_BASE_URL", "http://127.0.0.1:9/v1")  # unroutable: no test may reach an LLM
sys.path.insert(0, str(ROOT))

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password
from app.db import DB_PATH, get_conn, run_migrations
from app.main import app

DEMO_USERS = [
    ("admin", "Pat Admin", "admin", "admin123"),
    ("drchen", "Dr. Sarah Chen", "clinician", "clin123"),
    ("recep", "Rory Reception", "reception", "rec123"),
]


@pytest.fixture(scope="session", autouse=True)
def _seeded_db():
    run_migrations()
    conn = get_conn()
    try:
        for username, full_name, role, password in DEMO_USERS:
            if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                continue
            pw_hash, salt = hash_password(password)
            conn.execute(
                "INSERT INTO users (username, full_name, role, password_hash, salt) VALUES (?,?,?,?,?)",
                (username, full_name, role, pw_hash, salt))
        conn.commit()
    finally:
        conn.close()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def login(client, username="admin", password="admin123"):
    r = client.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture()
def admin(client):
    login(client, "admin", "admin123")
    return client


@pytest.fixture()
def clinician(client):
    login(client, "drchen", "clin123")
    return client


@pytest.fixture()
def reception(client):
    login(client, "recep", "rec123")
    return client


def make_patient(client, **overrides):
    """Create a patient via the API (as admin) and return the JSON body."""
    login(client, "admin", "admin123")
    payload = {
        "first_name": "Test",
        "last_name": f"Patient{uuid.uuid4().hex[:8]}",
        "mrn": f"MRN-T{uuid.uuid4().hex[:8].upper()}",
        "dob": "1980-05-20",
        "sex": "female",
        "phone": "+353 87 123 4567",
        "email": "test.patient@example.com",
    }
    payload.update(overrides)
    r = client.post("/api/patients", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def future_dt(days=3, hour=10, minute=0):
    return (datetime.now(timezone.utc) + timedelta(days=days)).strftime(f"%Y-%m-%dT{hour:02d}:{minute:02d}")


@contextmanager
def db_conn():
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()
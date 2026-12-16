import base64
import hashlib
import hmac
import secrets
import time

from fastapi import HTTPException, Request

from .db import DATA_DIR, get_conn

COOKIE_NAME = "pms_session"
SESSION_TTL_DAYS = 7


def _secret_path():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR / ".secret_key"


def _secret() -> bytes:
    path = _secret_path()
    if not path.exists():
        path.write_text(secrets.token_hex(32))
        path.chmod(0o600)
    return path.read_bytes()


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000)
    return dk.hex(), salt


def verify_password(password: str, stored_hash: str, salt: str) -> bool:
    candidate, _ = hash_password(password, salt)
    return hmac.compare_digest(candidate, stored_hash)


def make_token(user_id: int, ttl_days: int = SESSION_TTL_DAYS) -> str:
    exp = int(time.time()) + ttl_days * 86400
    payload = base64.urlsafe_b64encode(f"{user_id}:{exp}".encode()).decode()
    sig = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{payload}.{sig}"


def read_token(token: str) -> int | None:
    try:
        payload, sig = token.rsplit(".", 1)
        expected = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(expected, sig):
            return None
        uid_raw, exp_raw = base64.urlsafe_b64decode(payload).decode().split(":")
        if int(exp_raw) < time.time():
            return None
        return int(uid_raw)
    except Exception:
        return None


def get_current_user(request: Request) -> dict:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    user_id = read_token(token)
    if user_id is None:
        raise HTTPException(status_code=401, detail="Session expired or invalid")
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, username, full_name, role, active FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None or not row["active"]:
        raise HTTPException(status_code=401, detail="Invalid user")
    return dict(row)


# ---------- patient portal sessions ----------
# Patients are not staff users: they authenticate with MRN + date of birth and
# receive a short-lived, separately-namespaced cookie token.

PATIENT_COOKIE_NAME = "pms_portal"
PATIENT_TOKEN_TTL_HOURS = 12


def make_patient_token(patient_id: int, ttl_hours: int = PATIENT_TOKEN_TTL_HOURS) -> str:
    exp = int(time.time()) + ttl_hours * 3600
    payload = base64.urlsafe_b64encode(f"portal:{patient_id}:{exp}".encode()).decode()
    sig = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{payload}.{sig}"


def read_patient_token(token: str) -> int | None:
    try:
        payload, sig = token.rsplit(".", 1)
        expected = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(expected, sig):
            return None
        kind, pid_raw, exp_raw = base64.urlsafe_b64decode(payload).decode().split(":")
        if kind != "portal" or int(exp_raw) < time.time():
            return None
        return int(pid_raw)
    except Exception:
        return None


def get_current_patient(request: Request) -> dict:
    token = request.cookies.get(PATIENT_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    patient_id = read_patient_token(token)
    if patient_id is None:
        raise HTTPException(status_code=401, detail="Session expired or invalid")
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, mrn, first_name, last_name FROM patients "
            "WHERE id = ? AND deleted_at IS NULL", (patient_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise HTTPException(status_code=401, detail="Invalid patient session")
    return dict(row)


def require_roles(*roles: str):
    def dependency(request: Request) -> dict:
        user = get_current_user(request)
        if user["role"] not in roles:
            raise HTTPException(status_code=403, detail="Insufficient role permissions")
        return user

    return dependency
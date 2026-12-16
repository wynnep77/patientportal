import re
from datetime import date, datetime

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TAG_RE = re.compile(r"<[^>]*>")
_WS_RE = re.compile(r"\s+")
EMAIL_RE = re.compile(r"^[^@\s,<>()\[\];:]+\@[^@\s,<>()\[\];:]+\.[^@\s,<>()\[\];:]{2,}$")
PHONE_RE = re.compile(r"^\+?[0-9\s().-]{7,22}$")

DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%d-%b-%Y",
    "%d %b %Y",
    "%b %d, %Y",
    "%Y%m%d",
)

SEX_MAP = {
    "m": "male", "male": "male", "1": "male",
    "f": "female", "female": "female", "2": "female",
    "other": "other", "u": "unknown", "unknown": "unknown", "n/a": "unknown", "": "unknown",
}


def clean_text(value, max_len: int = 4000, strip_html: bool = True) -> str | None:
    if value is None:
        return None
    s = str(value)
    s = _CONTROL_RE.sub("", s)
    if strip_html:
        s = _TAG_RE.sub(" ", s)
    s = _WS_RE.sub(" ", s).strip()
    if not s or s.lower() in ("null", "none", "nan"):
        return None
    return s[:max_len]


def parse_date(value) -> str | None:
    """Return ISO date string or None when missing/unparseable."""
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.lower() in ("null", "none", "nan", "n/a", "-"):
        return None
    s = s.replace("T", " ").split("+")[0].split("Z")[0]
    s = re.sub(r"\.\d+", "", s).strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s).date().isoformat()
    except ValueError:
        return None


def parse_datetime(value) -> str | None:
    """Return ISO 'YYYY-MM-DDTHH:MM' or None when missing/unparseable."""
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.lower() in ("null", "none", "nan", "n/a", "-"):
        return None
    s = s.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        d = parse_date(s)
        if d is None:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M", "%m/%d/%Y %H:%M"):
                try:
                    dt = datetime.strptime(s, fmt)
                    break
                except ValueError:
                    continue
            else:
                return None
        else:
            dt = datetime.fromisoformat(d)
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt
        try:
            from datetime import timezone
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        except Exception:
            pass
    return dt.strftime("%Y-%m-%dT%H:%M")


def parse_float(value) -> float | None:
    if value is None:
        return None
    s = str(value).strip().replace(",", "")
    if not s:
        return None
    m = re.search(r"-?\d+(\.\d+)?", s)
    if not m:
        return None
    try:
        return float(m.group())
    except ValueError:
        return None


def normalize_sex(value) -> str:
    if value is None:
        return "unknown"
    return SEX_MAP.get(str(value).strip().lower(), "unknown")


def valid_email(value: str | None) -> bool:
    return bool(value and EMAIL_RE.match(value))


def valid_phone(value: str | None) -> bool:
    return bool(value and PHONE_RE.match(value.strip()))


def plausible_dob(iso: str | None) -> tuple[bool, str | None]:
    if not iso:
        return True, None
    try:
        d = date.fromisoformat(iso)
    except ValueError:
        return False, "invalid_dob"
    today = date.today()
    if d > today:
        return False, "future_dob"
    if d.year < 1900:
        return False, "implausible_dob"
    if (today - d).days > 130 * 365:
        return False, "implausible_dob"
    return True, None


def age_from_dob(iso: str | None) -> int | None:
    if not iso:
        return None
    try:
        d = date.fromisoformat(iso)
    except ValueError:
        return None
    today = date.today()
    return today.year - d.year - ((today.month, today.day) < (d.month, d.day))
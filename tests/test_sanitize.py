from datetime import date, timedelta

from app.sanitize import (age_from_dob, clean_text, normalize_sex, parse_date, parse_datetime,
                          parse_float, plausible_dob, valid_email, valid_phone)


def test_parse_date_formats():
    assert parse_date("1980-05-20") == "1980-05-20"
    assert parse_date("20/12/2026") == "2026-12-20"      # %d/%m/%Y
    assert parse_date("12/20/2026") == "2026-12-20"      # %m/%d/%Y
    assert parse_date("20-Dec-2026") == "2026-12-20"     # %d-%b-%Y
    assert parse_date("20261220") == "2026-12-20"        # compact
    assert parse_date("2026-12-20T14:30:00") == "2026-12-20"  # time component dropped
    assert parse_date("2026/12/20") == "2026-12-20"


def test_parse_date_rejects():
    assert parse_date(None) is None
    assert parse_date("") is None
    assert parse_date("N/A") is None
    assert parse_date("garbage") is None
    assert parse_date("2026-13-45") is None


def test_parse_datetime():
    assert parse_datetime("2026-01-05T09:30") == "2026-01-05T09:30"
    assert parse_datetime("2026-01-05 09:30:00") == "2026-01-05T09:30"
    assert parse_datetime("2026-01-05T09:30:00Z") == "2026-01-05T09:30"  # container runs UTC
    assert parse_datetime("2026-01-05") == "2026-01-05T00:00"
    assert parse_datetime("not a datetime") is None
    assert parse_datetime(None) is None


def test_parse_float():
    assert parse_float("7.4") == 7.4
    assert parse_float("1,200") == 1200.0
    assert parse_float("5.2 mg/dL") == 5.2
    assert parse_float("-3") == -3.0
    assert parse_float("abc") is None
    assert parse_float("") is None
    assert parse_float(None) is None


def test_normalize_sex():
    assert normalize_sex("M") == "male"
    assert normalize_sex("female") == "female"
    assert normalize_sex("2") == "female"
    assert normalize_sex("other") == "other"
    assert normalize_sex("banana") == "unknown"
    assert normalize_sex(None) == "unknown"


def test_contact_validators():
    assert valid_email("a@b.com")
    assert not valid_email("not-an-email")
    assert not valid_email("a@b")
    assert not valid_email(None)
    assert valid_phone("+353 87 123 4567")
    assert valid_phone("(01) 234 5678")
    assert not valid_phone("abc")
    assert not valid_phone("123")


def test_clean_text():
    assert clean_text("  <b>Hello</b>   world  ") == "Hello world"
    assert clean_text("null") is None
    assert clean_text("  NaN ") is None
    assert clean_text(None) is None
    assert clean_text("abc", 2) == "ab"
    assert clean_text("line\x00break") == "linebreak"


def test_plausible_dob():
    assert plausible_dob("1980-05-20") == (True, None)
    assert plausible_dob(None) == (True, None)
    future = (date.today() + timedelta(days=10)).isoformat()
    assert plausible_dob(future) == (False, "future_dob")
    assert plausible_dob("1890-01-01") == (False, "implausible_dob")
    ancient = (date.today() - timedelta(days=131 * 365)).isoformat()
    assert plausible_dob(ancient) == (False, "implausible_dob")


def test_age_from_dob():
    assert age_from_dob(None) is None
    assert age_from_dob("garbage") is None
    assert age_from_dob(date.today().isoformat()) == 0
    last_year = date.today() - timedelta(days=365)
    assert age_from_dob(last_year.isoformat()) in (0, 1)
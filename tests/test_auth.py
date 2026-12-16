from app.auth import hash_password, make_token, read_token, verify_password


def test_password_hash_roundtrip():
    pw_hash, salt = hash_password("s3cret-pass")
    assert verify_password("s3cret-pass", pw_hash, salt)
    assert not verify_password("wrong-pass", pw_hash, salt)


def test_password_salt_is_random_and_effective():
    h1, s1 = hash_password("same-password")
    h2, s2 = hash_password("same-password")
    assert s1 != s2
    assert h1 != h2
    assert verify_password("same-password", h2, s2)
    # a hash from one salt must not verify against another
    assert not verify_password("same-password", h1, s2)


def test_token_roundtrip():
    token = make_token(42)
    assert read_token(token) == 42


def test_token_tamper_rejected():
    token = make_token(7)
    payload, _sig = token.rsplit(".", 1)
    forged = payload + "." + ("0" * len(_sig))
    assert read_token(forged) is None
    assert read_token("garbage") is None
    assert read_token("") is None


def test_token_expiry_enforced():
    expired = make_token(9, ttl_days=-1)
    assert read_token(expired) is None
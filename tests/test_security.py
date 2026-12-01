import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest

from app.core import security as sec

BOT = "123456:TEST-TOKEN"


def make_init_data(token=BOT, user=None, auth_date=None, extra=None, tamper=None):
    """Незалежна від коду реалізація підпису за специфікацією Telegram."""
    user = user or {"id": 42, "first_name": "Test", "username": "tester"}
    fields = {"auth_date": str(int(auth_date if auth_date is not None else time.time())),
              "user": json.dumps(user, separators=(",", ":")), "query_id": "AAH"}
    fields.update(extra or {})
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if tamper:
        fields.update(tamper)
    return urlencode(fields)


def test_code_alphabet_and_length():
    codes = {sec.new_code() for _ in range(200)}
    assert len(codes) == 200
    assert all(len(c) == 8 and set(c) <= set(sec.CODE_ALPHABET) for c in codes)
    assert not set("ILO01") & set(sec.CODE_ALPHABET)


def test_normalize_and_format_code():
    assert sec.normalize_code(" abcd-efgh ") == "ABCDEFGH"
    assert sec.format_code("ABCDEFGH") == "ABCD-EFGH"
    assert sec.normalize_code(sec.format_code("ABCDEFGH")) == "ABCDEFGH"


def test_api_key_shape_and_hash():
    full, prefix, digest = sec.new_api_key()
    assert full.startswith(f"oms_{prefix}_")
    assert digest == hashlib.sha256(full.encode()).hexdigest()
    assert len(digest) == 64 and full not in digest


def test_init_data_valid():
    data = sec.verify_init_data(make_init_data(), BOT)
    assert data["user"]["id"] == 42


def test_init_data_tampered_user_rejected():
    bad = make_init_data(tamper={"user": json.dumps({"id": 1, "first_name": "Evil"})})
    with pytest.raises(sec.InitDataError):
        sec.verify_init_data(bad, BOT)


def test_init_data_wrong_token_rejected():
    with pytest.raises(sec.InitDataError):
        sec.verify_init_data(make_init_data(token="999:OTHER"), BOT)


def test_init_data_expired_and_future_rejected():
    with pytest.raises(sec.InitDataError):
        sec.verify_init_data(make_init_data(auth_date=time.time() - 7200), BOT, max_age_seconds=3600)
    with pytest.raises(sec.InitDataError):
        sec.verify_init_data(make_init_data(auth_date=time.time() + 3600), BOT)


def test_init_data_missing_hash_or_token():
    with pytest.raises(sec.InitDataError):
        sec.verify_init_data("auth_date=1&user=%7B%7D", BOT)
    with pytest.raises(sec.InitDataError):
        sec.verify_init_data(make_init_data(), "")


def test_password_roundtrip():
    pytest.importorskip("argon2")
    h = sec.hash_password("correct horse battery")
    assert h != "correct horse battery"
    assert sec.verify_password(h, "correct horse battery")
    assert not sec.verify_password(h, "wrong")
    assert not sec.verify_password(None, "anything")


def test_init_data_multiple_bot_tokens():
    other = "777:OTHER-BOT"
    data = make_init_data(token=other)
    assert sec.verify_init_data_multi(data, f"{BOT}, {other}")["user"]["id"] == 42
    with pytest.raises(sec.InitDataError):
        sec.verify_init_data_multi(data, BOT)
    with pytest.raises(sec.InitDataError):
        sec.verify_init_data_multi(data, " , ")

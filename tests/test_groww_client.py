import hashlib
import json
from datetime import datetime, timedelta, timezone

import httpx
import pyotp
import pytest

from app.services import groww

SECRET_B32 = pyotp.random_base32()


def _install(monkeypatch, handler):
    monkeypatch.setattr(groww, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))


def test_totp_token_request_format(monkeypatch):
    seen = {}

    def handler(req: httpx.Request):
        seen["url"], seen["auth"], seen["body"] = str(req.url), req.headers["Authorization"], json.loads(req.content)
        return httpx.Response(200, json={"token": "ACCESS"})

    _install(monkeypatch, handler)
    assert groww.generate_access_token("totp", "TOTP_TOKEN", SECRET_B32) == "ACCESS"
    assert seen["url"] == "https://api.groww.in/v1/token/api/access"
    assert seen["auth"] == "Bearer TOTP_TOKEN"
    assert seen["body"]["key_type"] == "totp"
    assert pyotp.TOTP(SECRET_B32).verify(seen["body"]["totp"], valid_window=1)


def test_api_key_checksum(monkeypatch):
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"token": "T"})

    _install(monkeypatch, handler)
    groww.generate_access_token("api_key", "KEY", "s3cret")
    b = seen["body"]
    assert b["key_type"] == "approval"
    assert b["checksum"] == hashlib.sha256(f"s3cret{b['timestamp']}".encode()).hexdigest()


def test_invalid_totp_secret():
    with pytest.raises(groww.GrowwError, match="TOTP secret"):
        groww.generate_access_token("totp", "TOTP_TOKEN", "not-base32-!!")


def test_auth_error_and_holdings_parsing(monkeypatch):
    _install(monkeypatch, lambda req: httpx.Response(401, json={}))
    with pytest.raises(groww.GrowwError) as ei:
        groww.fetch_holdings_raw("bad")
    assert ei.value.auth

    payload = {"status": "SUCCESS", "payload": {"holdings": [{"trading_symbol": "INFY", "quantity": 2, "average_price": 1500}]}}
    _install(monkeypatch, lambda req: httpx.Response(200, json=payload))
    assert groww.fetch_holdings_raw("ok")[0]["trading_symbol"] == "INFY"


def test_failure_status_is_error(monkeypatch):
    _install(monkeypatch, lambda req: httpx.Response(200, json={"status": "FAILURE", "error": {"message": "Bad key"}}))
    with pytest.raises(groww.GrowwError, match="Bad key"):
        groww.fetch_holdings_raw("x")


def test_token_rollover():
    ist = groww.IST
    at_7am = datetime(2026, 1, 5, 7, 0, tzinfo=ist)
    at_5am = datetime(2026, 1, 5, 5, 0, tzinfo=ist)
    assert groww._last_rollover(at_7am) == datetime(2026, 1, 5, 6, 0, tzinfo=ist)
    assert groww._last_rollover(at_5am) == datetime(2026, 1, 4, 6, 0, tzinfo=ist)
    assert groww._last_rollover(datetime.now(timezone.utc)) <= datetime.now(timezone.utc) + timedelta(seconds=1)

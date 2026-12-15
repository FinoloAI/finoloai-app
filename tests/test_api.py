from datetime import date, timedelta
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from app.db import SessionLocal
from app.models import GrowwConnection, LabRun
from app.services import market


def fake_closes(symbols, start, end):
    """Deterministic synthetic prices for any symbols / dates (no network)."""
    idx = pd.bdate_range(start, end)
    rng = np.random.default_rng(len(symbols))
    m = rng.normal(0.0003, 0.01, len(idx))
    cols = {}
    for i, s in enumerate(sorted(symbols)):
        b = 0.5 + (i % 8) * 0.15
        cols[s] = 100 * np.exp(np.cumsum(b * m + rng.normal(0, 0.006 + 0.0005 * (i % 6), len(idx))))
    return pd.DataFrame(cols, index=idx), pd.Series(10000 * np.exp(np.cumsum(m)), index=idx)


@pytest.fixture(autouse=True)
def offline_market():
    market._price_cache.clear()
    with patch.object(market, "load_closes", side_effect=fake_closes):
        yield


# ------------------------------------------------------------------ auth


def test_signup_login_logout_flow(client):
    r = client.post("/api/auth/signup", json={"email": "User@Example.com", "password": "abc12345"})
    assert r.status_code == 201 and r.json()["email"] == "user@example.com"
    assert client.get("/api/auth/me").status_code == 200
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/auth/me").status_code == 401
    assert client.post("/api/auth/login", json={"email": "user@example.com", "password": "wrong999"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "user@example.com", "password": "abc12345"}).status_code == 200


def test_duplicate_and_weak_password(client):
    assert client.post("/api/auth/signup", json={"email": "x@example.com", "password": "short"}).status_code == 422
    assert client.post("/api/auth/signup", json={"email": "x@example.com", "password": "abcdefgh"}).status_code == 422
    assert client.post("/api/auth/signup", json={"email": "x@example.com", "password": "abc12345"}).status_code == 201
    assert client.post("/api/auth/signup", json={"email": "x@example.com", "password": "abc12345"}).status_code == 409


def test_change_password_invalidates_old_sessions(auth_client):
    old = auth_client.cookies.get("finolo_session")
    r = auth_client.post("/api/auth/change-password", json={"current_password": "secret123", "new_password": "newpass456"})
    assert r.status_code == 204
    assert auth_client.get("/api/auth/me").status_code == 200
    auth_client.cookies.set("finolo_session", old)
    assert auth_client.get("/api/auth/me").status_code == 401


def test_protected_routes_require_auth(client):
    for path in ["/api/groww/status", "/api/portfolio/holdings", "/api/portfolio/analytics", "/api/screener", "/api/lab/runs"]:
        assert client.get(path).status_code == 401


# ------------------------------------------------------------------ groww


def test_groww_connect_encrypts_credentials(auth_client):
    raw = [{"trading_symbol": "TCS", "isin": "INE467B01029", "quantity": 3, "average_price": 3500}]
    with patch("app.services.groww.generate_access_token", return_value="tok"), patch(
        "app.services.groww.fetch_holdings_raw", return_value=raw
    ):
        r = auth_client.post("/api/groww/connect", json={"method": "totp", "api_key": "my-totp-token", "secret": "MYTOTPSECRET"})
    assert r.status_code == 200, r.text
    with SessionLocal() as db:
        conn = db.query(GrowwConnection).one()
        assert "my-totp-token" not in conn.api_key_enc and "MYTOTPSECRET" not in conn.secret_enc
    assert [h["trading_symbol"] for h in auth_client.get("/api/portfolio/holdings").json()] == ["TCS"]


def test_groww_connect_error_is_reported(auth_client):
    from app.services.groww import GrowwError

    with patch("app.services.groww.generate_access_token", side_effect=GrowwError("Groww rejected these credentials.")):
        r = auth_client.post("/api/groww/connect", json={"method": "api_key", "api_key": "xxxxxxxx", "secret": "yyyyyyyy"})
    assert r.status_code == 400 and "rejected" in r.json()["detail"]


# ------------------------------------------------------------------ analytics


def test_portfolio_analytics(auth_client):
    assert auth_client.get("/api/portfolio/analytics").status_code == 404  # no holdings yet
    assert auth_client.post("/api/groww/demo").status_code == 200
    r = auth_client.get("/api/portfolio/analytics?lookback_days=120")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["lookback_days"] == 120
    assert {h["symbol"] for h in d["holdings"]} >= {"RELIANCE", "INFY"}
    assert d["portfolio"]["beta"] is not None and d["correlation"]["symbols"]
    text = r.text.lower()
    assert "recommend" not in text and "signal" not in text


def test_screener_uses_lagged_data_and_user_filters(auth_client):
    meta = auth_client.get("/api/screener/meta").json()
    assert meta["data_lag_days"] == 90
    r = auth_client.get("/api/screener", params={"filters": "beta::1", "sort": "annual_volatility"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert date.fromisoformat(d["as_of"]) <= date.today() - timedelta(days=90)
    assert d["rows"] and all(row["beta"] <= 1 for row in d["rows"])
    vols = [row["annual_volatility"] for row in d["rows"]]
    assert vols == sorted(vols)
    assert auth_client.get("/api/screener", params={"filters": "score:0:"}).status_code == 422
    assert auth_client.get("/api/screener", params={"filters": "garbage"}).status_code == 422


def test_lab_rejects_periods_inside_the_data_lag(auth_client):
    recent = date.today() - timedelta(days=60)
    r = auth_client.post(
        "/api/lab/runs",
        json={"formation_start": (recent - timedelta(days=120)).isoformat(), "formation_end": recent.isoformat(), "holding_days": 20},
    )
    assert r.status_code == 422 and "delayed" in r.json()["detail"]
    assert auth_client.post("/api/lab/runs", json={"model": "beta_garch"}).status_code == 422  # no preset / dates


def test_lab_run_end_to_end(auth_client):
    from app.worker import process

    r = auth_client.post("/api/lab/runs", json={"preset": "bearish_2022", "model": "beta_garch", "top_n": 3})
    assert r.status_code == 202, r.text
    run_id = r.json()["id"]
    assert auth_client.post("/api/lab/runs", json={"preset": "bearish_2022"}).status_code == 409  # one at a time
    process(run_id)
    d = auth_client.get(f"/api/lab/runs/{run_id}").json()
    assert d["status"] == "done", d["error"]
    keys = {s["key"] for s in d["result"]["strategies"]}
    assert {"expected_sharpe", "notebook_ascending"} <= keys
    assert d["result"]["holding"]["start"] >= "2022-12-01"
    listing = auth_client.get("/api/lab/runs").json()
    assert listing[0]["id"] == run_id and "result" not in listing[0]
    with SessionLocal() as db:
        assert db.get(LabRun, run_id).params["formation_start"] == "2022-09-01"

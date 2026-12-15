"""Groww Trade API integration.

Groww does not offer a third-party "Sign in with Groww" OAuth flow. Each user
creates their own credentials at https://groww.in/trade-api/api-keys (requires an
active Trading API subscription) and pastes them into Finolo once:

  * TOTP flow (recommended, no daily approval): TOTP token + TOTP secret.
    Finolo generates the 6-digit code itself with pyotp.
  * API key flow: API key + secret. Groww requires the key to be approved daily
    on the Groww Cloud page before tokens can be issued.

Credentials are stored encrypted (Fernet). Access tokens are cached and refreshed
when they are older than the last 06:00 IST rollover, or when Groww rejects them.
"""

import binascii
import hashlib
import logging
import time as _time
import uuid
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pyotp

from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import GrowwConnection, Holding, utcnow
from ..security import decrypt, encrypt

log = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")

DEMO_HOLDINGS = [
    {"trading_symbol": "RELIANCE", "isin": "INE002A01018", "quantity": 12, "average_price": 1290.0},
    {"trading_symbol": "HDFCBANK", "isin": "INE040A01034", "quantity": 20, "average_price": 815.0},
    {"trading_symbol": "INFY", "isin": "INE009A01021", "quantity": 15, "average_price": 1450.0},
    {"trading_symbol": "TCS", "isin": "INE467B01029", "quantity": 6, "average_price": 3100.0},
    {"trading_symbol": "ICICIBANK", "isin": "INE090A01021", "quantity": 18, "average_price": 1260.0},
    {"trading_symbol": "ITC", "isin": "INE154A01025", "quantity": 60, "average_price": 405.0},
]


GROWW_BASE = "https://api.groww.in/v1"


class GrowwError(Exception):
    """User-facing error talking to Groww."""

    def __init__(self, message: str, auth: bool = False):
        super().__init__(message)
        self.auth = auth


def _last_rollover(now: datetime) -> datetime:
    now_ist = now.astimezone(IST)
    rollover = datetime.combine(now_ist.date(), time(6, 0), tzinfo=IST)
    if now_ist < rollover:
        rollover -= timedelta(days=1)
    return rollover


def _headers(key_or_token: str) -> dict:
    # Mirrors the official growwapi SDK. We call the REST API directly because the
    # SDK pins protobuf<6, which conflicts with TensorFlow (used for the LSTM model).
    return {
        "Authorization": f"Bearer {key_or_token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-API-VERSION": "1.0",
        "x-request-id": str(uuid.uuid4()),
    }


def _raise_for(resp: httpx.Response) -> dict:
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.status_code in (401, 403):
        raise GrowwError(
            "Groww rejected these credentials. Check the key/secret, that the key is approved for today "
            "(API-key flow), and that your Trading API subscription is active.",
            auth=True,
        )
    if resp.status_code == 429:
        raise GrowwError("Groww rate limit reached. Please try again in a minute.")
    err = body.get("error") if isinstance(body, dict) else None
    if not resp.is_success or (isinstance(body, dict) and body.get("status") == "FAILURE"):
        msg = (err or {}).get("displayMessage") or (err or {}).get("message") or f"HTTP {resp.status_code}"
        raise GrowwError(f"Groww error: {str(msg)[:200]}", auth=resp.status_code == 400 and "token" in str(msg).lower())
    return body if isinstance(body, dict) else {}


def _client() -> httpx.Client:
    return httpx.Client(timeout=get_settings().groww_timeout_seconds)


def generate_access_token(method: str, api_key: str, secret: str) -> str:
    if method == "totp":
        try:
            data = {"key_type": "totp", "totp": pyotp.TOTP(secret.replace(" ", "").upper()).now()}
        except (binascii.Error, ValueError) as exc:
            raise GrowwError("The TOTP secret is not valid. Copy it exactly as shown on Groww Cloud.") from exc
    elif method == "api_key":
        ts = str(int(_time.time()))
        data = {"key_type": "approval", "checksum": hashlib.sha256((secret + ts).encode()).hexdigest(), "timestamp": int(ts)}
    else:
        raise GrowwError(f"Unsupported connection method: {method}")
    try:
        with _client() as c:
            body = _raise_for(c.post(f"{GROWW_BASE}/token/api/access", headers=_headers(api_key), json=data))
    except httpx.HTTPError as exc:
        raise GrowwError("Could not reach Groww. Please try again.") from exc
    token = body.get("token") or (body.get("payload") or {}).get("token")
    if not token:
        raise GrowwError("Groww did not return an access token")
    return str(token)


def fetch_holdings_raw(access_token: str) -> list[dict]:
    try:
        with _client() as c:
            body = _raise_for(c.get(f"{GROWW_BASE}/holdings/user", headers=_headers(access_token)))
    except httpx.HTTPError as exc:
        raise GrowwError("Could not reach Groww. Please try again.") from exc
    payload = body.get("payload", body)
    return list(payload.get("holdings") or [])


def _is_auth_error(exc: GrowwError) -> bool:
    return exc.auth


def _ensure_token(db: Session, conn: GrowwConnection, force: bool = False) -> str:
    token = decrypt(conn.access_token_enc)
    fresh = conn.token_obtained_at is not None and conn.token_obtained_at.replace(
        tzinfo=conn.token_obtained_at.tzinfo or timezone.utc
    ) > _last_rollover(datetime.now(timezone.utc))
    if token and fresh and not force:
        return token

    api_key, secret = decrypt(conn.api_key_enc), decrypt(conn.secret_enc)
    if not api_key or not secret:
        raise GrowwError("Stored Groww credentials are unreadable. Please reconnect your Groww account.")
    token = generate_access_token(conn.method, api_key, secret)
    conn.access_token_enc = encrypt(token)
    conn.token_obtained_at = utcnow()
    db.commit()
    return token


def connect(db: Session, user_id: str, method: str, api_key: str, secret: str) -> GrowwConnection:
    """Validate credentials against Groww, then store them encrypted."""
    token = generate_access_token(method, api_key, secret)
    raw = fetch_holdings_raw(token)  # proves the token works for portfolio reads

    conn = db.query(GrowwConnection).filter_by(user_id=user_id).one_or_none() or GrowwConnection(user_id=user_id)
    conn.method = method
    conn.api_key_enc = encrypt(api_key)
    conn.secret_enc = encrypt(secret)
    conn.access_token_enc = encrypt(token)
    conn.token_obtained_at = utcnow()
    conn.status = "connected"
    conn.last_error = None
    db.add(conn)
    db.flush()
    _store_holdings(db, user_id, raw)
    conn.last_synced_at = utcnow()
    db.commit()
    return conn


def connect_demo(db: Session, user_id: str) -> GrowwConnection:
    conn = db.query(GrowwConnection).filter_by(user_id=user_id).one_or_none() or GrowwConnection(user_id=user_id)
    conn.method = "demo"
    conn.api_key_enc = conn.secret_enc = conn.access_token_enc = None
    conn.status = "connected"
    conn.last_error = None
    db.add(conn)
    db.flush()
    _store_holdings(db, user_id, DEMO_HOLDINGS)
    conn.last_synced_at = utcnow()
    db.commit()
    return conn


def sync_holdings(db: Session, conn: GrowwConnection) -> list[Holding]:
    if conn.method == "demo":
        _store_holdings(db, conn.user_id, DEMO_HOLDINGS)
    else:
        try:
            token = _ensure_token(db, conn)
            try:
                raw = fetch_holdings_raw(token)
            except GrowwError as exc:
                if not _is_auth_error(exc):
                    raise
                raw = fetch_holdings_raw(_ensure_token(db, conn, force=True))
        except GrowwError as exc:
            conn.status = "error"
            conn.last_error = str(exc)
            db.commit()
            raise
        _store_holdings(db, conn.user_id, raw)
    conn.status = "connected"
    conn.last_error = None
    conn.last_synced_at = utcnow()
    db.commit()
    return db.query(Holding).filter_by(user_id=conn.user_id).all()


def _store_holdings(db: Session, user_id: str, raw: list[dict]) -> None:
    db.query(Holding).filter_by(user_id=user_id).delete()
    now = utcnow()
    seen = set()
    for h in raw:
        sym = str(h.get("trading_symbol") or "").strip().upper()
        qty = float(h.get("quantity") or 0)
        if not sym or qty <= 0 or sym in seen:
            continue
        seen.add(sym)
        db.add(
            Holding(
                user_id=user_id,
                trading_symbol=sym,
                isin=h.get("isin"),
                quantity=qty,
                average_price=float(h.get("average_price") or 0),
                synced_at=now,
            )
        )
    db.flush()

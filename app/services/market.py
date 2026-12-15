"""Market data, feature caching and the three user-facing computations.

* Portfolio analytics  - descriptive metrics on the user's own holdings (current data).
* Screener             - market-wide metrics on data lagged by PUBLIC_DATA_LAG_DAYS.
* Strategy Lab         - historical backtests; the whole period ends before the lag.

None of these produce buy / sell / hold calls, ratings, targets or forecasts.
"""

import logging
import threading
import time
from datetime import date, timedelta

import pandas as pd
from finolo_engine import data as market_data
from finolo_engine.analytics import portfolio_analytics
from finolo_engine.backtest import PRESETS, run_backtest
from finolo_engine.features import garch_volatility, log_returns, lstm_available
from finolo_engine.screener import universe_metrics
from finolo_engine.universe import NIFTY50, from_yahoo, to_yahoo
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Holding, ScreenerSnapshot, StockFeature

log = logging.getLogger(__name__)

# The 15 stocks used in Bearish_Test2.ipynb (ZOMATO is now ETERNAL).
NOTEBOOK_UNIVERSE = [
    "INFY", "TCS", "HDFCBANK", "ICICIBANK", "RELIANCE", "ASIANPAINT", "MARUTI", "SUNPHARMA",
    "ITC", "LT", "ULTRACEMCO", "BAJAJ-AUTO", "TITAN", "WIPRO", "ETERNAL",
]  # fmt: skip
UNIVERSES = {"notebook15": NOTEBOOK_UNIVERSE, "nifty50": sorted(NIFTY50)}

_price_cache: dict[tuple, tuple[float, pd.DataFrame]] = {}
_price_lock = threading.Lock()


def data_cutoff() -> date:
    """Latest date public, market-wide content may use."""
    return date.today() - timedelta(days=get_settings().public_data_lag_days)


def load_closes(symbols: list[str], start: date, end: date) -> tuple[pd.DataFrame, pd.Series]:
    """(closes by NSE symbol, index closes) between start and end, cached in-process."""
    s = get_settings()
    key = (tuple(sorted(symbols)), start, end)
    now = time.monotonic()
    with _price_lock:
        hit = _price_cache.get(key)
        if hit and now - hit[0] < s.price_cache_seconds:
            raw = hit[1]
        else:
            raw = None
    if raw is None:
        raw = market_data.fetch_closes([to_yahoo(x) for x in symbols] + [s.market_index], start, end)
        with _price_lock:
            _price_cache[key] = (now, raw)
            if len(_price_cache) > 64:
                _price_cache.pop(next(iter(_price_cache)))
    if s.market_index not in raw.columns:
        raise RuntimeError("Could not download NIFTY 50 index data. Please try again later.")
    raw = raw[(raw.index >= pd.Timestamp(start)) & (raw.index <= pd.Timestamp(end))]
    return raw.drop(columns=[s.market_index]).rename(columns=from_yahoo), raw[s.market_index].dropna()


def cached_garch(db: Session, closes: pd.DataFrame, lookback_days: int) -> dict[str, float | None]:
    """Daily GARCH(1,1) volatility per symbol, cached by (symbol, as_of, lookback)."""
    if closes.empty:
        return {}
    as_of = closes.index.max().date()
    symbols = list(closes.columns)
    have = {
        f.symbol: f.data.get("garch_vol")
        for f in db.query(StockFeature).filter(
            StockFeature.symbol.in_(symbols),
            StockFeature.as_of == as_of,
            StockFeature.lookback_days == lookback_days,
            StockFeature.lstm.is_(False),
        )
    }
    for sym in symbols:
        if sym in have:
            continue
        r = log_returns(closes[sym])
        g = garch_volatility(r) if len(r) >= 30 else None
        have[sym] = g
        try:
            db.add(StockFeature(symbol=sym, as_of=as_of, lookback_days=lookback_days, lstm=False, data={"garch_vol": g}))
            db.commit()
        except IntegrityError:
            db.rollback()
    return have


# ---------------------------------------------------------------- portfolio

def analyse_portfolio(db: Session, user_id: str, lookback_days: int) -> dict | None:
    holdings = [
        {"symbol": h.trading_symbol, "quantity": h.quantity, "average_price": h.average_price}
        for h in db.query(Holding).filter_by(user_id=user_id).all()
    ]
    if not holdings:
        return None
    end = date.today()
    closes, index = load_closes([h["symbol"] for h in holdings], end - timedelta(days=lookback_days), end)
    out = portfolio_analytics(holdings, closes, index, cached_garch(db, closes, lookback_days))
    out["as_of"] = closes.index.max().date().isoformat() if not closes.empty else None
    out["lookback_days"] = lookback_days
    out["missing_data"] = sorted({h["symbol"] for h in holdings} - set(closes.columns))
    return out


# ---------------------------------------------------------------- screener

def screener_snapshot(db: Session, lookback_days: int) -> ScreenerSnapshot:
    cutoff = data_cutoff()
    snap = (
        db.query(ScreenerSnapshot)
        .filter(ScreenerSnapshot.lookback_days == lookback_days, ScreenerSnapshot.as_of <= cutoff)
        .order_by(ScreenerSnapshot.as_of.desc())
        .first()
    )
    if snap and (cutoff - snap.as_of).days <= 3:  # weekends / holidays
        return snap
    closes, index = load_closes(sorted(NIFTY50), cutoff - timedelta(days=lookback_days), cutoff)
    if closes.empty:
        raise RuntimeError("No market data available for the screener")
    rows = universe_metrics(closes, index, cached_garch(db, closes, lookback_days))
    as_of = closes.index.max().date()
    existing = db.query(ScreenerSnapshot).filter_by(as_of=as_of, lookback_days=lookback_days).one_or_none()
    if existing:
        return existing
    snap = ScreenerSnapshot(as_of=as_of, lookback_days=lookback_days, rows=rows)
    db.add(snap)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        snap = db.query(ScreenerSnapshot).filter_by(as_of=as_of, lookback_days=lookback_days).one()
    return snap


# ---------------------------------------------------------------- strategy lab

def resolve_lab_params(params: dict) -> dict:
    """Fill a preset, validate the dates against the data lag. Raises ValueError."""
    p = dict(params)
    if p.get("preset"):
        preset = next((x for x in PRESETS if x["key"] == p["preset"]), None)
        if not preset:
            raise ValueError("Unknown preset")
        p.update({k: preset[k] for k in ("formation_start", "formation_end", "holding_days")})
    fs, fe = date.fromisoformat(str(p["formation_start"])), date.fromisoformat(str(p["formation_end"]))
    hold = int(p["holding_days"])
    if (fe - fs).days < 45:
        raise ValueError("The formation window must be at least about 45 days long")
    if (fe - fs).days > 3 * 365:
        raise ValueError("The formation window can be at most 3 years")
    # ~1.5 calendar days per trading day, plus a margin for holidays.
    if fe + timedelta(days=int(hold * 1.5) + 10) > data_cutoff():
        raise ValueError(
            f"The holding period must end before {data_cutoff().isoformat()} "
            f"(market data in the lab is delayed by {get_settings().public_data_lag_days} days)"
        )
    if p.get("universe", "notebook15") not in UNIVERSES:
        raise ValueError("Unknown universe")
    p.update(formation_start=fs.isoformat(), formation_end=fe.isoformat(), holding_days=hold)
    p.setdefault("universe", "notebook15")
    p.setdefault("model", "beta_garch")
    p.setdefault("top_n", 5)
    return p


def run_lab(params: dict) -> dict:
    s = get_settings()
    fs, fe = date.fromisoformat(params["formation_start"]), date.fromisoformat(params["formation_end"])
    end = min(fe + timedelta(days=int(params["holding_days"] * 1.6) + 15), data_cutoff())
    closes, index = load_closes(UNIVERSES[params["universe"]], fs - timedelta(days=7), end)
    result = run_backtest(
        closes,
        index,
        fs,
        fe,
        holding_days=params["holding_days"],
        model_key=params["model"],
        top_n=params["top_n"],
        use_lstm=s.enable_lstm and lstm_available(),
        lstm_window=s.lstm_window,
        lstm_epochs=s.lstm_epochs,
    )
    result["params"] = params
    result["survivorship_note"] = params["universe"] == "nifty50"
    return result

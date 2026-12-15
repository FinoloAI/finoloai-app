"""Portfolio analytics, screener and Strategy Lab endpoints."""

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from finolo_engine.backtest import PRESETS, SELECTIONS
from finolo_engine.features import lstm_available
from finolo_engine.scoring import MODELS
from finolo_engine.screener import FIELDS, screen
from finolo_engine.universe import NIFTY50
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..deps import get_current_user
from ..models import LabRun, User, utcnow
from ..schemas import LabIn, LabOut, LabSummaryOut
from ..services import market

router = APIRouter(prefix="/api", tags=["analytics"])

MAX_LAB_RUNS_PER_HOUR = 10


@router.get("/portfolio/analytics")
def portfolio_analytics(
    lookback_days: int | None = Query(default=None, ge=60, le=730),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        out = market.analyse_portfolio(db, user.id, lookback_days or user.lookback_days)
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    if out is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No holdings yet. Connect Groww and sync first.")
    return out


@router.get("/screener/meta")
def screener_meta(user: User = Depends(get_current_user)):
    return {
        "fields": [{"key": k, "label": v[0], "unit": v[1]} for k, v in FIELDS.items()],
        "sectors": sorted(set(NIFTY50.values())),
        "data_lag_days": get_settings().public_data_lag_days,
        "data_cutoff": market.data_cutoff().isoformat(),
    }


def _parse_filters(raw: str | None) -> dict[str, tuple[float | None, float | None]]:
    """'beta:0:1,annual_volatility::0.3' -> {'beta': (0, 1), 'annual_volatility': (None, 0.3)}"""
    out: dict[str, tuple[float | None, float | None]] = {}
    if not raw:
        return out
    for part in raw.split(","):
        bits = part.split(":")
        if len(bits) != 3:
            raise ValueError(f"Bad filter {part!r}; use field:min:max")
        field, lo, hi = bits
        out[field] = (float(lo) if lo else None, float(hi) if hi else None)
    return out


@router.get("/screener")
def screener(
    filters: str | None = Query(default=None, description="field:min:max,... e.g. beta::1,sharpe:0.5:"),
    sector: list[str] | None = Query(default=None),
    sort: str = "symbol",
    descending: bool = False,
    lookback_days: int = Query(default=180, ge=60, le=730),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        snap = market.screener_snapshot(db, lookback_days)
        rows = screen(snap.rows, _parse_filters(filters), sector, sort, descending)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    return {"as_of": snap.as_of.isoformat(), "lookback_days": lookback_days, "count": len(rows), "rows": rows}


@router.get("/lab/meta")
def lab_meta(user: User = Depends(get_current_user)):
    ok = lstm_available() and get_settings().enable_lstm
    return {
        "presets": PRESETS,
        "selections": SELECTIONS,
        "universes": {"notebook15": "Notebook's 15 stocks", "nifty50": "Current NIFTY 50 (survivorship bias)"},
        "models": [
            {"key": m.key, "label": m.label, "available": ok or not m.needs_lstm} for m in MODELS.values()
        ],
        "data_cutoff": market.data_cutoff().isoformat(),
    }


@router.post("/lab/runs", response_model=LabOut, status_code=202)
def create_lab_run(body: LabIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        params = market.resolve_lab_params(body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    active = (
        db.query(LabRun)
        .filter(LabRun.user_id == user.id, LabRun.status.in_(["pending", "running"]))
        .first()
    )
    if active:
        raise HTTPException(status.HTTP_409_CONFLICT, "A lab run is already in progress. Wait for it to finish.")
    recent = (
        db.query(LabRun)
        .filter(LabRun.user_id == user.id, LabRun.created_at > utcnow() - timedelta(hours=1))
        .count()
    )
    if recent >= MAX_LAB_RUNS_PER_HOUR:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many lab runs this hour. Try again later.")
    run = LabRun(user_id=user.id, params=params)
    db.add(run)
    db.commit()
    return run


@router.get("/lab/runs", response_model=list[LabSummaryOut])
def list_lab_runs(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return db.query(LabRun).filter_by(user_id=user.id).order_by(LabRun.created_at.desc()).limit(20).all()


@router.get("/lab/runs/{run_id}", response_model=LabOut)
def get_lab_run(run_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    run = db.get(LabRun, run_id)
    if not run or run.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Lab run not found")
    return run

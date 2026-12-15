from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..deps import get_current_user
from ..models import GrowwConnection, Holding, User
from ..schemas import GrowwConnectIn, GrowwStatusOut, HoldingOut
from ..services import groww as groww_service
from ..services.groww import GrowwError

router = APIRouter(prefix="/api", tags=["groww"])


def _status(conn: GrowwConnection | None) -> GrowwStatusOut:
    demo = get_settings().demo_mode
    if not conn:
        return GrowwStatusOut(connected=False, demo_available=demo)
    return GrowwStatusOut(
        connected=True,
        method=conn.method,
        status=conn.status,
        last_error=conn.last_error,
        last_synced_at=conn.last_synced_at,
        demo_available=demo,
    )


@router.get("/groww/status", response_model=GrowwStatusOut)
def groww_status(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _status(db.query(GrowwConnection).filter_by(user_id=user.id).one_or_none())


@router.post("/groww/connect", response_model=GrowwStatusOut)
def groww_connect(body: GrowwConnectIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        conn = groww_service.connect(
            db, user.id, body.method, body.api_key.strip(), body.secret.strip()
        )
    except GrowwError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return _status(conn)


@router.post("/groww/demo", response_model=GrowwStatusOut)
def groww_demo(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not get_settings().demo_mode:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Demo mode is disabled")
    return _status(groww_service.connect_demo(db, user.id))


@router.delete("/groww/connect", status_code=204)
def groww_disconnect(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.query(GrowwConnection).filter_by(user_id=user.id).delete()
    db.query(Holding).filter_by(user_id=user.id).delete()
    db.commit()


@router.get("/portfolio/holdings", response_model=list[HoldingOut])
def holdings(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return db.query(Holding).filter_by(user_id=user.id).order_by(Holding.trading_symbol).all()


@router.post("/portfolio/sync", response_model=list[HoldingOut])
def sync(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    conn = db.query(GrowwConnection).filter_by(user_id=user.id).one_or_none()
    if not conn:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Connect your Groww account first")
    try:
        result = groww_service.sync_holdings(db, conn)
    except GrowwError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return sorted(result, key=lambda h: h.trading_symbol)

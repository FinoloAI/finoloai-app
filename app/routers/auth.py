from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..deps import clear_session_cookie, get_current_user, set_session_cookie
from ..models import User
from ..ratelimit import limiter
from ..schemas import ChangePasswordIn, LoginIn, PreferencesIn, SignupIn, UserOut
from ..security import hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])
RATE = get_settings().auth_rate_limit


@router.post("/signup", response_model=UserOut, status_code=201)
@limiter.limit(RATE)
def signup(request: Request, body: SignupIn, response: Response, db: Session = Depends(get_db)):
    email = body.email.lower()
    if db.query(User).filter_by(email=email).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists")
    s = get_settings()
    user = User(
        email=email,
        full_name=body.full_name.strip(),
        password_hash=hash_password(body.password),
        lookback_days=s.default_lookback_days,
    )
    db.add(user)
    db.commit()
    set_session_cookie(response, user)
    return user


@router.post("/login", response_model=UserOut)
@limiter.limit(RATE)
def login(request: Request, body: LoginIn, response: Response, db: Session = Depends(get_db)):
    user = db.query(User).filter_by(email=body.email.lower()).first()
    if not verify_password(body.password, user.password_hash if user else None) or not user or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    set_session_cookie(response, user)
    return user


@router.post("/logout", status_code=204)
def logout(response: Response):
    clear_session_cookie(response)


@router.post("/logout-all", status_code=204)
def logout_all(response: Response, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    user.token_version += 1
    db.merge(user)
    db.commit()
    clear_session_cookie(response)


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user


@router.patch("/me", response_model=UserOut)
def update_me(body: PreferencesIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    for field, value in body.model_dump(exclude_none=True).items():
        setattr(user, field, value.strip() if isinstance(value, str) and field == "full_name" else value)
    db.merge(user)
    db.commit()
    return user


@router.post("/change-password", status_code=204)
@limiter.limit(RATE)
def change_password(
    request: Request,
    body: ChangePasswordIn,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is incorrect")
    user.password_hash = hash_password(body.new_password)
    user.token_version += 1  # sign out other sessions
    db.merge(user)
    db.commit()
    set_session_cookie(response, user)


@router.delete("/me", status_code=204)
def delete_account(response: Response, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    db.delete(db.merge(user))
    db.commit()
    clear_session_cookie(response)

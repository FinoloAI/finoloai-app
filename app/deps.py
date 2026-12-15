from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import User
from .security import create_session_token, decode_session_token


def set_session_cookie(response: Response, user: User) -> None:
    s = get_settings()
    response.set_cookie(
        key=s.cookie_name,
        value=create_session_token(user.id, user.token_version),
        max_age=s.session_ttl_hours * 3600,
        httponly=True,
        secure=s.cookie_secure,
        samesite="lax",
        domain=s.cookie_domain,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    s = get_settings()
    response.delete_cookie(s.cookie_name, domain=s.cookie_domain, path="/")


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    unauthorized = HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    token = request.cookies.get(get_settings().cookie_name)
    if not token:
        raise unauthorized
    payload = decode_session_token(token)
    if not payload:
        raise unauthorized
    user = db.get(User, payload.get("sub"))
    if not user or not user.is_active or user.token_version != payload.get("ver"):
        raise unauthorized
    return user

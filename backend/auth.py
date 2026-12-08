from datetime import datetime, timedelta, timezone
import jwt
from pwdlib import PasswordHash
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from .config import settings
from .db import session
from .models import User


hasher = PasswordHash.recommended()
bearer = HTTPBearer()


def token(user: User) -> str:
    return jwt.encode({"sub": user.id, "tenant": user.tenant_id,
                       "ver": user.auth_version or 0,
                       "exp": datetime.now(timezone.utc) + timedelta(hours=8)}, settings().jwt_secret,
                      algorithm="HS256")


def current_user(request: Request, credentials: HTTPAuthorizationCredentials = Depends(bearer),
                 db: Session = Depends(session)) -> User:
    try:
        payload = jwt.decode(credentials.credentials, settings().jwt_secret, algorithms=["HS256"])
        user = db.get(User, payload["sub"])
        if (not user or not user.active or user.tenant_id != payload["tenant"]
                or payload.get("ver", 0) != user.auth_version):
            raise ValueError()
        request.state.audit_user = user
        return user
    except Exception:
        raise HTTPException(401, "登录已失效")


def require(user: User, *roles: str):
    if user.role not in roles:
        raise HTTPException(403, "无权操作")

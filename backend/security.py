"""Account controls with persistent login limits and tenant-scoped auditing."""
import hashlib
from datetime import timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .audit import record
from .auth import current_user, hasher, require, token
from .db import session
from .models import AuditEvent, LoginGuard, User, now

router = APIRouter(prefix="/api", tags=["账号与审计"])
WINDOW = timedelta(minutes=15)


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def lock(db, key):
    if db.bind.dialect.name == "postgresql":
        number = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big", signed=True)
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": number})


class LoginBody(BaseModel):
    tenant_id: str = Field(default="default", min_length=1, max_length=36)
    email: str = Field(min_length=1, max_length=255)
    password: str = Field(max_length=256)


@router.post("/auth/login")
def login(body: LoginBody, request: Request, db: Session = Depends(session)):
    clock = now()
    keys = [(hashlib.sha256(f"account:{body.tenant_id}:{body.email}".encode()).hexdigest(), 5),
            (hashlib.sha256(f"ip:{request.client.host if request.client else 'unknown'}".encode()).hexdigest(), 30)]
    guards = []
    for key, maximum in sorted(keys):
        lock(db, key)
        guard = db.get(LoginGuard, key)
        if guard is None:
            guard = LoginGuard(id=key, failures=0, window_start=clock)
            db.add(guard)
        if guard.blocked_until and utc(guard.blocked_until) > clock:
            seconds = max(1, int((utc(guard.blocked_until)-clock).total_seconds()))
            record(db, None, "login.blocked", tenant_id=body.tenant_id, outcome="denied")
            db.commit()
            raise HTTPException(429, "登录尝试过多，请稍后重试", headers={"Retry-After": str(seconds)})
        if utc(guard.window_start) + WINDOW <= clock:
            guard.failures, guard.window_start, guard.blocked_until = 0, clock, None
        guards.append((guard, maximum))
    user = db.scalar(select(User).where(User.tenant_id == body.tenant_id, User.email == body.email))
    valid = False
    if user and user.active:
        try:
            valid = hasher.verify(body.password, user.password_hash)
        except (ValueError, TypeError):
            pass
    if not valid:
        for guard, maximum in guards:
            guard.failures += 1
            if guard.failures >= maximum:
                guard.blocked_until = clock + WINDOW
        record(db, user, "login.failed", tenant_id=body.tenant_id, outcome="denied")
        db.commit()
        raise HTTPException(401, "邮箱或密码错误")
    # A correct account login clears its bucket; it must not reset the IP's failure history.
    account_key = keys[0][0]
    for guard, _ in guards:
        if guard.id == account_key:
            guard.failures, guard.window_start, guard.blocked_until = 0, clock, None
    result = {"token": token(user), "user": {"id": user.id, "email": user.email,
        "role": user.role, "tenant_id": user.tenant_id}}
    record(db, user, "login.success")
    db.commit()
    return result


class PasswordBody(BaseModel):
    current_password: str = Field(max_length=256)
    new_password: str = Field(min_length=10, max_length=256)


@router.post("/auth/password")
def change_password(body: PasswordBody, user: User = Depends(current_user), db: Session = Depends(session)):
    user = db.scalar(select(User).where(User.id == user.id).with_for_update().execution_options(populate_existing=True))
    # Same persistent account bucket also throttles attempts to guess a current password.
    key = hashlib.sha256(f"password:{user.id}".encode()).hexdigest()
    lock(db, key)
    guard = db.get(LoginGuard, key)
    clock = now()
    if guard and guard.blocked_until and utc(guard.blocked_until) > clock:
        raise HTTPException(429, "修改密码尝试过多，请稍后重试")
    if not hasher.verify(body.current_password, user.password_hash):
        if guard is None:
            guard = LoginGuard(id=key, failures=0, window_start=clock)
            db.add(guard)
        if utc(guard.window_start) + WINDOW <= clock:
            guard.failures, guard.window_start = 0, clock
        guard.failures += 1
        if guard.failures >= 5:
            guard.blocked_until = clock + WINDOW
        record(db, user, "password.failed", outcome="denied")
        db.commit()
        raise HTTPException(400, "当前密码不正确")
    if body.new_password == body.current_password:
        raise HTTPException(422, "新密码应与当前密码不同")
    user.password_hash = hasher.hash(body.new_password)
    user.auth_version += 1
    if guard:
        db.delete(guard)
    record(db, user, "password.changed")
    db.commit()
    return {"message": "密码已修改，请重新登录"}


@router.get("/security/users")
def list_accounts(user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    rows = db.scalars(select(User).where(User.tenant_id == user.tenant_id).order_by(User.email)).all()
    return [{"id": row.id, "email": row.email, "role": row.role, "active": row.active} for row in rows]


class ActiveBody(BaseModel):
    active: bool


@router.patch("/security/users/{user_id}/active")
def set_active(user_id: str, body: ActiveBody, user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    lock(db, "users:" + user.tenant_id)
    db.refresh(user)
    if not user.active:
        raise HTTPException(401, "登录已失效")
    target = db.scalar(select(User).where(User.id == user_id, User.tenant_id == user.tenant_id).with_for_update())
    if not target:
        raise HTTPException(404, "用户不存在")
    if target.id == user.id and not body.active:
        raise HTTPException(409, "不能停用当前登录账号")
    if target.active != body.active:
        target.active = body.active
        target.auth_version += 1
        record(db, user, "user.enabled" if body.active else "user.disabled", target.id)
        db.commit()
    return {"id": target.id, "active": target.active}


@router.get("/security/audit")
def audit_events(action: str | None = Query(None, max_length=80),
                 offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
                 user: User = Depends(current_user), db: Session = Depends(session)):
    require(user, "admin")
    filters = [AuditEvent.tenant_id == user.tenant_id]
    if action:
        filters.append(AuditEvent.action == action)
    total = db.scalar(select(func.count()).select_from(AuditEvent).where(*filters))
    rows = db.scalars(select(AuditEvent).where(*filters).order_by(
        AuditEvent.created_at.desc(), AuditEvent.id).offset(offset).limit(limit)).all()
    return {"total": total, "items": [{"id": row.id, "actor_email": row.actor_email,
        "action": row.action, "target_id": row.target_id, "outcome": row.outcome,
        "created_at": row.created_at, "details": row.details} for row in rows]}

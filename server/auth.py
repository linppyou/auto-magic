"""Web sessions and device credentials intentionally use separate authenticators."""

import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .catalog import Pagination, current_device
from .db import get_db, request_time
from .models import Audit, Device, Member, WebSession

router = APIRouter()
DB = Annotated[Session, Depends(get_db)]
Now = Annotated[datetime, Depends(request_time)]
passwords = PasswordHasher()
_dummy_hash = passwords.hash(secrets.token_urlsafe(32))
COOKIE = "am_session"
SESSION_SECONDS = 12 * 3600


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def csrf(token: str) -> str:
    return digest("csrf:" + token)


def require_login(request: Request, db: DB, now: Now) -> Member:
    token = request.cookies.get(COOKIE, "")
    user = db.scalar(
        select(Member)
        .join(WebSession)
        .where(WebSession.digest == digest(token), WebSession.expires_at > now, Member.enabled)
    )
    if not user:
        raise HTTPException(401, "请重新登录")
    if request.method not in {"GET", "HEAD"}:
        received = request.headers.get("X-CSRF-Token", "")
        if not secrets.compare_digest(received.encode(), csrf(token).encode()):
            raise HTTPException(403, "请求校验失败")
    return user


User = Annotated[Member, Depends(require_login)]


def require_admin(user: User) -> Member:
    if user.role != "admin":
        raise HTTPException(403, "仅管理员可执行此操作")
    return user


Admin = Annotated[Member, Depends(require_admin)]


def require_device(
    db: DB,
    auth: Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))],
) -> Device:
    device = None
    if auth:
        device = db.scalar(
            select(Device)
            .join(Member)
            .where(
                Device.enabled,
                Member.enabled,
                ~Device.signed_out,
                current_device(),
                Device.token_digest == digest(auth.credentials),
            )
        )
    if not device:
        raise HTTPException(401, "设备凭据无效", headers={"WWW-Authenticate": "Bearer"})
    return device


Machine = Annotated[Device, Depends(require_device)]


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=64, pattern=r"^[^\p{Cc}]+$")
    password: str = Field(repr=False)

    @field_validator("password")
    @classmethod
    def required_password(cls, value: str) -> str:
        if not value:
            raise ValueError("请输入密码")
        return value


class NewUser(Login):
    @field_validator("username")
    @classmethod
    def printable_name(cls, name: str):
        if not name.isprintable() or name.strip() != name:
            raise ValueError("用户名不能含不可显示字符或首尾空白")
        return name


def add_user(db: Session, credentials: NewUser, role: str, actor: str, now: datetime) -> Member:
    user = Member(
        username=credentials.username,
        role=role,
        password_hash=passwords.hash(credentials.password),
    )
    db.add(user)
    db.add(
        Audit(
            actor=actor,
            action="create_user",
            resource=user.username,
            occurred_at=now,
            changes={"role": role},
        )
    )
    return user


def public_user(user: Member) -> dict:
    return {"username": user.username, "role": user.role, "enabled": user.enabled}


@router.get("/admin/users")
def users(admin: Admin, db: DB, pagination: Pagination):
    return pagination.read(db, select(Member).order_by(Member.username), public_user)


@router.post("/admin/users")
def create_member(body: NewUser, admin: Admin, db: DB, now: Now):
    user = add_user(db, body, "member", admin.username, now)
    try:
        db.commit()
    except IntegrityError:
        raise HTTPException(409, "用户名已存在") from None
    return public_user(user)


def identity(user: Member, token: str) -> dict:
    return {"username": user.username, "role": user.role, "csrf_token": csrf(token)}


def authenticate(db: Session, credentials: Login) -> Member:
    user = db.get(Member, credentials.username)
    try:
        passwords.verify(user.password_hash if user else _dummy_hash, credentials.password)
    except VerificationError:
        raise HTTPException(401, "账号或密码错误") from None
    if not user or not user.enabled:
        raise HTTPException(401, "账号或密码错误")
    return user


@router.post("/auth/login")
def login(credentials: Login, request: Request, response: Response, db: DB, now: Now):
    user = authenticate(db, credentials)
    token = secrets.token_urlsafe(32)
    db.execute(delete(WebSession).where(WebSession.expires_at <= now))
    db.add(
        WebSession(
            digest=digest(token),
            member=user.username,
            expires_at=now + timedelta(seconds=SESSION_SECONDS),
        )
    )
    db.commit()
    response.set_cookie(
        COOKIE,
        token,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="strict",
        max_age=SESSION_SECONDS,
        path="/api/v1",
    )
    return identity(user, token)


@router.get("/auth/me")
def me(request: Request, user: User):
    return identity(user, request.cookies[COOKIE])


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, db: DB, user: User):
    db.execute(delete(WebSession).where(WebSession.digest == digest(request.cookies[COOKIE])))
    db.commit()
    response.delete_cookie(COOKIE, path="/api/v1")

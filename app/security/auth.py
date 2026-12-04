from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import secrets

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select

from app.security.identity import Principal
from app.security.models import AuthSession, LoginThrottle, record_security_event
from app.security.passwords import verify_password

COOKIE = "k8s_session"
router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def credential_version(config) -> str:
    return digest(repr((config.user_id, config.password_hash, config.roles, config.cluster, config.namespaces)))


def principal(config, *, service=False, development=False):
    return Principal("control-plane" if service else config.user_id, "service" if service else "human",
                     config.roles if not service else (), config.cluster, config.namespaces, development)


def check_origin(request: Request, config):
    origin = request.headers.get("origin")
    # Browser write requests must originate at an explicitly configured console.
    if origin not in config.origins:
        raise HTTPException(403, "Request origin is not allowed.")


async def load_identity(request: Request, config):
    token = request.cookies.get(COOKIE, "")
    if len(token) != 64:
        raise HTTPException(401, "Login required.")
    factory = getattr(request.app.state, "session_factory", None)
    if factory is None:
        raise HTTPException(503, "Authentication database is unavailable.")
    async with factory() as session:
        record = await session.get(AuthSession, digest(token))
        now = datetime.now(UTC)
        if (record is None or (record.expires_at.replace(tzinfo=UTC) if record.expires_at.tzinfo is None else record.expires_at) <= now or record.user_id != config.user_id
                or not hmac.compare_digest(record.credential_version, credential_version(config))):
            raise HTTPException(401, "Session expired; log in again.")
        request.state.auth_token_hash = record.token_hash
        request.state.csrf_token = record.csrf_token
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        check_origin(request, config)
        if not hmac.compare_digest(request.headers.get("x-csrf-token", "").encode(), record.csrf_token.encode()):
            raise HTTPException(403, "Invalid CSRF token.")
    return principal(config)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


@router.post("/login")
async def login(payload: LoginRequest, request: Request, response: Response):
    config = request.app.state.security
    if config.mode == "development":
        raise HTTPException(409, "Development identity does not use password login.")
    check_origin(request, config)
    factory = getattr(request.app.state, "session_factory", None)
    if factory is None:
        raise HTTPException(503, "Authentication database is unavailable.")
    failure = False
    async with factory() as session, session.begin():
        # Seeded by migration. A single-account throttle is global across processes/IPs.
        throttle = await session.scalar(select(LoginThrottle).where(LoginThrottle.id == "local").with_for_update())
        if throttle is None:
            raise HTTPException(503, "Authentication migration is required.")
        now = datetime.now(UTC)
        if throttle.blocked_until and throttle.blocked_until > now:
            raise HTTPException(429, "Too many login attempts; retry in one minute.", headers={"Retry-After": "60"})
        valid = await asyncio.to_thread(verify_password, payload.password, config.password_hash)
        if not valid or not hmac.compare_digest(payload.username.encode(), config.user_id.encode()):
            record_security_event(session, "login_failed")
            throttle.failures += 1
            if throttle.failures >= 5:
                throttle.blocked_until = now + timedelta(seconds=60)
                throttle.failures = 0
            failure = True
        else:
            record_security_event(session, "login_succeeded", config.user_id)
            throttle.failures = 0
            throttle.blocked_until = None
            token, csrf = secrets.token_hex(32), secrets.token_hex(32)
            old = request.cookies.get(COOKIE)
            if old:
                await session.execute(delete(AuthSession).where(AuthSession.token_hash == digest(old)))
            await session.execute(delete(AuthSession).where(AuthSession.expires_at <= now))
            session.add(AuthSession(token_hash=digest(token), user_id=config.user_id,
                credential_version=credential_version(config), csrf_token=csrf,
                expires_at=now + timedelta(seconds=config.session_seconds)))
    # Raise after commit so failures and lockout cannot roll back.
    if failure:
        raise HTTPException(401, "Invalid username or password.")
    response.set_cookie(COOKIE, token, max_age=config.session_seconds, httponly=True,
                        secure=config.secure_cookie, samesite="strict", path="/api")
    response.headers["Cache-Control"] = "no-store"
    return {"user_id": config.user_id, "roles": config.roles, "csrf_token": csrf, "mode": config.mode}


@router.get("/me")
async def me(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"user_id": request.state.principal.id, "roles": request.state.principal.roles,
            "csrf_token": getattr(request.state, "csrf_token", ""), "mode": request.app.state.security.mode}


@router.post("/logout")
async def logout(request: Request, response: Response):
    if request.app.state.security.mode != "development":
        async with request.app.state.session_factory() as session, session.begin():
            await session.execute(delete(AuthSession).where(AuthSession.token_hash == request.state.auth_token_hash))
            record_security_event(session, "logout", request.state.principal.id)
    response.delete_cookie(COOKIE, path="/api", secure=request.app.state.security.secure_cookie,
                           httponly=True, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return {"logged_out": True}

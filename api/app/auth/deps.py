"""Who is calling: a person (JWT from the Next.js BFF) or an outside agent (x-api-key)."""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Security
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings
from app.db.pool import pool
from app.harness.core import Principal


def make_token(user_id: str, role_id: str, name: str) -> str:
    s = settings()
    exp = datetime.now(timezone.utc) + timedelta(minutes=s.jwt_minutes)
    return jwt.encode({"sub": user_id, "role": role_id, "name": name, "exp": exp}, s.jwt_secret, algorithm="HS256")


async def login(email: str, password: str) -> dict:
    async with pool().acquire() as c:
        u = await c.fetchrow("SELECT u.*, r.name role_name FROM users u JOIN roles r ON r.id=u.role_id WHERE email=$1", email.lower())
    if u is None or not bcrypt.checkpw(password.encode(), u["password_hash"].encode()):
        raise HTTPException(401, "wrong email or password")
    return {"access_token": make_token(str(u["id"]), str(u["role_id"]), u["name"]), "token_type": "bearer",
            "user": {"id": str(u["id"]), "name": u["name"], "email": u["email"], "role": u["role_name"], "is_admin": u["is_admin"]}}


async def principal_from_api_key(raw: str) -> Principal:
    h = hashlib.sha256(raw.encode()).hexdigest()
    async with pool().acquire() as c:
        k = await c.fetchrow("SELECT * FROM api_keys WHERE key_hash=$1 AND NOT revoked", h)
        if k is None:
            raise HTTPException(401, "invalid API key")
        calls = await c.fetchval(
            """INSERT INTO api_key_usage (api_key_id, day, calls) VALUES ($1, current_date, 1)
               ON CONFLICT (api_key_id, day) DO UPDATE SET calls = api_key_usage.calls + 1 RETURNING calls""", k["id"])
    if calls > k["daily_quota"]:
        raise HTTPException(429, f"daily quota of {k['daily_quota']} calls used up")
    return Principal("api_key", str(k["id"]), str(k["role_id"]), k["name"])


# Declared as security schemes so the "Authorize" button in /docs works (Swagger won't send a plain
# "authorization" header parameter).
bearer_scheme = HTTPBearer(auto_error=False, description="Paste the access_token from POST /api/v1/auth/login")
api_key_scheme = APIKeyHeader(name="x-api-key", auto_error=False, description="Only for outside agents (MCP clients)")


async def current_principal(bearer: HTTPAuthorizationCredentials | None = Security(bearer_scheme),
                            x_api_key: str | None = Security(api_key_scheme)) -> Principal:
    if x_api_key:
        return await principal_from_api_key(x_api_key)
    if bearer and bearer.credentials:
        try:
            d = jwt.decode(bearer.credentials, settings().jwt_secret, algorithms=["HS256"])
        except jwt.PyJWTError:
            raise HTTPException(401, "token expired or invalid")
        return Principal("user", d["sub"], d["role"], d.get("name", ""))
    raise HTTPException(401, "log in or send x-api-key")


async def require_admin(p: Principal = Depends(current_principal)) -> Principal:
    async with pool().acquire() as c:
        ok = p.kind == "user" and await c.fetchval("SELECT is_admin FROM users WHERE id=$1", uuid.UUID(p.id))
    if not ok:
        raise HTTPException(403, "admin only")
    return p


async def can_approve(p: Principal, skill_id: str) -> bool:
    from app.harness.core import access_level
    async with pool().acquire() as c:
        return await access_level(c, p, skill_id) >= 3

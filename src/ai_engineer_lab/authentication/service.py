"""Async WorkOS calls and login policy shared by bearer and browser sessions."""

from __future__ import annotations

import asyncio
import json
import secrets
from typing import Any
from urllib.parse import urlsplit

import jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from workos import AsyncWorkOSClient

from ai_engineer_lab.authentication.repository import UserStore, token_hash
from ai_engineer_lab.authentication.tokens import TokenVerifier
from ai_engineer_lab.authentication.types import AuthUserRecord
from ai_engineer_lab.core.config import Settings
from ai_engineer_lab.core.feature_claims import flags_from_claims, permissions_from_claims


class AccessDenied(HTTPException):
    """A sign-in that worked but whose account has no access here (no active membership or role).

    Still a plain 403 for every API caller; the browser callback tells it apart so the sign-in page can say
    "this account hasn't been invited" instead of "sign-in failed".
    """


SESSION_COOKIE = "app_session"
FLOW_COOKIE = "workos_login_flow"
FLOW_SECONDS = 600
INVALID_SESSION = "Invalid session"


def return_url_allowed(value: str, allowed: list[str]) -> bool:
    """A return address is accepted if it is an allowed URL, or a page below one (``.../app`` allows ``.../app/chat``).

    The allowed URLs fix the scheme, host and port, so a page below one can only be on the same trusted site. The
    path boundary is a ``/``: ``.../app`` does not allow ``.../apple`` or ``.../app@evil.example``, and dot-segment
    traversal (``..``) is rejected.
    """
    if any(ord(char) < 33 or char == "\\" for char in value):
        return False
    if ".." in urlsplit(value).path.split("/"):
        return False
    return any(value == entry or value.startswith(entry.rstrip("/") + "/") for entry in allowed)


def _with_claims(user: AuthUserRecord, claims: dict[str, Any]) -> AuthUserRecord:
    """Attach token-derived feature flags and permissions to a verified user record."""
    user["feature_flags"] = flags_from_claims(claims)
    user["permissions"] = permissions_from_claims(claims)
    return user


class AuthService:
    def __init__(self, settings: Settings):
        if settings.workos_api_key is None or not settings.workos_api_key.get_secret_value():
            raise ValueError("WORKOS_API_KEY is required when authentication is enabled.")
        if (
            settings.workos_cookie_password is None
            or not settings.workos_cookie_password.get_secret_value()
        ):
            raise ValueError("WORKOS_COOKIE_PASSWORD is required when authentication is enabled.")
        self.settings = settings
        self.store = UserStore(settings)
        self.password = settings.workos_cookie_password.get_secret_value()
        self.fernet = Fernet(self.password.encode())
        self.client = AsyncWorkOSClient(
            api_key=settings.workos_api_key.get_secret_value(),
            client_id=settings.workos_client_id,
            request_timeout=10,
        )
        self.workos = self.client.user_management
        self.verifier = TokenVerifier(
            settings.workos_client_id, settings.workos_issuer, settings.workos_audience or None
        )

    async def close(self) -> None:
        await self.verifier.close()
        close_store = getattr(self.store, "close", None)
        if close_store is not None:
            await close_store()
        # WorkOS 5.x exposes transport cleanup on its HTTP client.
        await self.client._http_client.close()

    def encode_flow(self, data: dict) -> str:
        return self.fernet.encrypt(json.dumps(data).encode()).decode()

    def decode_flow(self, cookie: str, phase: str) -> dict:
        try:
            data = json.loads(self.fernet.decrypt(cookie.encode(), ttl=FLOW_SECONDS))
            if data.get("phase") != phase:
                raise ValueError("Wrong phase")
            return data
        except (InvalidToken, ValueError, TypeError):
            raise HTTPException(400, "Login expired or invalid. Start again.") from None

    def return_url(self, value: str | None) -> str:
        value = value or self.settings.auth_return_urls[0]
        if not return_url_allowed(value, self.settings.auth_return_urls):
            raise HTTPException(400, "Invalid return URL")
        return value

    def unseal(self, sealed: str) -> dict[str, Any]:
        # WorkOS 5.x seals its server sessions with Fernet. Decryption is local;
        # token verification uses our async JWKS fetcher, not SDK sync I/O.
        try:
            data = json.loads(self.fernet.decrypt(sealed.encode()))
        except (ValueError, TypeError):
            raise HTTPException(401, INVALID_SESSION) from None
        if not isinstance(data, dict):
            raise HTTPException(401, INVALID_SESSION)
        return data

    async def verify_session(self, sealed: str) -> dict[str, Any]:
        data = self.unseal(sealed)
        access_token = data.get("access_token")
        user_data = data.get("user")
        if not isinstance(access_token, str) or not isinstance(user_data, dict):
            raise HTTPException(401, INVALID_SESSION)
        claims = await self.verifier.verify(access_token)
        if claims["sub"] != user_data.get("id"):
            raise HTTPException(401, INVALID_SESSION)
        return claims

    async def profile(self, user_id: str, tenant_id: str | None) -> AuthUserRecord:
        if (
            not isinstance(tenant_id, str)
            or not tenant_id
            or (
                self.settings.workos_organization_id
                and tenant_id != self.settings.workos_organization_id
                and tenant_id != (self.settings.platform_org_id or None)
            )
        ):
            raise AccessDenied(403, "An approved organization membership is required.")
        user, page = await asyncio.gather(
            self.workos.get_user(user_id),
            self.workos.list_organization_memberships(
                user_id=user_id,
                organization_id=tenant_id,
                statuses=["active"],
                limit=2,
            ),
        )
        if user.id != user_id or not user.email_verified or len(page.data) != 1:
            raise AccessDenied(403, "A verified email and active membership are required.")
        membership = page.data[0]
        role = membership.role
        # WorkOS SDK releases represent this nested value either as a typed
        # object or a plain mapping. The authorization requirement is the
        # same in both cases.
        role_slug = role.get("slug") if isinstance(role, dict) else getattr(role, "slug", None)
        if (
            membership.status != "active"
            or membership.user_id != user_id
            or membership.organization_id != tenant_id
            or not isinstance(role_slug, str)
            or not role_slug
        ):
            raise AccessDenied(403, "An active organization role is required.")
        return {
            "first_name": user.first_name,
            "last_name": user.last_name,
            "email": user.email,
            "workos_id": user.id,
            "tenant_id": tenant_id,
            "role": role_slug,
            "membership_id": membership.id,
        }

    async def complete_login(self, code: str, flow: dict) -> str:
        result = await self.workos.authenticate_with_code(
            code=code,
            code_verifier=flow["verifier"],
            session={"seal_session": True, "cookie_password": self.password},
        )
        if not result.sealed_session:
            raise HTTPException(403, "Login denied.")
        claims = await self.verify_session(result.sealed_session)
        if claims["sub"] != result.user.id:
            raise HTTPException(403, "Login denied.")
        user = await self.profile(claims["sub"], claims.get("org_id"))
        token = secrets.token_urlsafe(32)
        await self.store.save_login(user, token, result.sealed_session)
        return token

    async def authenticate_bearer(self, token: str) -> tuple[AuthUserRecord, str]:
        claims = await self.verifier.verify(token)
        user = _with_claims(await self.profile(claims["sub"], claims.get("org_id")), claims)
        # Also supports clients using AuthKit directly: first authenticated
        # request provisions local metadata; repeated requests update it.
        await self.store.upsert_user(user)
        return user, claims["sid"]

    async def authenticate_session(self, token: str) -> tuple[AuthUserRecord, str]:
        # Fast path: read without FOR UPDATE so concurrent requests from the same user
        # never queue behind WorkOS profile() calls.
        row = await self.store.get_session(token)
        if row is None:
            raise HTTPException(401, "Please log in.")
        try:
            claims = await self.verify_session(row["sealed_session"])
        except jwt.ExpiredSignatureError:
            # Lock and commit the rotated refresh token BEFORE calling profile() or upsert_user():
            # otherwise a transient failure after rotation would roll back the new single-use
            # refresh token while WorkOS has already invalidated the old one.
            async with self.store.locked_session(token) as (conn, locked_row):
                if locked_row is None:
                    raise HTTPException(401, "Please log in.") from None
                row = locked_row
                sealed = row["sealed_session"]
                try:
                    claims = await self.verify_session(sealed)
                except jwt.ExpiredSignatureError:
                    data = self.unseal(sealed)
                    refresh_token = data.get("refresh_token")
                    if not isinstance(refresh_token, str) or not refresh_token:
                        raise HTTPException(401, "Please log in again.") from None
                    refreshed = await self.workos.authenticate_with_refresh_token(
                        refresh_token=refresh_token,
                        organization_id=row["tenant_id"],
                        session={"seal_session": True, "cookie_password": self.password},
                    )
                    if not refreshed.sealed_session:
                        raise HTTPException(401, "Please log in again.") from None
                    claims = await self.verify_session(refreshed.sealed_session)
                    await conn.execute(
                        "UPDATE auth_sessions SET sealed_session = %s WHERE token_hash = %s",
                        (refreshed.sealed_session, token_hash(token)),
                    )
        if claims["sub"] != row["workos_id"] or claims.get("org_id") != row["tenant_id"]:
            raise HTTPException(401, INVALID_SESSION)
        user = _with_claims(await self.profile(row["workos_id"], row["tenant_id"]), claims)
        await self.store.upsert_user(user)
        return user, claims["sid"]

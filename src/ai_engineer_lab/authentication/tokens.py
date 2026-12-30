"""Verify WorkOS access tokens using asynchronously fetched, cached JWKS."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

import httpx
import jwt

JWT_CLOCK_SKEW_SECONDS = 30


class TokenVerifier:
    def __init__(
        self,
        client_id: str,
        issuer: str,
        audience: str | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.url = f"https://api.workos.com/sso/jwks/{client_id}"
        self.issuer = issuer
        self.audience = audience
        self._clock = clock
        self.http = httpx.AsyncClient(timeout=10, follow_redirects=False)
        self.keys: dict[str, jwt.PyJWK] = {}
        self.fetched_at = 0.0
        self._fetched = False
        self.lock = asyncio.Lock()

    async def close(self) -> None:
        await self.http.aclose()

    async def verify(self, token: str) -> dict:
        if len(token) > 16384:
            raise jwt.InvalidTokenError("Token too large")
        header = jwt.get_unverified_header(token)
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not isinstance(kid, str):
            raise jwt.InvalidTokenError("Invalid algorithm or key ID")
        async with self.lock:
            age = self._clock() - self.fetched_at
            # Refresh for rotation, but unknown IDs (or empty keysets) cannot trigger
            # unlimited upstream requests. Client ID fixes the JWKS URL; ignore jku/x5u.
            if not self._fetched or age >= 300 or (kid not in self.keys and age >= 30):
                response = await self.http.get(self.url)
                response.raise_for_status()
                try:
                    keys = jwt.PyJWKSet.from_dict(response.json()).keys
                    self.keys = {
                        key.key_id: key
                        for key in keys
                        if key.algorithm_name == "RS256"
                        and isinstance(key.key_id, str)
                        and key.key_id
                    }
                except (ValueError, jwt.PyJWTError) as exc:
                    raise httpx.RequestError("Invalid authentication signing keys") from exc
                self.fetched_at = self._clock()
                self._fetched = True
            key = self.keys.get(kid)
        if key is None:
            raise jwt.InvalidTokenError("Unknown signing key")
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                issuer=self.issuer,
                audience=self.audience,
                # WorkOS and the API can differ by a few seconds even when
                # both clocks are synchronized. Keep this allowance small so
                # genuinely future-issued or expired tokens still fail.
                leeway=JWT_CLOCK_SKEW_SECONDS,
                options={
                    "verify_aud": self.audience is not None,
                    "require": ["exp", "iat", "sub", "sid", "iss"],
                },
            )
        except jwt.InvalidIssuerError as exc:
            # The issuer is a public URL. Including it in the server log makes
            # an exact domain or trailing-slash configuration error actionable
            # without disclosing the JWT or any of its private claims.
            try:
                received_issuer = jwt.decode(token, options={"verify_signature": False}).get("iss")
            except jwt.PyJWTError:
                received_issuer = "<unreadable>"
            raise jwt.InvalidIssuerError(
                f"Invalid issuer: expected {self.issuer!r}, received {received_issuer!r}"
            ) from exc
        if any(not isinstance(claims[name], str) or not claims[name] for name in ("sub", "sid")):
            raise jwt.InvalidTokenError("Invalid user or session ID")
        return claims

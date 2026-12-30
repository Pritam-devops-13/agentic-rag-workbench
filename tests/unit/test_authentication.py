from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import psycopg
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from workos.exceptions import BaseRequestException

from ai_engineer_lab.api.middleware import RequestContextMiddleware
from ai_engineer_lab.authentication.middleware import (
    PUBLIC_PATHS,
    AuthenticationMiddleware,
    auth_errors,
    login_redirect_url,
)
from ai_engineer_lab.authentication.repository import token_hash
from ai_engineer_lab.authentication.routes import build_pkce_challenge, router
from ai_engineer_lab.authentication.service import (
    FLOW_COOKIE,
    SESSION_COOKIE,
    AccessDenied,
    AuthService,
)
from ai_engineer_lab.authentication.tokens import TokenVerifier
from ai_engineer_lab.core.config import Settings

pytestmark = pytest.mark.asyncio


@pytest.fixture
def settings():
    return Settings(
        _env_file=None,
        auth_enabled=True,
        workos_api_key="sk_test",
        workos_client_id="client_test",
        workos_cookie_password=Fernet.generate_key().decode(),
        auth_cookie_secure=False,
        postgres_host="localhost",
        postgres_port=5432,
        postgres_db="test",
        postgres_user="test",
    )


@pytest_asyncio.fixture
async def auth(settings):
    service = AuthService(settings)
    service.store = SimpleNamespace(
        upsert_user=AsyncMock(),
        save_login=AsyncMock(),
        delete_session=AsyncMock(),
    )
    service.workos.get_user = AsyncMock(
        return_value=SimpleNamespace(
            id="user_1",
            first_name="Ada",
            last_name="Lovelace",
            email="ada@example.com",
            email_verified=True,
        )
    )
    service.workos.list_users = AsyncMock(
        return_value=SimpleNamespace(
            data=[SimpleNamespace(id="user_1", email="ada@example.com")],
        )
    )
    service.workos.list_organization_memberships = AsyncMock(
        return_value=SimpleNamespace(
            data=[
                SimpleNamespace(
                    id="om_1",
                    user_id="user_1",
                    organization_id="org_1",
                    status="active",
                    role=SimpleNamespace(slug="member"),
                )
            ],
        )
    )
    service.workos.revoke_session = AsyncMock()
    service.workos.authenticate_with_code = AsyncMock(
        return_value=SimpleNamespace(
            user=SimpleNamespace(id="user_1"),
            sealed_session="sealed",
        )
    )
    service.verify_session = AsyncMock(
        return_value={"sub": "user_1", "org_id": "org_1", "sid": "session_1"}
    )
    yield service
    await service.close()


@pytest_asyncio.fixture
async def client(auth, monkeypatch):
    monkeypatch.setattr("ai_engineer_lab.authentication.middleware.get_settings", lambda: auth.settings)
    app = FastAPI()
    app.state.auth = auth
    app.include_router(router)

    @app.post("/protected")
    async def protected(request: Request):
        return {"user_id": request.state.user_id, "tenant_id": request.state.tenant_id}

    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(AuthenticationMiddleware)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as c:
        yield c


@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_browser_root_redirects_to_configured_login_host(client, method):
    result = await client.request(method, "http://127.0.0.1:8000/")
    assert result.status_code == 303
    assert result.headers["location"] == "http://localhost:8000/auth/login"
    assert result.headers["cache-control"] == "no-store"
    assert "set-cookie" not in result.headers


async def test_login_on_loopback_alias_redirects_before_setting_cookie(client):
    result = await client.get(
        "http://127.0.0.1:8000/auth/login", params={"return_to": "http://localhost:3000/app"}
    )
    assert result.status_code == 303
    location = urlsplit(result.headers["location"])
    assert location.netloc == "localhost:8000"
    assert parse_qs(location.query)["return_to"] == ["http://localhost:3000/app"]
    assert "set-cookie" not in result.headers
    page = await client.get(result.headers["location"])
    assert page.status_code == 303
    assert FLOW_COOKIE in client.cookies


async def begin_login(client, auth):
    response = await client.get("/auth/login")
    assert response.status_code == 303
    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert query["code_challenge_method"] == ["S256"]
    return query["state"][0]


async def test_existing_user_login_saves_metadata_and_secure_session(client, auth):
    state = await begin_login(client, auth)
    result = await client.get("/auth/callback", params={"code": "code", "state": state})
    assert result.status_code == 303
    assert result.headers["location"] == "http://localhost:3000/app"
    user, token, sealed = auth.store.save_login.await_args.args
    assert user == {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.com",
        "workos_id": "user_1",
        "tenant_id": "org_1",
        "role": "member",
        "membership_id": "om_1",
    }
    assert client.cookies[SESSION_COOKIE] == token
    assert len(token) >= 40 and sealed == "sealed"
    assert "HttpOnly" in result.headers["set-cookie"]
    assert "SameSite=lax" in result.headers["set-cookie"]
    assert result.headers["cache-control"] == "no-store"
    assert FLOW_COOKIE not in client.cookies
    assert auth.workos.authenticate_with_code.await_args.kwargs["code_verifier"]


async def test_browser_session_can_bootstrap_csrf_without_exposing_cookie(client, auth):
    auth.authenticate_session = AsyncMock(
        return_value=(
            {
                "workos_id": "user_1",
                "tenant_id": "org_1",
                "role": "member",
                "email": "ada@example.com",
            },
            "session_1",
        )
    )
    client.cookies.set(SESSION_COOKIE, "cookie-token")
    response = await client.get("/auth/csrf")
    assert response.status_code == 200
    assert response.json() == {"csrf_token": token_hash("cookie-token")}
    assert "cookie-token" not in response.text


async def test_login_accepts_mapping_role_from_workos_sdk(client, auth):
    auth.workos.list_organization_memberships.return_value.data[0].role = {"slug": "member"}
    state = await begin_login(client, auth)
    result = await client.get("/auth/callback", params={"code": "code", "state": state})
    assert result.status_code == 303
    assert auth.store.save_login.await_args.args[0]["role"] == "member"


async def test_login_redirects_to_authkit_without_prechecking_email(client, auth):
    response = await client.get("/auth/login")
    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert "login_hint" not in query
    auth.workos.list_users.assert_not_awaited()


def sign_in_return(result):
    """The sign-in page the browser was sent back to, and what it was told: (path, auth_error, ref)."""
    assert result.status_code == 303
    location = urlsplit(result.headers["location"])
    query = parse_qs(location.query)
    assert result.headers["cache-control"] == "no-store"
    assert set(query) <= {"auth_error", "ref"}  # nothing but the outcome and the request id travels in the URL
    return f"{location.scheme}://{location.netloc}{location.path}", query["auth_error"][0], query.get("ref", [None])[0]


async def test_callback_requires_browser_bound_state(client, auth):
    await begin_login(client, auth)
    result = await client.get("/auth/callback?code=code&state=wrong")
    assert sign_in_return(result)[:2] == ("http://localhost:3000/app", "failed")
    auth.workos.authenticate_with_code.assert_not_awaited()
    auth.store.save_login.assert_not_awaited()
    assert FLOW_COOKIE not in client.cookies


async def test_login_rejects_open_redirect(client, auth):
    assert (await client.get("/auth/login?return_to=https://evil.example/")).status_code == 400


async def test_callback_rejects_mismatched_session_identity(client, auth):
    state = await begin_login(client, auth)
    auth.workos.authenticate_with_code.return_value.user.id = "user_other"
    result = await client.get("/auth/callback", params={"code": "code", "state": state})
    assert sign_in_return(result)[1] == "failed"  # an inconsistent sign-in is an error, not "not invited"
    auth.store.save_login.assert_not_awaited()


@pytest.mark.parametrize(
    "failure", ["unverified", "no_membership", "inactive", "wrong_tenant", "no_tenant"]
)
async def test_unapproved_login_never_writes_user(client, auth, failure):
    state = await begin_login(client, auth)
    if failure == "unverified":
        auth.workos.get_user.return_value.email_verified = False
    elif failure == "no_membership":
        auth.workos.list_organization_memberships.return_value.data = []
    elif failure == "inactive":
        auth.workos.list_organization_memberships.return_value.data[0].status = "inactive"
    elif failure == "wrong_tenant":
        auth.settings.workos_organization_id = "org_other"
    else:
        auth.verify_session.return_value["org_id"] = None
    result = await client.get("/auth/callback", params={"code": "code", "state": state})
    assert sign_in_return(result)[1] == "not_invited"
    assert SESSION_COOKIE not in client.cookies
    auth.store.save_login.assert_not_awaited()


async def test_database_failure_does_not_issue_session(client, auth):
    state = await begin_login(client, auth)
    auth.store.save_login.side_effect = psycopg.OperationalError("secret database connection")
    result = await client.get("/auth/callback", params={"code": "code", "state": state})
    assert sign_in_return(result)[1] == "failed"
    assert "secret" not in result.text and "secret" not in result.headers["location"]
    assert SESSION_COOKIE not in client.cookies


async def test_failed_sign_in_returns_to_the_page_it_started_from_with_a_reference(client, auth):
    response = await client.get("/auth/login", params={"return_to": "http://localhost:3000/app/chat?x=1"})
    state = parse_qs(urlsplit(response.headers["location"]).query)["state"][0]
    auth.workos.list_organization_memberships.return_value.data = []
    result = await client.get("/auth/callback", params={"code": "code", "state": state}, headers={"X-Request-Id": "req-12345678"})
    location = urlsplit(result.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == "http://localhost:3000/app/chat"
    assert parse_qs(location.query) == {"x": ["1"], "auth_error": ["not_invited"], "ref": ["req-12345678"]}
    assert FLOW_COOKIE not in client.cookies


async def test_cancelled_or_codeless_callback_is_a_failure_not_a_missing_invitation(client, auth):
    state = await begin_login(client, auth)
    result = await client.get("/auth/callback", params={"error": "access_denied", "state": state})
    assert sign_in_return(result)[1] == "failed"
    auth.workos.authenticate_with_code.assert_not_awaited()


async def test_expired_login_cookie_still_ends_on_the_sign_in_page(client, auth):
    result = await client.get("/auth/callback", params={"code": "code", "state": "s"})
    assert sign_in_return(result)[:2] == ("http://localhost:3000/app", "failed")


@pytest.mark.parametrize(
    ("code", "outcome"),
    [("organization_selection_required", "not_invited"), ("invalid_grant", "failed")],
)
async def test_workos_refusal_is_told_apart_by_its_code(client, auth, code, outcome):
    state = await begin_login(client, auth)
    response = httpx.Response(400, request=httpx.Request("POST", "https://api.workos.com/x"))
    auth.workos.authenticate_with_code.side_effect = BaseRequestException(response, {"code": code, "message": "secret detail"})
    result = await client.get("/auth/callback", params={"code": "code", "state": state})
    assert sign_in_return(result)[1] == outcome
    assert "secret" not in result.headers["location"]


async def test_login_asks_for_an_account_choice_only_when_told_to(client, auth):
    plain = await client.get("/auth/login")
    assert "prompt" not in parse_qs(urlsplit(plain.headers["location"]).query)
    chosen = await client.get("/auth/login", params={"prompt": "select_account"})
    assert parse_qs(urlsplit(chosen.headers["location"]).query)["prompt"] == ["select_account"]
    other = await client.get("/auth/login", params={"prompt": "none"})  # never passed on
    assert "prompt" not in parse_qs(urlsplit(other.headers["location"]).query)


async def test_loopback_alias_keeps_the_account_choice(client):
    result = await client.get(
        "http://127.0.0.1:8000/auth/login",
        params={"return_to": "http://localhost:3000/app", "prompt": "select_account"},
    )
    assert parse_qs(urlsplit(result.headers["location"]).query)["prompt"] == ["select_account"]


async def test_bearer_authentication_upserts_verified_identity_and_ignores_spoofed_header(
    client, auth
):
    auth.verifier.verify = AsyncMock(
        return_value={"sub": "user_1", "org_id": "org_1", "sid": "session_1"}
    )
    result = await client.post(
        "/protected", headers={"Authorization": "Bearer valid", "X-User-Id": "admin"}
    )
    assert result.status_code == 200
    assert result.json() == {"user_id": "user_1", "tenant_id": "org_1"}
    assert auth.store.upsert_user.await_args.args[0]["role"] == "member"
    auth.verifier.verify.assert_awaited_once_with("valid")


@pytest.mark.parametrize("header", [None, "Basic abc", "Bearer", "Bearer ", "Bearer a b"])
async def test_missing_or_malformed_bearer_rejected(client, auth, header):
    headers = {} if header is None else {"Authorization": header}
    result = await client.get("/auth/me", headers=headers)
    assert result.status_code == 401
    assert result.headers["www-authenticate"] == "Bearer"
    auth.store.upsert_user.assert_not_awaited()


async def test_invalid_bearer_never_falls_back_to_cookie(client, auth):
    auth.verifier.verify = AsyncMock(side_effect=jwt.InvalidSignatureError("bad"))
    auth.authenticate_session = AsyncMock()
    client.cookies.set(SESSION_COOKIE, "valid-cookie")
    result = await client.get("/auth/me", headers={"Authorization": "Bearer invalid"})
    assert result.status_code == 401
    auth.authenticate_session.assert_not_awaited()
    auth.store.upsert_user.assert_not_awaited()


async def test_cookie_mutations_require_csrf(client, auth):
    user = await auth.profile("user_1", "org_1")
    auth.authenticate_session = AsyncMock(return_value=(user, "session_1"))
    client.cookies.set(SESSION_COOKIE, "cookie-token")
    assert (await client.post("/protected")).status_code == 403
    result = await client.post("/protected", headers={"X-CSRF-Token": token_hash("cookie-token")})
    assert result.status_code == 200


async def test_logout_deletes_local_session_and_revokes_workos(client, auth):
    auth.authenticate_session = AsyncMock(
        return_value=(await auth.profile("user_1", "org_1"), "session_1")
    )
    client.cookies.set(SESSION_COOKIE, "cookie-token")
    result = await client.post("/auth/logout", headers={"X-CSRF-Token": token_hash("cookie-token")})
    assert result.status_code == 200
    auth.store.delete_session.assert_awaited_once_with("cookie-token")
    auth.workos.revoke_session.assert_awaited_once_with(session_id="session_1")


async def test_refresh_persists_rotated_session_under_lock(auth):
    events: list[str] = []
    conn = SimpleNamespace(execute=AsyncMock(side_effect=lambda *a, **kw: events.append("update")))
    row = {"sealed_session": "old", "workos_id": "user_1", "tenant_id": "org_1"}

    @asynccontextmanager
    async def locked(token):
        events.append("lock_enter")
        yield conn, row
        events.append("lock_exit")

    auth.store.get_session = AsyncMock(return_value=row)
    auth.store.locked_session = locked
    auth.verify_session.side_effect = [
        jwt.ExpiredSignatureError(),
        jwt.ExpiredSignatureError(),
        {"sub": "user_1", "org_id": "org_1", "sid": "session_1"},
    ]
    auth.unseal = lambda sealed: {"refresh_token": "refresh"}
    auth.workos.authenticate_with_refresh_token = AsyncMock(
        return_value=SimpleNamespace(sealed_session="new")
    )
    orig_profile = auth.profile

    async def tracked_profile(uid, tid):
        events.append("profile")
        return await orig_profile(uid, tid)

    auth.profile = tracked_profile
    user, sid = await auth.authenticate_session("opaque")
    assert user["workos_id"] == "user_1" and sid == "session_1"
    assert conn.execute.await_args.args[1] == ("new", token_hash("opaque"))
    assert (
        auth.workos.authenticate_with_refresh_token.await_args.kwargs["refresh_token"] == "refresh"
    )
    # Critical: the rotated refresh token must be committed and the row lock released BEFORE profile().
    assert events == ["lock_enter", "update", "lock_exit", "profile"]


async def test_refresh_fast_path_skips_lock_for_unexpired_session(auth):
    row = {"sealed_session": "fresh", "workos_id": "user_1", "tenant_id": "org_1"}
    auth.store.get_session = AsyncMock(return_value=row)
    auth.store.locked_session = AsyncMock(side_effect=AssertionError("must not lock"))
    auth.verify_session = AsyncMock(
        return_value={"sub": "user_1", "org_id": "org_1", "sid": "session_1"}
    )
    user, sid = await auth.authenticate_session("opaque")
    assert user["workos_id"] == "user_1" and sid == "session_1"
    auth.store.upsert_user.assert_awaited_once()


async def test_refresh_double_check_skips_workos_if_already_rotated(auth):
    row_old = {"sealed_session": "old", "workos_id": "user_1", "tenant_id": "org_1"}
    row_new = {"sealed_session": "new", "workos_id": "user_1", "tenant_id": "org_1"}
    conn = SimpleNamespace(execute=AsyncMock())

    @asynccontextmanager
    async def locked(token):
        yield conn, row_new

    auth.store.get_session = AsyncMock(return_value=row_old)
    auth.store.locked_session = locked
    auth.verify_session.side_effect = [
        jwt.ExpiredSignatureError(),
        {"sub": "user_1", "org_id": "org_1", "sid": "session_2"},
    ]
    auth.workos.authenticate_with_refresh_token = AsyncMock()
    user, sid = await auth.authenticate_session("opaque")
    assert user["workos_id"] == "user_1" and sid == "session_2"
    auth.workos.authenticate_with_refresh_token.assert_not_awaited()
    conn.execute.assert_not_awaited()


async def test_refresh_commits_rotation_even_when_profile_fails(auth):
    exited = False
    row = {"sealed_session": "old", "workos_id": "user_1", "tenant_id": "org_1"}
    conn = SimpleNamespace(execute=AsyncMock())

    @asynccontextmanager
    async def locked(token):
        nonlocal exited
        yield conn, row
        exited = True

    auth.store.get_session = AsyncMock(return_value=row)
    auth.store.locked_session = locked
    auth.verify_session.side_effect = [
        jwt.ExpiredSignatureError(),
        jwt.ExpiredSignatureError(),
        {"sub": "user_1", "org_id": "org_1", "sid": "session_1"},
    ]
    auth.unseal = lambda sealed: {"refresh_token": "refresh"}
    auth.workos.authenticate_with_refresh_token = AsyncMock(
        return_value=SimpleNamespace(sealed_session="new")
    )
    auth.workos.get_user.return_value.email_verified = False
    with pytest.raises(AccessDenied):
        await auth.authenticate_session("opaque")
    assert exited is True
    conn.execute.assert_awaited_once()


async def test_auth_errors_handles_none_response_and_timeout():
    from fastapi import HTTPException

    class NoResponseError(BaseRequestException):
        def __init__(self) -> None:
            Exception.__init__(self, "network dropped")
            self.response = None

    with pytest.raises(HTTPException) as exc, auth_errors():
        raise NoResponseError()
    assert exc.value.status_code == 503

    with pytest.raises(HTTPException) as exc2, auth_errors():
        raise TimeoutError("timed out")
    assert exc2.value.status_code == 503


async def test_unseal_rejects_corrupt_json_or_missing_keys(settings):
    from fastapi import HTTPException

    real_auth = AuthService(settings)
    try:
        bad_payload = real_auth.fernet.encrypt(b"not-json").decode()
        with pytest.raises(HTTPException) as exc:
            real_auth.unseal(bad_payload)
        assert exc.value.status_code == 401

        incomplete = real_auth.fernet.encrypt(json.dumps({"access_token": "tok"}).encode()).decode()
        with pytest.raises(HTTPException) as exc2:
            await real_auth.verify_session(incomplete)
        assert exc2.value.status_code == 401
    finally:
        await real_auth.close()


@pytest.mark.parametrize("status", [400, 404])
async def test_logout_succeeds_when_upstream_session_already_revoked(client, auth, status):
    auth.authenticate_session = AsyncMock(
        return_value=(await auth.profile("user_1", "org_1"), "session_1")
    )
    req = httpx.Request("POST", "https://api.workos.com/revoke")
    auth.workos.revoke_session.side_effect = BaseRequestException(
        httpx.Response(status, request=req), {"code": "not_found"}
    )
    client.cookies.set(SESSION_COOKIE, "cookie-token")
    result = await client.post("/auth/logout", headers={"X-CSRF-Token": token_hash("cookie-token")})
    assert result.status_code == 200
    auth.store.delete_session.assert_awaited_once_with("cookie-token")
    assert "max-age=0" in result.headers["set-cookie"].lower()


async def test_logout_clears_cookie_even_on_upstream_503(client, auth):
    auth.authenticate_session = AsyncMock(
        return_value=(await auth.profile("user_1", "org_1"), "session_1")
    )
    req = httpx.Request("POST", "https://api.workos.com/revoke")
    auth.workos.revoke_session.side_effect = BaseRequestException(
        httpx.Response(502, request=req), {"message": "bad gateway"}
    )
    client.cookies.set(SESSION_COOKIE, "cookie-token")
    result = await client.post("/auth/logout", headers={"X-CSRF-Token": token_hash("cookie-token")})
    assert result.status_code == 503
    assert "max-age=0" in result.headers["set-cookie"].lower()


async def test_callback_succeeds_even_if_old_session_cleanup_fails(client, auth):
    state = await begin_login(client, auth)
    client.cookies.set(SESSION_COOKIE, "old-cookie")
    auth.store.delete_session.side_effect = psycopg.OperationalError("cleanup hiccup")
    result = await client.get("/auth/callback", params={"code": "code", "state": state})
    assert result.status_code == 303
    assert result.headers["location"] == "http://localhost:3000/app"
    new_token = auth.store.save_login.await_args.args[1]
    assert f"{SESSION_COOKIE}={new_token}" in result.headers["set-cookie"]


async def test_csrf_refused_when_authorization_header_present(client, auth):
    auth.verifier.verify = AsyncMock(
        return_value={"sub": "user_1", "org_id": "org_1", "sid": "session_1"}
    )
    client.cookies.set(SESSION_COOKIE, "bogus-cookie")
    result = await client.get("/auth/csrf", headers={"Authorization": "Bearer valid"})
    assert result.status_code == 400


async def test_token_verifier_empty_jwks_respects_cooldown_and_skips_kidless_keys(signing_key):
    now = [10.0]
    calls = 0
    kidless = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key()))
    kidless.update(alg="RS256", use="sig")

    async def jwks(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"keys": [kidless]})

    validator = TokenVerifier("client_test", "https://api.workos.com", clock=lambda: now[0])
    await validator.http.aclose()
    validator.http = httpx.AsyncClient(
        transport=httpx.MockTransport(jwks), follow_redirects=False
    )
    try:
        token = make_token(signing_key)
        with pytest.raises(jwt.InvalidTokenError, match="Unknown signing key"):
            await validator.verify(token)
        assert calls == 1
        assert validator.keys == {}  # kid-less keys are never indexed
        now[0] = 20.0
        with pytest.raises(jwt.InvalidTokenError, match="Unknown signing key"):
            await validator.verify(token)
        assert calls == 1  # cooldown honored even when filtered keyset is empty
        now[0] = 45.0
        with pytest.raises(jwt.InvalidTokenError, match="Unknown signing key"):
            await validator.verify(token)
        assert calls == 2
    finally:
        await validator.close()


async def test_auth_helpers_and_on_profile_loaded_hook(client, auth):
    assert "/health" in PUBLIC_PATHS and "/auth/callback" in PUBLIC_PATHS
    assert login_redirect_url(auth.settings) == "http://localhost:8000/auth/login"
    assert len(build_pkce_challenge("verifier-123")) == 43

    hook_calls: list[str] = []

    async def hook(request, record):
        hook_calls.append(record["workos_id"])

    auth.verifier.verify = AsyncMock(
        return_value={"sub": "user_1", "org_id": "org_1", "sid": "session_1"}
    )
    client._transport.app.state.on_profile_loaded = hook
    res = await client.get("/auth/me", headers={"Authorization": "Bearer valid"})
    assert res.status_code == 200
    assert hook_calls == ["user_1"]


async def test_auth_service_rejects_missing_secrets(settings):
    missing_key = settings.model_copy(update={"workos_api_key": None})
    with pytest.raises(ValueError, match="WORKOS_API_KEY"):
        AuthService(missing_key)
    missing_pw = settings.model_copy(update={"workos_cookie_password": None})
    with pytest.raises(ValueError, match="WORKOS_COOKIE_PASSWORD"):
        AuthService(missing_pw)


async def test_user_store_uses_injected_pool_without_closing_it(settings):
    from ai_engineer_lab.authentication.repository import UserStore

    closed = False
    used = False

    class FakePool:
        @asynccontextmanager
        async def connection(self):
            nonlocal used
            used = True
            yield SimpleNamespace()

        async def close(self):
            nonlocal closed
            closed = True

    store = UserStore(settings, pool=FakePool())
    async with store.connection():
        assert used is True
    await store.close()
    assert closed is False


@pytest.fixture(scope="module")
def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest_asyncio.fixture
async def verifier(signing_key):
    verifier = TokenVerifier("client_test", "https://api.workos.com")
    await verifier.http.aclose()
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key()))
    jwk.update(kid="key1", alg="RS256", use="sig")
    requests = []

    async def jwks(request):
        requests.append(request)
        return httpx.Response(200, json={"keys": [jwk]})

    verifier.http = httpx.AsyncClient(transport=httpx.MockTransport(jwks))
    yield verifier, requests
    await verifier.close()


def make_token(key, **updates):
    claims = {
        "sub": "user_1",
        "sid": "session_1",
        "org_id": "org_1",
        "role": "admin",
        "iss": "https://api.workos.com",
        "iat": int(time.time()),
        "exp": int(time.time()) + 60,
    }
    claims.update(updates)
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "key1"})


async def test_real_signed_token_and_async_jwks_cache(verifier, signing_key):
    validator, requests = verifier
    token = make_token(signing_key)
    assert (await validator.verify(token))["sub"] == "user_1"
    await validator.verify(token)
    assert len(requests) == 1
    assert str(requests[0].url) == "https://api.workos.com/sso/jwks/client_test"


@pytest.mark.parametrize(
    "updates", [{"exp": 1}, {"iss": "https://evil.example/"}, {"iat": 9999999999}]
)
async def test_jwt_claim_validation(verifier, signing_key, updates):
    validator, _ = verifier
    with pytest.raises(jwt.InvalidTokenError):
        await validator.verify(make_token(signing_key, **updates))


async def test_jwt_allows_small_issued_at_clock_skew(verifier, signing_key):
    validator, _ = verifier

    claims = await validator.verify(make_token(signing_key, iat=int(time.time()) + 20))

    assert claims["sub"] == "user_1"


async def test_jwt_rejects_issued_at_beyond_clock_skew(verifier, signing_key):
    validator, _ = verifier

    with pytest.raises(jwt.ImmatureSignatureError):
        await validator.verify(make_token(signing_key, iat=int(time.time()) + 120))


async def test_wrong_signing_key_rejected(verifier):
    validator, _ = verifier
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(jwt.InvalidSignatureError):
        await validator.verify(make_token(other))


async def test_symmetric_token_rejected_before_jwks_request(verifier):
    validator, requests = verifier
    token = jwt.encode({"sub": "user_1"}, "a" * 32, algorithm="HS256", headers={"kid": "key1"})
    with pytest.raises(jwt.InvalidTokenError):
        await validator.verify(token)
    assert requests == []


async def test_audience_when_configured(verifier, signing_key):
    validator, _ = verifier
    validator.audience = "my-api"
    with pytest.raises(jwt.InvalidAudienceError):
        await validator.verify(make_token(signing_key, aud="other-api"))
    assert (await validator.verify(make_token(signing_key, aud="my-api")))["aud"] == "my-api"


async def test_startup_initializes_tables_and_closes_clients(settings, monkeypatch):
    from ai_engineer_lab.api.main import app, lifespan

    instance = SimpleNamespace(
        store=SimpleNamespace(setup=AsyncMock()),
        close=AsyncMock(),
        client=SimpleNamespace(user_management=SimpleNamespace()),  # the people directory is built on it
    )
    monkeypatch.setattr("ai_engineer_lab.api.main.get_settings", lambda: settings)
    monkeypatch.setattr("ai_engineer_lab.api.main.AuthService", lambda s: instance)
    async with lifespan(app):
        instance.store.setup.assert_awaited_once()
        assert app.state.auth is instance
        assert app.state.org_directory is not None
    instance.close.assert_awaited_once()


async def test_startup_database_failure_fails_closed(settings, monkeypatch):
    from ai_engineer_lab.api.main import app, lifespan

    instance = SimpleNamespace(
        store=SimpleNamespace(setup=AsyncMock(side_effect=psycopg.OperationalError())),
        close=AsyncMock(),
    )
    monkeypatch.setattr("ai_engineer_lab.api.main.get_settings", lambda: settings)
    monkeypatch.setattr("ai_engineer_lab.api.main.AuthService", lambda s: instance)
    with pytest.raises(psycopg.OperationalError):
        async with lifespan(app):
            pytest.fail("Startup must not succeed")
    instance.close.assert_awaited_once()
    assert app.state.auth is None

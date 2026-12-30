"""Where login may send the browser back to: an allowed page, or a page below one, never another site."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from ai_engineer_lab.authentication.service import AuthService, return_url_allowed

pytestmark = pytest.mark.unit

ALLOWED = ["http://localhost:3000/app", "http://localhost:8501/"]


@pytest.mark.parametrize(
    "value",
    [
        "http://localhost:3000/app",
        "http://localhost:3000/app/",
        "http://localhost:3000/app/observability",
        "http://localhost:3000/app/documents/3f2a9c",
        "http://localhost:8501/",
        "http://localhost:8501/chat",
    ],
)
def test_an_allowed_page_or_a_page_below_one_is_accepted(value) -> None:
    assert return_url_allowed(value, ALLOWED)


@pytest.mark.parametrize(
    "value",
    [
        "http://localhost:3000/apple",  # shares a prefix, not a path
        "http://localhost:3000/application",
        "http://localhost:3000/app@evil.example/x",  # the host would be evil.example
        "http://localhost:3000@evil.example/app/x",
        "http://localhost:3000.evil.example/app/x",
        "http://evil.example/app/x",
        "https://localhost:3000/app/x",  # another scheme
        "http://localhost:3001/app/x",  # another port
        "http://localhost:3000/",  # above the allowed page
        "http://localhost:3000/app/x\\..\\evil",
        "http://localhost:3000/app/../evil",
        "http://localhost:3000/app/chat/../../other",
        "http://localhost:3000/app/x\r\nSet-Cookie: a=b",
        "http://localhost:3000/app/ x",
        "//evil.example/app",
        "/app/observability",
        "",
    ],
)
def test_another_site_or_a_look_alike_is_refused(value) -> None:
    assert not return_url_allowed(value, ALLOWED)


def test_the_login_route_uses_it_and_defaults_to_the_first_allowed_url() -> None:
    auth = SimpleNamespace(settings=SimpleNamespace(auth_return_urls=ALLOWED))
    assert AuthService.return_url(auth, None) == "http://localhost:3000/app"
    assert AuthService.return_url(auth, "http://localhost:3000/app/observability") == (
        "http://localhost:3000/app/observability"
    )
    with pytest.raises(HTTPException) as refused:
        AuthService.return_url(auth, "http://evil.example/app")
    assert refused.value.status_code == 400

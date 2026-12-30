from __future__ import annotations

from types import SimpleNamespace

import pytest
from ai_engineer_lab.api.identity import user_email

pytestmark = pytest.mark.unit


def _request(auth_user) -> SimpleNamespace:
    return SimpleNamespace(state=SimpleNamespace(auth_user=auth_user))


def test_the_email_comes_from_the_verified_session() -> None:
    assert user_email(_request({"email": "ann@example.com"})) == "ann@example.com"


@pytest.mark.parametrize("auth_user", [None, {}, {"email": ""}, {"email": 7}, "not-a-dict"])
def test_no_usable_email_means_none(auth_user) -> None:
    assert user_email(_request(auth_user)) is None


def test_a_request_with_no_session_state_means_none() -> None:
    assert user_email(SimpleNamespace(state=SimpleNamespace())) is None

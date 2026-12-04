"""A project that signs people in in front of the site (an identity-aware
proxy such as Cloudflare Access) and says who a request is from itself
(``AUTHENTICATE``), in place of this package's OAuth tokens."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model

from django_admin_oauth_mcp import Caller

from .conftest import answer, rpc

pytestmark = pytest.mark.django_db

#: Where the test's stand-in proxy says who signed in.
HEADER = "X-Signed-In-As"


def from_the_proxy(request) -> Caller | None:
    """Whoever the header names, to read and nothing else."""
    email = request.headers.get(HEADER)
    user = get_user_model().objects.filter(email=email).first() if email else None
    return Caller(user=user, scopes=frozenset({"read"})) if user else None


@pytest.fixture(autouse=True)
def proxied(settings):
    settings.DJANGO_ADMIN_OAUTH_MCP = {
        **getattr(settings, "DJANGO_ADMIN_OAUTH_MCP", {}),
        "AUTHENTICATE": f"{__name__}.from_the_proxy",
    }


def call(user, method: str, params=None):
    return rpc(None, method, params, headers={HEADER: user.email})


def test_whoever_the_project_says_reads_what_the_admin_shows_them(person):
    promotions = person("Promotions")
    response = call(promotions, "tools/call", {"name": "list_models", "arguments": {}})
    readable = {m["model"] for m in answer(response.json()["result"])["models"]}
    assert "promotions.promotion" in readable
    assert "customers.customer" not in readable


def test_nobody_the_project_knows_is_refused():
    response = rpc(None, "tools/list")
    assert response.status_code == 401
    assert response["WWW-Authenticate"].startswith("Bearer")


def test_a_bearer_token_does_not_stand_in_for_the_project_s_say(person, connect):
    token = connect(person("Promotions"))
    assert rpc(token, "tools/list").status_code == 401


def test_only_what_the_project_gives_is_given(person):
    # The admin lets the Promotions role add and change promotions; reading is all
    # the project gives, so no tool that changes anything is offered.
    names = {t["name"] for t in call(person("Promotions"), "tools/list").json()["result"]["tools"]}
    assert "query_records" in names
    assert not names & {"describe_form", "create_record", "update_record", "delete_record"}


def test_somebody_who_may_not_use_the_admin_is_still_refused(person):
    response = call(person("Promotions", staff=False), "tools/list")
    assert response.status_code == 403

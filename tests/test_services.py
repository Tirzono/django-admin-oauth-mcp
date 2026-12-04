"""Tidying: clients registered and never used go, and expired tokens."""

from __future__ import annotations

import datetime as dt
import json

import pytest
import time_machine
from django.test import Client
from oauth2_provider.models import get_access_token_model, get_application_model

from django_admin_oauth_mcp import services
from tests.conftest import CLAUDE

pytestmark = pytest.mark.django_db


def register() -> str:
    body = {"redirect_uris": [CLAUDE], "token_endpoint_auth_method": "none"}
    response = Client().post("/o/register/", json.dumps(body), content_type="application/json")
    return response.json()["client_id"]


def test_a_client_never_used_goes_after_a_day():
    with time_machine.travel("2026-10-01 12:00", tick=False):
        unused = register()
    with time_machine.travel("2026-10-01 18:00", tick=False):
        recent = register()
    with time_machine.travel("2026-10-02 13:00", tick=False):
        assert services.forget_unused() == 1
    remaining = get_application_model().objects.values_list("client_id", flat=True)
    assert list(remaining) == [recent]
    assert unused not in remaining


def test_a_client_somebody_connected_through_stays(person, connect):
    connect(person("Promotions"))
    application = get_application_model().objects.get()
    application.created -= dt.timedelta(days=30)
    application.save()
    assert services.forget_unused() == 0


def test_expired_tokens_go(person, connect):
    connect(person("Promotions"))
    get_access_token_model().objects.update(expires=dt.datetime(2026, 1, 1, tzinfo=dt.UTC))
    services.forget_unused()
    assert not get_access_token_model().objects.exists()


def test_the_command_tidies_too(capsys):
    from django.core.management import call_command

    call_command("forget_unused_mcp_clients")
    assert "0 unused clients forgotten" in capsys.readouterr().out


def test_a_project_may_narrow_who_connects(person, connect, settings):
    from tests.conftest import rpc

    staff = person("Promotions")
    token = connect(staff)
    assert rpc(token, "ping").status_code == 200
    settings.DJANGO_ADMIN_OAUTH_MCP = {
        **settings.DJANGO_ADMIN_OAUTH_MCP,
        "MAY_CONNECT": lambda user: user.is_superuser,
    }
    assert rpc(token, "ping").status_code == 403
    assert rpc(connect(person(superuser=True)), "ping").status_code == 200


def test_nobody_inactive_connects_whatever_the_project_says(person, connect, settings):
    from tests.conftest import rpc

    settings.DJANGO_ADMIN_OAUTH_MCP = {
        **settings.DJANGO_ADMIN_OAUTH_MCP,
        "MAY_CONNECT": lambda user: True,
    }
    gone = person("Promotions")
    token = connect(gone)
    gone.is_active = False
    gone.save()
    assert rpc(token, "ping").status_code in (401, 403)

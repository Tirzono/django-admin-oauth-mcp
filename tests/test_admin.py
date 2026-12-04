"""The connected clients, for superusers: who is connected, and cutting one off."""

from __future__ import annotations

import pytest
from django.contrib import admin
from django.test import Client
from oauth2_provider.models import (
    get_access_token_model,
    get_application_model,
    get_refresh_token_model,
)

from tests.conftest import rpc

pytestmark = pytest.mark.django_db

CLIENTS = "/admin/oauth2_provider/application/"


def test_the_toolkit_s_own_admins_are_gone():
    assert get_application_model() in admin.site._registry
    assert get_access_token_model() not in admin.site._registry
    assert get_refresh_token_model() not in admin.site._registry


def test_the_list_says_who_is_connected(person, connect):
    staff = person("Promotions")
    connect(staff)
    token = get_access_token_model().objects.get()
    get_refresh_token_model().objects.create(
        user=staff, application=token.application, access_token=token, token="r"
    )
    browser = Client()
    browser.force_login(person(superuser=True))
    page = browser.get(CLIENTS).content.decode()
    assert staff.email in page


def test_deleting_a_client_cuts_it_off(person, connect):
    token = connect(person("Promotions"))
    get_application_model().objects.get().delete()
    assert rpc(token, "ping").status_code == 401


def test_it_is_for_superusers_only(person):
    browser = Client()
    browser.force_login(person("Promotions", "Support"))
    assert browser.get(CLIENTS).status_code == 403

"""Changing what a connection may do without connecting again: the page of
somebody's own connected apps, and each one's ticks."""

from __future__ import annotations

import pytest
from django.test import Client
from oauth2_provider.models import get_access_token_model, get_application_model

from tests.conftest import CLAUDE
from tests.test_oauth import MCP, authorize_query, pkce, register, say_yes, tokens

pytestmark = pytest.mark.django_db


@pytest.fixture
def connected(person):
    """A person in the Promotions role, connected the whole way through, as
    test_oauth's fixture of the same name."""
    staff = person("Promotions")
    browser = Client()
    client_id = register(browser)["client_id"]
    browser.force_login(staff)
    verifier, challenge = pkce()
    redirect = say_yes(browser, authorize_query(client_id, challenge))
    issued = tokens(
        browser,
        grant_type="authorization_code",
        code=redirect["code"][0],
        redirect_uri=CLAUDE,
        client_id=client_id,
        code_verifier=verifier,
        resource=MCP,
    )
    return staff, client_id, issued


def browser_for(person) -> Client:
    browser = Client()
    browser.force_login(person)
    return browser


def application(client_id: str):
    return get_application_model().objects.get(client_id=client_id)


class TestTheList:
    def test_it_lists_the_apps_the_person_is_connected_through(self, connected):
        staff, client_id, _ = connected
        page = browser_for(staff).get("/o/connections/")
        assert page.status_code == 200
        assert [one.client_id for one in page.context["connections"]] == [client_id]

    def test_somebody_else_does_not_see_them(self, connected, person):
        page = browser_for(person("Promotions")).get("/o/connections/")
        assert page.context["connections"] == []
        assert "No app is connected" in page.content.decode()

    def test_somebody_who_does_not_use_the_admin_is_refused(self, person):
        assert browser_for(person(staff=False)).get("/o/connections/").status_code == 403

    def test_signing_in_comes_first(self):
        response = Client().get("/o/connections/")
        assert response.status_code == 302
        assert "next=/o/connections/" in response["Location"]


class TestChangingOne:
    def url(self, client_id: str) -> str:
        return f"/o/connections/{application(client_id).pk}/"

    def test_it_is_ticked_as_it_stands(self, connected):
        staff, client_id, _ = connected
        page = browser_for(staff).get(self.url(client_id))
        ticked = {
            tick["scope"]
            for section in page.context["sections"]
            for tick in section["ticks"]
            if tick["ticked"]
        }
        assert ticked
        assert all(scope.endswith(".read") for scope in ticked)
        assert [column["kind"] for column in page.context["every"]] == ["read", "write", "delete"]

    def test_what_is_ticked_is_given_from_the_next_call(self, connected):
        staff, client_id, _ = connected
        response = browser_for(staff).post(
            self.url(client_id), {"grant": ["promotions.delete", "customers.write"]}
        )
        assert response.status_code == 302
        token = get_access_token_model().objects.get(user=staff)
        # Changing or deleting reads there too; customers are not the Promotions role's.
        assert token.scope == "promotions.delete promotions.read"

    def test_a_refreshed_token_keeps_what_was_changed(self, connected):
        staff, client_id, issued = connected
        browser_for(staff).post(self.url(client_id), {"grant": ["promotions.write"]})
        refreshed = tokens(
            Client(),
            grant_type="refresh_token",
            refresh_token=issued["refresh_token"],
            client_id=client_id,
            resource=MCP,
        )
        assert refreshed["status"] == 200, refreshed
        assert refreshed["scope"] == "promotions.read promotions.write"

    def test_nothing_ticked_is_asked_again(self, connected):
        staff, client_id, _ = connected
        before = get_access_token_model().objects.get(user=staff).scope
        response = browser_for(staff).post(self.url(client_id), {})
        assert response.status_code == 200
        assert "Tick at least one section" in response.content.decode()
        assert get_access_token_model().objects.get(user=staff).scope == before

    def test_somebody_else_cannot_change_it(self, connected, person):
        staff, client_id, _ = connected
        before = get_access_token_model().objects.get(user=staff).scope
        other = browser_for(person("Promotions"))
        assert other.get(self.url(client_id)).status_code == 404
        assert other.post(self.url(client_id), {"grant": ["promotions.delete"]}).status_code == 404
        assert get_access_token_model().objects.get(user=staff).scope == before

    def test_an_app_never_connected_is_not_found(self, person):
        browser = Client()
        client_id = register(browser)["client_id"]
        browser.force_login(person("Promotions"))
        assert browser.get(self.url(client_id)).status_code == 404

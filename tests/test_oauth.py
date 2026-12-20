"""Connecting a client, the whole way: discovering the server, registering,
signing in and saying yes, and the token that comes of it -- and everything
that is refused on the way."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlsplit

import pytest
from django.test import Client

from django_admin_oauth_mcp import conf
from tests.conftest import CLAUDE, rpc

pytestmark = pytest.mark.django_db

MCP = "http://testserver/mcp"


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode().rstrip("=")


def register(client: Client, **metadata) -> dict:
    metadata.setdefault("redirect_uris", [CLAUDE])
    metadata.setdefault("client_name", "Claude")
    metadata.setdefault("token_endpoint_auth_method", "none")
    response = client.post("/o/register/", json.dumps(metadata), content_type="application/json")
    return {"status": response.status_code, **response.json()}


def authorize_query(client_id: str, challenge: str, **extra: str) -> dict[str, str]:
    return {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CLAUDE,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "the-state",
        "scope": "read",
        "resource": MCP,
        **extra,
    }


def say_yes(
    client: Client, query: dict[str, str], ticked: tuple[str, ...] | None = None
) -> dict[str, list[str]]:
    """Opens the page, ticks [ticked] -- or leaves the ticks as the page
    starts them -- presses Connect, and returns what reached the redirect."""
    page = client.get("/o/authorize/", query)
    assert page.status_code == 200, page.content
    form = {key: value for key, value in page.context["form"].initial.items() if value}
    if ticked is None:
        ticked = tuple(starting_ticks(page))
    response = client.post("/o/authorize/", {**form, "allow": "on", "grant": list(ticked)})
    assert response.status_code == 302, response.content
    assert response["Location"].startswith(CLAUDE)
    return parse_qs(urlsplit(response["Location"]).query)


def starting_ticks(page) -> list[str]:
    return [
        tick["scope"]
        for section in page.context["sections"]
        for tick in section["ticks"]
        if tick["offered"] and tick["ticked"]
    ]


def offered_ticks(page) -> dict[str, list[str]]:
    """Each section's name, and the kinds it offers."""
    return {
        section["name"]: [tick["kind"] for tick in section["ticks"] if tick["offered"]]
        for section in page.context["sections"]
    }


def tokens(client: Client, **form: str) -> dict:
    response = Client().post("/o/token/", form)
    return {"status": response.status_code, **response.json()}


@pytest.fixture
def connected(person):
    """A person in the Promotions role, connected the whole way through."""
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


class TestDiscovery:
    def test_without_a_token_the_endpoint_says_where_to_sign_in(self):
        response = rpc(None, "initialize")
        assert response.status_code == 401
        challenge = response["WWW-Authenticate"]
        assert challenge.startswith("Bearer ")
        assert (
            'resource_metadata="http://testserver/.well-known/oauth-protected-resource/mcp"'
            in challenge
        )

    def test_the_resource_names_itself_and_its_authorization_server(self):
        document = Client().get("/.well-known/oauth-protected-resource/mcp").json()
        assert document["resource"] == MCP
        assert document["authorization_servers"] == ["http://testserver"]
        # All of them, which is what an MCP client asks for: the person picks.
        assert document["scopes_supported"] == ["delete", "read", "write"]

    def test_only_mcp_is_vouched_for_as_a_resource(self):
        assert Client().get("/.well-known/oauth-protected-resource/admin").status_code == 404

    def test_the_authorization_server_offers_only_the_safe_flows(self):
        document = Client().get("/.well-known/oauth-authorization-server").json()
        assert document["issuer"] == "http://testserver"
        assert document["authorization_endpoint"] == "http://testserver/o/authorize/"
        assert document["token_endpoint"] == "http://testserver/o/token/"
        assert document["registration_endpoint"] == "http://testserver/o/register/"
        assert document["response_types_supported"] == ["code"]
        assert document["grant_types_supported"] == ["authorization_code", "refresh_token"]
        assert document["code_challenge_methods_supported"] == ["S256"]
        assert "none" in document["token_endpoint_auth_methods_supported"]
        assert "introspection_endpoint" not in document

    def test_the_toolkit_pages_for_making_applications_are_not_there(self, person):
        browser = Client()
        browser.force_login(person(superuser=True))
        assert browser.get("/o/applications/register/").status_code == 404

    def test_it_is_on_the_admin_host_too(self, settings):
        settings.ADMIN_HOST = "admin.example.org"
        settings.ALLOWED_HOSTS = ["admin.example.org", "testserver"]
        admin = Client(HTTP_HOST="admin.example.org")
        document = admin.get("/.well-known/oauth-protected-resource/mcp").json()
        assert document["resource"] == "http://admin.example.org/mcp"
        assert admin.post("/mcp", "{}", content_type="application/json").status_code == 401


class TestConnecting:
    def test_a_person_who_says_yes_gets_a_token_that_reads(self, connected, tool):
        staff, _, issued = connected
        assert issued["status"] == 200
        assert issued["token_type"] == "Bearer"
        assert "promotions.read" in issued["scope"].split()
        response = rpc(issued["access_token"], "tools/call", {"name": "list_models"})
        assert response.json()["result"]["structuredContent"]["signed_in_as"] == staff.email

    def test_the_token_refreshes(self, connected):
        _, client_id, issued = connected
        refreshed = tokens(
            Client(),
            grant_type="refresh_token",
            refresh_token=issued["refresh_token"],
            client_id=client_id,
        )
        assert refreshed["status"] == 200
        assert rpc(refreshed["access_token"], "ping").status_code == 200

    def test_a_refresh_token_used_twice_ends_the_connection(self, connected):
        _, client_id, issued = connected
        refresh = {
            "grant_type": "refresh_token",
            "refresh_token": issued["refresh_token"],
            "client_id": client_id,
        }
        first = tokens(Client(), **refresh)
        assert tokens(Client(), **refresh)["status"] == 400
        assert rpc(first["access_token"], "ping").status_code == 401

    def test_the_token_is_kept_only_as_a_hash(self, connected):
        from oauth2_provider.models import get_access_token_model

        _, _, issued = connected
        stored = get_access_token_model().objects.get(user=connected[0])
        assert stored.token == ""
        assert stored.token_checksum == hashlib.sha256(issued["access_token"].encode()).hexdigest()

    def test_a_token_for_another_resource_is_refused_here(self, person, connect):
        token = connect(person("Promotions"), resource=("https://elsewhere.example.org/mcp",))
        assert rpc(token, "ping").status_code == 401

    def test_a_token_bound_to_this_resource_works(self, person, connect):
        assert rpc(connect(person("Promotions"), resource=(MCP,)), "ping").status_code == 200

    def test_a_token_without_the_read_scope_is_refused(self, person, connect):
        response = rpc(connect(person("Promotions"), scope="oauth2_provider:registration"), "ping")
        assert response.status_code == 403
        assert 'error="insufficient_scope"' in response["WWW-Authenticate"]

    def test_somebody_no_longer_staff_is_refused(self, connected):
        staff, _, issued = connected
        staff.is_staff = False
        staff.save()
        assert rpc(issued["access_token"], "ping").status_code == 403

    def test_somebody_no_longer_active_is_refused(self, connected):
        staff, _, issued = connected
        staff.is_active = False
        staff.save()
        assert rpc(issued["access_token"], "ping").status_code in (401, 403)

    def test_a_signed_in_browser_is_not_enough(self, person):
        browser = Client()
        browser.force_login(person(superuser=True))
        response = browser.post("/mcp", "{}", content_type="application/json")
        assert response.status_code == 401

    def test_a_token_in_the_url_is_refused(self, person, connect):
        token = connect(person("Promotions"))
        response = Client().post(
            f"/mcp?access_token={token}", "{}", content_type="application/json"
        )
        assert response.status_code == 401


class TestSayingYes:
    def test_somebody_signed_out_is_sent_to_sign_in_first(self):
        client_id = register(Client())["client_id"]
        response = Client().get("/o/authorize/", authorize_query(client_id, pkce()[1]))
        assert response.status_code == 302
        assert response["Location"].startswith("/login/?next=/o/authorize/")

    def test_the_page_says_who_is_asking_and_where_it_goes(self, person):
        browser = Client()
        client_id = register(browser, client_name="Claude")["client_id"]
        browser.force_login(person("Promotions"))
        page = browser.get("/o/authorize/", authorize_query(client_id, pkce()[1])).content.decode()
        assert "<strong>Claude</strong> is asking to use the Tests" in page
        assert "<strong>claude.ai</strong>" in page

    def test_somebody_who_does_not_use_the_admin_is_refused(self, person):
        browser = Client()
        client_id = register(browser)["client_id"]
        browser.force_login(person(staff=False))
        response = browser.get("/o/authorize/", authorize_query(client_id, pkce()[1]))
        assert response.status_code == 403
        assert "Not for this account" in response.content.decode()
        assert "Connect to Tests?" not in response.content.decode()

    def test_saying_no_tells_the_client_so(self, person):
        browser = Client()
        client_id = register(browser)["client_id"]
        browser.force_login(person("Promotions"))
        page = browser.get("/o/authorize/", authorize_query(client_id, pkce()[1]))
        form = {key: value for key, value in page.context["form"].initial.items() if value}
        response = browser.post("/o/authorize/", form)
        assert parse_qs(urlsplit(response["Location"]).query)["error"] == ["access_denied"]

    def test_a_plain_code_challenge_is_refused(self, person):
        browser = Client()
        client_id = register(browser)["client_id"]
        browser.force_login(person("Promotions"))
        verifier, _ = pkce()
        query = authorize_query(client_id, verifier, code_challenge_method="plain")
        response = browser.get("/o/authorize/", query)
        assert "code" not in parse_qs(urlsplit(response.get("Warehouse", "")).query)

    def test_no_code_challenge_is_refused(self, person):
        browser = Client()
        client_id = register(browser)["client_id"]
        browser.force_login(person("Promotions"))
        query = authorize_query(client_id, "")
        del query["code_challenge"], query["code_challenge_method"]
        response = browser.get("/o/authorize/", query)
        assert "code" not in parse_qs(urlsplit(response.get("Warehouse", "")).query)

    def test_the_code_needs_its_verifier(self, person):
        browser = Client()
        client_id = register(browser)["client_id"]
        browser.force_login(person("Promotions"))
        _, challenge = pkce()
        redirect = say_yes(browser, authorize_query(client_id, challenge))
        issued = tokens(
            browser,
            grant_type="authorization_code",
            code=redirect["code"][0],
            redirect_uri=CLAUDE,
            client_id=client_id,
            code_verifier=pkce()[0],
        )
        assert issued["status"] == 400


class TestChoosingWhatItMayDo:
    """Section by section: reading ticked to start with, changing and
    deleting not, and each only where the admin lets the person."""

    def page(self, person, scope: str = "read write delete", *roles: str):
        browser = Client()
        client_id = register(browser)["client_id"]
        browser.force_login(person(*(roles or ("Promotions",))))
        query = authorize_query(client_id, pkce()[1], scope=scope)
        if not scope:
            del query["scope"]
        return browser.get("/o/authorize/", query)

    def connect(self, person, scope: str, ticked: tuple[str, ...] | None = None) -> dict:
        browser = Client()
        client_id = register(browser)["client_id"]
        browser.force_login(person("Promotions"))
        verifier, challenge = pkce()
        query = authorize_query(client_id, challenge, scope=scope)
        if not scope:
            del query["scope"]
        redirect = say_yes(browser, query, ticked)
        return tokens(
            browser,
            grant_type="authorization_code",
            code=redirect["code"][0],
            redirect_uri=CLAUDE,
            client_id=client_id,
            code_verifier=verifier,
        )

    def test_each_section_offers_what_the_admin_lets_the_person_do(self, person):
        offered = offered_ticks(self.page(person))
        assert offered["Promotions"] == ["read", "write", "delete"]  # A campaign may be deleted.
        assert offered["Warehouses"] == ["read", "write"]
        assert "Customers" not in offered

    def test_every_section_has_a_tick_per_column_that_is_never_sent(self, person):
        page = self.page(person)
        assert [column["kind"] for column in page.context["every"]] == ["read", "write", "delete"]
        assert all(column["offered"] for column in page.context["every"])
        html = page.content.decode()
        assert 'data-every="delete"' in html
        assert 'name="grant" data-every' not in html.replace("\n", " ")

    def test_a_column_no_section_offers_has_no_every_tick(self, person):
        page = self.page(person, "read")
        assert 'data-every="write"' not in page.content.decode()

    def test_the_page_links_to_changing_it_later(self, person):
        assert 'href="/o/connections/"' in self.page(person).content.decode()

    def test_reading_starts_ticked_and_the_rest_do_not(self, person):
        page = self.page(person)
        sections = page.context["sections"]
        assert len(starting_ticks(page)) == len(sections)
        assert all(scope.endswith(".read") for scope in starting_ticks(page))

    def test_a_client_asking_only_to_read_is_offered_only_reading(self, person):
        page = self.page(person, "read")
        assert {kind for kinds in offered_ticks(page).values() for kind in kinds} == {"read"}
        assert ".write" not in page.content.decode()

    def test_as_the_page_starts_it_reads_everywhere_it_can(self, person):
        issued = self.connect(person, "read write delete")
        assert set(issued["scope"].split()) >= {"promotions.read", "warehouses.read"}
        assert all(scope.endswith(".read") for scope in issued["scope"].split())

    def test_what_is_ticked_is_given_and_changing_reads_too(self, person):
        issued = self.connect(
            person, "read write delete", ("promotions.write", "promotions.delete")
        )
        assert issued["scope"] == "promotions.delete promotions.read promotions.write"

    def test_what_the_admin_does_not_let_them_is_never_given(self, person):
        issued = self.connect(person, "read write delete", ("promotions.read", "customers.write"))
        assert issued["scope"] == "promotions.read"

    def test_what_the_client_did_not_ask_for_is_never_given(self, person):
        issued = self.connect(person, "read", ("promotions.read", "promotions.write"))
        assert issued["scope"] == "promotions.read"

    def test_a_client_asking_for_nothing_is_offered_every_tick(self, person):
        assert (
            self.connect(person, "", ("promotions.write",))["scope"]
            == "promotions.read promotions.write"
        )

    def test_nothing_ticked_is_asked_again(self, person):
        browser = Client()
        client_id = register(browser)["client_id"]
        browser.force_login(person("Promotions"))
        page = browser.get("/o/authorize/", authorize_query(client_id, pkce()[1]))
        form = {key: value for key, value in page.context["form"].initial.items() if value}
        response = browser.post("/o/authorize/", {**form, "allow": "on"})
        assert response.status_code == 200
        assert "Tick at least one section" in response.content.decode()
        assert "<strong>claude.ai</strong>" in response.content.decode()


class TestRegistering:
    def test_claude_registers_as_a_public_client(self):
        registered = register(Client())
        assert registered["status"] == 201
        assert registered["redirect_uris"] == [CLAUDE]
        assert registered["token_endpoint_auth_method"] == "none"
        assert "client_secret" not in registered

    @pytest.mark.parametrize("uri", conf.ANTIGRAVITY_REDIRECT_URIS)
    def test_antigravity_registers_as_a_public_client(self, uri):
        registered = register(Client(), client_name="Google Antigravity", redirect_uris=[uri])
        assert registered["status"] == 201
        assert registered["redirect_uris"] == [uri]
        assert registered["token_endpoint_auth_method"] == "none"
        assert "client_secret" not in registered

    def test_gemini_registers_as_a_public_client(self):
        uri = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-2fb806802e521742b5ba050a"
        registered = register(Client(), client_name="Google Gemini", redirect_uris=[uri])
        assert registered["status"] == 201
        assert registered["redirect_uris"] == [uri]
        assert registered["token_endpoint_auth_method"] == "none"
        assert "client_secret" not in registered

    def test_a_local_client_registers_on_this_machine(self):
        assert (
            register(Client(), redirect_uris=["http://localhost:33418/callback"])["status"] == 201
        )
        assert register(Client(), redirect_uris=["http://127.0.0.1:6274/oauth"])["status"] == 201

    def test_a_confidential_client_is_given_its_secret_once(self):
        registered = register(Client(), token_endpoint_auth_method="client_secret_post")
        assert registered["status"] == 201
        assert registered["client_secret"]

    @pytest.mark.parametrize(
        "uri",
        [
            "https://evil.example.org/callback",
            "https://claude.ai.evil.example.org/api/mcp/auth_callback",
            "https://claude.ai/api/mcp/auth_callback/../../steal",
            "http://claude.ai/api/mcp/auth_callback",
            "https://claude.ai/api/mcp/auth_callback#fragment",
            "https://antigravity.google.evil.example.org/oauth-callback",
            "http://antigravity.google/oauth-callback",
            "https://oauth-redirect.googleusercontent.com/r/",
            "https://oauth-redirect.googleusercontent.com/r/foo/bar",
            "https://oauth-redirect.googleusercontent.com/r/../../steal",
            "https://oauth-redirect.googleusercontent.com/r/foo?x=1",
            "http://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-123",
            "http://192.168.1.10:8080/callback",
        ],
    )
    def test_anywhere_else_is_refused(self, uri):
        registered = register(Client(), redirect_uris=[CLAUDE, uri])
        assert registered["status"] == 400
        assert registered["error"] == "invalid_redirect_uri"

    def test_a_client_must_say_where_to_send_people_back(self):
        assert register(Client(), redirect_uris=[])["error"] == "invalid_redirect_uri"

    @pytest.mark.parametrize("grant", ["client_credentials", "password", "implicit"])
    def test_only_the_code_grant_may_be_registered(self, grant):
        registered = register(Client(), grant_types=[grant])
        assert registered["status"] == 400
        assert registered["error"] == "invalid_client_metadata"

    def test_a_registration_cannot_be_changed_to_send_people_elsewhere(self):
        registered = register(Client())
        response = Client().put(
            urlsplit(registered["registration_client_uri"]).path,
            json.dumps({"redirect_uris": ["https://evil.example.org/callback"]}),
            content_type="application/json",
            headers={"Authorization": f"Bearer {registered['registration_access_token']}"},
        )
        assert response.status_code == 400
        assert response.json()["error"] == "invalid_redirect_uri"

    def test_another_client_s_redirect_can_be_allowed(self, settings):
        settings.DJANGO_ADMIN_OAUTH_MCP = {
            **settings.DJANGO_ADMIN_OAUTH_MCP,
            "REDIRECT_URIS": [*conf.CLAUDE_REDIRECT_URIS, "https://x.org/cb"],
        }
        assert register(Client(), redirect_uris=["https://x.org/cb"])["status"] == 201

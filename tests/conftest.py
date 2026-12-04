import datetime as dt
import json
import secrets
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import Client
from django.utils import timezone
from oauth2_provider.models import get_access_token_model, get_application_model, set_token_value

CLAUDE = "https://claude.ai/api/mcp/auth_callback"

#: The roles of the test project's admin, as the permissions each holds.
ROLES = {
    "Promotions": [
        "promotions.view_promotion",
        "promotions.add_promotion",
        "promotions.change_promotion",
        "promotions.view_campaign",
        "promotions.add_campaign",
        "promotions.change_campaign",
        "promotions.delete_campaign",
        "promotions.view_promotiontype",
        "warehouses.view_warehouse",
        "warehouses.add_warehouse",
        "warehouses.change_warehouse",
    ],
    "Help pages": [
        "help.view_section",
        "help.change_section",
        "help.view_link",
        "help.add_link",
        "help.change_link",
        "help.delete_link",
        "help.view_note",
        "help.add_note",
        "help.change_note",
        "help.delete_note",
    ],
    "Support": [
        "customers.view_customer",
        "customers.view_ticket",
        "customers.change_ticket",
    ],
}


@pytest.fixture(autouse=True)
def roles(db):
    """The groups somebody is given, in the admin, to do their job."""
    for name, permissions in ROLES.items():
        group = Group.objects.create(name=name)
        for permission in permissions:
            app_label, codename = permission.split(".")
            group.permissions.add(
                Permission.objects.get(content_type__app_label=app_label, codename=codename)
            )


@pytest.fixture
def person(db):
    """Somebody who uses the admin with [roles]; a superuser with superuser=True."""
    made = iter(range(1000))

    def _person(*roles: str, superuser: bool = False, staff: bool = True):
        email = f"person{next(made)}@example.org"
        User = get_user_model()
        if superuser:
            return User.objects.create_superuser(email, email, "x")
        user = User.objects.create_user(email, email, "x", is_staff=staff)
        user.groups.set(Group.objects.filter(name__in=roles))
        return user

    return _person


@pytest.fixture
def connect(db):
    """A bearer token for [user], as a client holds one once they said yes."""

    def _connect(user, *, scope: str = "read", resource: tuple[str, ...] = ()) -> str:
        Application = get_application_model()
        application = Application.objects.create(
            name="Claude",
            client_type=Application.CLIENT_PUBLIC,
            authorization_grant_type=Application.GRANT_AUTHORIZATION_CODE,
            redirect_uris=CLAUDE,
        )
        raw = secrets.token_urlsafe(32)
        token = get_access_token_model()(
            user=user,
            application=application,
            scope=scope,
            resource=list(resource),
            expires=timezone.now() + dt.timedelta(hours=1),
        )
        set_token_value(token, raw)
        token.save()
        return raw

    return _connect


def rpc(
    token: str | None,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] | None = None,
):
    """POST one JSON-RPC request to /mcp; the response."""
    headers = dict(headers or {})
    if token:
        headers["Authorization"] = f"Bearer {token}"
    message = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        message["params"] = params
    return Client().post(
        "/mcp", json.dumps(message), content_type="application/json", headers=headers
    )


@pytest.fixture
def tool():
    """Calls tool [name] with [arguments] as [token]; its result."""

    def _tool(token: str, name: str, **arguments: Any) -> dict[str, Any]:
        response = rpc(token, "tools/call", {"name": name, "arguments": arguments})
        assert response.status_code == 200, response.content
        return response.json()["result"]

    return _tool


def answer(result: dict[str, Any]) -> dict[str, Any]:
    """A tool's result that worked, as the structure it carries."""
    assert result["isError"] is False, result["content"][0]["text"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def refusal(result: dict[str, Any]) -> str:
    """A tool's result that did not, as what it says."""
    assert result["isError"] is True, result
    return result["content"][0]["text"]

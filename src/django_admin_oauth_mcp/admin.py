"""The clients connected through the OAuth server, for superusers.

django-oauth-toolkit registers an admin for each of its models, tokens
included. None of them is needed by hand: here is one list of the clients
that have registered, who is connected through each, and deleting one, which
ends every token it holds -- the way to cut a connection off. Nothing here is
added or changed by hand, and no role is given it.

Off with ``DJANGO_ADMIN_OAUTH_MCP["REGISTER_ADMIN"] = False``; made from
``ADMIN_CLASS`` (unfold's ``ModelAdmin``, say) so that it looks like the rest
of the project's admin.
"""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.http import HttpRequest
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html, format_html_join
from oauth2_provider.models import (
    get_access_token_model,
    get_application_model,
    get_grant_model,
    get_id_token_model,
    get_refresh_token_model,
)

from django_admin_oauth_mcp import conf, rules

Application = get_application_model()


class ConnectedClientAdminMixin:
    list_display = ("__str__", "connected", "registration_source", "created")
    list_filter = ("registration_source",)
    search_fields = ("name",)
    ordering = ("-created",)
    fields = ("name", "connected", "redirect_uris", "client_type", "registration_source", "created")
    readonly_fields = fields

    @admin.display(description="connected")
    def connected(self, application: Any) -> str:
        users = list(rules.connected(application))
        if not users:
            return "-"
        return format_html_join(", ", "{}", ((_link(user),) for user in users))

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


def _link(user: Any) -> str:
    """Somebody connected, linked to their page in the admin when it has one."""
    label = str(getattr(user, get_user_model().USERNAME_FIELD))
    opts = user._meta
    try:
        url = reverse(
            f"{conf.admin_site().name}:{opts.app_label}_{opts.model_name}_change", args=[user.pk]
        )
    except NoReverseMatch:
        return label
    return format_html('<a href="{}">{}</a>', url, label)


def register() -> None:
    site = conf.admin_site()
    for model in (
        Application,
        get_access_token_model(),
        get_grant_model(),
        get_id_token_model(),
        get_refresh_token_model(),
    ):
        for each in {admin.site, site}:
            if each.is_registered(model):
                each.unregister(model)
    base = conf.admin_class()
    ConnectedClientAdmin = type(
        "ConnectedClientAdmin", (ConnectedClientAdminMixin, base), {"__module__": __name__}
    )
    site.register(Application, ConnectedClientAdmin)


if conf.register_admin():
    register()

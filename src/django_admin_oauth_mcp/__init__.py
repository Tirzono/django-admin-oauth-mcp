"""An MCP server for Django that reads and changes what the admin allows.

See README.md for setting it up: ``INSTALLED_APPS``, ``OAUTH2_PROVIDER``
(``oauth2_provider_settings``), the URLs, and ``DJANGO_ADMIN_OAUTH_MCP``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django_admin_oauth_mcp.shows import shows

if TYPE_CHECKING:
    from django_admin_oauth_mcp.rules import Caller

__all__ = ["Caller", "oauth2_provider_settings", "shows"]


def __getattr__(name: str) -> Any:
    # Lazily, since rules imports Django's models, which a settings module
    # importing oauth2_provider_settings from here must not.
    if name == "Caller":
        from django_admin_oauth_mcp.rules import Caller

        return Caller
    raise AttributeError(name)


def oauth2_provider_settings(title: str, **overrides: Any) -> dict[str, Any]:
    """``settings.OAUTH2_PROVIDER`` for an MCP server called [title], with
    [overrides] over it.

    Reading, changing and deleting, each given section by section of the
    admin, as ticked on the page where somebody says yes (``scopes``). What
    RFC 9700 asks of a server is on -- PKCE with S256 only, no implicit or
    password grant, tokens never in a URL and only their hashes kept, a
    refresh token used twice ending the whole connection -- except refusing
    http outright, which local clients such as Claude Code need: that http
    goes nowhere but this machine is ``rules.redirect_uri_problem``'s to say.
    """
    return {
        "SCOPES_BACKEND_CLASS": "django_admin_oauth_mcp.scopes.Scopes",
        "SCOPES": {
            "read": f"Read what you can see in the {title} admin",
            "write": "Add and change what the admin lets you add and change",
            "delete": "Delete what the admin lets you delete",
        },
        "DEFAULT_SCOPES": ["read", "write", "delete"],
        "READ_SCOPE": "read",
        # An hour, then the client refreshes. A refresh token not used for a
        # month is gone, and the client has to ask the person again.
        "ACCESS_TOKEN_EXPIRE_SECONDS": 60 * 60,
        "REFRESH_TOKEN_EXPIRE_SECONDS": 60 * 60 * 24 * 30,
        "ROTATE_REFRESH_TOKEN": True,
        "REFRESH_TOKEN_REUSE_PROTECTION": True,
        "PKCE_REQUIRED": True,
        "ALLOWED_REDIRECT_URI_SCHEMES": ["https", "http"],
        "OAUTH2_RESPONSE_TYPES_SUPPORTED": ["code"],
        "OAUTH2_GRANT_TYPES_SUPPORTED": ["authorization_code", "refresh_token"],
        "OAUTH2_TOKEN_ENDPOINT_AUTH_METHODS_SUPPORTED": [
            "none",
            "client_secret_basic",
            "client_secret_post",
        ],
        "OAUTH2_PROTECTED_RESOURCE_NAME": title,
        "DCR_ENABLED": True,
        "DCR_REGISTRATION_PERMISSION_CLASSES": ("oauth2_provider.dcr.AllowAllDCRPermission",),
        "COMPLIANT_BCP_RFC9700_IMPLICIT_GRANT": True,
        "COMPLIANT_BCP_RFC9700_PASSWORD_GRANT": True,
        "COMPLIANT_BCP_RFC9700_PKCE_METHOD": True,
        "COMPLIANT_BCP_RFC9700_ACCESS_TOKEN_TRANSPORT": True,
        "COMPLIANT_BCP_RFC9700_AUTHZ_RESPONSE_ISS": True,
        "COMPLIANT_BCP_RFC9700_TOKEN_STORAGE": True,
        "COMPLIANT_BCP_RFC9700_REFRESH_TOKEN": True,
        # Off, since http is allowed at all, for this machine: `check --deploy`
        # warns rather than refuses.
        "COMPLIANT_BCP_RFC9700_REDIRECT_URI_SCHEME": False,
        "COMPLIANT_BCP_RFC9700_REDIRECT_URI_MATCHING": True,
        "COMPLIANT_BCP_RFC9700_PKCE_REQUIRED": True,
    } | overrides

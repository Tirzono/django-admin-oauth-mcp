"""What a project says about its MCP server, in ``settings.DJANGO_ADMIN_OAUTH_MCP``.

Every key is optional; each is read when it is needed, so a test's
``override_settings`` takes effect at once::

    DJANGO_ADMIN_OAUTH_MCP = {
        "NAME": "shop",
        "TITLE": "Shop",
        "INSTRUCTIONS": "Shop is where our orders are kept. ...",
        "SECRET_MODEL_FIELDS": {"customers.customer": ["api_key"]},
        "MAX_UPLOAD_BYTES": 25 * 1024 * 1024,
    }

The secrets a project names are added to the ones every project has
(``rules.SECRET_APPS`` and the rest); they never replace them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from typing import Any

from django.conf import settings
from django.contrib.admin import AdminSite
from django.utils.module_loading import import_string

#: Where Claude sends somebody back to once they have said it may connect:
#: claude.ai's and claude.com's connectors, and Claude Desktop's, which
#: signs in through them.
CLAUDE_REDIRECT_URIS = (
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
)

#: Where Antigravity sends somebody back to once they have said it may connect:
#: local surfaces (App, CLI, IDE) and Remote Agents.
ANTIGRAVITY_REDIRECT_URIS = (
    "https://antigravity.google/oauth-callback",
    "https://antigravity.google.com/oauth/callback",
)

#: Where Gemini web app custom connectors send somebody back to: a per-connector
#: relay path under Google's OAuth redirect host.
GEMINI_REDIRECT_URIS = ("https://oauth-redirect.googleusercontent.com/r/*",)

#: Default redirect URIs a client may register besides loopback http: Claude's,
#: Antigravity's, and Gemini's.
DEFAULT_REDIRECT_URIS = (*CLAUDE_REDIRECT_URIS, *ANTIGRAVITY_REDIRECT_URIS, *GEMINI_REDIRECT_URIS)

DEFAULTS: dict[str, Any] = {
    #: serverInfo's name: short, lower case, no spaces.
    "NAME": "django",
    #: What people, and the model, call the site: "the {TITLE} admin".
    "TITLE": "Django",
    #: What the model is told the tools are for; None for a sentence built
    #: from TITLE.
    "INSTRUCTIONS": None,
    #: serverInfo's version; None for settings.VERSION, or else this package's.
    "VERSION": None,
    #: Who may connect, and keep using a connection: a callable, or its
    #: dotted path, given the user. None for an active member of staff.
    "MAY_CONNECT": None,
    #: Who a request to /mcp is from, when something in front of the site
    #: has already signed them in (an identity-aware proxy, such as
    #: Cloudflare Access): a callable, or its dotted path, given the request
    #: and answering a ``Caller`` or None. None here for this package's own
    #: OAuth tokens, which is what a site reached directly wants.
    "AUTHENTICATE": None,
    #: The admin whose permissions, rows and forms are the rules: an
    #: AdminSite, or its dotted path.
    "ADMIN_SITE": "django.contrib.admin.site",
    #: Credentials besides the ones every project has (``rules``):
    #: applications, models (``app.model``), fields on every model, and fields
    #: on one model (``{"app.model": ["field"]}``).
    "SECRET_APPS": (),
    "SECRET_MODELS": (),
    "SECRET_FIELDS": (),
    "SECRET_MODEL_FIELDS": {},
    #: Admin actions a connector never runs, as ``app.model.action``, besides
    #: the ones every project has (``rules.NO_ACTIONS``).
    "NO_ACTIONS": (),
    #: The biggest file a client may send for a file field.
    "MAX_UPLOAD_BYTES": 10 * 1024 * 1024,
    #: Where a client may send somebody back to, exactly, besides this
    #: machine over http. Claude's and Antigravity's by default.
    "REDIRECT_URIS": DEFAULT_REDIRECT_URIS,
    #: Origins a browser page may call /mcp from, besides this site's own;
    #: None for settings.CORS_ALLOWED_ORIGINS, if there is one.
    "ALLOWED_ORIGINS": None,
    #: The page where somebody says yes, and the one for somebody who may not.
    "AUTHORIZE_TEMPLATE": "django_admin_oauth_mcp/authorize.html",
    "REFUSED_TEMPLATE": "django_admin_oauth_mcp/refused.html",
    #: The list of somebody's connected clients, and the page changing what
    #: one may do. Both include django_admin_oauth_mcp/_ticks.html for the grid.
    "CONNECTIONS_TEMPLATE": "django_admin_oauth_mcp/connections.html",
    "CONNECTION_TEMPLATE": "django_admin_oauth_mcp/connection.html",
    #: Whether to replace django-oauth-toolkit's admins with one list of the
    #: connected clients, and the ModelAdmin it is made from (unfold's, say).
    "REGISTER_ADMIN": True,
    "ADMIN_CLASS": "django.contrib.admin.ModelAdmin",
}


def get(name: str) -> Any:
    return getattr(settings, "DJANGO_ADMIN_OAUTH_MCP", {}).get(name, DEFAULTS[name])


def _imported(value: Any) -> Any:
    return import_string(value) if isinstance(value, str) else value


def title() -> str:
    return str(get("TITLE"))


def name() -> str:
    return str(get("NAME"))


def instructions() -> str:
    given = get("INSTRUCTIONS")
    if given:
        return str(given)
    return (
        f"These tools read the {title()} database as the {title()} admin shows it to the person "
        "who connected them, and nothing more: start with list_models, then describe_model "
        "before querying a model. Relations are followed by reading the related model by its "
        "pk. If they allowed it when connecting, the tools also add, change or delete records "
        "exactly as the admin's own pages would, and only what those pages let them: call "
        "describe_form before changing a model, and say what you are about to change before "
        "you do."
    )


def version() -> str:
    given = get("VERSION") or getattr(settings, "VERSION", None)
    if given:
        return str(given)
    try:
        return package_version("django-admin-oauth-mcp")
    except PackageNotFoundError:  # pragma: no cover - a checkout nobody installed
        return "dev"


def may_connect() -> Callable[[Any], bool] | None:
    return _imported(get("MAY_CONNECT"))


def authenticate() -> Callable[[Any], Any] | None:
    return _imported(get("AUTHENTICATE"))


def admin_site() -> AdminSite:
    site: AdminSite = _imported(get("ADMIN_SITE"))
    return site


def _names(value: Iterable[str]) -> frozenset[str]:
    return frozenset(str(each).lower() for each in value)


def secret_apps() -> frozenset[str]:
    return _names(get("SECRET_APPS"))


def secret_models() -> frozenset[str]:
    return _names(get("SECRET_MODELS"))


def secret_fields() -> frozenset[str]:
    return frozenset(get("SECRET_FIELDS"))


def secret_model_fields() -> dict[str, frozenset[str]]:
    given: Mapping[str, Iterable[str]] = get("SECRET_MODEL_FIELDS")
    return {label.lower(): frozenset(fields) for label, fields in given.items()}


def no_actions() -> frozenset[str]:
    return _names(get("NO_ACTIONS"))


def max_upload_bytes() -> int:
    return int(get("MAX_UPLOAD_BYTES"))


def max_message_bytes() -> int:
    """The most a request to /mcp may hold: a file at the most a client may
    send, as base64, and the rest of the message."""
    return max_upload_bytes() * 4 // 3 + 1024 * 1024


def redirect_uris() -> list[str]:
    return list(get("REDIRECT_URIS"))


def allowed_origins() -> list[str]:
    given = get("ALLOWED_ORIGINS")
    if given is None:
        given = getattr(settings, "CORS_ALLOWED_ORIGINS", ())
    return list(given)


def authorize_template() -> str:
    return str(get("AUTHORIZE_TEMPLATE"))


def refused_template() -> str:
    return str(get("REFUSED_TEMPLATE"))


def connections_template() -> str:
    return str(get("CONNECTIONS_TEMPLATE"))


def connection_template() -> str:
    return str(get("CONNECTION_TEMPLATE"))


def register_admin() -> bool:
    return bool(get("REGISTER_ADMIN"))


def admin_class() -> type:
    cls: type = _imported(get("ADMIN_CLASS"))
    return cls

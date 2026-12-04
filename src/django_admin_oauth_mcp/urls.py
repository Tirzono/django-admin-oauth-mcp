"""``/mcp``, and the OAuth server's URLs, at the root of whichever host serves
them: ``path("", include("django_admin_oauth_mcp.urls"))``. At the root, since a
client looks for the RFC 8414 and RFC 9728 documents there.

The OAuth URLs are in django-oauth-toolkit's namespace, because it reverses
its own URL names there. Only what an MCP client uses: the RFC 8414 and RFC 9728 documents
that point it at the rest, signing in, tokens, revoking one, and dynamic
registration -- and where somebody changes what a connection of theirs may
do (``views.connections``). Not the toolkit's own pages for managing applications, which
would let anybody signed in make one with any redirect URI, nor
introspection or the device flow, which nothing here uses.
"""

from django.urls import include, path
from oauth2_provider import views as oauth2

from django_admin_oauth_mcp import views

oauth2_patterns = [
    path(
        ".well-known/oauth-authorization-server",
        oauth2.OAuthServerMetadataView.as_view(),
        name="oauth-server-metadata",
    ),
    path(
        ".well-known/oauth-protected-resource",
        oauth2.OAuthProtectedResourceMetadataView.as_view(),
        name="oauth-resource-metadata",
    ),
    # RFC 9728's path form, which names /mcp itself the resource. Only /mcp:
    # the view would vouch for whatever path it was asked about.
    path(
        ".well-known/oauth-protected-resource/mcp",
        oauth2.OAuthProtectedResourceMetadataView.as_view(),
        name="oauth-resource-metadata-mcp",
    ),
    path("o/authorize/", views.AuthorizeView.as_view(), name="authorize"),
    path("o/connections/", views.connections, name="connections"),
    path("o/connections/<int:pk>/", views.connection, name="connection"),
    path("o/token/", oauth2.TokenView.as_view(), name="token"),
    path("o/revoke_token/", oauth2.RevokeTokenView.as_view(), name="revoke-token"),
    path("o/register/", views.RegisterView.as_view(), name="dcr-register"),
    path(
        "o/register/<str:client_id>/",
        views.RegistrationView.as_view(),
        name="dcr-register-management",
    ),
]


urlpatterns = [
    path("mcp", views.mcp, name="mcp"),
    path("", include((oauth2_patterns, "oauth2_provider"))),
]

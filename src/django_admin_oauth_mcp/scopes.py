"""django-oauth-toolkit's scopes, as ``rules`` names them.

A client is told of the three kinds (``rules.SCOPES``), and asks for them;
the person gives them section by section (``auth.read``), so a token may
hold any of those, and the server checks a grant against all of them.
"""

from __future__ import annotations

from typing import Any

from oauth2_provider.scopes import BaseScopes

from django_admin_oauth_mcp import rules


class Scopes(BaseScopes):
    def get_all_scopes(self) -> dict[str, str]:
        return rules.all_scopes()

    def get_available_scopes(
        self, application: Any = None, request: Any = None, *args: Any, **kwargs: Any
    ) -> list[str]:
        # Asked with no client only by the discovery documents, which tell a
        # client what to ask for: the kinds, never every section's.
        if application is None and request is None:
            return list(rules.SCOPES)
        return list(rules.all_scopes())

    def get_default_scopes(
        self, application: Any = None, request: Any = None, *args: Any, **kwargs: Any
    ) -> list[str]:
        # A client that asks for nothing is offered every tick: the person
        # decides, not the client.
        return list(rules.SCOPES)

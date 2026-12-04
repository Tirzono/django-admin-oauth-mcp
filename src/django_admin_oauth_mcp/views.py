"""The MCP endpoint, and the OAuth pages a client signs in through.

``/mcp`` answers a JSON-RPC message (``protocol``) for whoever its bearer
token belongs to, and nobody else: no session cookie counts here, so a page
on another site cannot make a signed-in browser ask anything. The OAuth
server is django-oauth-toolkit's; what is this package's own is who may say yes
(``rules.may_connect``) and where a client may send them back to
(``rules.registration_problem``).
"""

from __future__ import annotations

import json
from typing import Any, cast
from urllib.parse import urlsplit

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    JsonResponse,
)
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from oauth2_provider.oauth2_backends import get_oauthlib_core
from oauth2_provider.views import AuthorizationView
from oauth2_provider.views.dynamic_client_registration import (
    DynamicClientRegistrationManagementView,
    DynamicClientRegistrationView,
)
from oauth2_provider.www_authenticate import build_bearer_challenge, challenge_status

from django_admin_oauth_mcp import conf, protocol, rules, services


def _resource_metadata_url(request: HttpRequest) -> str:
    """RFC 9728's document for /mcp itself, which names it as the resource."""
    return request.build_absolute_uri(reverse("oauth2_provider:oauth-resource-metadata-mcp"))


def _refused(request: HttpRequest, oauth2_error: dict[str, str] | None) -> HttpResponse:
    response = JsonResponse(
        {"error": (oauth2_error or {}).get("error", "invalid_token")},
        status=challenge_status(oauth2_error),
    )
    response["WWW-Authenticate"] = build_bearer_challenge(
        request, oauth2_error, resource_metadata_url=_resource_metadata_url(request)
    )
    return response


def _origin_allowed(request: HttpRequest) -> bool:
    """A browser page may call only from this site or an origin CORS lists
    by name -- not a family of previews (the specification asks a server to
    check, against DNS rebinding). Claude calls from its servers, which send
    no Origin at all."""
    origin = request.headers.get("Origin")
    if origin is None:
        return True
    own = f"{request.scheme}://{request.get_host()}"
    return origin == own or origin in conf.allowed_origins()


def _caller(request: HttpRequest) -> rules.Caller | HttpResponse:
    """Who [request] is from: whoever the project's ``AUTHENTICATE`` says,
    when it has one, or else whoever its bearer token belongs to."""
    authenticate = conf.authenticate()
    if authenticate is not None:
        caller: rules.Caller | None = authenticate(request)
        if caller is None:
            # Signed in by something in front of the site, which is where a
            # client has to go: there is no OAuth server here to point it at.
            response = JsonResponse({"error": "invalid_token"}, status=401)
            response["WWW-Authenticate"] = 'Bearer error="invalid_token"'
            return response
        return caller
    valid, oauth_request = get_oauthlib_core().verify_request(request, scopes=[])
    if not valid:
        return _refused(request, getattr(oauth_request, "oauth2_error", None))
    return rules.Caller(
        user=oauth_request.user, scopes=frozenset(oauth_request.access_token.scope.split())
    )


@csrf_exempt
def mcp(request: HttpRequest) -> HttpResponse:
    """``POST /mcp``: one JSON-RPC message, for whoever the token is, in
    either era of the protocol (``protocol``).

    No event stream to ``GET`` and no session to ``DELETE``: both are
    optional, and a server of tools needs neither.
    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    if not _origin_allowed(request):
        return JsonResponse({"error": "That origin may not call this."}, status=403)

    caller = _caller(request)
    if isinstance(caller, HttpResponse):
        return caller
    given = rules.Leave(caller.scopes)
    if not given.allows_any(rules.READ):
        # A token, but not one for reading anywhere: one for registering.
        return _refused(request, {"error": "insufficient_scope"})
    user = caller.user
    if not rules.may_connect(user):
        # Signed in once, and no longer staff or no longer active.
        return JsonResponse(
            {"error": f"You may no longer read the {conf.title()} admin."}, status=403
        )
    # The token's person, for the admin's permission checks; never the session's.
    request.user = cast(Any, user)
    rules.give(request, given)

    # Read here rather than as request.body, whose limit is a form's: a
    # message may carry a picture (uploads).
    most = conf.max_message_bytes()
    body = request.read(most + 1)
    if len(body) > most:
        return JsonResponse(
            protocol.error(None, protocol.INVALID_REQUEST, "That message is too big."), status=413
        )
    try:
        message = json.loads(body)
    except ValueError:
        return JsonResponse(protocol.error(None, protocol.PARSE_ERROR, "Not JSON."), status=400)
    if isinstance(message, list):
        # JSON-RPC batches went from the protocol in 2025-06-18.
        return JsonResponse(
            protocol.error(None, protocol.INVALID_REQUEST, "One message at a time."), status=400
        )
    answer = protocol.answer(request, message, request.headers)
    if answer.body is None:
        return HttpResponse(status=answer.status)
    return JsonResponse(answer.body, status=answer.status)


def grid(request: HttpRequest, kinds: list[str], ticked: rules.Leave) -> dict[str, Any]:
    """What django_admin_oauth_mcp/_ticks.html draws: a row for each section of the admin
    [request]'s person may let a client into, a column for each of [kinds],
    a tick where the admin lets them, on where [ticked] allows it."""
    offered = rules.sections(request)
    sections = [
        {
            "name": section.name,
            "ticks": [
                {
                    "kind": kind,
                    "scope": rules.scope(section.app_label, kind),
                    "offered": kind in section.kinds,
                    "ticked": kind in section.kinds and ticked.allows(kind, section.app_label),
                }
                for kind in kinds
            ],
        }
        for section in offered
    ]
    # A tick above each column for every section at once, where any section
    # offers that kind. It has no name, so it is never sent.
    every = [
        {"kind": kind, "offered": any(kind in section.kinds for section in offered)}
        for kind in kinds
    ]
    return {"kinds": kinds, "sections": sections, "every": every}


class AuthorizeView(AuthorizationView):
    """Where somebody says a client may read what the admin shows them, and
    ticks what it may do in each section of the admin.

    django-oauth-toolkit's page, asked every time, after the project's
    sign-in page (``settings.LOGIN_URL``), and only for somebody who may use the
    admin: anybody else is told so, and the client is told nothing. Each
    section the admin shows them is a row (``rules.sections``), with a tick
    for reading, on to start with, and for changing and deleting where the
    admin lets them, off; the client is given what was ticked, of what it
    asked for (``rules.granted``).
    """

    def get_template_names(self) -> list[str]:
        return [conf.authorize_template()]

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        user = request.user
        if user.is_authenticated and not rules.may_connect(user):
            return render(
                request,
                conf.refused_template(),
                {"email": getattr(user, "email", ""), "title": conf.title()},
                status=403,
            )
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        # From the request on the way in; from the form when it comes back.
        form = context.get("form")
        redirect_uri = context.get("redirect_uri") or (form and form["redirect_uri"].value()) or ""
        context["title"] = conf.title()
        context["returns_to"] = urlsplit(redirect_uri).hostname or ""
        asked = set(((form and form["scope"].value()) or "").split())
        kinds = [kind for kind in rules.SCOPES if kind in asked]
        context.update(grid(self.request, kinds, rules.Leave(frozenset({rules.READ}))))
        return context

    def form_valid(self, form: Any) -> HttpResponse:
        asked = (form.cleaned_data.get("scope") or "").split()
        offered = [scope for section in rules.sections(self.request) for scope in section.scopes()]
        given = rules.granted(asked, self.request.POST.getlist("grant"), offered)
        if form.cleaned_data.get("allow") and not given:
            form.add_error(None, "Tick at least one section for it to read.")
            return self.form_invalid(form)
        form.cleaned_data["scope"] = " ".join(given)
        return super().form_valid(form)


def _registration_refused(request: HttpRequest) -> JsonResponse | None:
    try:
        metadata = json.loads(request.body)
    except ValueError:
        return None  # The registration endpoint says what is wrong with it.
    problem = rules.registration_problem(metadata, conf.redirect_uris())
    if problem is None:
        return None
    code, description = problem
    return JsonResponse({"error": code, "error_description": description}, status=400)


class RegisterView(DynamicClientRegistrationView):
    """RFC 7591's registration, open to anybody as MCP clients need it to be,
    for the redirect URIs ``rules.redirect_uri_problem`` allows."""

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        return _registration_refused(request) or super().post(request, *args, **kwargs)


class RegistrationView(DynamicClientRegistrationManagementView):
    """RFC 7592's: a client reads, changes or deletes its own registration,
    with the token it was given -- and changes it only within the same rules."""

    def put(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        return _registration_refused(request) or super().put(request, *args, **kwargs)


def _connecting(request: HttpRequest) -> HttpResponse | None:
    """Somebody signed in who may not use the admin has no connections: told so."""
    if rules.may_connect(request.user):
        return None
    return render(
        request,
        conf.refused_template(),
        {"email": getattr(request.user, "email", ""), "title": conf.title()},
        status=403,
    )


@login_required
def connections(request: HttpRequest) -> HttpResponse:
    """``/o/connections/``: the clients the signed-in person is connected
    through, each with a link to change what it may do."""
    if refused := _connecting(request):
        return refused
    return render(
        request,
        conf.connections_template(),
        {"connections": rules.connections(request.user), "title": conf.title()},
    )


@login_required
def connection(request: HttpRequest, pk: int) -> HttpResponse:
    """``/o/connections/<pk>/``: what one of the signed-in person's
    connections may do, ticked as it stands, to change without connecting
    again. Every kind the admin lets them is offered, as on the connect page
    for a client that asks for all three, as Claude does; what was ticked is
    given from the connection's next call (``services.change_leave``)."""
    if refused := _connecting(request):
        return refused
    application = next((one for one in rules.connections(request.user) if one.pk == pk), None)
    if application is None:
        raise Http404
    kinds = list(rules.SCOPES)
    ticked = rules.given_to(request.user, application)
    error = ""
    if request.method == "POST":
        offered = [scope for section in rules.sections(request) for scope in section.scopes()]
        given = rules.granted(kinds, request.POST.getlist("grant"), offered)
        if given:
            services.change_leave(request.user, application, given)
            messages.success(
                request, f"{application.name or 'The app'} may now do what you ticked."
            )
            return redirect("oauth2_provider:connections")
        error = "Tick at least one section for it to read, or disconnect it in the app."
        ticked = rules.Leave(frozenset())
    return render(
        request,
        conf.connection_template(),
        {
            "application": application,
            "error": error,
            "title": conf.title(),
            **grid(request, kinds, ticked),
        },
    )

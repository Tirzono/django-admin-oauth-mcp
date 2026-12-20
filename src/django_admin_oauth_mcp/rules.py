"""Who may connect Claude to the site, where a client may send them back to, and
what each person may read and change through it.

The rule for what may be read is the admin's own, asked of the admin itself:
a model is readable if its admin would let the person open its list
(``has_view_or_change_permission``), its rows are the ones that list starts
from (``get_queryset``, so somebody sees only the rows the admin lists them),
and its fields are the ones its pages show. Nothing here restates who may see
what, so a change to the admin's permissions is a change here too: somebody
the admin shows no orders reads no orders, exactly as the admin shows them
none.

Superusers may also read the models the admin does not list, such as a
user's profile or a row's history: they could in the shell, and those are
most of what is worth asking a database that the admin cannot answer.

Changing is the admin's too, and only through it: a row may be added,
changed or deleted if its admin would let the person do it on its pages
(``has_add_permission``, ``has_change_permission``, ``has_delete_permission``),
with the fields its form for that row has. A row the admin edits only inside
another row's page -- an order's lines, a shop's opening times -- is
changed as that page changes it: through the inline's own form and
permissions, on a parent the person may change (``Parent``). A model the
admin shows nowhere is never changed, by anybody. And only as far as the person said when they
connected: for each section of the admin, whether it may read, change and
delete there (``Leave``).

Credentials are never readable, by anybody: passwords, API and OAuth tokens,
sessions, and whatever a project adds in ``DJANGO_ADMIN_OAUTH_MCP`` (``conf``).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import structlog
from django.apps import apps
from django.contrib.admin import ModelAdmin
from django.contrib.admin.options import InlineModelAdmin
from django.contrib.admin.utils import flatten_fieldsets
from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import AnonymousUser
from django.db import models
from django.forms.models import _get_foreign_key
from django.http import HttpRequest
from oauth2_provider.models import (
    get_access_token_model,
    get_application_model,
    get_refresh_token_model,
)
from oauth2_provider.settings import oauth2_settings

from django_admin_oauth_mcp import conf
from django_admin_oauth_mcp.shows import shown_by

logger = structlog.get_logger(__name__)

Person = AbstractBaseUser | AnonymousUser

#: What a connector may do: read rows, add and change them, and delete them,
#: apart, since that cannot be undone. Each is a scope a client asks for
#: (and all a client is told of), and is given section by section: the
#: person ticks, on the page where they say yes, what it may do in each of
#: the admin's sections, by application -- ``orders.read``,
#: ``customers.write``. A plain ``read`` is every section, which only the
#: connections made before the ticks hold.
READ = "read"
WRITE = "write"
DELETE = "delete"
SCOPES = (READ, WRITE, DELETE)

#: Applications whose every row is a credential or a session.
SECRET_APPS = frozenset({"oauth2_provider", "sessions", "authtoken"})
#: Models that are: a social login's tokens, its client's secret, and the
#: codes that confirm an address.
SECRET_MODELS = frozenset(
    {"socialaccount.socialtoken", "socialaccount.socialapp", "account.emailconfirmation"}
)
#: Fields that are, on whichever model has them.
SECRET_FIELDS = frozenset({"password"})
#: Fields that are, on one model; a project names its own (``conf``).
SECRET_MODEL_FIELDS: dict[str, frozenset[str]] = {}

#: Where a local client waits to be sent back to (RFC 8252): Claude Code, an
#: MCP inspector. Nobody else can receive anything sent there.
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

#: The only grants a client may register for: a person says it may connect,
#: and it refreshes its token after.
REGISTRABLE_GRANTS = frozenset({"authorization_code", "refresh_token"})


def may_connect(user: Person) -> bool:
    """Whoever may use the admin: a connector reads what the admin shows them,
    so somebody it shows nothing has nothing to connect to. A project may
    narrow that (``conf``), but never to somebody who is not signed in."""
    if not isinstance(user, get_user_model()) or not user.is_active:
        return False
    rule = conf.may_connect()
    if rule is None:
        return bool(getattr(user, "is_staff", False))
    return bool(rule(user))


def scope(app_label: str, kind: str) -> str:
    """What doing [kind] in one section of the admin is called: ``orders.read``."""
    return f"{app_label}.{kind}"


def kind_of(name: str) -> str:
    """``read``, ``write`` or ``delete``: what a scope lets a client do."""
    return name.rpartition(".")[2]


@dataclass(frozen=True)
class Leave:
    """What a token was given: which kinds of thing, in which sections."""

    scopes: frozenset[str]

    def allows(self, kind: str, app_label: str) -> bool:
        return kind in self.scopes or scope(app_label, kind) in self.scopes

    def allows_any(self, kind: str) -> bool:
        return any(kind_of(name) == kind for name in self.scopes)


@dataclass(frozen=True)
class Caller:
    """Who a request to /mcp is from, and what they may do, as a project's
    own ``AUTHENTICATE`` says (``conf``): a person, and the scopes a token
    would hold -- ``{"read"}`` to read every section and do nothing else."""

    user: Person
    scopes: frozenset[str]


def why_not() -> str:
    """Why a client may not do something the admin has: one or the other."""
    return f": the admin does not let you, or it was not ticked when {conf.title()} was connected."


#: Admin actions a connector never runs, by anybody, by model and name: an
#: address marked verified, and the task queue's own jobs. A project adds its
#: own with ``DJANGO_ADMIN_OAUTH_MCP["NO_ACTIONS"]``: whatever should stay a
#: person's click in the admin.
NO_ACTIONS = frozenset(
    {
        "account.emailaddress.make_verified",
        "procrastinate.procrastinatejob.retry",
        "procrastinate.procrastinatejob.cancel",
        "procrastinate.procrastinatejob.abort",
    }
)


#: What a request with no token has been given: nothing.
NO_LEAVE = Leave(frozenset())


def give(request: HttpRequest, given: Leave) -> None:
    """Says what [request]'s token was given, for every rule here to ask."""
    setattr(request, "_connector_leave", given)  # noqa: B010


def leave(request: HttpRequest) -> Leave:
    return getattr(request, "_connector_leave", NO_LEAVE)


def granted(asked: Iterable[str], ticked: Iterable[str], offered: Iterable[str]) -> list[str]:
    """The scopes somebody gives a client that [asked] for some, having
    [ticked] some of the ones the page [offered] them. Never what the client
    did not ask for, in any section, nor what was not offered and ticked;
    and changing or deleting in a section reads there too, since what cannot
    be read cannot be found to change."""
    asked, offered = set(asked), set(offered)
    given = {name for name in set(ticked) & offered if kind_of(name) in asked or name in asked}
    given |= {scope(name.rpartition(".")[0], READ) for name in given}
    return sorted(given & offered)


@dataclass(frozen=True)
class Section:
    """One section of the admin, as the page where somebody says yes offers
    it: what they could let a client do there."""

    app_label: str
    name: str
    #: The kinds the admin lets them do there, in the order of ``SCOPES``.
    kinds: tuple[str, ...]

    def scopes(self) -> list[str]:
        return [scope(self.app_label, kind) for kind in self.kinds]


def sections(request: HttpRequest) -> list[Section]:
    """Every section of the admin [request]'s person could let a client read
    in, and whether change and delete there: whether the admin lets them add
    or change, or delete, at least one of its models."""
    found: dict[str, set[str]] = {}
    for model in readable_models(request, everywhere=True):
        kinds = found.setdefault(app_of(model), {READ})
        model_admin = _registry().get(model)
        if model_admin is None:
            continue  # Read by a superuser; never changed.
        if model_admin.has_add_permission(request) or model_admin.has_change_permission(request):
            kinds.add(WRITE)
        if model_admin.has_delete_permission(request):
            kinds.add(DELETE)
    return sorted(
        (
            Section(
                app_label=label,
                name=str(apps.get_app_config(label).verbose_name),
                kinds=tuple(kind for kind in SCOPES if kind in kinds),
            )
            for label, kinds in found.items()
        ),
        key=lambda section: section.name.lower(),
    )


def all_scopes() -> dict[str, str]:
    """Every scope there is, with what the page says of it: the three kinds,
    and each of them in every application."""
    named = dict(oauth2_settings.SCOPES)
    for config in apps.get_app_configs():
        for kind, verb in _VERBS.items():
            named[scope(config.label, kind)] = f"{verb}: {config.verbose_name}"
    return named


_VERBS = {READ: "Read", WRITE: "Add and change", DELETE: "Delete"}


def redirect_uri_problem(uri: str, allowed: Iterable[str]) -> str | None:
    """Why a client may not send somebody back to [uri]; None when it may.

    Exactly one of [allowed] (Claude's, Antigravity's, and Gemini's, unless a
    deployment says otherwise — entries ending in ``/*`` match a single path
    segment under that prefix), or anywhere on this machine over plain http,
    the way RFC 8252 has local clients wait. Everything else is refused at
    registration, because anybody may register a client: one that could send
    people anywhere could have them hand it their access from a link.
    """
    parts = urlsplit(uri)
    if parts.fragment:
        return f"{uri} has a fragment, which a redirect URI may not."
    if parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS:
        return None
    if uri in allowed:
        return None
    for pattern in allowed:
        if pattern.endswith("/*"):
            prefix = pattern[:-1]
            suffix = uri[len(prefix) :]
            if (
                uri.startswith(prefix)
                and suffix
                and "/" not in suffix
                and not parts.query
                and ".." not in parts.path.split("/")
            ):
                return None
    return f"{uri} is not a redirect URI this server sends anybody back to."


def registration_problem(metadata: Any, allowed: Iterable[str]) -> tuple[str, str] | None:
    """Why a client may not register with [metadata] (RFC 7591), as the
    error code and its description; None when it may. Only what this server
    adds to the protocol: the redirect URIs, and the grants."""
    if not isinstance(metadata, dict):
        return None  # The registration endpoint itself says what is wrong.
    uris = metadata.get("redirect_uris")
    if not isinstance(uris, list) or not uris:
        return ("invalid_redirect_uri", "A client registers at least one redirect URI.")
    for uri in uris:
        problem = redirect_uri_problem(uri, allowed) if isinstance(uri, str) else None
        if problem:
            return ("invalid_redirect_uri", problem)
    grants = metadata.get("grant_types", ["authorization_code"])
    if not isinstance(grants, list) or not set(grants) <= REGISTRABLE_GRANTS:
        return (
            "invalid_client_metadata",
            "A client registers for authorization_code, and refresh_token, only.",
        )
    return None


def connected(application: Any) -> models.QuerySet[Any]:
    """Who is connected through [application]: a refresh token not yet revoked."""
    tokens = get_refresh_token_model().objects.filter(application=application, revoked__isnull=True)
    User = get_user_model()
    return User._default_manager.filter(pk__in=tokens.values("user")).order_by(User.USERNAME_FIELD)


def connections(user: Person) -> list[Any]:
    """The clients [user] is connected through, newest first: a refresh
    token of theirs not yet revoked."""
    tokens = get_refresh_token_model().objects.filter(user_id=user.pk, revoked__isnull=True)
    return list(
        get_application_model()
        .objects.filter(pk__in=tokens.values("application"))
        .order_by("-created")
    )


def given_to(user: Person, application: Any) -> Leave:
    """What [user]'s connection through [application] may do now: what its
    newest token was given."""
    token = (
        get_access_token_model()
        .objects.filter(user_id=user.pk, application=application)
        .exclude(scope=oauth2_settings.DCR_REGISTRATION_SCOPE)
        .order_by("-created")
        .first()
    )
    return Leave(frozenset(token.scope.split()) if token else frozenset())


# -- What a person may read ---------------------------------------------------


@dataclass(frozen=True)
class Parent:
    """Where the admin edits a model it has no page of its own for: inside
    another model's page, in one of its inlines -- an order's lines."""

    #: The admin of the page the rows are on.
    model_admin: ModelAdmin
    #: The inline they are in on it.
    inline: type[InlineModelAdmin]
    #: The row's link to the row whose page it is on.
    fk: models.ForeignKey

    @property
    def model(self) -> type[models.Model]:
        return self.model_admin.model

    def of(self, obj: models.Model) -> models.Model:
        """The row [obj] is edited on the page of."""
        return getattr(obj, self.fk.name)

    def inline_on(self, request: HttpRequest, parent: models.Model | None) -> Any:
        """The inline as [parent]'s page has it for the person, or None when
        the page leaves it out for them: no permission, or not on this row
        (``get_inlines``)."""
        for inline in self.model_admin.get_inline_instances(request, parent):
            if type(inline) is self.inline:
                return inline
        return None

    def may_view(self, request: HttpRequest) -> bool:
        return self.model_admin.has_view_or_change_permission(request) and self.inline(
            self.model, self.model_admin.admin_site
        ).has_view_or_change_permission(request)


def parents(request: HttpRequest, model: type[models.Model]) -> list[Parent]:
    """The pages the admin edits [model] on, when it has none of its own."""
    found = []
    for parent_model, model_admin in _registry().items():
        inlines = list(model_admin.inlines)
        inlines += [each for each in model_admin.get_inlines(request, None) if each not in inlines]
        for inline in inlines:
            if inline.model is model:
                fk = _get_foreign_key(parent_model, model, fk_name=inline.fk_name)
                found.append(Parent(model_admin=model_admin, inline=inline, fk=fk))
    return found


@dataclass(frozen=True)
class Table:
    """One model, as a person may read it."""

    model: type[models.Model]
    #: The admin it is read through; None for a model the admin does not
    #: list, which only a superuser reads -- unless it is edited inside
    #: another model's page ([parent]).
    model_admin: ModelAdmin | None
    #: What may be read of each row, by name. Always the primary key.
    fields: dict[str, models.Field]
    #: Where the admin edits it, when it has no page of its own.
    parent: Parent | None = None

    @property
    def name(self) -> str:
        return self.model._meta.label_lower

    def rows(self, request: HttpRequest) -> models.QuerySet[Any]:
        """Every row the person may read: the ones the admin's list starts
        from; or, for rows edited inside another row's page, the ones on the
        pages the person may open."""
        if self.model_admin is None:
            rows = self.model._default_manager.all()
            if self.parent is not None and not getattr(request.user, "is_superuser", False):
                parents = self.parent.model_admin.get_queryset(request)
                rows = rows.filter(**{f"{self.parent.fk.name}__in": parents.values("pk")})
            return rows
        return self.model_admin.get_queryset(request)

    def may_read_row(self, request: HttpRequest, obj: models.Model) -> bool:
        return self.model_admin is None or self.model_admin.has_view_or_change_permission(
            request, obj
        )

    # Changing a row, as its admin would let the person, and as far as they
    # let the client in its section. Never a model the admin shows nowhere:
    # nothing but the admin's own forms change a row.

    def may_add(self, request: HttpRequest, parent: models.Model | None = None) -> bool:
        """Whether the person may add a row; to [parent]'s page, for a row
        edited on another's, or to any such page, without one."""
        if self.model_admin is None:
            inline = self._inline(request, WRITE, parent)
            return inline is not None and inline.has_add_permission(request, parent)
        return leave(request).allows(
            WRITE, app_of(self.model)
        ) and self.model_admin.has_add_permission(request)

    def may_change(self, request: HttpRequest, obj: models.Model) -> bool:
        if self.model_admin is None:
            parent = self.parent.of(obj) if self.parent else None
            inline = self._inline(request, WRITE, parent)
            return inline is not None and inline.has_change_permission(request, parent)
        return leave(request).allows(
            WRITE, app_of(self.model)
        ) and self.model_admin.has_change_permission(request, obj)

    def may_delete(self, request: HttpRequest, obj: models.Model) -> bool:
        if self.model_admin is None:
            parent = self.parent.of(obj) if self.parent else None
            inline = self._inline(request, DELETE, parent)
            return (
                inline is not None
                and inline.can_delete
                and inline.has_delete_permission(request, parent)
            )
        return leave(request).allows(
            DELETE, app_of(self.model)
        ) and self.model_admin.has_delete_permission(request, obj)

    def _inline(self, request: HttpRequest, kind: str, parent: models.Model | None) -> Any:
        """The inline [parent]'s page has for the person (None: any such
        page), if they may change that page, and gave the client [kind] in
        its section. Adding, changing or deleting a row on a page is saving
        the page."""
        if self.parent is None or not leave(request).allows(kind, app_of(self.parent.model)):
            return None
        if not self.parent.model_admin.has_change_permission(request, parent):
            return None
        if parent is None:
            return self.parent.inline(self.parent.model, self.parent.model_admin.admin_site)
        return self.parent.inline_on(request, parent)

    def actions(self, request: HttpRequest) -> dict[str, tuple[Any, str]]:
        """The actions the admin's list offers the person, by name, with what
        each says it does: as far as they let the client change things in its
        section, and never Django's own deleting (``delete_record`` does that)
        or one of ``NO_ACTIONS``."""
        given = leave(request)
        if self.model_admin is None or not given.allows(WRITE, app_of(self.model)):
            return {}
        deletes = given.allows(DELETE, app_of(self.model))
        offered = {}
        for name, action in self.model_admin.get_actions(request).items():
            if (
                action is None
                or name == "delete_selected"
                or f"{self.name}.{name}" in NO_ACTIONS | conf.no_actions()
            ):
                continue
            func, _, description = action
            # One that deletes as it goes (a merge) only where deleting was ticked.
            if "delete" in getattr(func, "allowed_permissions", ()) and not deletes:
                continue
            offered[name] = (func, str(description))
        return offered

    def may_give_permissions(self, request: HttpRequest) -> bool:
        """Whether the person may say who may do what with one of its rows,
        as the Object permissions page of its admin lets them: a model whose
        admin has one (django-guardian's), and leave to change its rows there
        -- the page asks no more -- as far as they let the client change
        things in its section."""
        return (
            self.model_admin is not None
            and hasattr(self.model_admin, "obj_perms_manage_view")
            and leave(request).allows(WRITE, app_of(self.model))
            and self.model_admin.has_change_permission(request, None)
        )

    def parent_table(self) -> Table:
        """The table of the rows this one's are edited on the pages of."""
        assert self.parent is not None
        return Table(model=self.parent.model, model_admin=self.parent.model_admin, fields={})

    def secret_fields(self) -> frozenset[str]:
        return secret_fields(self.model)


def secret_fields(model: type[models.Model]) -> frozenset[str]:
    """[model]'s fields that are credentials: every project's, and its own."""
    label = _label(model)
    return (
        SECRET_FIELDS
        | conf.secret_fields()
        | SECRET_MODEL_FIELDS.get(label, frozenset())
        | conf.secret_model_fields().get(label, frozenset())
    )


def _registry() -> dict[type[models.Model], ModelAdmin]:
    return conf.admin_site()._registry


def _label(model: type[models.Model]) -> str:
    """A row's history is as secret as the row: the model django-pghistory
    keeps history of, whose fields its events copy."""
    tracked = getattr(model, "pgh_tracked_model", None)
    return (tracked or model)._meta.label_lower


def app_of(model: type[models.Model]) -> str:
    """The section of the admin [model] is in, by its application; a row's
    history is in its row's."""
    return _label(model).partition(".")[0]


def is_secret(model: type[models.Model]) -> bool:
    label = _label(model)
    app = label.partition(".")[0]
    return (
        app in SECRET_APPS
        or app in conf.secret_apps()
        or label in SECRET_MODELS
        or label in conf.secret_models()
    )


def in_admin(model: type[models.Model]) -> bool:
    """Whether the admin lists [model]. A superuser reads one it does not."""
    return model in _registry()


def readable_models(request: HttpRequest, *, everywhere: bool = False) -> list[type[models.Model]]:
    """The models [request]'s person may read, in the order Django lists them:
    in the sections its token was given, or [everywhere] the admin lets them."""
    user = request.user
    if not may_connect(user):
        return []
    given = leave(request)
    readable = []
    for model in apps.get_models():
        if is_secret(model):
            continue
        if not everywhere and not given.allows(READ, app_of(model)):
            continue
        model_admin = _registry().get(model)
        if model_admin is None:
            if getattr(user, "is_superuser", False) or any(
                parent.may_view(request) for parent in parents(request, model)
            ):
                readable.append(model)
        elif model_admin.has_view_or_change_permission(request):
            readable.append(model)
    return readable


def table(request: HttpRequest, name: str) -> Table | None:
    """[name] (``auth.group``) as [request]'s person may read it; None when
    they may not read it at all, or there is no such model."""
    model = next(
        (model for model in readable_models(request) if model._meta.label_lower == name.lower()),
        None,
    )
    if model is None:
        return None
    model_admin = _registry().get(model)
    parent = None
    if model_admin is None:
        # The page of what a row can't be without (a key that may not be
        # empty) first: another page may list some of the same rows too.
        found = sorted(parents(request, model), key=lambda each: each.fk.null)
        parent = next((each for each in found if each.may_view(request)), None)
        if parent is None and found and getattr(request.user, "is_superuser", False):
            parent = found[0]
    if model_admin is not None:
        shown = _shown_by(request, model_admin, model)
    elif parent is not None and not getattr(request.user, "is_superuser", False):
        shown = _shown_inline(request, parent)
    else:
        shown = None
    return Table(model=model, model_admin=model_admin, fields=_fields(model, shown), parent=parent)


def _shown_inline(request: HttpRequest, parent: Parent) -> set[str]:
    """The fields of a row the inline it is edited in shows, and which row's
    page it is on."""
    inline = parent.inline(parent.model, parent.model_admin.admin_site)
    return {*flatten_fieldsets(inline.get_fieldsets(request)), parent.fk.name}


def _shown_by(request: HttpRequest, model_admin: ModelAdmin, model: type[models.Model]) -> set[str]:
    """The fields [model_admin]'s pages show: a row's page, and the list."""
    try:
        # A row's page, rather than the page for adding one, which is all
        # Django's UserAdmin gives without a row.
        fieldsets = model_admin.get_fieldsets(request, model())
    except Exception:
        # An admin whose pages depend on the row -- a submission's, on its
        # kind -- and cannot say without one: the page for adding one, which
        # shows no more than a row's.
        logger.debug("admin fields read without a row", model=model._meta.label_lower)
        fieldsets = model_admin.get_fieldsets(request)
    shown = set(flatten_fieldsets(fieldsets))
    shown.update(name for name in model_admin.get_list_display(request) if isinstance(name, str))
    # And the fields a read-only display draws from the row, as the method
    # drawing it says (core.shows): a table of what was sent shows what was
    # sent, though no fieldset names it.
    for name in list(shown):
        display = getattr(model_admin, name, None) or getattr(model, name, None)
        shown.update(shown_by(display))
    return shown


def _fields(model: type[models.Model], shown: set[str] | None) -> dict[str, models.Field]:
    """The fields of [model] that are columns or many-to-many, of those in
    [shown] (every one, for None), less the secret ones."""
    secret = secret_fields(model)
    fields: dict[str, models.Field] = {}
    for field in model._meta.get_fields():
        if not isinstance(field, models.Field) or not field.concrete:
            continue  # A reverse relation, or a generic one.
        if field.name in secret or isinstance(field, models.BinaryField):
            continue
        if shown is not None and field.name not in shown and not field.primary_key:
            continue
        fields[field.name] = field
    return fields

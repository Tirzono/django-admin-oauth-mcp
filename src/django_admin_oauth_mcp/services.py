"""Changing rows as their admin pages do, for a connector; and tidying the
OAuth server's tables. Registering and signing in are django-oauth-toolkit's
own."""

from __future__ import annotations

import contextlib
import datetime as dt
import html
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from django.contrib.auth.models import Group
from django.db import connection, models, transaction
from django.db.models import Exists, OuterRef
from django.http import HttpRequest, QueryDict
from django.utils import timezone
from oauth2_provider.models import (
    clear_expired,
    get_access_token_model,
    get_application_model,
    get_grant_model,
    get_refresh_token_model,
)
from oauth2_provider.settings import oauth2_settings

from django_admin_oauth_mcp import forms, rules
from django_admin_oauth_mcp.queries import STATEMENT_TIMEOUT_MS, Refused
from django_admin_oauth_mcp.rules import Table

#: How long a registered client is kept without ever having been given a token.
KEEP_UNUSED_CLIENTS_FOR = dt.timedelta(days=1)


def forget_unused(now: dt.datetime | None = None) -> int:
    """Deletes expired tokens and the clients that were registered and never
    used -- anybody may register one -- and says how many clients went."""
    now = now or timezone.now()
    clear_expired()
    Application = get_application_model()
    unused = Application.objects.filter(
        registration_source=Application.RegistrationSource.DCR,
        created__lt=now - KEEP_UNUSED_CLIENTS_FOR,
    ).exclude(
        Exists(get_grant_model().objects.filter(application=OuterRef("pk")))
        | Exists(
            get_access_token_model()
            .objects.filter(application=OuterRef("pk"))
            .exclude(scope=oauth2_settings.DCR_REGISTRATION_SCOPE)
        )
        | Exists(get_refresh_token_model().objects.filter(application=OuterRef("pk")))
    )
    with transaction.atomic():
        _, deleted = unused.delete()
    return deleted.get(Application._meta.label, 0)


def change_leave(user: Any, application: Any, scopes: list[str]) -> int:
    """Gives [user]'s connection through [application] [scopes] instead of
    what it had, from its next call on, and says how many tokens changed.

    Every token of theirs for it, not only the newest: a refreshed token
    takes its scope from the one before (django-oauth-toolkit's
    ``get_original_scopes``), so none may keep the old scopes to come back
    with."""
    return (
        get_access_token_model()
        .objects.filter(user_id=user.pk, application=application)
        .exclude(scope=oauth2_settings.DCR_REGISTRATION_SCOPE)
        .update(scope=" ".join(scopes))
    )


# -- Changing rows, as the admin does ----------------------------------------


@dataclass
class Done:
    """A row added, changed or deleted, and what the admin would have said
    about it above the page: a picture that was not saved, say."""

    obj: models.Model
    said: list[str] = field(default_factory=list)


class _Said:
    """Where the admin's messages to the person go while a connector writes:
    back to the client, rather than into a session nobody will open."""

    def __init__(self) -> None:
        self.said: list[str] = []

    def add(self, level: int, message: Any, extra_tags: str = "") -> None:
        self.said.append(str(message))


@contextlib.contextmanager
def _as_the_admin(request: HttpRequest) -> Iterator[_Said]:
    """One transaction, which gives up after a while, with the admin's
    messages caught. Whatever history a project writes is the person's:
    ``request.user`` is the token's (``views.mcp``)."""
    said = _Said()
    kept = getattr(request, "_messages", None)
    request._messages = said  # type: ignore[attr-defined]
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
            yield said
    finally:
        if kept is None:
            del request._messages  # type: ignore[attr-defined]
        else:
            request._messages = kept  # type: ignore[attr-defined]


def add(request: HttpRequest, table: Table, values: Mapping[str, Any]) -> Done:
    """A new row of [table], as its admin's page for adding one saves it; or,
    for a row edited on another's page, as saving that page with it added."""
    if table.parent is not None:
        on = page_of(request, table, values)
        if not table.may_add(request, on):
            raise Refused(f"You cannot add a {table.name} to {on}{rules.why_not()}")
        rest = {name: value for name, value in values.items() if name != table.parent.fk.name}
        return _save_on_page(request, table, on, None, rest)
    if not table.may_add(request):
        raise Refused(f"You cannot add a {table.name}{rules.why_not()}")
    return _save(request, table, None, values)


def change(
    request: HttpRequest, table: Table, obj: models.Model, values: Mapping[str, Any]
) -> Done:
    """[obj] with [values] changed, as its admin page saves it, or the page
    it is edited on."""
    if not table.may_change(request, obj):
        raise Refused(f"You can read {table.name} {obj.pk}, but not change it{rules.why_not()}")
    if table.parent is not None:
        on = table.parent.of(obj)
        fk = table.parent.fk.name
        if fk in values and forms.pk_of(values[fk]) not in (on.pk, str(on.pk)):
            raise Refused(
                f"{table.name} {obj.pk} is on {on}'s page, and cannot be moved to another: "
                "add a new one there, and delete this one."
            )
        rest = {name: value for name, value in values.items() if name != fk}
        return _save_on_page(request, table, on, obj, rest)
    return _save(request, table, obj, values)


def page_of(request: HttpRequest, table: Table, values: Mapping[str, Any]) -> models.Model:
    """The row whose page a new row of [table] goes on, as [values] names it."""
    parent = table.parent
    assert parent is not None
    name = parent.fk.name
    pk = forms.pk_of(values.get(name))
    if pk is None or isinstance(pk, bool) or not isinstance(pk, int | str):
        raise Refused(f"Say which {parent.model._meta.verbose_name} it goes on, as {name}: its pk.")
    on = parent.model_admin.get_queryset(request).filter(pk=pk).first()
    if on is None or not parent.model_admin.has_view_or_change_permission(request, on):
        raise Refused(f"There is no {parent.model._meta.label_lower} {pk} that you can read.")
    return on


def _save_on_page(
    request: HttpRequest,
    table: Table,
    on: models.Model,
    obj: models.Model | None,
    values: Mapping[str, Any],
    *,
    delete: bool = False,
) -> Done:
    """What [on]'s admin page does once posted unchanged but for one row of
    one inline -- [obj], or a new one -- so that what the page does after
    saving its rows is done too: whatever its save_related sends or works out, the
    history, the admin's log."""
    page = table.parent_table()
    model_admin = page.model_admin
    assert model_admin is not None
    with _as_the_admin(request) as said:
        form = forms.filled(request, page, on, {})
        formset = forms.filled_inline(request, table, on, obj, values, delete=delete)
        if not form.is_valid():
            raise Refused(f"{on}'s page cannot be saved as it is. {forms.problems(form)}")
        if not formset.is_valid():
            raise Refused(forms.inline_problems(formset))
        saved = model_admin.save_form(request, form, change=True)
        model_admin.save_model(request, saved, form, True)
        model_admin.save_related(request, form, [formset], True)
        message = model_admin.construct_change_message(request, form, [formset], False)  # type: ignore[arg-type]
        model_admin.log_change(request, saved, message)
    if delete:
        assert obj is not None
        return Done(obj, said.said)
    row = formset.forms[0].instance
    if row.pk is None:
        # Kept from the formset by the page's own saving (an answer is sent
        # through its service): the row it made instead.
        made = getattr(formset, "new_objects", None) or []
        row = made[0] if made else row
    return Done(row, said.said)


def _save(
    request: HttpRequest, table: Table, obj: models.Model | None, values: Mapping[str, Any]
) -> Done:
    """What the admin's change form does once posted (``_changeform_view``),
    without the rows edited inside it, which are changed on their own."""
    model_admin = table.model_admin
    assert model_admin is not None
    adding = obj is None
    with _as_the_admin(request) as said:
        form = forms.filled(request, table, obj, values)
        if not form.is_valid():
            raise Refused(forms.problems(form))
        saved = model_admin.save_form(request, form, change=not adding)
        model_admin.save_model(request, saved, form, not adding)
        model_admin.save_related(request, form, [], not adding)
        message = model_admin.construct_change_message(request, form, [], adding)  # type: ignore[arg-type]
        if adding:
            model_admin.log_addition(request, saved, message)
        else:
            model_admin.log_change(request, saved, message)
    return Done(saved, said.said)


#: The fields an action's own page posts that are not its questions.
_ACTION_PAGE_FIELDS = frozenset(
    {"csrfmiddlewaretoken", "action", "_selected_action", "index", "select_across", "post"}
)


def run_action(
    request: HttpRequest,
    table: Table,
    name: str,
    rows: models.QuerySet[Any],
    answers: Mapping[str, Any],
) -> Done:
    """[name], one of ``table.actions``, run on [rows] as the admin's list
    runs it once they are ticked; with [answers] posted, for an action whose
    own page asks something first (which to keep, when merging). An action
    that would show that page, or hand back a file, changes nothing."""
    actions = table.actions(request)
    if name not in actions:
        raise Refused(
            f"{table.name} has no action {name!r} that you can run{rules.why_not()} "
            "list_actions lists the ones there are."
        )
    func, description = actions[name]
    model_admin = table.model_admin
    assert model_admin is not None
    posted = QueryDict(mutable=True)
    for key, value in answers.items():
        for each in value if isinstance(value, list) else [value]:
            posted.appendlist(key, forms.text_of(each))
    kept_post = request.POST
    request.POST = posted  # type: ignore[assignment]
    stopped = None
    try:
        with _as_the_admin(request) as said:
            response = func(model_admin, request, rows)
            if response is not None and not 300 <= response.status_code < 400:
                stopped = response
                raise _Stopped  # Undoing anything it did before it asked.
    except _Stopped:
        pass
    finally:
        request.POST = kept_post
    if stopped is not None:
        # Drawn once the admin's messages are the request's own again.
        raise Refused(_asks(description, stopped))
    return Done(table.model(), said.said)


class _Stopped(Exception):
    """An action showed a page or a file instead of finishing."""


def _asks(description: str, response: Any) -> str:
    """Why [response] stopped an action: the page it shows asks something
    first, and what; or it is a file, which a connector does not hand back."""
    if not hasattr(response, "render"):
        return f"{description!r} answers with a file: run it in the admin. Nothing was changed."
    drawn = response.render().content.decode()
    # Only what its own form posts: not the admin's search box around it.
    page = " ".join(re.findall(r'<form\b[^>]*method="post"[^>]*>(.*?)</form>', drawn, re.S | re.I))
    asked: dict[str, list[str]] = {}
    for tag in re.findall(r"<(?:input|select|textarea)\b[^>]*>", page):
        named = re.search(r'name="([^"]+)"', tag)
        if named is None or named.group(1) in _ACTION_PAGE_FIELDS:
            continue
        value = re.search(r'value="([^"]*)"', tag)
        values = asked.setdefault(named.group(1), [])
        if value is not None and value.group(1) not in values:
            values.append(html.unescape(value.group(1)))
    for select in re.findall(r'<select\b[^>]*name="([^"]+)"[^>]*>(.*?)</select>', page, re.S):
        asked.setdefault(select[0], []).extend(
            html.unescape(each) for each in re.findall(r'<option[^>]*value="([^"]*)"', select[1])
        )
    if not asked:
        return f"{description!r} shows a page of its own: run it in the admin. Nothing was changed."
    return (
        f"{description!r} asks first, on a page of its own. Nothing was changed. Run it again "
        "with answers, the fields that page posts and the values it offers: "
        + json.dumps(asked, ensure_ascii=False)
    )


def deleting(request: HttpRequest, table: Table, obj: models.Model) -> dict[str, int]:
    """What deleting [obj] would delete with it, by model, as the admin's
    page asks before it does; refused where the admin would refuse."""
    if not table.may_delete(request, obj):
        raise Refused(f"You can read {table.name} {obj.pk}, but not delete it{rules.why_not()}")
    # A row edited on another's page is deleted from it, with what goes with
    # it as that page's admin asks.
    model_admin = table.parent.model_admin if table.parent else table.model_admin
    assert model_admin is not None
    _, counts, perms_needed, protected = model_admin.get_deleted_objects([obj], request)
    if protected:
        raise Refused(
            f"{obj} cannot be deleted while these need it: "
            + "; ".join(str(each) for each in protected)
        )
    if perms_needed:
        raise Refused(
            f"Deleting {obj} would delete {', '.join(sorted(map(str, perms_needed)))} too, "
            "which you cannot delete."
        )
    return {str(name): count for name, count in counts.items()}


def delete(request: HttpRequest, table: Table, obj: models.Model) -> Done:
    """[obj] gone, as the admin's page deletes it, once ``deleting`` allows it;
    or ticked to delete on the page it is edited on, and that page saved."""
    if table.parent is not None:
        deleting(request, table, obj)
        return _save_on_page(request, table, table.parent.of(obj), obj, {}, delete=True)
    model_admin = table.model_admin
    assert model_admin is not None
    with _as_the_admin(request) as said:
        deleting(request, table, obj)
        model_admin.log_deletions(request, table.model._default_manager.filter(pk=obj.pk))
        model_admin.delete_model(request, obj)
    return Done(obj, said.said)


# -- Who may do what with one row ---------------------------------------------


def give_permissions(
    request: HttpRequest, table: Table, obj: models.Model, who: models.Model, codenames: list[str]
) -> None:
    """Gives [who] -- a person or a group -- exactly [codenames] on [obj],
    and takes away any other it had there, as the admin's Object permissions
    page for that person or group saves it (django-guardian's own form)."""
    if not table.may_give_permissions(request):
        raise Refused(f"You cannot say who may do what with {table.name} records{rules.why_not()}")
    admin = table.model_admin
    assert admin is not None
    if isinstance(who, Group):
        form_class = admin.get_obj_perms_manage_group_form(request)  # type: ignore[attr-defined]
    else:
        form_class = admin.get_obj_perms_manage_user_form(request)  # type: ignore[attr-defined]
    data = QueryDict(mutable=True)
    data.setlist("permissions", codenames)
    form = form_class(who, obj, data)
    if not form.is_valid():
        raise Refused(
            "Those are not permissions of this model: "
            f"{'; '.join(str(e) for errors in form.errors.values() for e in errors)}"
        )
    with transaction.atomic():
        form.save_obj_perms()

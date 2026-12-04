"""Filling a model's own admin form with what a client sent.

A connector changes a row only through the form its admin page has for that
person and that row: the same fields (the read-only ones are not in it), the
same choices, the same validation and the same ``clean``. So nothing here
says what may be written, or how: a client's values are put into the form
the way the page's widgets would have posted them, and the form decides.

Values are JSON: a related row by its pk (or as a record gives it, a pk and
a display), many of them as a list, a date, time or date and time in ISO
8601, a JSON field as JSON, and a picture or a file as ``uploads`` takes it
-- as if uploaded on the page.

A row the admin edits only inside another row's page (``rules.Parent``) is
filled into the inline's formset as that page posts it, one row of it: the
row's own form, with which row's page it is on as the inline's foreign key.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from typing import Any

from django import forms
from django.contrib.admin.utils import flatten_fieldsets
from django.db import models
from django.forms.formsets import DELETION_FIELD_NAME, ORDERING_FIELD_NAME
from django.http import HttpRequest
from django.utils.datastructures import MultiValueDict
from django.utils.dateparse import parse_datetime

from django_admin_oauth_mcp import uploads
from django_admin_oauth_mcp.queries import Refused, jsonable
from django_admin_oauth_mcp.rules import Parent, Table


def form_class(request: HttpRequest, table: Table, obj: models.Model | None) -> Any:
    """The form [table]'s admin has for adding a row (None) or changing [obj],
    as its page builds it."""
    model_admin = table.model_admin
    assert model_admin is not None  # Table.may_add and may_change have seen to it
    fieldsets = model_admin.get_fieldsets(request, obj)
    return model_admin.get_form(
        request, obj, change=obj is not None, fields=flatten_fieldsets(fieldsets)
    )


def writable(table: Table, form: forms.BaseForm) -> dict[str, forms.Field]:
    """[form]'s fields a client may send: not a credential, and not one the
    admin shows but will not take."""
    secret = table.secret_fields()
    return {
        name: field
        for name, field in form.fields.items()
        if name not in secret and not field.disabled
    }


def describe(table: Table, form: forms.BaseForm) -> list[dict[str, Any]]:
    """What each field [form] takes is, and what it holds now."""
    described = []
    for name, field in writable(table, form).items():
        about: dict[str, Any] = {
            "name": name,
            "type": type(field).__name__.removesuffix("Field") or "Text",
            "label": str(field.label or name),
            "required": field.required,
            "now": _now(form, name, field),
        }
        if field.help_text:
            about["help"] = str(field.help_text)
        if isinstance(field, forms.FileField):
            about["send"] = uploads.HOW
        elif isinstance(field, forms.ModelChoiceField) and field.queryset is not None:
            about["related_model"] = field.queryset.model._meta.label_lower
            about["many"] = isinstance(field, forms.ModelMultipleChoiceField)
        elif isinstance(field, forms.ChoiceField):
            about["choices"] = [
                {"value": jsonable(value), "label": str(label)}
                for value, label in _flat(field.choices)
                if value not in ("", None)
            ]
            about["many"] = isinstance(field, forms.MultipleChoiceField)
        described.append(about)
    return described


def filled(
    request: HttpRequest, table: Table, obj: models.Model | None, values: Mapping[str, Any]
) -> forms.ModelForm:
    """[table]'s admin form for [obj] (None, a new row), with what it holds
    now -- or starts from, for a new row -- and [values] over it."""
    FormClass = form_class(request, table, obj)
    unbound = FormClass(instance=obj)
    fields = writable(table, unbound)
    unknown = sorted(set(values) - set(fields))
    if unknown:
        raise Refused(
            f"{table.name} has no field {', '.join(map(repr, unknown))} that you can change "
            "here. describe_form lists the ones there are."
        )
    data: MultiValueDict[str, Any] = MultiValueDict()
    files: MultiValueDict[str, Any] = MultiValueDict()
    _fill(data, files, unbound, unbound.fields, values)
    return FormClass(data, files, instance=obj)


def _fill(
    data: MultiValueDict[str, Any],
    files: MultiValueDict[str, Any],
    unbound: forms.BaseForm,
    fields: Mapping[str, forms.Field],
    values: Mapping[str, Any],
) -> None:
    """[unbound]'s [fields] posted into [data] and [files]: [values] where
    sent, and what the form holds now where not."""
    for name, field in fields.items():
        if isinstance(field, forms.FileField):
            _attach(data, files, unbound.add_prefix(name), field, values, name)
            continue
        if name in values:
            value = _sent(field, values[name])
        else:
            value = field.prepare_value(unbound.get_initial_for_field(field, name))
        _post(data, unbound.add_prefix(name), field, field.widget, value)


# -- A row edited inside another row's page ------------------------------------


def _formset(
    request: HttpRequest,
    parent: Parent,
    on: models.Model,
    obj: models.Model | None,
    data: MultiValueDict[str, Any] | None = None,
    files: MultiValueDict[str, Any] | None = None,
) -> Any:
    """The inline's formset on [on]'s page, as the page makes it (with what
    the page adds, such as Unfold's paging), holding [obj] alone, or one new
    row."""
    inline = parent.inline_on(request, on)
    assert inline is not None  # Table.may_add and may_change have seen to it
    FormSet = inline.get_formset(
        request, on, fields=flatten_fieldsets(inline.get_fieldsets(request, on))
    )
    kwargs = parent.model_admin.get_formset_kwargs(
        request, on, inline, FormSet.get_default_prefix()
    )
    rows = inline.get_queryset(request)
    rows = rows.filter(pk=obj.pk) if obj is not None else rows.none()
    kwargs.update(data=data, files=files, queryset=rows)
    return FormSet(**kwargs)


def _row_form(formset: Any, obj: models.Model | None) -> forms.BaseForm:
    """The one row of [formset]: [obj]'s, or a new one."""
    if obj is not None:
        return formset.forms[0]
    form = formset.empty_form
    form.prefix = formset.add_prefix(0)
    return form


def _inline_writable(table: Table, form: forms.BaseForm) -> dict[str, forms.Field]:
    """What a client may send of an inline row's form: not which row it is,
    which page it is on, nor the formset's own ticks."""
    parent = table.parent
    assert parent is not None
    own = {table.model._meta.pk.name, parent.fk.name, DELETION_FIELD_NAME, ORDERING_FIELD_NAME}
    return {name: field for name, field in writable(table, form).items() if name not in own}


def describe_inline(
    request: HttpRequest, table: Table, on: models.Model | None, obj: models.Model | None
) -> list[dict[str, Any]]:
    """What an inline row's form takes, led by which row's page it is on."""
    parent = table.parent
    assert parent is not None
    page = {
        "name": parent.fk.name,
        "type": "ModelChoice",
        "label": str(parent.fk.verbose_name),
        "required": True,
        "now": None if on is None else jsonable(on.pk),
        "related_model": parent.model._meta.label_lower,
        "many": False,
        "help": (
            f"The {parent.model._meta.verbose_name} it is on: the admin edits these on its page."
            + (" It cannot be moved to another." if obj is not None else "")
        ),
    }
    if on is None:
        # No page yet: the inline's form as any page has it.
        inline = parent.inline(parent.model, parent.model_admin.admin_site)
        FormSet = inline.get_formset(
            request, None, fields=flatten_fieldsets(inline.get_fieldsets(request))
        )
        form: forms.BaseForm = FormSet(
            instance=parent.model(), queryset=table.model._default_manager.none()
        ).empty_form
    else:
        form = _row_form(_formset(request, parent, on, obj), obj)
    fields = _inline_writable(table, form)
    return [page, *(about for about in describe(table, form) if about["name"] in fields)]


def filled_inline(
    request: HttpRequest,
    table: Table,
    on: models.Model,
    obj: models.Model | None,
    values: Mapping[str, Any],
    *,
    delete: bool = False,
) -> Any:
    """The inline's formset on [on]'s page, posted as the page posts it with
    [obj] (None, a new row) changed by [values], or ticked to delete."""
    parent = table.parent
    assert parent is not None
    unbound = _formset(request, parent, on, obj)
    form = _row_form(unbound, obj)
    fields = _inline_writable(table, form)
    unknown = sorted(set(values) - set(fields))
    if unknown:
        raise Refused(
            f"{table.name} has no field {', '.join(map(repr, unknown))} that you can change "
            "here. describe_form lists the ones there are."
        )
    data: MultiValueDict[str, Any] = MultiValueDict()
    files: MultiValueDict[str, Any] = MultiValueDict()
    management = unbound.management_form
    data[management.add_prefix("TOTAL_FORMS")] = "1"
    data[management.add_prefix("INITIAL_FORMS")] = "0" if obj is None else "1"
    data[management.add_prefix("MIN_NUM_FORMS")] = "0"
    data[management.add_prefix("MAX_NUM_FORMS")] = "1000"
    if obj is not None:
        data[form.add_prefix(table.model._meta.pk.name)] = str(obj.pk)
    if delete:
        data[form.add_prefix(DELETION_FIELD_NAME)] = "on"
    _fill(data, files, form, fields, values)
    return _formset(request, parent, on, obj, data, files)


def inline_problems(formset: Any) -> str:
    """Why [formset]'s one row was not saved."""
    errors: dict[str, list[str]] = {}
    for form in formset.forms:
        for field, messages in form.errors.items():
            errors.setdefault(field or "the record", []).extend(str(m) for m in messages)
    if formset.non_form_errors():
        errors.setdefault("the record", []).extend(str(m) for m in formset.non_form_errors())
    return "That was not saved: " + json.dumps(errors, ensure_ascii=False)


def problems(form: forms.BaseForm) -> str:
    """Why [form] was not saved, field by field, for whoever sent it."""
    errors = {
        field or "the record": [str(message) for message in messages]
        for field, messages in form.errors.items()
    }
    return "That was not saved: " + json.dumps(errors, ensure_ascii=False)


def _now(form: forms.BaseForm, name: str, field: forms.Field) -> Any:
    value = form.get_initial_for_field(field, name)
    if isinstance(value, models.Model):
        return jsonable(value.pk)
    if isinstance(value, models.QuerySet | list | tuple):
        return [jsonable(item.pk if isinstance(item, models.Model) else item) for item in value]
    return jsonable(value)


def _flat(choices: Any) -> list[tuple[Any, Any]]:
    flat: list[tuple[Any, Any]] = []
    for value, label in choices:
        if isinstance(label, list | tuple):
            flat.extend(label)  # A group of choices under a heading.
        else:
            flat.append((value, label))
    return flat


def _sent(field: forms.Field, value: Any) -> Any:
    """A client's [value] for [field], as its page would have it: a related
    row as a record gives it is its pk."""
    if isinstance(field, forms.ModelChoiceField):
        if isinstance(value, list):
            return [pk_of(item) for item in value]
        return pk_of(value)
    if isinstance(field, forms.SplitDateTimeField) and isinstance(value, str):
        parsed = parse_datetime(value)
        if parsed is None:
            raise Refused(f"{value!r} is not a date and time: write it as 2026-10-03T14:30.")
        return parsed
    return value


def _attach(
    data: MultiValueDict[str, Any],
    files: MultiValueDict[str, Any],
    html_name: str,
    field: forms.FileField,
    values: Mapping[str, Any],
    name: str,
) -> None:
    """A file sent for [field] as if uploaded on the page; None clears one
    the row has, where the page has a box to tick for that; left out, the
    field keeps what it has."""
    if name not in values:
        return
    value = values[name]
    if value is None:
        widget = field.widget
        if not isinstance(widget, forms.ClearableFileInput):
            raise Refused(f"{name} cannot be cleared: send a file, or leave it out.")
        data.setlist(widget.clear_checkbox_name(html_name), ["on"])
        return
    files.setlist(html_name, [uploads.upload(value)])


def pk_of(value: Any) -> Any:
    return value.get("pk") if isinstance(value, dict) else value


def _post(
    data: MultiValueDict[str, Any],
    name: str,
    field: forms.Field | None,
    widget: forms.Widget,
    value: Any,
) -> None:
    """Puts [value] into [data] under [name] as [widget] reads it back."""
    if isinstance(widget, forms.MultiWidget):
        parts = value if isinstance(value, list | tuple) else widget.decompress(value) or []
        names = widget.widgets_names  # type: ignore[attr-defined]
        for suffix, part_widget, part in zip(names, widget.widgets, parts, strict=False):
            _post(data, name + suffix, None, part_widget, part)
        return
    if value is None:
        return  # As a page posts an empty box: nothing.
    if isinstance(field, forms.JSONField):
        data.setlist(name, [value if isinstance(value, str) else json.dumps(value)])
    elif isinstance(value, list | tuple | set | frozenset | models.QuerySet):
        data.setlist(name, [text_of(item) for item in value])
    else:
        data.setlist(name, [text_of(value)])


def text_of(value: Any) -> str:
    """[value] as a page posts it."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, models.Model):
        return str(value.pk)
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    return str(value)

"""The tools a connector offers: finding out what there is, reading it, and
-- for somebody who said so when they connected -- changing it.

Thin, like views: each takes the arguments a client sent, checks their shape,
and answers with ``rules`` and ``queries``, or changes rows with
``services``. Each needs one kind of scope (``rules.SCOPES``) in at least
one section, and a client is only told of the tools its token can use.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.http import HttpRequest

from django_admin_oauth_mcp import conf, forms, queries, rules, services
from django_admin_oauth_mcp.queries import Refused

DEFAULT_ROWS = 25


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    run: Callable[[HttpRequest, Mapping[str, Any]], dict[str, Any]]
    #: What the token needs to be given it.
    scope: str = rules.READ
    #: Whether it changes anything; one that does not runs read-only.
    writes: bool = False
    #: Whether what it changes is lost: a row overwritten, or deleted.
    destructive: bool = False
    idempotent: bool = True

    def listing(self) -> dict[str, Any]:
        """As tools/list gives it, naming the site as the project calls it."""
        return {
            "name": self.name,
            "title": self.title,
            "description": _filled(self.description),
            "inputSchema": _filled(self.input_schema),
            "annotations": {
                "title": self.title,
                "readOnlyHint": not self.writes,
                "destructiveHint": self.destructive,
                "idempotentHint": self.idempotent,
                "openWorldHint": False,
            },
        }


def _filled(value: Any) -> Any:
    """[value] with ``{title}`` and ``{time_zone}`` in its text filled in.
    Not str.format, since a description's examples hold JSON's braces."""
    if isinstance(value, str):
        return value.replace("{title}", conf.title()).replace(
            "{time_zone}", str(settings.TIME_ZONE or "UTC")
        )
    if isinstance(value, dict):
        return {key: _filled(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_filled(item) for item in value]
    return value


# -- Arguments ----------------------------------------------------------------


def _text(arguments: Mapping[str, Any], name: str, *, required: bool = False) -> str:
    value = arguments.get(name, "")
    if not isinstance(value, str) or (required and not value):
        raise Refused(f"{name} is {'required, and ' if required else ''}a string.")
    return value


def _texts(arguments: Mapping[str, Any], name: str) -> list[str]:
    value = arguments.get(name) or []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise Refused(f"{name} is a list of strings.")
    return value


def _mapping(arguments: Mapping[str, Any], name: str) -> dict[str, Any]:
    value = arguments.get(name) or {}
    if not isinstance(value, dict):
        raise Refused(f"{name} is an object of field lookups and values.")
    return value


def _number(arguments: Mapping[str, Any], name: str, default: int, most: int) -> int:
    value = arguments.get(name, default)
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= most:
        raise Refused(f"{name} is a whole number from 0 to {most}.")
    return value


def _record(request: HttpRequest, table: rules.Table, arguments: Mapping[str, Any]) -> Any:
    """The row [arguments] names by its pk, if the person may read it."""
    pk = arguments.get("pk")
    if not isinstance(pk, int | str) or isinstance(pk, bool):
        raise Refused("pk is the record's id.")
    obj = table.rows(request).filter(pk=pk).first()
    if obj is None or not table.may_read_row(request, obj):
        raise Refused(f"There is no {table.name} {pk} that you can read.")
    return obj


def _table(request: HttpRequest, arguments: Mapping[str, Any]) -> rules.Table:
    name = _text(arguments, "model", required=True)
    table = rules.table(request, name)
    if table is None:
        raise Refused(
            f"There is no model {name!r} that you can read. list_models lists the ones there are."
        )
    return table


# -- The tools ----------------------------------------------------------------


def list_models(request: HttpRequest, arguments: Mapping[str, Any]) -> dict[str, Any]:
    user = request.user
    return {
        "signed_in_as": user.get_username(),
        "superuser": bool(getattr(user, "is_superuser", False)),
        "models": [
            {
                "model": model._meta.label_lower,
                "name": str(model._meta.verbose_name),
                "plural": str(model._meta.verbose_name_plural),
                "app": str(model._meta.app_config.verbose_name),
                "in_admin": rules.in_admin(model),
            }
            for model in rules.readable_models(request)
        ],
    }


def describe_model(request: HttpRequest, arguments: Mapping[str, Any]) -> dict[str, Any]:
    table = _table(request, arguments)
    model_admin = table.model_admin
    fields = []
    for field in table.fields.values():
        about: dict[str, Any] = {
            "name": field.name,
            "type": field.get_internal_type(),
            "label": str(field.verbose_name),
            "null": field.null,
        }
        if field.help_text:
            about["help"] = str(field.help_text)
        if field.choices:
            about["choices"] = [
                {"value": queries.jsonable(value), "label": str(label)}
                for value, label in field.flatchoices
            ]
        if field.is_relation and field.related_model is not None:
            about["related_model"] = field.related_model._meta.label_lower
        fields.append(about)
    return {
        "model": table.name,
        "name": str(table.model._meta.verbose_name),
        "description": (table.model.__doc__ or "").strip(),
        "rows": table.rows(request).count(),
        "fields": fields,
        "search_fields": list(model_admin.get_search_fields(request)) if model_admin else [],
        # By name only: an ordering can be an expression too (by a name as
        # people read it, say), which says nothing a reader could use.
        "ordering": [
            each
            for each in (
                (model_admin.get_ordering(request) if model_admin else None)
                or table.model._meta.ordering
                or []
            )
            if isinstance(each, str)
        ],
    }


def query_records(request: HttpRequest, arguments: Mapping[str, Any]) -> dict[str, Any]:
    table = _table(request, arguments)
    queryset = queries.rows(
        request,
        table,
        filters=_mapping(arguments, "filters"),
        exclude=_mapping(arguments, "exclude"),
        search=_text(arguments, "search"),
    )
    queryset = queries.ordered(table, queryset, _texts(arguments, "order_by"))
    fields = queries.chosen_fields(table, _texts(arguments, "fields"))
    limit = _number(arguments, "limit", DEFAULT_ROWS, queries.MAX_ROWS)
    offset = _number(arguments, "offset", 0, 10**9)
    records = queries.page(queryset, fields, limit=limit, offset=offset)
    total = queryset.count()
    return {
        "model": table.name,
        "total": total,
        "offset": offset,
        "records": records,
        "more": offset + len(records) < total,
    }


def get_record(request: HttpRequest, arguments: Mapping[str, Any]) -> dict[str, Any]:
    table = _table(request, arguments)
    obj = _record(request, table, arguments)
    return {"model": table.name, "record": queries.record(obj, list(table.fields.values()))}


def count_records(request: HttpRequest, arguments: Mapping[str, Any]) -> dict[str, Any]:
    table = _table(request, arguments)
    queryset = queries.rows(
        request,
        table,
        filters=_mapping(arguments, "filters"),
        exclude=_mapping(arguments, "exclude"),
        search=_text(arguments, "search"),
    )
    return {
        "model": table.name,
        **queries.counts(
            table,
            queryset,
            group_by=_texts(arguments, "group_by"),
            metrics=_texts(arguments, "metrics"),
            limit=_number(arguments, "limit", 50, queries.MAX_ROWS),
        ),
    }


# -- Changing ------------------------------------------------------------------


def describe_form(request: HttpRequest, arguments: Mapping[str, Any]) -> dict[str, Any]:
    table = _table(request, arguments)
    if arguments.get("pk") is None:
        if not table.may_add(request):
            raise Refused(f"You cannot add a {table.name}{rules.why_not()}")
        obj = None
    else:
        obj = _record(request, table, arguments)
        if not table.may_change(request, obj):
            raise Refused(f"You can read {table.name} {obj.pk}, but not change it{rules.why_not()}")
    if table.parent is not None:
        on = None if obj is None else table.parent.of(obj)
        fields = forms.describe_inline(request, table, on, obj)
    else:
        fields = forms.describe(table, forms.form_class(request, table, obj)(instance=obj))
    return {
        "model": table.name,
        "pk": None if obj is None else queries.jsonable(obj.pk),
        "fields": fields,
    }


def _values(arguments: Mapping[str, Any]) -> dict[str, Any]:
    values = arguments.get("values")
    if not isinstance(values, dict) or not values:
        raise Refused("values is an object of the fields to set and what to set them to.")
    return values


def _done(table: rules.Table, done: services.Done) -> dict[str, Any]:
    obj = done.obj
    answer: dict[str, Any] = {
        "model": table.name,
        "record": queries.record(obj, list(table.fields.values())),
    }
    if done.said:
        answer["admin_said"] = done.said
    return answer


def create_record(request: HttpRequest, arguments: Mapping[str, Any]) -> dict[str, Any]:
    table = _table(request, arguments)
    return _done(table, services.add(request, table, _values(arguments)))


def update_record(request: HttpRequest, arguments: Mapping[str, Any]) -> dict[str, Any]:
    table = _table(request, arguments)
    obj = _record(request, table, arguments)
    return _done(table, services.change(request, table, obj, _values(arguments)))


def delete_record(request: HttpRequest, arguments: Mapping[str, Any]) -> dict[str, Any]:
    table = _table(request, arguments)
    obj = _record(request, table, arguments)
    confirm = arguments.get("confirm", False)
    if not isinstance(confirm, bool):
        raise Refused("confirm is true or false.")
    if not confirm:
        return {
            "model": table.name,
            "pk": queries.jsonable(obj.pk),
            "display": str(obj),
            "deleted": False,
            "would_delete": services.deleting(request, table, obj),
        }
    pk, display = queries.jsonable(obj.pk), str(obj)
    done = services.delete(request, table, obj)
    answer: dict[str, Any] = {"model": table.name, "pk": pk, "display": display, "deleted": True}
    if done.said:
        answer["admin_said"] = done.said
    return answer


def _permissions_table(request: HttpRequest, arguments: Mapping[str, Any]) -> rules.Table:
    table = _table(request, arguments)
    if not table.may_give_permissions(request):
        raise Refused(
            f"You cannot say who may do what with {table.name} records: it has no Object "
            f"permissions page in the admin, the admin does not let you, or it was not ticked "
            f"when {conf.title()} was connected."
        )
    return table


def _permissions(table: rules.Table, obj: Any) -> dict[str, Any]:
    return {
        "model": table.name,
        "pk": queries.jsonable(obj.pk),
        "display": str(obj),
        **queries.permissions_on(obj),
    }


def list_object_permissions(request: HttpRequest, arguments: Mapping[str, Any]) -> dict[str, Any]:
    table = _permissions_table(request, arguments)
    return _permissions(table, _record(request, table, arguments))


def set_object_permissions(request: HttpRequest, arguments: Mapping[str, Any]) -> dict[str, Any]:
    table = _permissions_table(request, arguments)
    obj = _record(request, table, arguments)
    person, group = arguments.get("person"), arguments.get("group")
    if (person is None) == (group is None):
        raise Refused("Name one person (person, their pk) or one group (group, its pk).")
    pk = person if person is not None else group
    if not isinstance(pk, int) or isinstance(pk, bool):
        raise Refused("person or group is a pk, a whole number.")
    model = get_user_model() if person is not None else Group
    who = model._default_manager.filter(pk=pk).first()
    if who is None:
        raise Refused(f"There is no {'person' if person is not None else 'group'} {pk}.")
    if "permissions" not in arguments:
        raise Refused("permissions is the list of codenames they are to have; [] for none.")
    services.give_permissions(request, table, obj, who, _texts(arguments, "permissions"))
    return _permissions(table, obj)


def _rows_named(request: HttpRequest, table: rules.Table, arguments: Mapping[str, Any]) -> Any:
    """The rows [arguments] names by their pks, every one readable."""
    pks = arguments.get("pks")
    if (
        not isinstance(pks, list)
        or not pks
        or not all(isinstance(pk, int | str) and not isinstance(pk, bool) for pk in pks)
    ):
        raise Refused("pks is a list of the records' ids.")
    if len(pks) > queries.MAX_ROWS:
        raise Refused(f"At most {queries.MAX_ROWS} records at a time.")
    rows = table.rows(request).filter(pk__in=pks)
    found = {str(pk) for pk in rows.values_list("pk", flat=True)}
    missing = [pk for pk in pks if str(pk) not in found]
    if missing:
        raise Refused(f"There is no {table.name} {', '.join(map(str, missing))} that you can read.")
    return rows


def list_actions(request: HttpRequest, arguments: Mapping[str, Any]) -> dict[str, Any]:
    table = _table(request, arguments)
    return {
        "model": table.name,
        "actions": [
            {
                "name": name,
                "description": description,
                **({"about": func.__doc__.strip()} if func.__doc__ else {}),
            }
            for name, (func, description) in table.actions(request).items()
        ],
    }


def run_action(request: HttpRequest, arguments: Mapping[str, Any]) -> dict[str, Any]:
    table = _table(request, arguments)
    name = _text(arguments, "action", required=True)
    rows = _rows_named(request, table, arguments)
    answers = _mapping(arguments, "answers")
    confirm = arguments.get("confirm", False)
    if not isinstance(confirm, bool):
        raise Refused("confirm is true or false.")
    actions = table.actions(request)
    if name not in actions:
        raise Refused(
            f"{table.name} has no action {name!r} that you can run{rules.why_not()} "
            "list_actions lists the ones there are."
        )
    named = [{"pk": queries.jsonable(obj.pk), "display": str(obj)} for obj in rows.order_by("pk")]
    answer: dict[str, Any] = {
        "model": table.name,
        "action": name,
        "description": actions[name][1],
        "records": named,
        "ran": False,
    }
    if not confirm:
        return answer
    done = services.run_action(request, table, name, rows, answers)
    answer["ran"] = True
    if done.said:
        answer["admin_said"] = done.said
    return answer


_MODEL = {
    "type": "string",
    "description": "A model's name as list_models gives it, e.g. auth.group.",
}
_FILTERS = {
    "type": "object",
    "description": (
        "Field lookups and their values, all of which must match, e.g. "
        '{"status": "shipped", "placed_on__gte": "2026-10-01", "reference__icontains": "ab", '
        '"customer": 12, "placed_on__year": 2026}. After a field comes exact (the default), '
        "iexact, contains, icontains, startswith, istartswith, endswith, iendswith, in (a "
        "list), gt, gte, lt, lte, range (a list of two) or isnull; a date or time may first "
        "take date, year, quarter, month, week, day, week_day or hour. A related row is "
        "matched by its id, with exact, in, isnull or a comparison: relations cannot be "
        "followed into other models."
    ),
}
_PK = {"type": ["integer", "string"], "description": "The record's pk."}
_VALUES = {
    "type": "object",
    "description": (
        "The fields to set, by name, as describe_form lists them, and their values: text, "
        "numbers, true or false, a choice's value, a related record's pk (a list of pks "
        "where there are many), a date, time or date and time in ISO 8601 "
        "(2026-10-03T14:30, in {time_zone} time unless it says otherwise). Fields left out "
        "keep what they hold, or start as the admin starts them. A picture or file is the file "
        'itself, {"base64": "...", "filename": "poster.png"}, never a link; null clears '
        "one the record keeps, where the admin lets it be cleared."
    ),
}
_EXCLUDE = {**_FILTERS, "description": "As filters, for the rows to leave out."}
_SEARCH = {
    "type": "string",
    "description": "Words to find, as the admin's search box does, across the model's "
    "search_fields (see describe_model).",
}

TOOLS = {
    tool.name: tool
    for tool in [
        Tool(
            name="list_models",
            title="List what you can read",
            description=(
                "Lists the models (tables) in the {title} database that you can read: exactly "
                "what the {title} admin shows you. Start here."
            ),
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            run=list_models,
        ),
        Tool(
            name="describe_model",
            title="Describe a model",
            description=(
                "Describes one model: what each readable field means, its type and its "
                "choices, what a relation points at, which fields search covers, and how many "
                "rows you can read."
            ),
            input_schema={
                "type": "object",
                "properties": {"model": _MODEL},
                "required": ["model"],
                "additionalProperties": False,
            },
            run=describe_model,
        ),
        Tool(
            name="query_records",
            title="Find records",
            description=(
                "Lists a model's records, filtered, searched and ordered, a page at a time. "
                "Each record is its pk, how the admin names it (display) and its fields; a "
                "related record is its pk and display."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "model": _MODEL,
                    "filters": _FILTERS,
                    "exclude": _EXCLUDE,
                    "search": _SEARCH,
                    "order_by": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": 'Fields to order by, "-" first for descending.',
                    },
                    "fields": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Only these fields of each record. Every one, if left out.",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": queries.MAX_ROWS,
                        "default": DEFAULT_ROWS,
                    },
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                },
                "required": ["model"],
                "additionalProperties": False,
            },
            run=query_records,
        ),
        Tool(
            name="get_record",
            title="Read one record",
            description="Reads one record of a model, by its pk, with every field you can read.",
            input_schema={
                "type": "object",
                "properties": {"model": _MODEL, "pk": _PK},
                "required": ["model", "pk"],
                "additionalProperties": False,
            },
            run=get_record,
        ),
        Tool(
            name="count_records",
            title="Count records",
            description=(
                "Counts a model's records, filtered as query_records does: overall, or in "
                "groups by fields (or a part of a date, e.g. created_at__month), largest "
                "first, with sums, averages, minimums or maximums of other fields."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "model": _MODEL,
                    "filters": _FILTERS,
                    "exclude": _EXCLUDE,
                    "search": _SEARCH,
                    "group_by": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            'Fields to count by, e.g. ["status"] or '
                            '["created_at__year", "created_at__month"]. A relation groups '
                            "by the related record's pk."
                        ),
                    },
                    "metrics": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Of each group, besides how many: sum, avg, min or max of a "
                            'field, written "function:field", e.g. ["max:placed_on"].'
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": queries.MAX_ROWS,
                        "default": 50,
                        "description": "The most groups to give.",
                    },
                },
                "required": ["model"],
                "additionalProperties": False,
            },
            run=count_records,
        ),
        Tool(
            name="describe_form",
            title="What you can change",
            description=(
                "Lists the fields you can set on a model's records, as its page in the {title} "
                "admin offers them to you: for adding one (no pk), or for changing the record "
                "with that pk, with what each holds now. Ask before create_record or "
                "update_record: the fields can differ from what describe_model reads."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "model": _MODEL,
                    "pk": {**_PK, "description": "The record to change; left out, to add one."},
                },
                "required": ["model"],
                "additionalProperties": False,
            },
            run=describe_form,
            scope=rules.WRITE,
        ),
        Tool(
            name="create_record",
            title="Add a record",
            description=(
                "Adds a record, exactly as saving the {title} admin's page for adding one would: "
                "the same checks, and the same things done after. Only the record itself: "
                "rows the admin edits inside its page are added on their own, naming it. "
                "Answers with the record as get_record reads it, and anything the admin said."
            ),
            input_schema={
                "type": "object",
                "properties": {"model": _MODEL, "values": _VALUES},
                "required": ["model", "values"],
                "additionalProperties": False,
            },
            run=create_record,
            scope=rules.WRITE,
            writes=True,
            idempotent=False,
        ),
        Tool(
            name="update_record",
            title="Change a record",
            description=(
                "Changes some fields of one record, exactly as saving its page in the {title} "
                "admin would; the rest keep what they hold. Answers with the record as "
                "get_record reads it, and anything the admin said."
            ),
            input_schema={
                "type": "object",
                "properties": {"model": _MODEL, "pk": _PK, "values": _VALUES},
                "required": ["model", "pk", "values"],
                "additionalProperties": False,
            },
            run=update_record,
            scope=rules.WRITE,
            writes=True,
            destructive=True,
        ),
        Tool(
            name="delete_record",
            title="Delete a record",
            description=(
                "Deletes one record, as its page in the {title} admin would, with whatever "
                "the admin deletes along with it. Without confirm, deletes nothing and says "
                "what would go: ask the person before calling it again with confirm true."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "model": _MODEL,
                    "pk": _PK,
                    "confirm": {
                        "type": "boolean",
                        "default": False,
                        "description": "True to delete; left out, to see what would go.",
                    },
                },
                "required": ["model", "pk"],
                "additionalProperties": False,
            },
            run=delete_record,
            scope=rules.DELETE,
            writes=True,
            destructive=True,
        ),
        Tool(
            name="list_actions",
            title="What you can do to records",
            description=(
                "Lists the actions the {title} admin's list of a model offers you on ticked "
                "records -- publish, merge -- by name, "
                "with what each says it does. Run one with run_action."
            ),
            input_schema={
                "type": "object",
                "properties": {"model": _MODEL},
                "required": ["model"],
                "additionalProperties": False,
            },
            run=list_actions,
            scope=rules.WRITE,
        ),
        Tool(
            name="run_action",
            title="Do something to records",
            description=(
                "Runs one of list_actions' actions on records, exactly as ticking them in the "
                "{title} admin's list and choosing it would. Without confirm, runs nothing and "
                "says which records it would run on: say what it will do before calling it "
                "again with confirm true. An action that asks something on a page of its own "
                "first (which one to keep, when merging) changes nothing and says what it "
                "asks; run it again with answers."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "model": _MODEL,
                    "action": {
                        "type": "string",
                        "description": "Its name, as list_actions gives it.",
                    },
                    "pks": {
                        "type": "array",
                        "items": {"type": ["integer", "string"]},
                        "minItems": 1,
                        "description": "The records to run it on, by pk.",
                    },
                    "answers": {
                        "type": "object",
                        "description": (
                            "For an action that asks first: what its page posts, by field, "
                            'as the refusal lists them, e.g. {"keep": 12}.'
                        ),
                    },
                    "confirm": {
                        "type": "boolean",
                        "default": False,
                        "description": "True to run it; left out, to see what it would run on.",
                    },
                },
                "required": ["model", "action", "pks"],
                "additionalProperties": False,
            },
            run=run_action,
            scope=rules.WRITE,
            writes=True,
            destructive=True,
            idempotent=False,
        ),
        Tool(
            name="list_object_permissions",
            title="Who may do what with a record",
            description=(
                "For a record whose page in the {title} admin has Object permissions "
                "(django-guardian's): who has been given what on it alone, "
                "people and groups, and the permissions there are to give. Change them with "
                "set_object_permissions."
            ),
            input_schema={
                "type": "object",
                "properties": {"model": _MODEL, "pk": _PK},
                "required": ["model", "pk"],
                "additionalProperties": False,
            },
            run=list_object_permissions,
            scope=rules.WRITE,
        ),
        Tool(
            name="set_object_permissions",
            title="Say who may do what with a record",
            description=(
                "Gives one person or one group exactly these permissions on one record, and "
                "takes away any other they had on it, as saving the admin's Object permissions "
                "page for them would; an empty list takes them all away. Permissions by "
                "codename, as list_object_permissions lists them, e.g. change_article. Say who "
                "gets what before calling it: it is seen by them at once."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "model": _MODEL,
                    "pk": _PK,
                    "person": {"type": "integer", "description": "A person's pk (the user model)."},
                    "group": {"type": "integer", "description": "A group's pk (auth.group)."},
                    "permissions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "The codenames they are to have on it; [] for none.",
                    },
                },
                "required": ["model", "pk", "permissions"],
                "additionalProperties": False,
            },
            run=set_object_permissions,
            scope=rules.WRITE,
            writes=True,
            destructive=True,
        ),
    ]
}


def offered(given: rules.Leave) -> list[Tool]:
    """The tools a token is given: those it may use in at least one section."""
    return [tool for tool in TOOLS.values() if given.allows_any(tool.scope)]

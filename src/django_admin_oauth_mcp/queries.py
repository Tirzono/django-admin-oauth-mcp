"""Reading a table as a connector asks to: filters, search, order, counts.

Every name a client sends is checked against the fields the person may read
(``rules.Table.fields``) before it reaches the ORM, and none of them may
cross a relation: a relation is filtered, ordered and grouped by the related
row's id, on its own column. Otherwise a filter could reach through one model
the person may read into another they may not -- an order's customer,
the customer's address -- and answer by whether anything matched.
Search is the exception, because it is the admin's own: the same
``search_fields`` the admin's search box already offers that person.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import decimal
import uuid
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from django.db import connection, models, transaction
from django.db.models import Avg, Count, Max, Min, Sum
from django.db.models.fields.files import FieldFile
from django.http import HttpRequest

from django_admin_oauth_mcp.rules import Table

#: The most rows, and groups, one answer has.
MAX_ROWS = 200

#: How long one question may take the database, in milliseconds.
STATEMENT_TIMEOUT_MS = 10_000

#: Comparisons on a plain column.
LOOKUPS = frozenset(
    {
        "exact",
        "iexact",
        "contains",
        "icontains",
        "startswith",
        "istartswith",
        "endswith",
        "iendswith",
        "in",
        "gt",
        "gte",
        "lt",
        "lte",
        "range",
        "isnull",
    }
)
#: Comparisons on a relation's id: no text, so nothing that could be read as
#: the name of a field on the other side.
RELATION_LOOKUPS = frozenset({"exact", "in", "isnull", "gt", "gte", "lt", "lte"})
MANY_LOOKUPS = frozenset({"exact", "in", "isnull"})
#: Parts of a date or a time, compared or grouped by.
DATE_PARTS = frozenset({"date", "year", "quarter", "month", "week", "day", "week_day", "hour"})
METRICS = {"sum": Sum, "avg": Avg, "min": Min, "max": Max}


class Refused(Exception):
    """What was asked cannot be answered, in words for whoever asked."""


@contextlib.contextmanager
def read_only() -> Iterator[None]:
    """A transaction that cannot write, and gives up after a while.

    Not a service, though it opens a transaction: it is there so that nothing
    a connector asks can change anything. Inside a transaction already -- the
    tests -- Postgres will not make it read-only, and the timeout is all.
    """
    nested = connection.in_atomic_block
    with transaction.atomic():
        with connection.cursor() as cursor:
            if not nested:
                cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
        yield


def _field(table: Table, name: str) -> models.Field:
    field = table.fields.get(name) or next(
        (field for field in table.fields.values() if field.attname == name), None
    )
    if field is None:
        raise Refused(
            f"{table.name} has no field {name!r} that you can read. "
            "describe_model lists the ones there are."
        )
    return field


def _column(field: models.Field) -> str:
    """Where [field] is compared: a relation's own id column, never the far side."""
    return field.attname if field.is_relation and not field.many_to_many else field.name


def _is_dated(field: models.Field) -> bool:
    return isinstance(field, models.DateField | models.DateTimeField | models.TimeField)


def lookup(table: Table, key: str) -> str:
    """The ORM's spelling of a filter's [key] (``starts_on__year__gte``),
    once it is known to stay on [table]'s readable fields."""
    name, *rest = key.split("__")
    field = _field(table, name)
    if field.many_to_many:
        allowed = MANY_LOOKUPS
    elif field.is_relation:
        allowed = RELATION_LOOKUPS
    else:
        allowed = LOOKUPS
    parts = [_column(field)]
    if rest and rest[0] in DATE_PARTS and _is_dated(field):
        parts.append(rest.pop(0))
    if len(rest) > 1 or (rest and rest[0] not in allowed):
        raise Refused(
            f"{key!r} is not a filter on {table.name}. After a field's name comes one of "
            f"{', '.join(sorted(allowed))}"
            + (
                f", after a part of the date: {', '.join(sorted(DATE_PARTS))}"
                if _is_dated(field)
                else ""
            )
            + ". Related rows are filtered by their id."
        )
    return "__".join(parts + rest)


def group(table: Table, key: str) -> str:
    """The ORM's spelling of a group's [key] (``status``, ``starts_on__month``)."""
    name, *rest = key.split("__")
    field = _field(table, name)
    if rest and not (len(rest) == 1 and rest[0] in DATE_PARTS and _is_dated(field)):
        raise Refused(
            f"{key!r} is not something to group {table.name} by: a field, or a date's "
            f"{', '.join(sorted(DATE_PARTS))} (created_at__month)."
        )
    return "__".join([_column(field), *rest])


def rows(
    request: HttpRequest,
    table: Table,
    *,
    filters: Mapping[str, Any] | None = None,
    exclude: Mapping[str, Any] | None = None,
    search: str = "",
) -> models.QuerySet[Any]:
    """[table]'s rows the person may read, narrowed as asked."""
    queryset = table.rows(request)
    if filters:
        queryset = queryset.filter(**{lookup(table, key): value for key, value in filters.items()})
    if exclude:
        queryset = queryset.exclude(**{lookup(table, key): value for key, value in exclude.items()})
    if search:
        model_admin = table.model_admin
        if model_admin is None or not model_admin.get_search_fields(request):
            raise Refused(f"{table.name} cannot be searched: filter on its fields instead.")
        queryset, duplicates = model_admin.get_search_results(request, queryset, search)
        if duplicates:
            queryset = queryset.distinct()
    return queryset


def ordered(table: Table, queryset: models.QuerySet[Any], order_by: Sequence[str]) -> Any:
    keys = []
    for key in order_by:
        descending = key.startswith("-")
        field = _field(table, key.removeprefix("-"))
        if field.many_to_many:
            raise Refused(f"{table.name} cannot be ordered by {field.name}, which is many rows.")
        keys.append(("-" if descending else "") + _column(field))
    return queryset.order_by(*keys) if keys else queryset


def chosen_fields(table: Table, names: Sequence[str] | None) -> list[models.Field]:
    if not names:
        return list(table.fields.values())
    return [_field(table, name) for name in names]


def page(
    queryset: models.QuerySet[Any], fields: Sequence[models.Field], *, limit: int, offset: int
) -> list[dict[str, Any]]:
    """[limit] rows from [offset], each as ``record`` writes it."""
    single = [field.name for field in fields if field.is_relation and not field.many_to_many]
    many = [field.name for field in fields if field.many_to_many]
    # Never select_related() with nothing named, which follows every relation.
    if single:
        queryset = queryset.select_related(*single)
    if many:
        queryset = queryset.prefetch_related(*many)
    return [record(obj, fields) for obj in queryset[offset : offset + limit]]


def record(obj: models.Model, fields: Sequence[models.Field]) -> dict[str, Any]:
    """[obj] as JSON: its id, how the admin names it, and [fields]. A related
    row is its id and its name, as the admin shows it in a list."""
    out: dict[str, Any] = {"pk": jsonable(obj.pk), "display": str(obj)}
    for field in fields:
        if field.many_to_many:
            out[field.name] = [
                {"pk": jsonable(related.pk), "display": str(related)}
                for related in getattr(obj, field.name).all()
            ]
        elif field.is_relation:
            related_id = getattr(obj, field.attname)
            out[field.name] = (
                None
                if related_id is None
                else {"pk": jsonable(related_id), "display": str(getattr(obj, field.name))}
            )
        else:
            out[field.name] = jsonable(field.value_from_object(obj))
    return out


def counts(
    table: Table,
    queryset: models.QuerySet[Any],
    *,
    group_by: Sequence[str],
    metrics: Sequence[str],
    limit: int,
) -> dict[str, Any]:
    """How many of [queryset] there are, overall or in groups, with [metrics]
    (``sum:total``) of each."""
    # Counted afresh from the ids, rather than on the admin's own query, whose
    # annotations join other tables in -- an order's lines -- and would
    # multiply every count and sum by them.
    base = table.model._default_manager.filter(pk__in=queryset.values("pk"))
    aggregates: dict[str, Any] = {"count": Count("pk")}
    for metric in metrics:
        function, _, name = metric.partition(":")
        field = _field(table, name)
        if function not in METRICS or field.is_relation:
            raise Refused(
                f"{metric!r} is not a metric: one of {', '.join(METRICS)}, a colon, and a "
                "field that is not a relation (sum:capacity)."
            )
        aggregates[f"{function}_{field.name}"] = METRICS[function](field.name)
    if not group_by:
        return {
            "total": {key: jsonable(value) for key, value in base.aggregate(**aggregates).items()}
        }
    keys = [group(table, key) for key in group_by]
    groups = base.values(*keys).annotate(**aggregates).order_by("-count", *keys)
    found = groups.count()
    return {
        "groups": [{key: jsonable(value) for key, value in row.items()} for row in groups[:limit]],
        "group_count": found,
        "truncated": found > limit,
    }


def jsonable(value: Any) -> Any:
    """[value] as something json.dumps takes."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, decimal.Decimal | uuid.UUID):
        return str(value)
    if isinstance(value, FieldFile):
        return value.name or None
    if isinstance(value, Mapping):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [jsonable(item) for item in value]
    return str(value)


def permissions_on(obj: models.Model) -> dict[str, Any]:
    """Who may do what with [obj], as its admin's Object permissions page
    lists them: each person and each group given any permission on it
    alone -- not a person's through their groups, nor one given on the whole
    model -- and the permissions there are to give. Only ever asked where
    the admin has that page (``Table.may_give_permissions``), so only with
    django-guardian installed: the ``[guardian]`` extra."""
    from guardian.shortcuts import (
        get_groups_with_perms,
        get_perms_for_model,
        get_users_with_perms,
    )

    users: dict[Any, list[str]] = get_users_with_perms(  # type: ignore[assignment]
        obj, attach_perms=True, with_group_users=False
    )
    groups: dict[Any, list[str]] = get_groups_with_perms(obj, attach_perms=True)  # type: ignore[assignment]
    return {
        "may_be_given": [
            {"codename": p.codename, "name": p.name} for p in get_perms_for_model(obj)
        ],
        "people": [
            {"pk": user.pk, "display": str(user), "permissions": sorted(perms)}
            for user, perms in sorted(users.items(), key=lambda pair: str(pair[0]))
        ],
        "groups": [
            {"pk": group.pk, "display": str(group), "permissions": sorted(perms)}
            for group, perms in sorted(groups.items(), key=lambda pair: str(pair[0]))
        ],
    }

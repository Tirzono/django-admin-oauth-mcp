"""Who may do what with one row -- an promotion seen before it is published --
said through a connector, as the admin's own Object permissions page
(django-guardian's) says it, and only where that page lets the person.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.contrib.auth.models import Group
from guardian.shortcuts import assign_perm, get_perms

from tests.apps.promotions.models import Promotion
from tests.apps.warehouses.models import Warehouse

from .conftest import answer, refusal, rpc

pytestmark = pytest.mark.django_db

EVERYTHING = "read write delete"


@pytest.fixture
def draft(db) -> Promotion:
    day = dt.date(2026, 12, 1)
    warehouse = Warehouse.objects.create(name="North warehouse", address="Unit 1, Example Park")
    return Promotion.objects.create(title="Test", starts_on=day, ends_on=day, warehouse=warehouse)


@pytest.fixture
def tester(person):
    return person(staff=False)


def tools(token) -> set[str]:
    return {tool["name"] for tool in rpc(token, "tools/list").json()["result"]["tools"]}


def give(tool, token, draft, **who_and_what):
    return tool(
        token, "set_object_permissions", model="promotions.promotion", pk=draft.pk, **who_and_what
    )


class TestGiving:
    def test_a_person_is_given_exactly_what_is_said(self, person, connect, tool, draft, tester):
        token = connect(person("Promotions"), scope=EVERYTHING)
        result = answer(
            give(tool, token, draft, person=tester.pk, permissions=["preview_promotion"])
        )
        assert get_perms(tester, draft) == ["preview_promotion"]
        assert result["people"] == [
            {"pk": tester.pk, "display": str(tester), "permissions": ["preview_promotion"]}
        ]
        assert "preview_promotion" in {p["codename"] for p in result["may_be_given"]}

    def test_an_empty_list_takes_it_all_away(self, person, connect, tool, draft, tester):
        assign_perm("preview_promotion", tester, draft)
        token = connect(person(superuser=True), scope=EVERYTHING)
        answer(give(tool, token, draft, person=tester.pk, permissions=[]))
        assert get_perms(tester, draft) == []

    def test_a_group(self, person, connect, tool, draft):
        group = Group.objects.create(name="Testers")
        token = connect(person(superuser=True), scope=EVERYTHING)
        result = answer(give(tool, token, draft, group=group.pk, permissions=["preview_promotion"]))
        assert result["groups"][0]["permissions"] == ["preview_promotion"]

    def test_listing_shows_who_has_what(self, person, connect, tool, draft, tester):
        assign_perm("preview_promotion", tester, draft)
        token = connect(person(superuser=True), scope=EVERYTHING)
        listed = answer(
            tool(token, "list_object_permissions", model="promotions.promotion", pk=draft.pk)
        )
        assert [each["pk"] for each in listed["people"]] == [tester.pk]


class TestRefusing:
    def test_a_permission_the_model_does_not_have(self, person, connect, tool, draft, tester):
        token = connect(person(superuser=True), scope=EVERYTHING)
        said = refusal(give(tool, token, draft, person=tester.pk, permissions=["view_warehouse"]))
        assert "not permissions of this model" in said
        assert get_perms(tester, draft) == []

    def test_a_model_without_the_page(self, person, connect, tool):
        token = connect(person(superuser=True), scope=EVERYTHING)
        warehouse = Warehouse.objects.create(name="North warehouse", address="Unit 1, Example Park")
        said = refusal(
            tool(token, "list_object_permissions", model="warehouses.warehouse", pk=warehouse.pk)
        )
        assert "no Object permissions page" in said

    def test_without_leave_to_change_there(self, person, connect, tool, draft, tester):
        reading = connect(person(superuser=True), scope="read")
        assert "set_object_permissions" not in tools(reading)
        elsewhere = connect(person(superuser=True), scope="read warehouses.write")
        said = refusal(
            give(tool, elsewhere, draft, person=tester.pk, permissions=["preview_promotion"])
        )
        assert "cannot say who may do what" in said
        assert get_perms(tester, draft) == []

    def test_somebody_the_admin_does_not_let_change_promotions(self, person, connect, tool, draft):
        token = connect(person("Help pages"), scope=EVERYTHING)
        said = refusal(
            tool(token, "list_object_permissions", model="promotions.promotion", pk=draft.pk)
        )
        assert "no model" in said or "cannot say" in said

    def test_one_person_or_one_group(self, person, connect, tool, draft):
        token = connect(person(superuser=True), scope=EVERYTHING)
        said = refusal(give(tool, token, draft, permissions=["preview_promotion"]))
        assert "one person" in said

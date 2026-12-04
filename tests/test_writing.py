"""What a connector changes: what the admin's own pages would let the person
change, through those pages' own forms, and only with the leave they gave
when they connected.

The roles are the test project's (conftest.ROLES), as in test_reading.
"""

from __future__ import annotations

import datetime as dt

import pytest
from django.contrib.admin.models import ADDITION, CHANGE, DELETION, LogEntry

from tests.apps.customers.models import Customer
from tests.apps.help.models import Link, Section
from tests.apps.promotions.models import Promotion, PromotionType
from tests.apps.warehouses.models import Warehouse

from .conftest import answer, refusal, rpc

pytestmark = pytest.mark.django_db

EVERYTHING = "read write delete"


@pytest.fixture
def promotions_person(person):
    return person("Promotions")


@pytest.fixture
def promotions(promotions_person, connect) -> str:
    """A token for somebody in the Promotions role, who ticked everything."""
    return connect(promotions_person, scope=EVERYTHING)


@pytest.fixture
def superuser(person, connect) -> str:
    return connect(person(superuser=True), scope=EVERYTHING)


@pytest.fixture
def warehouse(db) -> Warehouse:
    return Warehouse.objects.create(name="North warehouse", address="Unit 1, Example Park")


@pytest.fixture
def promotion(warehouse) -> Promotion:
    day = dt.date(2026, 10, 3)
    return Promotion.objects.create(
        warehouse=warehouse, title="Summer sale", starts_on=day, ends_on=day
    )


def tools(token) -> set[str]:
    return {tool["name"] for tool in rpc(token, "tools/list").json()["result"]["tools"]}


class TestLeave:
    """What the person ticked when they connected."""

    READING = {"list_models", "describe_model", "query_records", "get_record", "count_records"}

    def test_reading_only_is_given_the_reading_tools(self, person, connect):
        assert tools(connect(person("Promotions"))) == self.READING

    def test_changing_adds_the_tools_that_change(self, person, connect):
        token = connect(person("Promotions"), scope="read write")
        assert tools(token) == self.READING | {
            "describe_form",
            "create_record",
            "update_record",
            "list_actions",
            "run_action",
            "list_object_permissions",
            "set_object_permissions",
        }

    def test_deleting_adds_the_tool_that_deletes(self, promotions):
        assert "delete_record" in tools(promotions)

    def test_the_tools_that_change_say_so(self, promotions):
        listed = {
            tool["name"]: tool for tool in rpc(promotions, "tools/list").json()["result"]["tools"]
        }
        assert listed["create_record"]["annotations"]["readOnlyHint"] is False
        assert listed["update_record"]["annotations"]["destructiveHint"] is True
        assert listed["delete_record"]["annotations"]["destructiveHint"] is True
        assert listed["describe_form"]["annotations"]["readOnlyHint"] is True

    def test_a_tool_not_given_cannot_be_called(self, tool, person, connect, promotion):
        token = connect(person("Promotions"))
        said = refusal(
            tool(
                token,
                "update_record",
                model="promotions.promotion",
                pk=promotion.pk,
                values={"title": "X"},
            )
        )
        assert "Connect it again" in said
        promotion.refresh_from_db()
        assert promotion.title == "Summer sale"

    def test_the_list_of_tools_is_kept_only_by_its_client(self, promotions):
        headers = {"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "tools/list"}
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        result = rpc(promotions, "tools/list", {"_meta": meta}, headers=headers).json()["result"]
        assert result["cacheScope"] == "private"


class TestChanging:
    def test_a_record_is_changed_through_its_admin_form(self, tool, promotions, promotion):
        changed = answer(
            tool(
                promotions,
                "update_record",
                model="promotions.promotion",
                pk=promotion.pk,
                values={"title": "Summer sale 2026", "start_time": "10:00", "end_time": "16:00"},
            )
        )
        assert changed["record"]["title"] == "Summer sale 2026"
        promotion.refresh_from_db()
        assert promotion.title == "Summer sale 2026"
        assert promotion.start_time == dt.time(10, 0)
        # What was not sent keeps what it held.
        assert promotion.starts_on == dt.date(2026, 10, 3)
        assert promotion.warehouse is not None

    def test_a_related_record_is_given_by_its_pk(self, tool, promotions, promotion):
        other = Warehouse.objects.create(name="South warehouse", address="Unit 2, Example Park")
        answer(
            tool(promotions, "update_record", model="promotions.promotion", pk=promotion.pk,
                 values={"warehouse": {"pk": other.pk, "display": "South warehouse"}})
        )  # fmt: skip
        promotion.refresh_from_db()
        assert promotion.warehouse == other

    def test_a_date_and_time_is_in_the_project_s_time_zone(self, tool, promotions, promotion):
        answer(
            tool(
                promotions,
                "update_record",
                model="promotions.promotion",
                pk=promotion.pk,
                values={"opens_at": "2026-09-01T09:00"},
            )
        )
        promotion.refresh_from_db()
        assert promotion.opens_at == dt.datetime(2026, 9, 1, 8, 0, tzinfo=dt.UTC)

    def test_the_form_s_checks_say_what_is_wrong(self, tool, promotions, promotion):
        said = refusal(
            tool(
                promotions,
                "update_record",
                model="promotions.promotion",
                pk=promotion.pk,
                values={"title": ""},
            )
        )
        assert "not saved" in said and "title" in said
        promotion.refresh_from_db()
        assert promotion.title == "Summer sale"

    def test_a_field_the_form_does_not_have_is_refused(self, tool, promotions, promotion):
        said = refusal(
            tool(promotions, "update_record", model="promotions.promotion", pk=promotion.pk,
                 values={"created_at": "2020-01-01T00:00"})
        )  # fmt: skip
        assert "no field 'created_at'" in said

    def test_the_admin_keeps_who_changed_it(self, tool, promotions, promotions_person, promotion):
        tool(
            promotions,
            "update_record",
            model="promotions.promotion",
            pk=promotion.pk,
            values={"title": "Fair"},
        )
        entry = LogEntry.objects.get(object_id=str(promotion.pk), action_flag=CHANGE)
        assert entry.user == promotions_person

    def test_a_record_the_admin_shows_but_will_not_let_them_change(self, tool, promotions):
        kind = PromotionType.objects.create(name="Fairs")
        said = refusal(
            tool(promotions, "update_record", model="promotions.promotiontype", pk=kind.pk,
                 values={"name": "Elsewhere"})
        )  # fmt: skip
        assert "not change it" in said

    def test_a_model_they_cannot_read_cannot_be_changed(self, tool, promotions):
        customer = Customer.objects.create()
        said = refusal(
            tool(promotions, "update_record", model="customers.customer", pk=customer.pk,
                 values={"name": "X"})
        )  # fmt: skip
        assert "no model 'customers.customer'" in said

    def test_a_model_the_admin_does_not_list_is_never_changed(self, tool, superuser, person):
        from tests.apps.profiles.models import Profile

        profile, _ = Profile.objects.get_or_create(user=person())
        said = refusal(
            tool(superuser, "update_record", model="profiles.profile", pk=profile.pk,
                 values={"phone": "01480 000000"})
        )  # fmt: skip
        assert "not change it" in said

    def test_a_credential_is_never_written(self, tool, promotions, promotion, settings):
        settings.DJANGO_ADMIN_OAUTH_MCP = {
            **settings.DJANGO_ADMIN_OAUTH_MCP,
            "SECRET_MODEL_FIELDS": {"promotions.promotion": ["notes"]},
        }
        said = refusal(
            tool(promotions, "update_record", model="promotions.promotion", pk=promotion.pk,
                 values={"notes": "LETMEIN"})
        )  # fmt: skip
        assert "no field 'notes'" in said
        described = answer(
            tool(promotions, "describe_form", model="promotions.promotion", pk=promotion.pk)
        )
        assert "notes" not in {field["name"] for field in described["fields"]}

    def test_the_form_lists_what_can_be_changed_and_what_it_holds(
        self, tool, promotions, promotion
    ):
        described = answer(
            tool(promotions, "describe_form", model="promotions.promotion", pk=promotion.pk)
        )
        fields = {field["name"]: field for field in described["fields"]}
        assert fields["title"]["now"] == "Summer sale"
        assert fields["title"]["required"] is True
        assert fields["warehouse"]["related_model"] == "warehouses.warehouse"
        assert {"value": "cancelled", "label": "Cancelled"} in fields["status"]["choices"]
        assert "created_at" not in fields
        assert fields["photo"]["type"] == "Image"
        assert "base64" in fields["photo"]["send"]


class TestAdding:
    def test_a_record_is_added_through_its_admin_form(self, tool, promotions, promotions_person):
        added = answer(
            tool(
                promotions,
                "create_record",
                model="warehouses.warehouse",
                values={
                    "name": "South warehouse",
                    "address": "Unit 2, Example Park",
                    "postcode": "AB1 2CD",
                },
            )
        )
        warehouse = Warehouse.objects.get(pk=added["record"]["pk"])
        assert warehouse.name == "South warehouse"
        entry = LogEntry.objects.get(object_id=str(warehouse.pk), action_flag=ADDITION)
        assert entry.user == promotions_person

    def test_what_the_form_requires_is_asked_for(self, tool, promotions):
        said = refusal(
            tool(promotions, "create_record", model="warehouses.warehouse",
                 values={"name": "South", "address": "Unit 2, Example Park"})
        )  # fmt: skip
        assert "postcode" in said
        assert not Warehouse.objects.filter(name="South").exists()

    def test_a_model_they_may_not_add_to(self, tool, promotions):
        said = refusal(
            tool(
                promotions,
                "create_record",
                model="promotions.promotiontype",
                values={"name": "Fairs"},
            )
        )
        assert "cannot add" in said


class TestDeleting:
    def test_without_confirm_nothing_goes(self, tool, superuser, promotion):
        said = answer(
            tool(superuser, "delete_record", model="promotions.promotion", pk=promotion.pk)
        )
        assert said["deleted"] is False
        assert said["would_delete"]
        assert Promotion.objects.filter(pk=promotion.pk).exists()

    def test_with_confirm_it_goes_as_the_admin_deletes_it(self, tool, superuser, promotion):
        said = answer(
            tool(
                superuser,
                "delete_record",
                model="promotions.promotion",
                pk=promotion.pk,
                confirm=True,
            )
        )
        assert said["deleted"] is True
        assert not Promotion.objects.filter(pk=promotion.pk).exists()
        assert LogEntry.objects.filter(object_id=str(promotion.pk), action_flag=DELETION).exists()

    def test_a_role_that_may_not_delete_it(self, tool, promotions, promotion):
        said = refusal(
            tool(promotions, "delete_record", model="promotions.promotion", pk=promotion.pk)
        )
        assert "not delete it" in said
        assert Promotion.objects.filter(pk=promotion.pk).exists()

    def test_what_others_need_is_not_deleted(self, tool, superuser):
        section = Section.objects.create(name="Orders")
        Link.objects.create(section=section, name="Size guide", url="https://example.org")
        said = refusal(
            tool(superuser, "delete_record", model="help.section", pk=section.pk,
                 confirm=True)
        )  # fmt: skip
        assert "cannot be deleted" in said
        assert Section.objects.filter(pk=section.pk).exists()

    def test_leave_to_change_is_not_leave_to_delete(self, tool, person, connect, promotion):
        token = connect(person(superuser=True), scope="read write")
        said = refusal(tool(token, "delete_record", model="promotions.promotion", pk=promotion.pk))
        assert "Connect it again" in said


def test_the_admin_said_is_passed_on(tool, promotions, promotion, monkeypatch):
    from tests.apps.promotions.admin import PromotionAdmin

    def save_model(self, request, obj, form, change):
        obj.save()
        self.message_user(request, "The image was not saved: too large.")

    monkeypatch.setattr(PromotionAdmin, "save_model", save_model)
    said = answer(
        tool(
            promotions,
            "update_record",
            model="promotions.promotion",
            pk=promotion.pk,
            values={"title": "Fair"},
        )
    )
    assert said["admin_said"] == ["The image was not saved: too large."]


class TestSectionBySection:
    """What was ticked in each section of the admin, and nothing beyond it."""

    def test_only_the_sections_ticked_for_reading_are_read(self, tool, person, connect):
        token = connect(person("Promotions"), scope="promotions.read")
        readable = {model["model"] for model in answer(tool(token, "list_models"))["models"]}
        assert "promotions.promotion" in readable
        assert "warehouses.warehouse" not in readable
        assert "no model 'warehouses.warehouse'" in refusal(
            tool(token, "query_records", model="warehouses.warehouse")
        )

    def test_changing_in_one_section_is_not_changing_in_another(
        self, tool, person, connect, promotion, warehouse
    ):
        token = connect(
            person("Promotions"), scope="promotions.read promotions.write warehouses.read"
        )
        answer(
            tool(
                token,
                "update_record",
                model="promotions.promotion",
                pk=promotion.pk,
                values={"title": "Fair"},
            )
        )
        said = refusal(
            tool(token, "update_record", model="warehouses.warehouse", pk=warehouse.pk,
                 values={"name": "Elsewhere"})
        )  # fmt: skip
        assert "not ticked" in said
        warehouse.refresh_from_db()
        assert warehouse.name == "North warehouse"

    def test_the_tools_are_those_ticked_somewhere(self, person, connect):
        token = connect(person("Promotions"), scope="promotions.read promotions.write")
        assert "update_record" in tools(token)
        assert "delete_record" not in tools(token)

    def test_a_token_that_reads_nowhere_is_refused(self, person, connect):
        response = rpc(connect(person("Promotions"), scope="promotions.write"), "ping")
        assert response.status_code == 403

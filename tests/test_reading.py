"""What a connector reads: what the admin shows the person, and nothing more.

The roles are the test project's (conftest.ROLES), held to its admins
(tests/apps), not to a copy of them.
"""

from __future__ import annotations

import datetime as dt

import pytest

from tests.apps.customers.models import Customer, Ticket
from tests.apps.promotions.models import Promotion
from tests.apps.warehouses.models import Warehouse

from .conftest import answer, refusal

pytestmark = pytest.mark.django_db


def models(tool, token) -> set[str]:
    return {model["model"] for model in answer(tool(token, "list_models"))["models"]}


@pytest.fixture
def promotions(person, connect) -> str:
    """A token for somebody in the Promotions role."""
    return connect(person("Promotions"))


@pytest.fixture
def superuser(person, connect) -> str:
    return connect(person(superuser=True))


@pytest.fixture
def warehouse(db) -> Warehouse:
    return Warehouse.objects.create(name="North warehouse", address="Unit 1, Example Park")


def an_promotion(warehouse: Warehouse, **fields) -> Promotion:
    fields.setdefault("title", "Summer sale")
    fields.setdefault("starts_on", dt.date(2026, 10, 3))
    fields.setdefault("ends_on", fields["starts_on"])
    return Promotion.objects.create(warehouse=warehouse, **fields)


class TestWhichModels:
    def test_a_role_reads_what_the_admin_shows_it(self, tool, promotions):
        readable = models(tool, promotions)
        assert {"promotions.promotion", "promotions.campaign", "warehouses.warehouse"} <= readable
        assert "promotions.promotiontype" in readable  # Seen, not changed: still read.

    def test_a_role_reads_nothing_the_admin_hides_from_it(self, tool, promotions):
        readable = models(tool, promotions)
        for hidden in (
            "customers.customer",
            "customers.ticket",
            "auth.user",
            "help.section",
            "profiles.profile",
        ):
            assert hidden not in readable

    def test_customers_are_only_for_reviewers(self, tool, person, connect):
        readable = models(tool, connect(person("Support")))
        assert {"customers.customer", "customers.ticket"} <= readable
        assert "promotions.promotion" not in readable

    def test_a_model_outside_a_role_cannot_be_read_by_naming_it(self, tool, promotions):
        assert "no model 'customers.customer'" in refusal(
            tool(promotions, "query_records", model="customers.customer")
        )
        assert "no model" in refusal(tool(promotions, "count_records", model="auth.user"))

    def test_a_superuser_reads_what_the_admin_does_not_list(self, tool, superuser):
        readable = models(tool, superuser)
        assert {"profiles.profile", "warehouses.warehouseevent", "auth.user"} <= readable

    def test_credentials_are_never_read_by_anybody(self, tool, superuser):
        readable = models(tool, superuser)
        for secret in (
            "oauth2_provider.accesstoken",
            "oauth2_provider.refreshtoken",
            "oauth2_provider.application",
            "oauth2_provider.grant",
            "sessions.session",
        ):
            assert secret not in readable
        assert "no model" in refusal(
            tool(superuser, "query_records", model="oauth2_provider.accesstoken")
        )

    def test_a_project_s_own_secret_models_are_never_read(self, tool, superuser, settings):
        settings.DJANGO_ADMIN_OAUTH_MCP = {
            **settings.DJANGO_ADMIN_OAUTH_MCP,
            "SECRET_MODELS": ["profiles.Profile"],
            "SECRET_APPS": ["help"],
        }
        readable = models(tool, superuser)
        assert "profiles.profile" not in readable
        assert "help.section" not in readable
        assert "promotions.promotion" in readable


class TestWhichFields:
    def test_no_password_is_read(self, tool, superuser):
        fields = {
            f["name"]
            for f in answer(tool(superuser, "describe_model", model="auth.user"))["fields"]
        }
        assert "email" in fields
        assert "password" not in fields
        record = answer(tool(superuser, "query_records", model="auth.user"))["records"][0]
        assert "password" not in record

    def test_a_password_cannot_be_filtered_on_either(self, tool, superuser):
        result = tool(
            superuser,
            "count_records",
            model="auth.user",
            filters={"password__startswith": "md5"},
        )
        assert "no field 'password'" in refusal(result)

    def test_a_project_s_own_secret_fields_are_never_read(self, tool, person, connect):
        # customers.customer's api_key is in the test settings.
        customer = Customer.objects.create(api_key="ABC123")
        for token in (connect(person(superuser=True)), connect(person("Support"))):
            got = tool(token, "get_record", model="customers.customer", pk=customer.pk)
            assert "api_key" not in answer(got)["record"]
            assert "ABC123" not in str(got)
            assert "api_key" in refusal(
                tool(token, "count_records", model="customers.customer",
                     filters={"api_key": "ABC123"})
            )  # fmt: skip

    def test_a_history_is_as_secret_as_its_row(self, tool, superuser, settings):
        # Whatever is secret on a row is secret in its history (pghistory's),
        # which copies every field of it.
        settings.DJANGO_ADMIN_OAUTH_MCP = {
            **settings.DJANGO_ADMIN_OAUTH_MCP,
            "SECRET_MODEL_FIELDS": {"warehouses.warehouse": ["address"]},
        }
        for model in ("warehouses.warehouse", "warehouses.warehouseevent"):
            fields = {
                f["name"] for f in answer(tool(superuser, "describe_model", model=model))["fields"]
            }
            assert "name" in fields
            assert "address" not in fields

    def test_only_the_fields_the_admin_shows(self, tool, person, connect):
        token = connect(person("Support"))
        fields = {
            f["name"]
            for f in answer(tool(token, "describe_model", model="customers.customer"))["fields"]
        }
        # The customer's page shows when it was made and changed, and nothing else.
        assert fields == {"id", "created_at", "updated_at"}

    def test_a_related_row_is_its_id_and_its_name(self, tool, promotions, warehouse):
        promotion = an_promotion(warehouse)
        record = answer(
            tool(promotions, "get_record", model="promotions.promotion", pk=promotion.pk)
        )["record"]
        assert record["warehouse"] == {"pk": warehouse.pk, "display": str(warehouse)}
        assert record["title"] == "Summer sale"
        assert record["starts_on"] == "2026-10-03"


class TestWhichRows:
    def test_a_checker_reads_only_what_they_check(self, tool, person, connect):
        refund = Ticket.objects.create(kind="refund")
        other = Ticket.objects.create(kind="exchange")
        token = connect(person("Support"))
        found = answer(tool(token, "query_records", model="customers.ticket"))
        assert [record["pk"] for record in found["records"]] == [refund.pk]
        assert answer(tool(token, "count_records", model="customers.ticket"))["total"]["count"] == 1
        assert "no customers.ticket" in refusal(
            tool(token, "get_record", model="customers.ticket", pk=other.pk)
        )

    def test_a_checker_reads_what_was_sent(self, tool, person, connect):
        # The admin shows it as a table drawn by a method (the_change, marked
        # with @shows): the connector reads the fields it shows, so a checker
        # asking Claude sees what they would on the page.
        sent = {"name": "Example Ltd", "approved": False}
        refund = Ticket.objects.create(kind="refund", data=sent)
        token = connect(person("Support"))
        record = answer(tool(token, "get_record", model="customers.ticket", pk=refund.pk))
        assert record["record"]["data"] == sent
        found = answer(tool(token, "query_records", model="customers.ticket"))
        assert found["records"][0]["data"]["name"] == "Example Ltd"

    def test_a_row_that_is_not_there_is_refused(self, tool, promotions):
        assert "no promotions.promotion 999" in refusal(
            tool(promotions, "get_record", model="promotions.promotion", pk=999)
        )


class TestAsking:
    def test_filters_order_and_pages(self, tool, promotions, warehouse):
        for day in (1, 2, 3):
            an_promotion(warehouse, title=f"Fair {day}", starts_on=dt.date(2026, 10, day))
        an_promotion(warehouse, title="Flash sale", starts_on=dt.date(2026, 11, 1))
        found = answer(
            tool(
                promotions,
                "query_records",
                model="promotions.promotion",
                filters={"title__icontains": "fair", "starts_on__month": 10},
                order_by=["-starts_on"],
                fields=["title", "starts_on"],
                limit=2,
            )
        )
        assert found["total"] == 3
        assert found["more"] is True
        assert [r["title"] for r in found["records"]] == ["Fair 3", "Fair 2"]
        assert set(found["records"][0]) == {"pk", "display", "title", "starts_on"}

    def test_exclude(self, tool, promotions, warehouse):
        an_promotion(warehouse, title="Fair")
        an_promotion(warehouse, title="Flash sale")
        found = answer(
            tool(
                promotions,
                "query_records",
                model="promotions.promotion",
                exclude={"title": "Flash sale"},
            )
        )
        assert [r["title"] for r in found["records"]] == ["Fair"]

    def test_a_related_row_is_found_by_its_id(self, tool, promotions, warehouse):
        an_promotion(warehouse)
        an_promotion(Warehouse.objects.create(name="East warehouse"))
        for filters in ({"warehouse": warehouse.pk}, {"warehouse__in": [warehouse.pk]}):
            found = answer(
                tool(promotions, "query_records", model="promotions.promotion", filters=filters)
            )
            assert found["total"] == 1

    @pytest.mark.parametrize(
        "key",
        [
            "warehouse__name",
            "warehouse__name__icontains",
            "warehouse__address",
            "warehouse__part_of__name",
            "warehouse__date",
            "type__name",
        ],
    )
    def test_a_relation_is_never_followed(self, tool, promotions, warehouse, key):
        an_promotion(warehouse)
        assert "is not a filter" in refusal(
            tool(promotions, "query_records", model="promotions.promotion", filters={key: "North"})
        )
        assert "is not a filter" in refusal(
            tool(promotions, "count_records", model="promotions.promotion", exclude={key: "North"})
        )

    def test_a_field_the_admin_does_not_show_is_not_there_to_follow(self, tool, promotions):
        # The promotion's page does not show its campaign: not a field, nor a way in.
        assert "no field 'campaign'" in refusal(
            tool(
                promotions,
                "query_records",
                model="promotions.promotion",
                filters={"campaign__title": "x"},
            )
        )

    def test_nor_by_grouping_or_ordering(self, tool, promotions):
        assert "not something to group" in refusal(
            tool(
                promotions,
                "count_records",
                model="promotions.promotion",
                group_by=["warehouse__name"],
            )
        )
        assert "no field" in refusal(
            tool(
                promotions,
                "query_records",
                model="promotions.promotion",
                order_by=["warehouse__name"],
            )
        )

    def test_search_is_the_admin_s(self, tool, promotions, warehouse):
        an_promotion(warehouse, title="Summer sale")
        an_promotion(warehouse, title="Weekend flash sale")
        found = answer(
            tool(promotions, "query_records", model="promotions.promotion", search="weekend")
        )
        assert [r["title"] for r in found["records"]] == ["Weekend flash sale"]

    def test_a_model_the_admin_cannot_search_says_so(self, tool, superuser):
        assert "cannot be searched" in refusal(
            tool(superuser, "query_records", model="profiles.profile", search="x")
        )

    def test_a_value_of_the_wrong_kind_is_a_mistake_to_put_right(self, tool, promotions):
        assert refusal(
            tool(
                promotions,
                "query_records",
                model="promotions.promotion",
                filters={"starts_on": "soon"},
            )
        )

    def test_too_many_rows_are_refused(self, tool, promotions):
        assert "from 0 to 200" in refusal(
            tool(promotions, "query_records", model="promotions.promotion", limit=1000)
        )


class TestCounting:
    def test_in_groups_with_metrics(self, tool, promotions, warehouse):
        an_promotion(warehouse, starts_on=dt.date(2026, 10, 1))
        an_promotion(warehouse, starts_on=dt.date(2026, 10, 9))
        an_promotion(warehouse, starts_on=dt.date(2026, 11, 2), status=Promotion.Status.CANCELLED)
        counted = answer(
            tool(
                promotions,
                "count_records",
                model="promotions.promotion",
                group_by=["starts_on__month"],
                metrics=["max:starts_on"],
            )
        )
        assert counted["groups"] == [
            {"starts_on__month": 10, "count": 2, "max_starts_on": "2026-10-09"},
            {"starts_on__month": 11, "count": 1, "max_starts_on": "2026-11-02"},
        ]
        assert counted["truncated"] is False

    def test_by_a_relation_is_by_its_id(self, tool, promotions, warehouse):
        an_promotion(warehouse)
        counted = answer(
            tool(promotions, "count_records", model="promotions.promotion", group_by=["warehouse"])
        )
        assert counted["groups"] == [{"warehouse_id": warehouse.pk, "count": 1}]

    def test_the_admin_s_own_joins_do_not_multiply_the_count(self, tool, promotions, warehouse):
        # The warehouses' admin counts each one's promotions, by joining them in.
        for day in (1, 2, 3):
            an_promotion(warehouse, starts_on=dt.date(2026, 10, day))
        assert answer(tool(promotions, "count_records", model="warehouses.warehouse"))["total"] == {
            "count": 1
        }

    def test_a_metric_of_a_relation_is_refused(self, tool, promotions):
        assert "is not a metric" in refusal(
            tool(
                promotions, "count_records", model="promotions.promotion", metrics=["sum:warehouse"]
            )
        )


def test_every_model_reads(tool, superuser):
    """Every model a superuser may read: described, listed and counted."""
    for model in sorted(models(tool, superuser)):
        assert answer(tool(superuser, "describe_model", model=model))["fields"], model
        answer(tool(superuser, "query_records", model=model, limit=5))
        answer(tool(superuser, "count_records", model=model))

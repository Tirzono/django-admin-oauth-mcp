"""The admin's actions run through a connector: the ones its list offers the
person, as ticking rows and choosing one would, with what it asks first
answered, and never the ones a project keeps to a person's click
(``NO_ACTIONS``).
"""

from __future__ import annotations

import pytest
from django.utils import timezone

from tests.apps.help.models import Link, Section

from .conftest import answer, refusal

pytestmark = pytest.mark.django_db

EVERYTHING = "read write delete"


@pytest.fixture
def help(person, connect) -> str:
    return connect(person("Help pages"), scope=EVERYTHING)


@pytest.fixture
def superuser(person, connect) -> str:
    return connect(person(superuser=True), scope=EVERYTHING)


@pytest.fixture
def section(db) -> Section:
    return Section.objects.create(name="Orders")


@pytest.fixture
def link(section) -> Link:
    return Link.objects.create(section=section, name="Returns policy", url="https://example.org")


def names(token, tool, model) -> set[str]:
    return {each["name"] for each in answer(tool(token, "list_actions", model=model))["actions"]}


class TestListing:
    def test_the_lists_actions_are_offered(self, help, tool, link):
        assert {"checked_today", "merge"} <= names(help, tool, "help.link")

    def test_each_says_what_it_does(self, help, tool, link):
        listed = answer(tool(help, "list_actions", model="help.link"))["actions"]
        merge = next(each for each in listed if each["name"] == "merge")
        assert merge["description"] == "Merge"
        assert "keep" in merge["about"]

    def test_deleting_is_left_to_delete_record(self, help, tool, link):
        assert "delete_selected" not in names(help, tool, "help.link")

    def test_what_the_project_keeps_to_a_person_is_never_offered(self, superuser, tool):
        assert "send_to_everyone" not in names(superuser, tool, "help.link")

    def test_a_merge_needs_deleting_ticked(self, person, connect, tool):
        token = connect(person(superuser=True), scope="read write")
        assert "merge" not in names(token, tool, "help.link")

    def test_nothing_without_leave_to_change(self, person, connect, tool):
        token = connect(person("Help pages"), scope="read write")
        reading = connect(person("Help pages"))
        assert names(token, tool, "help.link")
        assert "isError" in tool(reading, "list_actions", model="help.link")


class TestRunning:
    def run(self, tool, token, *pks, confirm: bool = False, **more):
        return tool(
            token,
            "run_action",
            model="help.link",
            pks=list(pks),
            **({"confirm": True} if confirm else {}),
            **more,
        )

    def test_without_confirm_nothing_runs(self, help, tool, link):
        said = answer(self.run(tool, help, link.pk, action="checked_today"))
        assert said["ran"] is False
        assert said["records"] == [{"pk": link.pk, "display": str(link)}]
        link.refresh_from_db()
        assert link.checked_on is None

    def test_it_runs_as_the_admins_list_runs_it(self, help, tool, link):
        said = answer(self.run(tool, help, link.pk, action="checked_today", confirm=True))
        assert said["ran"] is True
        assert said["admin_said"] == ["1 marked as checked today."]
        link.refresh_from_db()
        assert link.checked_on == timezone.localdate()

    def test_an_action_never_offered_is_refused(self, superuser, tool, link):
        said = refusal(self.run(tool, superuser, link.pk, action="send_to_everyone", confirm=True))
        assert "no action" in said

    def test_a_record_that_cannot_be_read_is_refused(self, help, tool):
        said = refusal(self.run(tool, help, 999999, action="checked_today", confirm=True))
        assert "999999" in said


class TestAskingFirst:
    def test_a_merge_says_what_it_asks(self, superuser, tool, section):
        keep = Link.objects.create(section=section, name="Size guide", url="https://example.org/a")
        other = Link.objects.create(section=section, name="size guide", url="https://example.org/b")
        said = refusal(
            tool(
                superuser,
                "run_action",
                model="help.link",
                action="merge",
                pks=[keep.pk, other.pk],
                confirm=True,
            )
        )
        assert "Nothing was changed" in said
        assert f'{{"keep": ["{keep.pk}", "{other.pk}"]}}' in said
        assert Link.objects.filter(pk=other.pk).exists()

    def test_answered_it_runs(self, superuser, tool, section):
        keep = Link.objects.create(section=section, name="Size guide", url="https://example.org/a")
        other = Link.objects.create(section=section, name="size guide", url="https://example.org/b")
        said = answer(
            tool(
                superuser,
                "run_action",
                model="help.link",
                action="merge",
                pks=[keep.pk, other.pk],
                answers={"keep": keep.pk},
                confirm=True,
            )
        )
        assert said["ran"] is True
        assert not Link.objects.filter(pk=other.pk).exists()
        assert Link.objects.filter(pk=keep.pk).exists()

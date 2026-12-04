"""Rows the admin edits only inside another row's page -- a section's notes
-- changed through a connector as that page changes them: the inline's own
form and permissions, on a parent the person may change, and the parent's
page saved with them, so its log says so.
"""

from __future__ import annotations

import pytest
from django.contrib.admin.models import CHANGE, LogEntry

from tests.apps.help.models import Note, Section

from .conftest import answer, refusal

pytestmark = pytest.mark.django_db

EVERYTHING = "read write delete"

NEW = {"title": "Shipping times", "url": "https://example.org/rules.pdf"}


@pytest.fixture
def section(db) -> Section:
    return Section.objects.create(name="Orders")


@pytest.fixture
def note(section) -> Note:
    return Note.objects.create(section=section, title="Size chart", url="https://example.org/m.pdf")


@pytest.fixture
def help(person, connect) -> str:
    """Somebody in the Help pages role, who ticked everything."""
    return connect(person("Help pages"), scope=EVERYTHING)


@pytest.fixture
def superuser(person, connect) -> str:
    return connect(person(superuser=True), scope=EVERYTHING)


def add(tool, token, **values):
    return tool(token, "create_record", model="help.note", values=values)


class TestAdding:
    def test_a_note_is_added_to_its_section(self, help, tool, section):
        done = answer(add(tool, help, section=section.pk, **NEW))
        note = Note.objects.get(pk=done["record"]["pk"])
        assert (note.section, note.title) == (section, "Shipping times")

    def test_the_sections_page_is_saved_with_it(self, help, tool, section):
        add(tool, help, section=section.pk, **NEW)
        entry = LogEntry.objects.get(object_id=str(section.pk))
        assert entry.action_flag == CHANGE
        assert "Added note" in entry.get_change_message()

    def test_a_superuser_adds_one_too(self, superuser, tool, section):
        answer(add(tool, superuser, section=section.pk, **NEW))
        assert section.notes.count() == 1

    def test_which_section_must_be_said(self, help, tool):
        assert "Say which section" in refusal(add(tool, help, **NEW))

    def test_the_inlines_own_checks_apply(self, help, tool, section):
        said = refusal(add(tool, help, section=section.pk, **{**NEW, "url": "not a link"}))
        assert "url" in said
        assert not section.notes.exists()

    def test_a_field_the_form_does_not_have_is_refused(self, help, tool, section):
        said = refusal(add(tool, help, section=section.pk, **NEW, created_at="2020-01-01"))
        assert "created_at" in said

    def test_nothing_is_added_without_leave_to_change(self, person, connect, tool, section):
        token = connect(person("Help pages"), scope="read")
        assert add(tool, token, section=section.pk, **NEW)["isError"] is True
        assert not section.notes.exists()

    def test_nor_by_somebody_whose_role_cannot(self, person, connect, tool, section):
        token = connect(person("Promotions"), scope=EVERYTHING)
        assert add(tool, token, section=section.pk, **NEW)["isError"] is True
        assert not section.notes.exists()


class TestDescribing:
    def test_the_form_leads_with_which_section(self, help, tool):
        fields = answer(tool(help, "describe_form", model="help.note"))["fields"]
        assert fields[0]["name"] == "section"
        assert fields[0]["related_model"] == "help.section"
        assert {f["name"] for f in fields} == {"section", "title", "url"}

    def test_a_notes_form_says_what_it_holds(self, help, tool, note):
        fields = answer(tool(help, "describe_form", model="help.note", pk=note.pk))
        now = {f["name"]: f["now"] for f in fields["fields"]}
        assert now["section"] == note.section.pk
        assert now["title"] == "Size chart"


class TestChanging:
    def test_a_note_is_changed(self, help, tool, note):
        answer(
            tool(
                help,
                "update_record",
                model="help.note",
                pk=note.pk,
                values={"title": "Last minutes"},
            )
        )
        note.refresh_from_db()
        assert note.title == "Last minutes"
        assert note.url == "https://example.org/m.pdf"

    def test_it_cannot_move_to_another_section(self, help, tool, note):
        other = Section.objects.create(name="Delivery")
        said = refusal(
            tool(
                help,
                "update_record",
                model="help.note",
                pk=note.pk,
                values={"section": other.pk},
            )
        )
        assert "cannot be moved" in said
        note.refresh_from_db()
        assert note.section_id != other.pk


class TestDeleting:
    def test_asking_first_says_what_would_go(self, help, tool, note):
        said = answer(tool(help, "delete_record", model="help.note", pk=note.pk))
        assert said["deleted"] is False
        assert Note.objects.filter(pk=note.pk).exists()

    def test_a_note_is_deleted(self, help, tool, note):
        said = answer(tool(help, "delete_record", model="help.note", pk=note.pk, confirm=True))
        assert said["deleted"] is True
        assert not Note.objects.filter(pk=note.pk).exists()


class TestReading:
    def test_somebody_who_may_open_the_page_reads_its_rows(self, help, tool, note):
        rows = answer(
            tool(
                help,
                "query_records",
                model="help.note",
                filters={"section": note.section.pk},
            )
        )
        assert [row["pk"] for row in rows["records"]] == [note.pk]

    def test_somebody_who_may_not_reads_none(self, person, connect, tool, note):
        token = connect(person("Promotions"))
        assert refusal(tool(token, "query_records", model="help.note"))

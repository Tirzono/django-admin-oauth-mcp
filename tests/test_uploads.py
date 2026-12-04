"""Pictures and files sent through a connector: the file itself, into the
admin's own form as if uploaded on its page. Never a link to fetch."""

from __future__ import annotations

import base64
import datetime as dt
import io
import os

import pytest
from PIL import Image

from django_admin_oauth_mcp import conf
from tests.apps.promotions.models import Promotion
from tests.apps.warehouses.models import Warehouse

from .conftest import answer, refusal, rpc

pytestmark = pytest.mark.django_db


def png(width: int = 800, height: int = 600) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), (230, 120, 20)).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def promotions(person, connect) -> str:
    return connect(person("Promotions"), scope="read write delete")


@pytest.fixture
def promotion(db) -> Promotion:
    day = dt.date(2026, 10, 31)
    warehouse = Warehouse.objects.create(name="North warehouse", address="Unit 1, Example Park")
    return Promotion.objects.create(
        warehouse=warehouse, title="Clearance", starts_on=day, ends_on=day
    )


def set_photo(tool, token, promotion, photo, **more):
    values = {"photo": photo, **more}
    return tool(
        token, "update_record", model="promotions.promotion", pk=promotion.pk, values=values
    )


class TestSendingTheFile:
    def test_a_photo_sent_as_base64_is_the_promotion_s_photo(self, tool, promotions, promotion):
        photo = {"base64": base64.b64encode(png()).decode(), "filename": "poster.png"}
        answer(set_photo(tool, promotions, promotion, photo))
        promotion.refresh_from_db()
        assert promotion.photo.name.startswith("promotions/poster")
        assert promotion.photo.name.endswith(".png")

    def test_a_data_url_is_taken_too(self, tool, promotions, promotion):
        photo = {"base64": "data:image/png;base64," + base64.b64encode(png()).decode()}
        answer(set_photo(tool, promotions, promotion, photo))
        promotion.refresh_from_db()
        assert promotion.photo.name.endswith(".png")  # Named by the type it came as.

    def test_a_picture_without_a_name_is_named_by_what_it_is(self, tool, promotions, promotion):
        answer(set_photo(tool, promotions, promotion, {"base64": base64.b64encode(png()).decode()}))
        promotion.refresh_from_db()
        assert promotion.photo.name.endswith(".png")

    def test_null_clears_the_file(self, tool, promotions, promotion):
        answer(set_photo(tool, promotions, promotion, {"base64": base64.b64encode(png()).decode()}))
        answer(set_photo(tool, promotions, promotion, None))
        promotion.refresh_from_db()
        assert not promotion.photo

    def test_a_file_too_big_is_refused(self, tool, promotions, promotion, settings):
        settings.DJANGO_ADMIN_OAUTH_MCP = {
            **settings.DJANGO_ADMIN_OAUTH_MCP,
            "MAX_UPLOAD_BYTES": 1024,
        }
        photo = {"base64": base64.b64encode(png()).decode(), "filename": "big.png"}
        assert "too big" in refusal(set_photo(tool, promotions, promotion, photo))

    def test_what_is_not_an_image_is_refused_by_the_form(self, tool, promotions, promotion):
        photo = {"base64": base64.b64encode(b"not a picture").decode(), "filename": "x.png"}
        said = refusal(set_photo(tool, promotions, promotion, photo))
        assert "photo" in said
        promotion.refresh_from_db()
        assert not promotion.photo

    def test_what_is_not_base64(self, tool, promotions, promotion):
        assert "not base64" in refusal(set_photo(tool, promotions, promotion, {"base64": "%%%"}))

    def test_a_file_is_an_object(self, tool, promotions, promotion):
        assert "is an object" in refusal(set_photo(tool, promotions, promotion, "poster.png"))

    def test_a_big_picture_fits_in_one_message(self, tool, promotions, promotion):
        # Bigger than a form's limit for a request's body, as a phone's photo is.
        noise = Image.frombytes("RGB", (1200, 1200), os.urandom(1200 * 1200 * 3))
        out = io.BytesIO()
        noise.save(out, "PNG")
        photo = {"base64": base64.b64encode(out.getvalue()).decode(), "filename": "big.png"}
        assert len(photo["base64"]) > 2_621_440
        answer(set_photo(tool, promotions, promotion, photo))
        promotion.refresh_from_db()
        assert promotion.photo

    def test_describe_form_says_how_to_send_one(self, tool, promotions, promotion):
        described = answer(
            tool(promotions, "describe_form", model="promotions.promotion", pk=promotion.pk)
        )
        photo = next(field for field in described["fields"] if field["name"] == "photo")
        assert "base64" in photo["send"]


def test_a_link_is_never_fetched(tool, promotions, promotion, monkeypatch):
    import socket

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: pytest.fail("looked it up"))
    said = refusal(
        set_photo(tool, promotions, promotion, {"url": "https://example.org/poster.png"})
    )
    assert "not a link" in said
    promotion.refresh_from_db()
    assert not promotion.photo


def test_a_message_too_big_is_refused(promotions):
    huge = "x" * (conf.max_message_bytes() + 10)
    response = rpc(promotions, "tools/call", {"name": "list_models", "arguments": {"x": huge}})
    assert response.status_code == 413

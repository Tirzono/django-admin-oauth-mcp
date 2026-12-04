"""A picture or a file a client sends, as the admin's form would receive it.

A client sends a file field the file itself, ``{"base64": ...,
"filename": "poster.png"}``, or a data URL. It becomes an upload in the
form's files, which the admin's own field and ``save_model`` then check and
keep as they would one uploaded on its page.

Never a link for the server to fetch: that would have the server make requests
wherever a client says, and is deliberately not offered.
"""

from __future__ import annotations

import base64
import binascii
import io
import mimetypes
import posixpath
from typing import Any

from django.core.files.uploadedfile import SimpleUploadedFile

from django_admin_oauth_mcp import conf
from django_admin_oauth_mcp.queries import Refused

try:
    from PIL import Image
except ImportError:  # pragma: no cover - Pillow is optional
    Image = None  # type: ignore[assignment]

HOW = 'Send a file as {"base64": "...", "filename": "poster.png"}: the file itself, not a link.'


def upload(value: Any) -> SimpleUploadedFile:
    """What a client sent for a file field, as an uploaded file."""
    if not isinstance(value, dict):
        raise Refused(f"A file is an object, not {type(value).__name__}. {HOW}")
    if isinstance(value.get("base64"), str):
        data, content_type = _decoded(value["base64"])
        filename = value.get("filename")
        name = filename if isinstance(filename, str) else ""
    else:
        raise Refused(HOW)
    if len(data) > conf.max_upload_bytes():
        raise Refused(_too_big())
    name = _named(posixpath.basename(name) or "upload", content_type, data)
    content_type = mimetypes.guess_type(name)[0] or content_type or "application/octet-stream"
    return SimpleUploadedFile(name, data, content_type)


def _named(name: str, content_type: str, data: bytes) -> str:
    """[name] with an extension, which the admin's fields check: from the
    type it came as, or else what the bytes are, if they are a picture."""
    if mimetypes.guess_type(name)[0]:
        return name
    extension = mimetypes.guess_extension(content_type) if content_type else None
    if extension is None and Image is not None:
        try:
            with Image.open(io.BytesIO(data)) as image:
                extension = f".{(image.format or '').lower()}" if image.format else None
        except (OSError, Image.DecompressionBombError):
            extension = None
    return name + (extension or "")


def _decoded(text: str) -> tuple[bytes, str]:
    """base64, or a data URL, as its bytes and the type it says it is."""
    content_type = ""
    payload = text
    if text.startswith("data:"):
        header, _, payload = text.partition(",")
        content_type = header.removeprefix("data:").partition(";")[0]
    if len(payload) > conf.max_upload_bytes() * 4 // 3 + 4:
        raise Refused(_too_big())
    try:
        return base64.b64decode(payload, validate=True), content_type
    except (binascii.Error, ValueError):
        raise Refused("base64 is not base64.") from None


def _too_big() -> str:
    return f"That file is too big: keep it under {conf.max_upload_bytes() // 1024 // 1024} MB."

"""The Model Context Protocol, as much of it as a server of tools needs.

JSON-RPC 2.0 messages, one per HTTP request, answered with one JSON object,
in either of the protocol's two eras:

* **2026-07-28**, where every request carries its own protocol version and
  client capabilities in ``params._meta``, mirrors its version, method and
  tool in HTTP headers, and a client learns what the server is with
  ``server/discover``. There is no handshake and no session.
* **2025-03-26 to 2025-11-25**, which open with an ``initialize`` handshake
  and name the version agreed in the ``MCP-Protocol-Version`` header after.
  Served here without the event streams and sessions those versions leave
  optional, so a request needs nothing kept from the one before it.

A request is told apart the way the official SDK tells it: a version header
naming one of the handshake versions, or none at all, is the older era;
anything else is the newer one, whose checks then say what is wrong with it.

What each message may contain, and what each answer must, is ``mcp-types``'s
-- the protocol's own schema, per version, as the official SDK uses it -- so
a request is checked against the version it names, and an answer is shaped
for it. Only the dispatch is this package's: which methods there are, and the tools.
The SDK itself needs an asynchronous server to run in, and this one is not.

https://modelcontextprotocol.io/specification/2026-07-28
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import structlog
from django.core.exceptions import FieldError, ValidationError
from django.db import DatabaseError
from django.http import HttpRequest
from mcp_types import (
    CLIENT_CAPABILITIES_META_KEY,
    PROTOCOL_VERSION_META_KEY,
    UnsupportedProtocolVersionErrorData,
)
from mcp_types import methods as schema
from mcp_types.jsonrpc import (
    HEADER_MISMATCH,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    UNSUPPORTED_PROTOCOL_VERSION,
    ErrorData,
    JSONRPCError,
    JSONRPCRequest,
    JSONRPCResponse,
)
from pydantic import ValidationError as SchemaError

from django_admin_oauth_mcp import conf, queries, rules
from django_admin_oauth_mcp.queries import Refused
from django_admin_oauth_mcp.tools import TOOLS, offered

logger = structlog.get_logger(__name__)

#: The versions with a handshake that this server speaks: the ones with the
#: Streamable HTTP transport. Oldest first.
HANDSHAKE_VERSIONS = ("2025-03-26", "2025-06-18", "2025-11-25")
#: The versions without one. A version is added here when this module serves
#: it, not when mcp-types learns of it.
MODERN_VERSIONS = ("2026-07-28",)
LATEST_HANDSHAKE_VERSION = HANDSHAKE_VERSIONS[-1]
#: What a request without a version header is taken to speak (the 2025-06-18
#: specification's rule, for clients that predate the header).
DEFAULT_VERSION = "2025-03-26"

#: The HTTP status of an error in the 2026-07-28 era; any other is 200.
ERROR_STATUS = {
    PARSE_ERROR: 400,
    INVALID_REQUEST: 400,
    INVALID_PARAMS: 400,
    HEADER_MISMATCH: 400,
    UNSUPPORTED_PROTOCOL_VERSION: 400,
    METHOD_NOT_FOUND: 404,
}

#: How long a client may keep the list of tools, and what the server is,
#: before asking again. What the server is is the same for everybody; the
#: tools are the ones the token was given, so only its client keeps them.
CACHE_MS = 10 * 60 * 1000

SERVER_INFO_META_KEY = "io.modelcontextprotocol/serverInfo"
VERSION_HEADER = "MCP-Protocol-Version"
METHOD_HEADER = "Mcp-Method"
NAME_HEADER = "Mcp-Name"

#: A header value too awkward for HTTP, as a client wraps it.
_BASE64 = re.compile(r"^=\?base64\?(?P<payload>.*)\?=$")


@dataclass(frozen=True)
class Answer:
    """What to send back: an HTTP status, and a JSON-RPC message or nothing."""

    status: int
    body: dict[str, Any] | None = None


def error(message_id: Any, code: int, text: str, data: Any = None) -> dict[str, Any]:
    reply = JSONRPCError(
        jsonrpc="2.0", id=message_id, error=ErrorData(code=code, message=text, data=data)
    )
    return reply.model_dump(mode="json", exclude_none=True) | {"id": message_id}


def _failed(message_id: Any, code: int, text: str, *, modern: bool, data: Any = None) -> Answer:
    status = ERROR_STATUS.get(code, 200) if modern else 200
    return Answer(status, error(message_id, code, text, data))


def _server_info() -> dict[str, str]:
    return {"name": conf.name(), "title": conf.title(), "version": conf.version()}


def answer(request: HttpRequest, message: Any, headers: Mapping[str, str]) -> Answer:
    """What to send back for [message], which came with [headers]."""
    if not isinstance(message, dict):
        return Answer(400, error(None, INVALID_REQUEST, "Not a JSON-RPC 2.0 message."))
    if "method" not in message or "id" not in message:
        # A notification -- notifications/initialized -- or a response: neither
        # era has one this server acts on, so each is only acknowledged.
        if message.get("jsonrpc") != "2.0":
            return Answer(400, error(None, INVALID_REQUEST, "Not a JSON-RPC 2.0 message."))
        return Answer(202)
    try:
        envelope = JSONRPCRequest.model_validate(message)
    except SchemaError:
        return Answer(400, error(message.get("id"), INVALID_REQUEST, "Not a JSON-RPC 2.0 request."))
    version = headers.get(VERSION_HEADER)
    if version is not None and version not in HANDSHAKE_VERSIONS:
        return _modern(request, envelope, headers)
    return _handshake(request, envelope, version)


def _handshake(request: HttpRequest, envelope: JSONRPCRequest, version: str | None) -> Answer:
    """A request in the era of the initialize handshake."""
    method, params = envelope.method, envelope.params
    if method == "initialize":
        asked = (params or {}).get("protocolVersion")
        version = asked if asked in HANDSHAKE_VERSIONS else LATEST_HANDSHAKE_VERSION
    version = version or DEFAULT_VERSION
    try:
        schema.parse_client_request(method, version, params)
    except KeyError:
        return _failed(envelope.id, METHOD_NOT_FOUND, f"No method {method!r}.", modern=False)
    except SchemaError as exc:
        return _failed(envelope.id, INVALID_PARAMS, _first(exc), modern=False)
    if method == "initialize":
        result: dict[str, Any] = {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": _server_info(),
            "instructions": conf.instructions(),
        }
    elif method == "ping":
        result = {}
    else:
        dispatched = _dispatch(request, envelope)
        if isinstance(dispatched, Answer):
            return dispatched
        result = dispatched
    return _result(envelope.id, method, version, result)


def _modern(request: HttpRequest, envelope: JSONRPCRequest, headers: Mapping[str, str]) -> Answer:
    """A request in the 2026-07-28 era, after its checks, in the
    specification's order: the envelope in ``_meta``, the headers agreeing
    with the body, then a version this server speaks."""
    method, params = envelope.method, envelope.params or {}
    meta = params.get("_meta")
    missing = [
        key
        for key in (PROTOCOL_VERSION_META_KEY, CLIENT_CAPABILITIES_META_KEY)
        if not isinstance(meta, dict) or key not in meta
    ]
    if missing:
        return _failed(
            envelope.id,
            INVALID_PARAMS,
            f"params._meta is missing {', '.join(missing)}.",
            modern=True,
        )
    assert isinstance(meta, dict)
    version = meta[PROTOCOL_VERSION_META_KEY]
    if headers.get(VERSION_HEADER) != version:
        return _failed(
            envelope.id, HEADER_MISMATCH, f"{VERSION_HEADER} is not params._meta's.", modern=True
        )
    if headers.get(METHOD_HEADER) != method:
        return _failed(
            envelope.id, HEADER_MISMATCH, f"{METHOD_HEADER} is not the method.", modern=True
        )
    if method == "tools/call" and params.get("name") is not None:
        if _decoded(headers.get(NAME_HEADER)) != params["name"]:
            return _failed(
                envelope.id, HEADER_MISMATCH, f"{NAME_HEADER} is not the tool.", modern=True
            )
    if version not in MODERN_VERSIONS:
        supported = UnsupportedProtocolVersionErrorData(
            supported=list(MODERN_VERSIONS), requested=str(version)
        )
        return _failed(
            envelope.id,
            UNSUPPORTED_PROTOCOL_VERSION,
            "Unsupported protocol version",
            modern=True,
            data=supported.model_dump(mode="json"),
        )
    try:
        schema.parse_client_request(method, version, params)
    except KeyError:
        return _failed(envelope.id, METHOD_NOT_FOUND, f"No method {method!r}.", modern=True)
    except SchemaError as exc:
        return _failed(envelope.id, INVALID_PARAMS, _first(exc), modern=True)
    if method == "server/discover":
        result: dict[str, Any] = {
            "supportedVersions": [*MODERN_VERSIONS, *reversed(HANDSHAKE_VERSIONS)],
            "capabilities": {"tools": {"listChanged": False}},
            "instructions": conf.instructions(),
            "cacheScope": "public",
            "ttlMs": CACHE_MS,
        }
    else:
        dispatched = _dispatch(request, envelope)
        if isinstance(dispatched, Answer):
            return dispatched
        result = dispatched
        if method == "tools/list":
            result |= {"cacheScope": "private", "ttlMs": CACHE_MS}
    result |= {"resultType": "complete", "_meta": {SERVER_INFO_META_KEY: _server_info()}}
    return _result(envelope.id, method, version, result)


def _dispatch(request: HttpRequest, envelope: JSONRPCRequest) -> dict[str, Any] | Answer:
    """The two methods both eras share; anything else this server does not offer."""
    params = envelope.params or {}
    given = rules.leave(request)
    if envelope.method == "tools/list":
        return {"tools": [tool.listing() for tool in offered(given)]}
    if envelope.method == "tools/call":
        name = params["name"]  # The schema has seen that there is one, a string.
        if name not in TOOLS:
            return Answer(200, error(envelope.id, INVALID_PARAMS, f"No tool {name!r}."))
        if not given.allows_any(TOOLS[name].scope):
            return _tool_error(
                f"{name} was not allowed in any section when {conf.title()} was connected. "
                "Connect it again, and tick what it may do, to use it."
            )
        return _call(request, name, params.get("arguments") or {})
    return Answer(200, error(envelope.id, METHOD_NOT_FOUND, f"No method {envelope.method!r}."))


def _result(message_id: Any, method: str, version: str, result: dict[str, Any]) -> Answer:
    """[result], shaped for [version] by its schema, which raises on an
    answer that version does not allow: a mistake here, not the client's."""
    shaped = schema.serialize_server_result(method, version, result)
    reply = JSONRPCResponse(jsonrpc="2.0", id=message_id, result=shaped)
    return Answer(200, reply.model_dump(mode="json"))


def _first(exc: SchemaError) -> str:
    problem = exc.errors()[0]
    where = ".".join(str(part) for part in problem["loc"])
    return f"{where}: {problem['msg']}"


def _decoded(value: str | None) -> str | None:
    """A header's value, unwrapped from base64 if the client wrapped it;
    None for one that does not decode, which then matches nothing."""
    if value is None or (wrapped := _BASE64.fullmatch(value)) is None:
        return value
    try:
        return base64.b64decode(wrapped["payload"], validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return None


def _call(request: HttpRequest, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """A tool's answer, or what went wrong as a tool error, which the model
    reads and can put right -- not a protocol error, which it never sees."""
    # Which tool and which model, never the filters: they can be about people.
    logger.info(
        "connector tool called", user=request.user.pk, tool=name, model=arguments.get("model")
    )
    tool = TOOLS[name]
    try:
        # A tool that writes opens its own transaction, as a service does.
        with contextlib.nullcontext() if tool.writes else queries.read_only():
            structured = tool.run(request, arguments)
    except Refused as refusal:
        return _tool_error(str(refusal))
    except (FieldError, ValidationError, ValueError, TypeError) as exc:
        return _tool_error(f"That cannot be asked: {exc}")
    except DatabaseError:
        logger.warning("connector query failed", user=request.user.pk, tool=name, exc_info=True)
        return _tool_error(
            "The database could not answer that: a value of the wrong type for its field, "
            "or a question that took too long."
        )
    return {
        "content": [{"type": "text", "text": json.dumps(structured, ensure_ascii=False)}],
        "structuredContent": structured,
        "isError": False,
    }


def _tool_error(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}

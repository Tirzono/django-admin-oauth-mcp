"""The Model Context Protocol, over /mcp: one JSON-RPC message per request,
in either era -- the initialize handshake (2025) and the per-request
envelope (2026-07-28) -- and every answer as the protocol's schema has it."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest
from django.test import Client
from mcp_types import methods as schema
from mcp_types.version import KNOWN_PROTOCOL_VERSIONS

from django_admin_oauth_mcp import protocol
from tests.conftest import rpc

pytestmark = pytest.mark.django_db

MODERN = "2026-07-28"
CLIENT = {"name": "claude", "version": "1"}


@pytest.fixture
def token(person, connect) -> str:
    return connect(person("Promotions"))


def post(token: str, body: str, **headers: str):
    return Client().post(
        "/mcp",
        body,
        content_type="application/json",
        headers={"Authorization": f"Bearer {token}", **headers},
    )


def modern(
    token: str,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    version: str = MODERN,
    headers: dict[str, str] | None = None,
    meta: dict[str, Any] | None = None,
):
    """A 2026-07-28 request, as a client sends one: the envelope in _meta,
    and the headers mirroring it."""
    params = dict(params or {})
    params["_meta"] = (
        {
            "io.modelcontextprotocol/protocolVersion": version,
            "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": CLIENT,
        }
        if meta is None
        else meta
    )
    sent = {"MCP-Protocol-Version": version, "Mcp-Method": method}
    if method == "tools/call":
        sent["Mcp-Name"] = params.get("name", "")
    return rpc(token, method, params, headers=sent | (headers or {}))


def test_every_version_served_is_one_the_protocol_has():
    assert set(protocol.HANDSHAKE_VERSIONS + protocol.MODERN_VERSIONS) <= set(
        KNOWN_PROTOCOL_VERSIONS
    )


class TestTheHandshake:
    def test_initialize_agrees_the_version_the_client_asks_for(self, token):
        result = rpc(
            token,
            "initialize",
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": CLIENT},
        ).json()["result"]
        assert result["protocolVersion"] == "2025-06-18"
        assert result["capabilities"] == {"tools": {"listChanged": False}}
        assert result["serverInfo"]["name"] == "tests"
        assert "list_models" in result["instructions"]

    def test_initialize_offers_the_newest_for_a_version_it_does_not_know(self, token):
        result = rpc(
            token,
            "initialize",
            {"protocolVersion": "1999-01-01", "capabilities": {}, "clientInfo": CLIENT},
        ).json()["result"]
        assert result["protocolVersion"] == protocol.LATEST_HANDSHAKE_VERSION

    def test_initialize_is_checked_against_the_schema(self, token):
        response = rpc(token, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {}})
        assert response.json()["error"]["code"] == -32602
        assert "clientInfo" in response.json()["error"]["message"]

    def test_a_notification_is_only_acknowledged(self, token):
        response = post(
            token, json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        )
        assert response.status_code == 202
        assert response.content == b""

    def test_ping(self, token):
        assert rpc(token, "ping").json() == {"jsonrpc": "2.0", "id": 1, "result": {}}

    def test_every_tool_is_listed_and_says_it_only_reads(self, token):
        tools = rpc(token, "tools/list").json()["result"]["tools"]
        assert {tool["name"] for tool in tools} == {
            "list_models",
            "describe_model",
            "query_records",
            "get_record",
            "count_records",
        }
        for tool in tools:
            assert tool["inputSchema"]["type"] == "object"
            assert tool["annotations"]["readOnlyHint"] is True
            assert tool["annotations"]["destructiveHint"] is False

    def test_a_method_of_the_protocol_this_server_does_not_offer(self, token):
        assert rpc(token, "resources/list").json()["error"]["code"] == -32601

    def test_a_method_that_is_not_the_protocol_s(self, token):
        assert rpc(token, "tables/drop").json()["error"]["code"] == -32601

    def test_a_method_from_the_other_era(self, token):
        assert rpc(token, "server/discover").json()["error"]["code"] == -32601

    def test_an_unknown_tool_is_an_error(self, token):
        response = rpc(token, "tools/call", {"name": "drop_tables", "arguments": {}})
        assert response.json()["error"]["code"] == -32602

    def test_a_tool_name_that_is_not_a_name_is_an_error(self, token):
        response = rpc(token, "tools/call", {"name": ["list_models"], "arguments": {}})
        assert response.json()["error"]["code"] == -32602

    def test_arguments_that_are_not_an_object_are_an_error(self, token):
        response = rpc(token, "tools/call", {"name": "list_models", "arguments": ["x"]})
        assert response.json()["error"]["code"] == -32602

    def test_a_tool_s_mistake_is_a_result_the_model_can_read(self, token):
        result = rpc(token, "tools/call", {"name": "describe_model", "arguments": {}}).json()
        assert result["result"]["isError"] is True
        assert "model is required" in result["result"]["content"][0]["text"]

    def test_the_version_header_names_the_schema(self, token):
        response = rpc(token, "ping", headers={"MCP-Protocol-Version": "2025-06-18"})
        assert response.status_code == 200

    def test_a_version_it_does_not_speak_is_refused(self, token):
        response = rpc(token, "ping", headers={"MCP-Protocol-Version": "1999-01-01"})
        assert response.status_code == 400


class TestTheEnvelope:
    """2026-07-28: no handshake, and every request says what it is."""

    def test_discover_says_what_the_server_is(self, token):
        response = modern(token, "server/discover")
        assert response.status_code == 200
        result = response.json()["result"]
        assert result["supportedVersions"][0] == MODERN
        assert set(protocol.HANDSHAKE_VERSIONS) <= set(result["supportedVersions"])
        assert result["capabilities"] == {"tools": {"listChanged": False}}
        assert result["resultType"] == "complete"
        assert result["cacheScope"] == "public"
        assert result["ttlMs"] > 0
        assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "tests"

    def test_the_tools_are_listed(self, token):
        result = modern(token, "tools/list").json()["result"]
        assert len(result["tools"]) == 5
        assert result["resultType"] == "complete"
        # The ones this token was given: only its client may keep them.
        assert result["cacheScope"] == "private"

    def test_a_tool_is_called(self, token):
        result = modern(token, "tools/call", {"name": "list_models", "arguments": {}}).json()
        assert result["result"]["resultType"] == "complete"
        assert result["result"]["isError"] is False
        assert result["result"]["structuredContent"]["models"]

    def test_a_tool_whose_name_had_to_be_wrapped(self, token):
        wrapped = "=?base64?" + base64.b64encode(b"list_models").decode() + "?="
        response = modern(
            token,
            "tools/call",
            {"name": "list_models", "arguments": {}},
            headers={"Mcp-Name": wrapped},
        )
        assert response.status_code == 200

    def test_there_is_no_ping_or_handshake_in_this_era(self, token):
        for method in ("ping", "initialize"):
            response = modern(token, method)
            assert response.status_code == 404
            assert response.json()["error"]["code"] == -32601

    def test_a_request_without_its_envelope_is_refused(self, token):
        response = modern(token, "tools/list", meta={})
        assert response.status_code == 400
        assert response.json()["error"]["code"] == -32602

    @pytest.mark.parametrize(
        "headers",
        [
            {"MCP-Protocol-Version": "2026-01-01"},
            {"Mcp-Method": "tools/list"},
            {"Mcp-Name": "count_records"},
        ],
    )
    def test_headers_that_disagree_with_the_body_are_refused(self, token, headers):
        response = modern(
            token, "tools/call", {"name": "list_models", "arguments": {}}, headers=headers
        )
        assert response.status_code == 400
        assert response.json()["error"]["code"] == -32020

    def test_a_version_of_this_era_it_does_not_speak_is_refused_with_what_it_does(self, token):
        response = modern(token, "tools/list", version="2027-01-01")
        assert response.status_code == 400
        error = response.json()["error"]
        assert error["code"] == -32022
        assert error["data"] == {"supported": [MODERN], "requested": "2027-01-01"}

    def test_a_request_that_breaks_the_schema_is_refused(self, token):
        response = modern(token, "tools/call", {"name": "list_models", "arguments": ["x"]})
        assert response.status_code == 400
        assert response.json()["error"]["code"] == -32602

    def test_a_notification_is_only_acknowledged(self, token):
        body = json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}})
        assert post(token, body, **{"MCP-Protocol-Version": MODERN}).status_code == 202


@pytest.mark.parametrize("version", [*protocol.HANDSHAKE_VERSIONS, *protocol.MODERN_VERSIONS])
def test_every_answer_is_what_its_version_s_schema_allows(token, version):
    """Each result read back against the schema of the version it answers."""
    send = (
        (lambda method, params=None: modern(token, method, params, version=version))
        if version in protocol.MODERN_VERSIONS
        else (
            lambda method, params=None: rpc(
                token, method, params, headers={"MCP-Protocol-Version": version}
            )
        )
    )
    calls = [
        ("tools/list", None),
        ("tools/call", {"name": "list_models", "arguments": {}}),
        ("tools/call", {"name": "describe_model", "arguments": {"model": "promotions.promotion"}}),
        ("tools/call", {"name": "describe_model", "arguments": {}}),
    ]
    if version in protocol.MODERN_VERSIONS:
        calls.append(("server/discover", None))
    for method, params in calls:
        result = send(method, params).json()["result"]
        schema.validate_server_result(method, version, result)


class TestTransport:
    def test_a_response_from_the_client_is_only_acknowledged(self, token):
        assert post(token, json.dumps({"jsonrpc": "2.0", "id": 7, "result": {}})).status_code == 202

    def test_a_batch_is_refused(self, token):
        message = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        response = post(token, json.dumps([message, message]))
        assert response.status_code == 400
        assert response.json()["error"]["code"] == -32600

    def test_something_that_is_not_json_is_refused(self, token):
        response = post(token, "{not json")
        assert response.status_code == 400
        assert response.json()["error"]["code"] == -32700

    def test_something_that_is_not_json_rpc_is_refused(self, token):
        response = post(token, json.dumps({"id": 1, "method": "ping"}))
        assert response.status_code == 400
        assert response.json()["error"]["code"] == -32600

    def test_there_is_no_stream_to_open(self, token):
        response = Client().get("/mcp", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 405
        assert response["Allow"] == "POST"

    def test_a_page_on_another_site_is_refused(self, token):
        response = rpc(token, "ping", headers={"Origin": "https://evil.example.org"})
        assert response.status_code == 403

    def test_a_page_on_this_site_or_an_allowed_origin_is_not(self, token, settings):
        assert rpc(token, "ping", headers={"Origin": "http://testserver"}).status_code == 200
        settings.CORS_ALLOWED_ORIGINS = ["https://app.example.com"]
        response = rpc(token, "ping", headers={"Origin": "https://app.example.com"})
        assert response.status_code == 200

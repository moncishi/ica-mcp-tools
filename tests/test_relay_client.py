"""Tests for the built-in dc-cloudflare-server bridge client."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from mcp_tools.config import AppConfig, load_config
from mcp_tools.relay_client import (
    MAX_CHUNK_DATA_BYTES,
    RPC_ERR_LOCAL_MCP,
    ChunkAssembler,
    RelayClient,
    _build_connect_headers,
    _build_connect_url,
    encode_with_chunking,
)

BRIDGE_CFG = {
    "relay_enabled": True,
    "relay_worker_url": "wss://dc.monci.top/device/connect",
    "relay_token": "device-secret-token",
    "relay_name": "ica-pc1",
    "relay_local_url": "http://127.0.0.1:3456/mcp",
    "relay_local_token": "local-token",
}


class FakeWS:
    """In-memory WebSocket: records every sent frame."""

    def __init__(self) -> None:
        self.raw_sent: list[str] = []

    @property
    def sent(self) -> list[dict]:
        return [json.loads(r) for r in self.raw_sent if r.startswith("{")]

    async def send(self, raw: str) -> None:
        self.raw_sent.append(raw)


def make_client(handler, **overrides) -> RelayClient:
    cfg = {**BRIDGE_CFG, **overrides}
    client = RelayClient(AppConfig(**cfg))
    client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


class TestBridgeConfigAndConnect:
    def test_defaults(self):
        cfg = AppConfig()
        assert cfg.relay_enabled is False
        assert cfg.relay_worker_url == ""
        assert cfg.relay_token == ""
        assert cfg.relay_local_url == "http://127.0.0.1:3456/mcp"
        assert cfg.relay_local_token == ""

    def test_load_fields(self, tmp_path):
        config_file = tmp_path / "cfg.json"
        config_file.write_text(json.dumps(BRIDGE_CFG))
        cfg = load_config(str(config_file))
        assert cfg.relay_enabled is True
        assert cfg.relay_worker_url == "wss://dc.monci.top/device/connect"
        assert cfg.relay_token == "device-secret-token"
        assert cfg.relay_name == "ica-pc1"
        assert cfg.relay_local_token == "local-token"

    def test_connect_url_appends_device_id(self):
        cfg = AppConfig(**BRIDGE_CFG)
        assert _build_connect_url(cfg) == "wss://dc.monci.top/device/connect?deviceId=ica-pc1"

    def test_connect_url_defaults_to_default_device(self):
        cfg = AppConfig(**{**BRIDGE_CFG, "relay_name": ""})
        assert _build_connect_url(cfg) == "wss://dc.monci.top/device/connect?deviceId=default"

    def test_connect_url_preserves_explicit_device_id(self):
        cfg = AppConfig(
            **{
                **BRIDGE_CFG,
                "relay_worker_url": "wss://dc.monci.top/device/connect?deviceId=custom",
            }
        )
        assert _build_connect_url(cfg) == "wss://dc.monci.top/device/connect?deviceId=custom"

    def test_connect_headers_bearer_only(self):
        cfg = AppConfig(**BRIDGE_CFG)
        assert _build_connect_headers(cfg) == {"Authorization": "Bearer device-secret-token"}


class TestChunkingProtocol:
    def test_small_message_single_frame(self):
        msg = {"type": "rpc_response", "reqId": "1", "result": {"ok": True}}
        frames = encode_with_chunking(msg)
        assert len(frames) == 1
        assembler = ChunkAssembler()
        assert assembler.push_frame(frames[0]) == msg

    def test_large_message_splits_and_reassembles_out_of_order(self):
        big = {
            "type": "rpc_response",
            "reqId": "big-1",
            "result": {"text": "A" * (1_100 * 1024)},
        }
        frames = encode_with_chunking(big, transfer_id="t-1")
        assert len(frames) == 2
        for raw in frames:
            frame = json.loads(raw)
            assert frame["type"] == "chunk"
            assert frame["transferId"] == "t-1"
            assert len(frame["data"].encode("utf-8")) <= MAX_CHUNK_DATA_BYTES

        assembler = ChunkAssembler()
        assert assembler.push_frame(frames[1]) is None
        assert assembler.push_frame(frames[0]) == big


class TestHelloAndRpcDispatch:
    async def test_send_hello_uses_local_initialize(self):
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            assert body["method"] == "initialize"
            assert request.headers["x-mcp-token"] == "local-token"
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "serverInfo": {"name": "ica-mcp-tools", "version": "0.0.8"},
                        "capabilities": {"tools": {"listChanged": False}},
                    },
                },
            )

        client = make_client(handler)
        ws = FakeWS()
        try:
            await client._send_hello(ws)
        finally:
            await client._http.aclose()

        assert len(ws.sent) == 1
        hello = ws.sent[0]
        assert hello["type"] == "hello"
        assert hello["deviceId"] == "ica-pc1"
        assert hello["serverInfo"] == {"name": "ica-mcp-tools", "version": "0.0.8"}
        assert hello["capabilities"] == {"tools": {"listChanged": False}}

    async def test_rpc_request_json_response_and_headers(self):
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            seen["headers"] = dict(request.headers)
            seen["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "ssh_connect"}]}},
            )

        client = make_client(handler)
        ws = FakeWS()
        try:
            await client._handle_rpc_request(
                ws,
                {
                    "type": "rpc_request",
                    "reqId": "req-1",
                    "method": "tools/list",
                    "params": {},
                    "meta": {"clientId": "claude-code"},
                },
            )
        finally:
            await client._http.aclose()

        assert seen["url"] == "http://127.0.0.1:3456/mcp"
        assert seen["headers"]["x-mcp-token"] == "local-token"
        assert seen["headers"]["x-client-id"] == "claude-code"
        assert seen["body"]["method"] == "tools/list"
        assert ws.sent == [
            {
                "type": "rpc_response",
                "reqId": "req-1",
                "result": {"tools": [{"name": "ssh_connect"}]},
            }
        ]

    async def test_rpc_request_sse_response(self):
        sse_body = (
            "event: message\n"
            'data: {"jsonrpc":"2.0","id":1,"result":{"content":[{"type":"text","text":"ok"}]}}\n\n'
        )

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                content=sse_body.encode("utf-8"),
                headers={"content-type": "text/event-stream"},
            )

        client = make_client(handler)
        ws = FakeWS()
        try:
            await client._handle_rpc_request(
                ws,
                {
                    "type": "rpc_request",
                    "reqId": "req-sse",
                    "method": "tools/call",
                    "params": {"name": "serial_status", "arguments": {}},
                },
            )
        finally:
            await client._http.aclose()

        assert ws.sent == [
            {
                "type": "rpc_response",
                "reqId": "req-sse",
                "result": {"content": [{"type": "text", "text": "ok"}]},
            }
        ]

    async def test_rpc_request_local_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        client = make_client(handler)
        ws = FakeWS()
        try:
            await client._handle_rpc_request(
                ws,
                {"type": "rpc_request", "reqId": "req-err", "method": "tools/list"},
            )
        finally:
            await client._http.aclose()

        assert len(ws.sent) == 1
        assert ws.sent[0]["type"] == "rpc_response"
        assert ws.sent[0]["reqId"] == "req-err"
        assert ws.sent[0]["error"]["code"] == RPC_ERR_LOCAL_MCP
        assert "connection refused" in ws.sent[0]["error"]["message"]

    async def test_dispatch_otp_challenge_and_rpc_cancel(self):
        client = make_client(lambda req: httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {}}))
        ws = FakeWS()
        try:
            await client._dispatch(
                ws,
                json.dumps(
                    {
                        "type": "otp_challenge",
                        "challengeId": "c1",
                        "otp": "123456",
                        "clientName": "Claude",
                        "clientId": "cid",
                        "requesterIp": "1.2.3.4",
                        "expiresInSec": 180,
                    }
                ),
            )
            assert ws.sent[0]["type"] == "otp_ack"
            assert ws.sent[0]["challengeId"] == "c1"

            dummy = asyncio.create_task(asyncio.sleep(10))
            client._inflight["req-cancel"] = dummy
            await client._dispatch(
                ws,
                json.dumps({"type": "rpc_cancel", "reqId": "req-cancel", "reason": "timeout"}),
            )
            await asyncio.sleep(0)
            assert dummy.cancelled()
        finally:
            await client._http.aclose()
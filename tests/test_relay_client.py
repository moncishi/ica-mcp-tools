"""Tests for the outbound relay client (WS tunnel → local FastMCP)."""

from __future__ import annotations

import asyncio
import base64
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from mcp_tools.config import AppConfig, load_config
from mcp_tools.relay_client import CHUNK_BYTES, RelayClient, _build_connect_headers

RELAY_CFG = {
    "relay_enabled": True,
    "relay_worker_url": "wss://testpc-relay.example.workers.dev/relay",
    "relay_token": "relay-token",
    "relay_local_url": "http://127.0.0.1:3456/mcp",
    "relay_local_token": "local-token",
}


class FakeWS:
    """In-memory WebSocket: records every JSON message sent."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


def make_client(handler) -> RelayClient:
    client = RelayClient(AppConfig(**RELAY_CFG))
    client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


REQUEST_MSG = {
    "type": "http_request",
    "id": "r1",
    "method": "POST",
    "path": "/mcp",
    "headers": {"content-type": "application/json"},
    "body": base64.b64encode(b'{"jsonrpc":"2.0"}').decode(),
}


class TestRelayConfig:
    def test_defaults(self):
        cfg = AppConfig()
        assert cfg.relay_enabled is False
        assert cfg.relay_worker_url == ""
        assert cfg.relay_token == ""
        assert cfg.relay_local_url == "http://127.0.0.1:3456/mcp"
        assert cfg.relay_local_token == ""

    def test_load_relay_fields(self, tmp_path):
        config_file = tmp_path / "cfg.json"
        config_file.write_text(json.dumps(RELAY_CFG))

        cfg = load_config(str(config_file))

        assert cfg.relay_enabled is True
        assert cfg.relay_worker_url == RELAY_CFG["relay_worker_url"]
        assert cfg.relay_token == "relay-token"
        assert cfg.relay_local_token == "local-token"
        # 未设置的字段仍用默认值
        assert cfg.port == 3456


class TestConnectHeaders:
    def test_bearer_token_always_present(self):
        cfg = AppConfig(relay_enabled=True, relay_worker_url="wss://w/relay", relay_token="tok")
        headers = _build_connect_headers(cfg)
        assert headers == {"Authorization": "Bearer tok"}

    def test_testpc_header_when_named(self):
        cfg = AppConfig(
            relay_enabled=True,
            relay_worker_url="wss://w/relay",
            relay_token="tok",
            relay_name="testpc1",
        )
        headers = _build_connect_headers(cfg)
        assert headers == {"Authorization": "Bearer tok", "X-TestPC": "testpc1"}

    def test_invalid_relay_name_rejected(self):
        with pytest.raises(ValueError, match="relay_name"):
            AppConfig(relay_enabled=True, relay_name="bad/name")

    def test_too_long_relay_name_rejected(self):
        with pytest.raises(ValueError, match="relay_name"):
            AppConfig(relay_enabled=True, relay_name="a" * 65)

    def test_valid_relay_name_accepted(self):
        cfg = AppConfig(relay_enabled=True, relay_name="TestPC-2_alpha")
        assert cfg.relay_name == "TestPC-2_alpha"


class TestHandleRequest:
    async def test_forward_and_reply(self):
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["method"] = request.method
            seen["url"] = str(request.url)
            seen["headers"] = dict(request.headers)
            seen["body"] = request.content
            return httpx.Response(
                200,
                content=b'{"result": {"ok": 1}}',
                headers={"content-type": "application/json", "server": "test"},
            )

        client = make_client(handler)
        ws = FakeWS()
        try:
            await client._handle_request(ws, REQUEST_MSG)
        finally:
            await client._http.aclose()

        # 本地请求：URL/method/body/头原样转发，并附加本地 token
        assert seen["method"] == "POST"
        assert seen["url"] == "http://127.0.0.1:3456/mcp"
        assert seen["body"] == b'{"jsonrpc":"2.0"}'
        assert seen["headers"]["content-type"] == "application/json"
        assert seen["headers"]["x-mcp-token"] == "local-token"

        # 回传：响应头只保留白名单，body 分块
        assert ws.sent[0] == {
            "type": "http_response_start",
            "id": "r1",
            "status": 200,
            "headers": {"content-type": "application/json"},
        }
        assert ws.sent[-1] == {"type": "http_end", "id": "r1", "error": None}
        chunks = [m for m in ws.sent if m["type"] == "http_chunk"]
        assert len(chunks) == 1
        assert base64.b64decode(chunks[0]["data"]) == b'{"result": {"ok": 1}}'

    async def test_large_body_split_into_chunks(self):
        payload = b"x" * (150 * 1024)  # 150KB > 64KB 分块上限

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                content=payload,
                headers={"content-type": "text/event-stream"},
            )

        client = make_client(handler)
        ws = FakeWS()
        try:
            await client._handle_request(ws, REQUEST_MSG)
        finally:
            await client._http.aclose()

        chunks = [m for m in ws.sent if m["type"] == "http_chunk"]
        assert len(chunks) >= 3
        for m in chunks:
            assert len(base64.b64decode(m["data"])) <= CHUNK_BYTES
        assert b"".join(base64.b64decode(m["data"]) for m in chunks) == payload
        assert ws.sent[0]["headers"] == {"content-type": "text/event-stream"}

    async def test_no_local_token_when_unset(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert "x-mcp-token" not in request.headers
            return httpx.Response(200, content=b"ok")

        cfg = AppConfig(
            relay_enabled=True,
            relay_worker_url="wss://w/relay",
            relay_token="t",
            relay_local_url="http://127.0.0.1:3456/mcp",
            relay_local_token="",
        )
        client = RelayClient(cfg)
        client._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        ws = FakeWS()
        try:
            await client._handle_request(ws, REQUEST_MSG)
        finally:
            await client._http.aclose()
        assert ws.sent[-1] == {"type": "http_end", "id": "r1", "error": None}

    async def test_local_error_sends_end_error(self):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused", request=request)

        client = make_client(handler)
        ws = FakeWS()
        try:
            await client._handle_request(ws, REQUEST_MSG)
        finally:
            await client._http.aclose()

        assert len(ws.sent) == 1
        assert ws.sent[0]["type"] == "http_end"
        assert "connection refused" in ws.sent[0]["error"]

    async def test_preserves_request_path_and_query(self):
        seen_urls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_urls.append(str(request.url))
            return httpx.Response(200, content=b"ok")

        client = make_client(handler)
        ws = FakeWS()
        msg = {**REQUEST_MSG, "path": "/messages/?session_id=abc&x=1"}
        try:
            await client._handle_request(ws, msg)
            await client._handle_request(ws, {**REQUEST_MSG, "path": ""})
        finally:
            await client._http.aclose()

        assert seen_urls == [
            "http://127.0.0.1:3456/messages/?session_id=abc&x=1",
            "http://127.0.0.1:3456/mcp",
        ]

    async def test_rejects_protocol_relative_path(self):
        client = make_client(lambda req: httpx.Response(200, content=b"ok"))
        ws = FakeWS()
        try:
            await client._handle_request(ws, {**REQUEST_MSG, "path": "//evil.com/x"})
        finally:
            await client._http.aclose()

        assert len(ws.sent) == 1
        assert ws.sent[0]["type"] == "http_end"
        assert "Invalid relay path" in ws.sent[0]["error"]


class TestProtocolErrors:
    """坏 base64 / 坏 headers / 缺 id：统一异常闭环，不裸抛穿透。"""

    async def test_bad_base64_with_id_sends_http_end_error(self):
        client = make_client(lambda req: httpx.Response(200, content=b"ok"))
        ws = FakeWS()
        msg = {**REQUEST_MSG, "body": "%%%not-base64%%%"}
        try:
            await client._handle_request(ws, msg)
        finally:
            await client._http.aclose()

        assert len(ws.sent) == 1
        assert ws.sent[0]["type"] == "http_end"
        assert ws.sent[0]["id"] == "r1"
        assert ws.sent[0]["error"]

    async def test_bad_headers_with_id_sends_http_end_error(self):
        client = make_client(lambda req: httpx.Response(200, content=b"ok"))
        ws = FakeWS()
        msg = {**REQUEST_MSG, "headers": "not-a-dict"}
        try:
            await client._handle_request(ws, msg)
        finally:
            await client._http.aclose()

        assert len(ws.sent) == 1
        assert ws.sent[0]["type"] == "http_end"
        assert ws.sent[0]["id"] == "r1"
        assert ws.sent[0]["error"]

    async def test_bad_fields_without_valid_id_logs_and_drops(self, caplog):
        client = make_client(lambda req: httpx.Response(200, content=b"ok"))
        ws = FakeWS()
        for bad_id in (None, "", 123):
            msg = {**REQUEST_MSG, "id": bad_id, "body": "%%%bad%%%"}
            try:
                await client._handle_request(ws, msg)
            finally:
                await client._http.aclose()

        assert ws.sent == []
        assert "invalid fields" in caplog.text

    async def test_unparseable_json_logged_and_dropped(self, caplog):
        client = RelayClient(AppConfig(**RELAY_CFG))
        ws = FakeWS()
        await client._dispatch(ws, "{not json", set())
        assert ws.sent == []
        assert "unparseable" in caplog.text


class TestRunShutdown:
    """run() 取消/致命异常路径都必须关闭 httpx.AsyncClient。"""

    async def test_run_closes_http_client_on_cancel(self):
        client = RelayClient(AppConfig(**RELAY_CFG))
        client._http = AsyncMock()
        started = asyncio.Event()

        async def blocking_serve():
            started.set()
            await asyncio.sleep(3600)

        client._serve = blocking_serve
        task = asyncio.create_task(client.run())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        client._http.aclose.assert_awaited_once()

    async def test_run_closes_http_client_on_fatal_error(self):
        client = RelayClient(AppConfig(**RELAY_CFG))
        client._http = AsyncMock()

        async def broken_serve():
            raise RuntimeError("boom")

        async def cancel_sleep(_):
            raise asyncio.CancelledError

        client._serve = broken_serve
        with (
            patch("asyncio.sleep", side_effect=cancel_sleep),
            pytest.raises(asyncio.CancelledError),
        ):
            await client.run()
        client._http.aclose.assert_awaited_once()


class TestTaskErrors:
    """handler task 异常必须被消费/记录，不允许 "Task exception was never retrieved"。"""

    async def test_handler_task_exception_is_logged(self, caplog):
        client = RelayClient(AppConfig(**RELAY_CFG))

        async def failing(*_args, **_kwargs):
            raise ValueError("boom")

        ws = FakeWS()
        inflight: set[asyncio.Task] = set()
        with patch.object(client, "_handle_request", side_effect=failing):
            await client._dispatch(
                ws,
                json.dumps(
                    {
                        "type": "http_request",
                        "id": "rX",
                        "method": "GET",
                        "path": "/mcp",
                        "headers": {},
                        "body": "",
                    }
                ),
                inflight,
            )
            await asyncio.gather(*list(inflight), return_exceptions=True)

        assert "Relay handler task failed" in caplog.text


class TestDispatch:
    async def test_ping_replies_pong(self):
        client = RelayClient(AppConfig(**RELAY_CFG))
        ws = FakeWS()
        await client._dispatch(ws, json.dumps({"type": "ping"}), set())
        assert ws.sent == [{"type": "pong"}]

    async def test_pong_ignored(self):
        client = RelayClient(AppConfig(**RELAY_CFG))
        ws = FakeWS()
        await client._dispatch(ws, json.dumps({"type": "pong"}), set())
        assert ws.sent == []

    async def test_unknown_type_ignored(self):
        client = RelayClient(AppConfig(**RELAY_CFG))
        ws = FakeWS()
        await client._dispatch(ws, json.dumps({"type": "nope"}), set())
        assert ws.sent == []

    async def test_http_request_spawns_handler_task(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"ok")

        client = make_client(handler)
        ws = FakeWS()
        inflight: set[asyncio.Task] = set()
        try:
            await client._dispatch(
                ws,
                json.dumps(
                    {
                        "type": "http_request",
                        "id": "r9",
                        "method": "GET",
                        "path": "/mcp",
                        "headers": {},
                        "body": "",
                    }
                ),
                inflight,
            )
            while not inflight:
                await asyncio.sleep(0)
            await asyncio.gather(*list(inflight))
        finally:
            await client._http.aclose()

        assert ws.sent[0]["type"] == "http_response_start"
        assert ws.sent[-1] == {"type": "http_end", "id": "r9", "error": None}


def test_run_requires_no_import_side_effects():
    """模块导入不触发网络/日志副作用（server.py 集成的前置条件）。"""
    import mcp_tools.relay_client as rc

    assert callable(rc.run_relay_client)
    assert rc.RECONNECT_MAX_S >= rc.RECONNECT_BASE_S
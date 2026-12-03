"""Tests for the X-MCP-Token authentication middleware."""

from __future__ import annotations

import pytest

from mcp_tools.server import TOKEN_HEADER, TokenAuthMiddleware


class _StubApp:
    """Inner ASGI app that records whether it was reached."""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, scope, receive, send) -> None:
        self.calls += 1
        await send(
            {"type": "http.response.start", "status": 200, "headers": []}
        )
        await send({"type": "http.response.body", "body": b"ok"})


async def _drive(middleware, scope) -> list[dict]:
    messages: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        messages.append(message)

    await middleware(scope, receive, send)
    return messages


def _http_scope(headers: dict[bytes, bytes] | None = None) -> dict:
    return {"type": "http", "headers": list((headers or {}).items())}


@pytest.mark.asyncio
async def test_missing_token_rejected():
    inner = _StubApp()
    messages = await _drive(TokenAuthMiddleware(inner, "secret"), _http_scope())

    assert messages[0]["status"] == 401
    assert inner.calls == 0


@pytest.mark.asyncio
async def test_wrong_token_rejected():
    inner = _StubApp()
    messages = await _drive(
        TokenAuthMiddleware(inner, "secret"),
        _http_scope({TOKEN_HEADER: b"nope"}),
    )

    assert messages[0]["status"] == 401
    assert inner.calls == 0


@pytest.mark.asyncio
async def test_correct_token_passes():
    inner = _StubApp()
    messages = await _drive(
        TokenAuthMiddleware(inner, "secret"),
        _http_scope({TOKEN_HEADER: b"secret"}),
    )

    assert messages[0]["status"] == 200
    assert inner.calls == 1


@pytest.mark.asyncio
async def test_empty_token_disables_auth():
    inner = _StubApp()
    messages = await _drive(TokenAuthMiddleware(inner, ""), _http_scope())

    assert messages[0]["status"] == 200
    assert inner.calls == 1


@pytest.mark.asyncio
async def test_lifespan_scope_bypasses_token_check():
    inner = _StubApp()
    await _drive(TokenAuthMiddleware(inner, "secret"), {"type": "lifespan"})

    assert inner.calls == 1


@pytest.mark.asyncio
async def test_client_id_propagated_and_logged_in_middleware(caplog):
    import logging

    from mcp_tools.server import (
        CLIENT_ID_HEADER,
        ParamHintsMiddleware,
        _resolve_request_client_id,
    )

    observed: list[str] = []

    class _CaptureApp:
        async def __call__(self, scope, receive, send) -> None:
            observed.append(_resolve_request_client_id())

    mw = TokenAuthMiddleware(_CaptureApp(), "")
    await _drive(mw, _http_scope({CLIENT_ID_HEADER: b"devin-agent-1"}))
    await _drive(mw, _http_scope())
    assert observed == ["devin-agent-1", "anonymous"]
    assert _resolve_request_client_id() == "anonymous"

    class _Msg:
        name = "host_status"

    class _Ctx:
        message = _Msg()

    async def _next(_ctx):
        return "ok"

    hints = ParamHintsMiddleware(None)  # type: ignore[arg-type]
    with caplog.at_level(logging.INFO, logger="mcp_tools.server"):
        res = await hints.on_call_tool(_Ctx(), _next)
    assert res == "ok"
    assert "client=anonymous tool=host_status" in caplog.text


@pytest.mark.asyncio
async def test_gui_probe_status_suppressed_from_info_and_audit(caplog, tmp_path):
    import logging

    from mcp_tools.server import (
        CLIENT_ID_HEADER,
        GUI_PROBE_CLIENT_ID,
        ParamHintsMiddleware,
    )
    from mcp_tools.shared.interaction_log import init_interaction_logs

    mgr = init_interaction_logs(tmp_path, instance_id="20261127_102000_1")
    hints = ParamHintsMiddleware(None)  # type: ignore[arg-type]

    async def _next(_ctx):
        return "ok"

    class _ProbeApp:
        def __init__(self, tool: str, args: dict):
            self.tool = tool
            self.args = args

        async def __call__(self, scope, receive, send) -> None:
            class _Msg:
                name = self.tool
                arguments = self.args

            class _Ctx:
                message = _Msg()

            await hints.on_call_tool(_Ctx(), _next)

    # 1) Read-only status probe from GUI: suppressed from INFO & audit
    with caplog.at_level(logging.INFO, logger="mcp_tools.server"):
        mw = TokenAuthMiddleware(_ProbeApp("tftp_control", {"action": "status"}), "")
        await _drive(mw, _http_scope({CLIENT_ID_HEADER: GUI_PROBE_CLIENT_ID.encode()}))
    assert "tftp_control" not in caplog.text
    assert mgr.audit_log_path() is None or not mgr.audit_log_path().exists()

    # 2) Non-status action even with _gui_probe header: MUST still log & audit
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="mcp_tools.server"):
        mw = TokenAuthMiddleware(_ProbeApp("tftp_control", {"action": "start"}), "")
        await _drive(mw, _http_scope({CLIENT_ID_HEADER: GUI_PROBE_CLIENT_ID.encode()}))
    assert "tool=tftp_control" in caplog.text
    audit_path = mgr.audit_log_path()
    assert audit_path is not None and "tool=tftp_control" in audit_path.read_text(encoding="utf-8")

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

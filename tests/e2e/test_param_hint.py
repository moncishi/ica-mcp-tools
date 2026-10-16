"""Validation errors must name the parameters a tool accepts.

Customer feedback: guessing a parameter name cost three rounds of trial and
error because the pydantic dump never listed the valid ones.  The middleware
appends that list to every validation-style tool error.
"""

from __future__ import annotations

import pytest
from fastmcp import FastMCP

from mcp_tools.server import ParamHintsMiddleware
from mcp_tools.tools.remote_board import register as register_remote_board


def _app() -> FastMCP:
    app = FastMCP("param-hint-test")
    app.add_middleware(ParamHintsMiddleware(app))
    register_remote_board(app)
    return app


@pytest.mark.asyncio
async def test_unknown_param_error_lists_available_params():
    """'baud' should be answered with the real names, not just a dump."""
    app = _app()

    with pytest.raises(Exception) as exc:
        await app.call_tool("serial_connect", {"port": "COM20", "baud": 9600})

    text = str(exc.value)
    assert "Available params for serial_connect" in text
    assert "port*" in text  # required marker
    assert "baudrate" in text  # the real name, not the guessed 'baud'
    assert "capture_file" in text


@pytest.mark.asyncio
async def test_missing_params_error_lists_available_params():
    """Empty arguments ({}) get the same self-correct hint."""
    app = _app()

    with pytest.raises(Exception) as exc:
        await app.call_tool("serial_connect", {})

    text = str(exc.value)
    assert "Available params for serial_connect" in text
    assert "port*" in text


@pytest.mark.asyncio
async def test_plugin_tool_errors_get_the_hint_too():
    """Plugin-registered tools are covered (docs may be stale elsewhere)."""
    from extensions.sc_board import register as register_sc_board

    app = FastMCP("param-hint-plugin-test")
    app.add_middleware(ParamHintsMiddleware(app))
    register_sc_board(app)

    with pytest.raises(Exception) as exc:
        await app.call_tool("file_pull", {"remote_path": "/tmp/x"})

    text = str(exc.value)
    assert "Available params for file_pull" in text
    assert "source_path*" in text


@pytest.mark.asyncio
async def test_non_validation_tool_errors_stay_untouched():
    """Runtime tool errors must not gain a bogus parameter list."""
    app = _app()

    with pytest.raises(Exception) as exc:
        await app.call_tool(
            "serial_read", {"connection_id": "COM99", "timeout_s": 0.05}
        )

    text = str(exc.value)
    assert "No active serial connection" in text
    assert "Available params" not in text

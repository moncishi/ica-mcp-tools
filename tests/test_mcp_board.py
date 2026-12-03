"""Tests for mcp_board CLI SSE parsing, isError handling, and P1 subcommands."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from mcp_tools import mcp_board


def test_sse_parse_handles_no_space_and_multiline_events():
    raw = (
        "event: message\n"
        'data:{"jsonrpc":"2.0","id":0,"result":{"progress":50}}\n'
        "\n"
        "event: message\n"
        'data: {"jsonrpc":"2.0","id":1,\n'
        'data:"result":{"content":[{"type":"text","text":"final ok"}]}}\n\n'
    )
    parsed = mcp_board._sse_parse(raw)
    assert parsed["result"]["content"][0]["text"] == "final ok"


def test_call_tool_raises_on_is_error_true():
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.text = (
        'data: {"jsonrpc":"2.0","id":1,'
        '"result":{"isError":true,"content":[{"type":"text","text":"port busy"}]}}\n\n'
    )

    client_ctx = MagicMock()
    client_ctx.__enter__.return_value.post.return_value = resp

    with (
        patch("mcp_tools.mcp_board.httpx.Client", return_value=client_ctx),
        pytest.raises(mcp_board.ToolCallError, match="port busy"),
    ):
        mcp_board._call_tool("serial_read", {"timeout_s": 1.0})


def test_main_exits_nonzero_when_tool_returns_is_error(monkeypatch):
    monkeypatch.setattr("sys.argv", ["mcp_board", "host-status"])
    with (
        patch(
            "mcp_tools.mcp_board._call_tool",
            side_effect=mcp_board.ToolCallError("boom"),
        ),
        pytest.raises(SystemExit) as exc,
    ):
        mcp_board.main()
    assert exc.value.code == 1


def test_new_cli_subcommands_wire_expected_mcp_tools(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def _fake_call(name: str, args: dict, timeout: float = 60.0) -> str:
        calls.append((name, args))
        return json.dumps({"ok": True})

    monkeypatch.setattr("mcp_tools.mcp_board._call_tool", _fake_call)
    parser = mcp_board.build_parser()

    for argv in (
        ["host-status", "--target-host", "192.168.1.1"],
        ["serial", "status", "COM3"],
        ["serial", "execute", "COM3", "ls", "--timeout", "12"],
        ["serial", "expect-send", "COM3", "--pre", "Hit", "--send", " ", "--post", "=>", "--append-line-ending"],
        ["serial", "set-baud", "COM3", "921600"],
        ["ssh", "shell-open", "ssh://1.2.3.4:22"],
        ["ssh", "shell-exec", "ssh://1.2.3.4:22", "pwd"],
        ["ssh", "shell-send", "ssh://1.2.3.4:22", "\\x03"],
        ["ssh", "shell-close", "ssh://1.2.3.4:22"],
        ["ssh", "relay-upload", "ssh://1.2.3.4:22", "/b/a.bin", "/tmp/a.bin"],
        ["sc", "tftp", "status"],
        ["sc", "poe", "cycle", "--serial", "COM3"],
    ):
        ns = parser.parse_args(argv)
        ns.func(ns)

    assert [name for name, _ in calls] == [
        "host_status",
        "serial_status",
        "serial_execute",
        "serial_expect_send",
        "serial_set_baud",
        "ssh_shell_open",
        "ssh_shell_exec",
        "ssh_shell_send",
        "ssh_shell_close",
        "ssh_relay_upload",
        "tftp_control",
        "poe_control",
    ]

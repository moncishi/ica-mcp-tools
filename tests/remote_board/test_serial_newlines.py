"""Serial line-break handling — CR / CRLF / LF all terminate a line.

Embedded consoles frequently end a line with a bare ``\\r``.  Before these
guards existed the whole capture arrived as a single line, ``\r``-only
devices never got their completed lines consumed (buffer growth), and a
CR-terminated command echo was never absorbed (fake "done" on ``post_pattern``).
"""

from __future__ import annotations

import re
from unittest.mock import MagicMock

import pytest

from mcp_tools.tools.remote_board.protocol import ConnectionConfig
from mcp_tools.tools.remote_board.serial import (
    SerialConnection,
    _first_line_end,
    _last_line_end,
    _line_ending,
    _normalize_newlines,
)


@pytest.fixture
def conn() -> SerialConnection:
    c = SerialConnection()
    c._ser = MagicMock()
    c._ser.is_open = True
    c._config = ConnectionConfig(protocol="serial", host="COM3")
    return c


# ---------- helpers ----------

def test_normalize_newlines_handles_cr_and_crlf():
    assert _normalize_newlines("a\r\nb") == "a\nb"
    assert _normalize_newlines("a\rb") == "a\nb"
    assert _normalize_newlines("a\nb") == "a\nb"


def test_first_line_end_counts_crlf_once():
    assert _first_line_end(b"abc\r\ndef") == 5  # CRLF consumed together
    assert _first_line_end(b"abc\rdef") == 4
    assert _first_line_end(b"abc\ndef") == 4
    assert _first_line_end(b"no terminator") == -1


def test_last_line_end_sees_cr():
    assert _last_line_end(b"a\nb\rc") == 3
    assert _last_line_end(b"a\nb\r") == 3
    assert _last_line_end(b"none") == -1


# ---------- expect_one ----------

def test_expect_one_normalises_cr_output(conn):
    """A CR-terminated match is returned with \\n line breaks."""
    conn._rx_buffer.extend(b"line1\rline2\rDONE")
    assert conn.expect_one("DONE", timeout=0.5) == "DONE"


def test_expect_raw_consumes_cr_terminated_lines(conn):
    """CR-only output must be consumed while waiting (no buffer growth)."""
    conn._rx_buffer.extend(b"line1\rline2\rhalf")

    consumed, matched = conn._expect_raw(
        re.compile(b"never"), 0.05, consume_lines=True
    )

    assert matched is None
    assert consumed == b"line1\rline2\r"
    assert bytes(conn._rx_buffer) == b"half"


# ---------- execute ----------

def test_execute_output_uses_lf(conn):
    """execute() must not hand raw CR back to the caller."""
    prompt = b"root@dut:~# "
    conn._expect_raw = MagicMock(  # type: ignore[method-assign]
        return_value=(b"cmd\rout1\rout2\r" + prompt, prompt)
    )

    result = conn._execute_sync("cmd", timeout=1.0)

    assert result.output == "out1\nout2"


def test_execute_strips_cr_only_echo(conn):
    """A CR-terminated echo line is still recognised and stripped."""
    prompt = b"WA7220-G #"
    conn._expect_raw = MagicMock(  # type: ignore[method-assign]
        return_value=(b"help\rUsage: ...\r" + prompt, prompt)
    )

    result = conn._execute_sync("help", timeout=1.0)

    assert result.output == "Usage: ..."


# ---------- strict post matching ----------

def test_expect_send_absorbs_cr_terminated_echo(conn):
    """Regression: a device echoing with CR only must not fake a post match."""
    conn._ser.write.side_effect = (
        lambda data: conn._rx_buffer.extend(data + b"Reading byte(s)...\r")
    )

    result = conn.expect_send(
        pre_pattern="",
        send_data="run upgrade_all\r",
        post_pattern="=>",
        timeout=0.3,
    )

    assert result["post_matched"] is False
    assert result["matched_after_send"] is False
    assert result["ignored_echo_bytes"] == len(b"run upgrade_all\r")


# ---------- outgoing terminator ----------

def test_line_ending_defaults_to_lf():
    assert _line_ending(None) == "\n"
    assert _line_ending(ConnectionConfig(protocol="serial")) == "\n"


def test_line_ending_accepts_literal_spellings():
    """A JSON client sending "\\\\r" means CR, not backslash-r."""
    for sent, expected in (("\\r", "\r"), ("\\n", "\n"), ("\\r\\n", "\r\n")):
        assert _line_ending(ConnectionConfig(protocol="serial", line_ending=sent)) == expected


def test_line_ending_rejects_garbage():
    """An unknown value must not be transmitted verbatim."""
    assert _line_ending(ConnectionConfig(protocol="serial", line_ending="nl")) == "\n"


def test_execute_sends_configured_ending(conn):
    """A CR-only console must receive CR, or the command never runs."""
    conn._config.line_ending = "\r"
    conn._expect_raw = MagicMock(  # type: ignore[method-assign]
        return_value=(b"", None)
    )

    conn._execute_sync("ls", timeout=0.05)

    conn._ser.write.assert_called_once_with(b"ls\r")


def test_execute_sends_lf_by_default(conn):
    conn._expect_raw = MagicMock(return_value=(b"", None))  # type: ignore[method-assign]

    conn._execute_sync("ls", timeout=0.05)

    conn._ser.write.assert_called_once_with(b"ls\n")

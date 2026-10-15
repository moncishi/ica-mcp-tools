"""Tests for the serial expect/send engine (buffer, patterns, capture)."""

from __future__ import annotations

import re
import tempfile
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from mcp_tools.tools.remote_board.protocol import ConnectionConfig
from mcp_tools.tools.remote_board.serial import SerialConnection


@pytest.fixture
def conn() -> SerialConnection:
    c = SerialConnection()
    c._ser = MagicMock()
    c._ser.is_open = True
    c._config = ConnectionConfig(protocol="serial", host="COM3")
    return c


# ---------- expect_one / pattern normalisation ----------

def test_expect_one_literal_matches(conn):
    """Plain strings are matched literally (escaped)."""
    conn._rx_buffer.extend(b"boot done")
    assert conn.expect_one("boot done", timeout=0.5) == "boot done"
    # consumed up to and including the match
    assert bytes(conn._rx_buffer) == b""


def test_expect_one_literal_escapes_regex_chars(conn):
    """'a.b' must not match 'axb' — literals are escaped."""
    conn._rx_buffer.extend(b"axb")
    assert conn.expect_one("a.b", timeout=0.05) is None


def test_expect_one_regex_prefix(conn):
    """'re:' switches to regex mode."""
    conn._rx_buffer.extend(b"login: ")
    assert conn.expect_one("re:log(in|o):", timeout=0.5) == "login:"


def test_expect_raw_discards_completed_lines(conn):
    """While waiting, complete lines are consumed; the tail is kept."""
    conn._rx_buffer.extend(b"line1\nline2\nhalf")
    consumed, matched = conn._expect_raw(
        re.compile(b"never"), 0.05, consume_lines=True
    )
    assert consumed == b"line1\nline2\n"
    assert matched is None
    assert bytes(conn._rx_buffer) == b"half"


def test_expect_raw_keeps_buffer_without_line_consumption(conn):
    """execute() mode (no line consumption) must not drop output."""
    conn._rx_buffer.extend(b"line1\nline2")
    consumed, _matched = conn._expect_raw(
        re.compile(b"never"), 0.05, consume_lines=False
    )
    assert consumed == b""
    assert bytes(conn._rx_buffer) == b"line1\nline2"


def test_expect_one_timeout_keeps_partial_line(conn):
    """A trailing half line is never discarded."""
    conn._rx_buffer.extend(b"partial")

    assert conn.expect_one("never-there", timeout=0.05) is None
    # nothing was consumed because there was no complete line
    assert bytes(conn._rx_buffer) == b"partial"


# ---------- read_all ----------

def test_read_all_take_and_clear(conn):
    conn._rx_buffer.extend(b"abc")
    assert conn.read_all(timeout=0.2) == b"abc"
    assert conn.read_all(timeout=0.02) == b""


def test_read_all_raises_when_connection_lost(conn):
    conn.connection_lost = True
    with pytest.raises(RuntimeError, match="disconnected"):
        conn.read_all(timeout=0.5)


# ---------- expect_send ----------

def test_expect_send_happy_path(conn):
    """pre → send → post completes in one call."""
    conn._rx_buffer.extend(b"WA7220-G #\r\nflashing...\r\nWA7220-G #")

    result = conn.expect_send(
        pre_pattern="WA7220-G #",
        send_data="help\r\n",
        post_pattern="WA7220-G #",
        timeout=1.0,
    )

    assert result["pre_matched"] is True
    assert result["post_matched"] is True
    assert result["timed_out"] is False
    conn._ser.write.assert_called_once_with(b"help\r\n")


def test_expect_send_pre_timeout_skips_send(conn):
    """A missing prompt must not transmit anything."""
    result = conn.expect_send(
        pre_pattern="never-there",
        send_data="dangerous\r\n",
        post_pattern="",
        timeout=0.05,
    )

    assert result == {
        "pre_matched": False,
        "post_matched": True,
        "matched_text": "",
        "timed_out": True,
    }
    conn._ser.write.assert_not_called()


def test_expect_send_post_timeout_reports_sent(conn):
    conn._rx_buffer.extend(b"prompt>")

    result = conn.expect_send(
        pre_pattern="prompt>",
        send_data="go\r\n",
        post_pattern="never-there",
        timeout=0.05,
    )

    assert result["pre_matched"] is True
    assert result["post_matched"] is False
    assert result["timed_out"] is True
    conn._ser.write.assert_called_once_with(b"go\r\n")


def test_expect_send_raises_when_connection_lost(conn):
    conn.connection_lost = True
    with pytest.raises(RuntimeError, match="disconnected"):
        conn.expect_send(
            pre_pattern="prompt>",
            send_data="x",
            post_pattern="",
            timeout=0.5,
        )


def test_expect_send_expands_escapes(conn):
    conn._rx_buffer.extend(b"U-Boot>")
    conn.expect_send(pre_pattern="U-Boot>", send_data="\\x03", post_pattern="", timeout=0.5)
    conn._ser.write.assert_called_once_with(b"\x03")


# ---------- connect / threads / capture ----------

@pytest.mark.asyncio
async def test_connect_starts_threads_and_capture(tmp_path):
    """connect() starts reader+monitor threads and opens the capture file."""
    ser = MagicMock()
    ser.is_open = True
    ser.in_waiting = 0
    ser.port = "COM3"
    ser.baudrate = 115200
    capture = tmp_path / "logs" / "flash.log"

    conn = SerialConnection()
    with patch("serial.Serial", return_value=ser):
        await conn.connect(
            ConnectionConfig(
                protocol="serial", host="COM3", capture_file=str(capture)
            )
        )

    try:
        assert conn._reader_thread is not None and conn._reader_thread.is_alive()
        assert conn._monitor_thread is not None and conn._monitor_thread.is_alive()
        assert capture.exists()
        assert conn.connection_lost is False
    finally:
        await conn.disconnect()

    assert conn._ser is None
    assert conn._reader_thread is None
    assert conn._monitor_thread is None
    assert conn._capture_fh is None
    ser.close.assert_called_once()


def test_reader_thread_captures_and_bounds_buffer():
    """Incoming bytes land in the capture file and the bounded buffer."""
    ser = MagicMock()
    ser.is_open = True
    ser.in_waiting = 5

    conn = SerialConnection()
    conn._ser = ser
    conn._config = ConnectionConfig(protocol="serial", host="COM3")
    conn._rx_max = 1024

    chunks = iter([b"12345", b"67890"])

    def _read(_n):
        return next(chunks, b"")

    ser.read.side_effect = _read

    with tempfile.NamedTemporaryFile(delete=False) as fh:
        capture_path = fh.name
    conn._capture_fh = open(capture_path, "ab")  # noqa: SIM115

    conn._reader_thread = threading.Thread(target=conn._reader_loop, daemon=True)
    conn._reader_thread.start()
    time.sleep(0.2)
    conn._stop_event.set()
    conn._reader_thread.join(timeout=1)
    conn._capture_fh.close()
    conn._capture_fh = None

    with open(capture_path, "rb") as fh:
        assert fh.read() == b"1234567890"
    assert bytes(conn._rx_buffer) == b"1234567890"

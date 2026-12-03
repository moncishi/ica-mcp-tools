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


def test_expect_raw_no_race_with_reader_trim(conn):
    """Consume offsets must stay valid when the reader trims concurrently.

    Reproduces the old snapshot/reacquire race: the snapshot and the prefix
    deletion were two separate lock acquisitions, so the reader thread's
    overflow trim could slip in between them and shift the offsets, silently
    deleting live data after the match.  The hook fires on the *second*
    acquisition only — which is the code shape that was buggy.  The fix does
    snapshot+match+consume in a single hold, so it never reaches a second
    acquisition and ``EF`` survives.
    """

    class _TrimmingLock:
        """Real lock; injects a reader trim on the N-th acquire."""

        def __init__(self, real, fire_on=2):
            self._real = real
            self._fire_on = fire_on
            self._n = 0

        def __enter__(self):
            self._n += 1
            if self._n == self._fire_on:  # reader drops "AB" mid-sequence
                with self._real:
                    del conn._rx_buffer[:2]
            self._real.acquire()
            return self

        def __exit__(self, *exc):
            self._real.release()

    conn._rx_buffer.extend(b"ABCDEF")  # match b"CD" -> keep b"EF"
    lock = _TrimmingLock(conn._rx_lock)
    conn._rx_lock = lock

    consumed, matched = conn._expect_raw(
        re.compile(b"CD"), 1.0, consume_lines=False
    )

    assert matched == b"CD"
    assert consumed == b"ABCD"
    assert bytes(conn._rx_buffer) == b"EF"  # old code left b"" here
    assert lock._n == 1  # single lock hold proves the fix's shape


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
    """pre → send → post completes; post only sees post-send data."""
    conn._rx_buffer.extend(b"WA7220-G #")

    def _device_reply(data):
        # the device echoes the command, then prints a new prompt
        conn._rx_buffer.extend(data + b"\r\nWA7220-G #")

    conn._ser.write.side_effect = _device_reply

    result = conn.expect_send(
        pre_pattern="WA7220-G #",
        send_data="help\r\n",
        post_pattern="WA7220-G #",
        timeout=1.0,
    )

    assert result["pre_matched"] is True
    assert result["post_matched"] is True
    assert result["timed_out"] is False
    assert result["ignored_stale_bytes"] == 0  # pre consumed everything
    assert result["ignored_echo_bytes"] == len(b"help\r\n")
    assert result["matched_after_send"] is True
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
        "matched_index": None,
        "pre_matched_text": "",
        "pre_matched_index": None,
        "pre_matched_pattern": "",
        "post_matched_text": "",
        "post_matched_index": None,
        "post_matched_pattern": "",
        "output": "",
        "output_truncated": False,
        "timed_out": True,
        "ignored_stale_bytes": 0,
        "ignored_echo_bytes": 0,
        "matched_after_send": False,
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


# ---------- strict post matching (stale backlog / command echo) ----------

def test_expect_send_drops_stale_backlog(conn):
    """Leftover data from before the send must not satisfy post_pattern."""
    conn._rx_buffer.extend(b"=> stale prompt\n=> more stale")
    conn._ser.write.side_effect = lambda data: conn._rx_buffer.extend(data)

    result = conn.expect_send(
        pre_pattern="",
        send_data="run upgrade_all\n",
        post_pattern="re:=>",
        timeout=0.2,
    )

    assert result["post_matched"] is False
    assert result["timed_out"] is True
    assert result["ignored_stale_bytes"] == len(b"=> stale prompt\n=> more stale")


def test_expect_send_ignores_echo_containing_pattern(conn):
    """Regression: an echoed '=> run upgrade_all' must not count as done.

    The customer's exact case: post_pattern='=>' used to match the echoed
    command while the board had only just started 'Reading byte(s)'.
    """
    conn._ser.write.side_effect = (
        lambda data: conn._rx_buffer.extend(data + b"\r\nReading byte(s)...")
    )

    result = conn.expect_send(
        pre_pattern="",
        send_data="=> run upgrade_all\n",
        post_pattern="=>",
        timeout=0.3,
    )

    assert result["post_matched"] is False
    assert result["matched_after_send"] is False
    assert result["ignored_echo_bytes"] == len("=> run upgrade_all\n")


def test_expect_send_wait_only_keeps_backlog(conn):
    """send_data='' (wait-only) must still match pre-existing data."""
    conn._rx_buffer.extend(b"response already here")

    result = conn.expect_send(
        pre_pattern="",
        send_data="",
        post_pattern="already",
        timeout=0.5,
    )

    assert result["post_matched"] is True
    assert result["matched_after_send"] is False
    assert result["ignored_stale_bytes"] == 0


def test_expect_send_legacy_match_restores_old_behaviour(conn):
    """legacy_match=True may match data that predates the send."""
    conn._rx_buffer.extend(b"=> stale")
    conn._ser.write.side_effect = lambda data: conn._rx_buffer.extend(data)

    result = conn.expect_send(
        pre_pattern="",
        send_data="cmd\n",
        post_pattern="re:=>",
        timeout=0.3,
        legacy_match=True,
    )

    assert result["post_matched"] is True
    assert result["matched_after_send"] is False
    assert result["ignored_stale_bytes"] == 0
    assert result["ignored_echo_bytes"] == 0


def test_expect_send_non_echoing_device_loses_nothing(conn):
    """A silent (non-echoing) device: the echo probe gives up, no data lost."""
    conn._ser.write.side_effect = (
        lambda data: conn._rx_buffer.extend(b"actual output\n")
    )

    result = conn.expect_send(
        pre_pattern="",
        send_data="help\n",
        post_pattern="actual",
        timeout=0.5,
    )

    assert result["post_matched"] is True
    assert result["ignored_echo_bytes"] == 0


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


def test_expect_send_returns_post_output_and_phase_matched_texts(conn):
    """expect_send keeps full post output and separates pre/post matched text."""
    conn._rx_buffer.extend(b"Hit any key ")

    def _reply(data):
        if data == b" ":
            conn._rx_buffer.extend(b"\r\nU-Boot 2024\r\n=>")

    conn._ser.write.side_effect = _reply
    res = conn.expect_send(
        pre_pattern="Hit any key",
        send_data=" ",
        post_pattern="=>",
        timeout=0.5,
    )
    assert res["pre_matched"] is True
    assert res["post_matched"] is True
    assert res["pre_matched_text"] == "Hit any key"
    assert res["post_matched_text"] == "=>"
    assert res["matched_text"] == "=>"
    assert "U-Boot 2024" in res["output"]
    assert res["output_truncated"] is False


def test_expect_send_post_timeout_returns_output_without_pre_bleed(conn):
    """Post timeout still returns collected output and keeps post_matched_text empty."""
    conn._rx_buffer.extend(b"READY>")
    conn._ser.write.side_effect = lambda data: conn._rx_buffer.extend(
        data + b"TFTP error: Retry count exceeded\r\nWaiting..."
    )

    res = conn.expect_send(
        pre_pattern="READY>",
        send_data="tftpboot\n",
        post_pattern="Bytes transferred",
        timeout=0.2,
    )
    assert res["timed_out"] is True
    assert res["pre_matched_text"] == "READY>"
    assert res["post_matched_text"] == ""
    assert "Retry count exceeded" in res["output"]
    assert "Waiting..." in res["output"]


def test_expect_send_truncates_output_above_64kb(conn):
    """Outputs > 64KB keep only the tail and flag output_truncated=True."""
    big = (b"X" * 1000 + b"\n") * 80  # ~80 KB
    conn._ser.write.side_effect = lambda data: conn._rx_buffer.extend(
        data + big + b"DONE\n=>"
    )

    res = conn.expect_send(
        pre_pattern="",
        send_data="flash\n",
        post_pattern="=>",
        timeout=0.5,
    )
    assert res["post_matched"] is True
    assert res["output_truncated"] is True
    assert len(res["output"]) == 64 * 1024
    assert res["output"].endswith("DONE\n=>")


def test_expect_send_absorbs_whitespace_and_prompt_prefixed_echo(conn):
    """Echo stripping handles late prompt space and '=> cmd' inline echoes."""
    conn._ser.write.side_effect = lambda _data: conn._rx_buffer.extend(
        b" => run upgrade\r\nWriting flash...\r\n=>"
    )

    res = conn.expect_send(
        pre_pattern="",
        send_data="run upgrade\r",
        post_pattern="=>",
        timeout=0.5,
    )
    assert res["post_matched"] is True
    assert res["matched_after_send"] is True
    assert res["ignored_echo_bytes"] == len(b" => run upgrade\r\n")
    assert res["output"] == "Writing flash...\n=>"


def test_expect_send_append_line_ending(conn):
    """append_line_ending=True appends config.line_ending when missing."""
    conn._config.line_ending = "\r"
    conn._ser.write.side_effect = lambda data: conn._rx_buffer.extend(
        data + b"ok\r=>"
    )

    res = conn.expect_send(
        pre_pattern="",
        send_data="version",
        post_pattern="=>",
        timeout=0.5,
        append_line_ending=True,
    )
    conn._ser.write.assert_called_once_with(b"version\r")
    assert res["output"] == "ok\n=>"


def test_expect_raw_matches_multiline_regex_across_chunks(conn):
    """Cross-line regex succeeds even after completed lines drain from _rx_buffer."""
    conn._rx_buffer.extend(b"header\n")

    def _feed_later():
        time.sleep(0.05)
        with conn._rx_lock:
            conn._rx_buffer.extend(b"second line")

    t = threading.Thread(target=_feed_later, daemon=True)
    t.start()
    consumed, matched = conn._expect_raw(
        re.compile(b"header\nsecond line", re.MULTILINE), 1.0, consume_lines=True
    )
    t.join(timeout=1.0)
    assert matched == b"header\nsecond line"
    assert consumed == b"header\nsecond line"


# ---------- New features: execute flush/prompt/ANSI, pre-timeout output, idle_timeout/peek, expect_any ----------


def test_execute_flushes_stale_prompt_before_send(conn):
    """Old prompt lingering in RX buffer must not short-circuit serial_execute."""
    conn._rx_buffer.extend(b"stale kernel log\nroot@board:~# ")

    def _on_write(payload: bytes):
        conn._rx_buffer.extend(b"uname -a\nLinux board 6.6\nroot@board:~# ")
        conn._notify_rx()
        return len(payload)

    conn._ser.write.side_effect = _on_write
    res = conn._execute_sync("uname -a", timeout=1.0)
    assert res.timed_out is False
    assert res.output == "Linux board 6.6"


def test_execute_custom_prompt_and_ansi_stripping(conn):
    """Custom prompt_pattern and ANSI-colored prompts/output work cleanly."""
    def _on_write(payload: bytes):
        conn._rx_buffer.extend(
            b"id\n\x1b[32muid=0(root)\x1b[0m\n\x1b[1;34mmyboard>\x1b[0m "
        )
        conn._notify_rx()
        return len(payload)

    conn._ser.write.side_effect = _on_write
    res = conn._execute_sync("id", timeout=1.0, prompt_pattern=r"myboard>\s*$", strip_ansi=True)
    assert res.timed_out is False
    assert res.output == "uid=0(root)"

    # With strip_ansi=False, ANSI codes in output are preserved when prompt matches raw text
    def _on_write_raw(payload: bytes):
        conn._rx_buffer.extend(b"id\n\x1b[32muid=0\x1b[0m\nmyboard> ")
        conn._notify_rx()
        return len(payload)

    conn._ser.write.side_effect = _on_write_raw
    res_raw = conn._execute_sync("id", timeout=1.0, prompt_pattern=r"myboard>\s*$", strip_ansi=False)
    assert res_raw.timed_out is False
    assert "\x1b[32muid=0\x1b[0m" in res_raw.output


def test_expect_send_pre_timeout_returns_observed_output(conn):
    """When pre_pattern times out, output contains whatever arrived during wait."""
    conn._rx_buffer.extend(b"U-Boot 2024.01\nHit any key to stop autoboot: 0\nKernel panic!")
    res = conn.expect_send(
        pre_pattern="U-Boot>",
        send_data="printenv\r\n",
        post_pattern="U-Boot>",
        timeout=0.05,
    )
    assert res["pre_matched"] is False
    assert res["timed_out"] is True
    assert "Kernel panic!" in res["output"]
    conn._ser.write.assert_not_called()


def test_read_all_idle_timeout_coalesces_burst_and_peek_preserves_buffer(conn):
    """idle_timeout coalesces split chunks; peek=True leaves buffer intact for expect_send."""
    def _feeder():
        time.sleep(0.01)
        with conn._rx_lock:
            conn._rx_buffer.extend(b"U-Boot")
            conn._rx_cond.notify_all()
        time.sleep(0.015)
        with conn._rx_lock:
            conn._rx_buffer.extend(b"> ")
            conn._rx_cond.notify_all()

    th = threading.Thread(target=_feeder)
    th.start()
    peeked = conn.read_all(timeout=0.5, idle_timeout=0.05, peek=True)
    th.join()

    assert peeked == b"U-Boot> "
    # Buffer must still contain the prompt so expect_send can match it
    assert bytes(conn._rx_buffer) == b"U-Boot> "
    res = conn.expect_send(pre_pattern="U-Boot>", send_data="", post_pattern="", timeout=0.2)
    assert res["pre_matched"] is True
    assert res["pre_matched_text"] == "U-Boot>"


def test_expect_send_multi_pattern_expect_any_picks_earliest_branch(conn):
    """List patterns match earliest occurrence in stream and report branch index."""
    def _on_write(payload: bytes):
        conn._rx_buffer.extend(
            b"boot\nStarting kernel...\nKernel panic - not syncing\nlogin: "
        )
        conn._notify_rx()
        return len(payload)

    conn._ser.write.side_effect = _on_write
    branches = ["U-Boot>", "login:", "re:root@.*#", "Kernel panic"]
    res = conn.expect_send(
        pre_pattern="",
        send_data="boot\n",
        post_pattern=branches,
        timeout=0.5,
    )
    assert res["post_matched"] is True
    assert res["timed_out"] is False
    # "Kernel panic" appeared earlier in the stream than "login:"
    assert res["post_matched_index"] == 3
    assert res["matched_index"] == 3
    assert res["post_matched_pattern"] == "Kernel panic"
    assert res["post_matched_text"] == "Kernel panic"
    assert "Starting kernel..." in res["output"]

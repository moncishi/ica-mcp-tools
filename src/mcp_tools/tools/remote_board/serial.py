"""Serial (pyserial) connection implementing ProtocolConnection.

Design (mirrors the battle-tested ``SerialTerminal``):

* a background **reader thread** drains the port into ``_rx_buffer`` and
  mirrors every byte into an optional capture file;
* a background **monitor thread** polls port presence once per second and
  raises ``connection_lost`` when the USB adapter disappears;
* ``expect_one`` / ``read_all`` / ``send_text`` are *blocking* primitives —
  the MCP tool layer must call them through ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
import time
from pathlib import Path

import serial
import serial.tools.list_ports

from mcp_tools.shared.interaction_log import get_interaction_logger
from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    ExecuteResult,
    ProtocolConnection,
    TransferResult,
    expand_escapes as _expand_escapes,
    normalize_newlines as _normalize_newlines,
)

logger = logging.getLogger(__name__)

ENCODING = "utf-8"
DEFAULT_RX_MAX_BYTES = 1024 * 1024
OUTPUT_MAX_BYTES = 64 * 1024
MAX_MULTILINE_OVERLAP = 4096
POLL_INTERVAL = 0.01  # seconds
ECHO_PROBE_S = 0.25  # a device silent this long is assumed not to echo
# How long a trailing CR waits for a possible LF before being consumed as a
# CR-only terminator.  Kept short: CR-only consoles pay this per echoed line.
CRLF_GRACE_S = 0.03
# Literal spellings a JSON client may send instead of the control characters.
_LINE_ENDING_ALIASES = {
    "\\r\\n": "\r\n",
    "\\r": "\r",
    "\\n": "\n",
}
_VALID_LINE_ENDINGS = ("\n", "\r", "\r\n")


def _first_line_end(data: bytes) -> int:
    """Exclusive end index of the first line, or ``-1`` when none is complete.

    ``\\n``, ``\\r`` and ``\\r\\n`` all terminate a line; a CRLF pair counts
    as one terminator so the ``\\n`` is consumed together with its ``\\r``.
    """
    ends = [i for i in (data.find(b"\r"), data.find(b"\n")) if i != -1]
    if not ends:
        return -1
    idx = min(ends)
    return idx + 2 if data[idx : idx + 2] == b"\r\n" else idx + 1


def _last_line_end(data: bytes) -> int:
    """Index of the last complete line terminator (``\\n`` or ``\\r``)."""
    return max(data.rfind(b"\n"), data.rfind(b"\r"))


def _line_ending(config: ConnectionConfig | None) -> str:
    """Terminator ``execute()`` appends to a command.

    Defaults to LF; a CR-only console must be told so at connect time, since
    the device would otherwise never run the command (it waits for CR).
    Literal two-character spellings (``"\\r"`` as backslash-r) are accepted
    because they are what a JSON client naturally sends.  Anything else falls
    back to LF rather than transmitting garbage.
    """
    ending = (config.line_ending if config else "") or ""
    ending = _LINE_ENDING_ALIASES.get(ending, ending)
    return ending if ending in _VALID_LINE_ENDINGS else "\n"


def _compile_pattern(pattern: object) -> re.Pattern[bytes]:
    """Normalise a user pattern into a bytes-mode regex.

    * ``"re:<expr>"`` → compiled from ``<expr>`` as-is
    * other ``str`` → literal match (escaped)
    * compiled pattern with a str body → recompiled in bytes mode
    * bytes / bytes-compiled pattern → compiled as-is
    """
    if isinstance(pattern, str):
        if pattern.startswith("re:"):
            return re.compile(pattern[3:].strip().encode(ENCODING), re.MULTILINE)
        return re.compile(re.escape(pattern.encode(ENCODING)))
    if hasattr(pattern, "search"):
        compiled: re.Pattern[bytes] = pattern  # type: ignore[assignment]
        if isinstance(compiled.pattern, str):
            return re.compile(compiled.pattern.encode(ENCODING), compiled.flags)
        return compiled
    if isinstance(pattern, bytes):
        return re.compile(pattern)
    raise ValueError(f"Unsupported pattern type: {type(pattern)}")


class SerialConnection(ProtocolConnection):
    """Serial-port connection via pyserial with a background RX pipeline."""

    def __init__(self) -> None:
        self._ser: serial.Serial | None = None
        self._config: ConnectionConfig | None = None
        self._lock = asyncio.Lock()
        # RX pipeline + hardware / capture handle synchronization
        self._rx_buffer = bytearray()
        self._rx_lock = threading.Lock()
        self._io_lock = threading.Lock()
        self._capture_lock = threading.Lock()
        self._op_lock = threading.RLock()
        self._op_cancel = threading.Event()
        self._rx_max = DEFAULT_RX_MAX_BYTES
        self._reconnect_grace_s = 0.0
        self._dtr: bool | None = None
        self._rts: bool | None = None
        self._last_consumed_truncated = False
        self._stop_event = threading.Event()
        self._monitor_wake = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self._monitor_thread: threading.Thread | None = None
        self._capture_fh = None  # binary file handle for full RX history
        self.connection_lost = False
        self.reconnecting = False

    def _interaction_cid(self) -> str:
        return f"serial://{self._config.host}" if (self._config and self._config.host) else ""

    def _open_serial_port(self, config: ConnectionConfig) -> serial.Serial:
        """Open the serial port, applying pre-open DTR/RTS when requested."""
        baudrate = config.baudrate
        if self._dtr is not None or self._rts is not None:
            # Construct without *port* so DTR/RTS are staged before open().
            ser = serial.Serial()
            ser.port = config.host
            ser.baudrate = baudrate
            ser.bytesize = 8
            ser.parity = "N"
            ser.stopbits = 1
            ser.timeout = 0.2
            ser.write_timeout = config.timeout
            ser.xonxoff = False
            ser.rtscts = False
            ser.dsrdtr = False
            if self._dtr is not None:
                ser.dtr = bool(self._dtr)
            if self._rts is not None:
                ser.rts = bool(self._rts)
            ser.open()
        else:
            ser = serial.Serial(
                port=config.host,
                baudrate=baudrate,
                bytesize=8,
                parity="N",
                stopbits=1,
                timeout=0.2,
                write_timeout=config.timeout,
                xonxoff=False,
                rtscts=False,
                dsrdtr=False,
            )
        try:
            ser.set_buffer_size(rx=self._rx_max)  # Windows only
        except (AttributeError, TypeError, OSError, serial.SerialException):
            pass  # platform without tunable buffers
        return ser

    async def connect(self, config: ConnectionConfig) -> None:
        self._config = config
        self._rx_max = int(
            config.extra.get("rx_max_bytes", DEFAULT_RX_MAX_BYTES)
        )
        self._reconnect_grace_s = max(
            0.0, float(config.extra.get("reconnect_grace_s", 0.0) or 0.0)
        )
        self._dtr = config.extra.get("dtr")
        self._rts = config.extra.get("rts")
        self.connection_lost = False
        self.reconnecting = False
        self._stop_event.clear()
        self._monitor_wake.clear()

        def _open() -> serial.Serial:
            ser = self._open_serial_port(config)
            if config.capture_file:
                capture = Path(config.capture_file)
                try:
                    capture.parent.mkdir(parents=True, exist_ok=True)
                    with self._capture_lock:
                        # Long-lived append handle, closed by disconnect().
                        self._capture_fh = open(capture, "ab")  # noqa: SIM115
                except OSError:
                    # Do not leak the just-opened port handle.
                    ser.close()
                    raise
            return ser

        self._ser = await asyncio.to_thread(_open)

        self._reader_thread = threading.Thread(
            target=self._reader_loop, name="serial-rx", daemon=True
        )
        self._reader_thread.start()
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop, name="serial-monitor", daemon=True
        )
        self._monitor_thread.start()

        logger.info(
            "Serial: connected %s @ %d baud (capture=%s)",
            self._ser.port,
            self._ser.baudrate,
            config.capture_file or "-",
        )
        get_interaction_logger().log_event(
            "serial",
            self._interaction_cid(),
            "event",
            f"connected port={config.host} baud={config.baudrate} capture={config.capture_file or '-'}",
        )

    async def disconnect(self) -> None:
        self._op_cancel.set()
        async with self._lock:
            self._stop_event.set()
            self._monitor_wake.set()
            self.reconnecting = False
            for thread in (self._reader_thread, self._monitor_thread):
                if thread is not None and thread.is_alive():
                    await asyncio.to_thread(thread.join, 2.0)
            self._reader_thread = None
            self._monitor_thread = None

            with self._io_lock:
                if self._ser and self._ser.is_open:
                    try:
                        self._ser.close()
                    except (serial.SerialException, OSError):
                        logger.warning("Serial: error while closing port", exc_info=True)
                    logger.info("Serial: disconnected")
                self._ser = None

            with self._capture_lock:
                if self._capture_fh is not None:
                    try:
                        self._capture_fh.close()
                    finally:
                        self._capture_fh = None

            if self._interaction_cid():
                get_interaction_logger().log_event(
                    "serial", self._interaction_cid(), "event", "disconnected"
                )

    # ------------------------------------------------------------------ #
    #  Background threads
    # ------------------------------------------------------------------ #

    def _reader_loop(self) -> None:
        """Drain the port into ``_rx_buffer`` (bounded) and the capture file."""
        while not self._stop_event.is_set():
            if self.connection_lost:
                break
            if self.reconnecting:
                time.sleep(0.05)
                continue
            try:
                with self._io_lock:
                    ser = self._ser
                    if ser is None or not ser.is_open:
                        if self._reconnect_grace_s > 0 and self.reconnecting:
                            data = b""
                        else:
                            break
                    else:
                        waiting = ser.in_waiting
                        data = ser.read(min(waiting, 4096)) if waiting > 0 else b""
                if not data:
                    time.sleep(POLL_INTERVAL)
                    continue
                with self._rx_lock:
                    self._rx_buffer.extend(data)
                    overflow = len(self._rx_buffer) - self._rx_max
                    if overflow > 0:
                        del self._rx_buffer[:overflow]  # drop oldest
                with self._capture_lock:
                    if self._capture_fh is not None:
                        self._capture_fh.write(data)
                        self._capture_fh.flush()
                get_interaction_logger().log_rx_chunk(
                    "serial", self._interaction_cid(), data
                )
            except (serial.SerialException, OSError):
                port = self._config.host if self._config else "?"
                if self._reconnect_grace_s > 0 and not self._stop_event.is_set():
                    if not self.reconnecting:
                        logger.warning(
                            "Serial: %s lost momentarily, waiting up to %.1fs to reconnect",
                            port,
                            self._reconnect_grace_s,
                        )
                        get_interaction_logger().log_event(
                            "serial",
                            self._interaction_cid(),
                            "event",
                            f"reconnecting grace={self._reconnect_grace_s}s",
                        )
                    self.reconnecting = True
                    with self._io_lock:
                        if self._ser is not None:
                            try:
                                self._ser.close()
                            except Exception:  # noqa: BLE001
                                pass
                            self._ser = None
                    self._monitor_wake.set()
                    time.sleep(0.05)
                    continue
                if not self.connection_lost:
                    logger.error("Serial: %s raised, device likely unplugged", port)
                    self.connection_lost = True
                    get_interaction_logger().log_event(
                        "serial",
                        self._interaction_cid(),
                        "event",
                        f"connection_lost port={port}",
                    )
                break
            except Exception:  # reader must never die silently
                logger.warning("Serial: reader error", exc_info=True)
                time.sleep(POLL_INTERVAL)

    def _monitor_loop(self) -> None:
        """Poll port presence once per second; attempt grace reconnect if configured."""
        port = self._config.host if self._config else ""
        grace_deadline: float | None = None
        while not self._stop_event.is_set():
            poll_interval = 0.15 if self.reconnecting else 1.0
            self._monitor_wake.wait(poll_interval)
            self._monitor_wake.clear()
            if self._stop_event.is_set() or self.connection_lost:
                break

            present = self._port_present(port)
            if present and not self.reconnecting:
                continue

            if self._reconnect_grace_s <= 0:
                if not present:
                    logger.error("Serial: %s disconnected", port)
                    self.connection_lost = True
                    break
                continue

            if grace_deadline is None:
                grace_deadline = time.monotonic() + self._reconnect_grace_s
                if not self.reconnecting:
                    logger.warning(
                        "Serial: %s disappeared, attempting reconnect within %.1fs",
                        port,
                        self._reconnect_grace_s,
                    )
                    self.reconnecting = True
                    with self._io_lock:
                        if self._ser is not None:
                            try:
                                self._ser.close()
                            except Exception:  # noqa: BLE001
                                pass
                            self._ser = None

            if present and self._config is not None:
                try:
                    new_ser = self._open_serial_port(self._config)
                except (serial.SerialException, OSError):
                    new_ser = None
                if new_ser is not None:
                    with self._io_lock:
                        self._ser = new_ser
                    self.reconnecting = False
                    grace_deadline = None
                    logger.info(
                        "Serial: %s reconnected cleanly within grace window", port
                    )
                    get_interaction_logger().log_event(
                        "serial", self._interaction_cid(), "event", "reconnected"
                    )
                    continue

            if time.monotonic() >= grace_deadline:
                logger.error(
                    "Serial: %s disconnected (reconnect grace %.1fs expired)",
                    port,
                    self._reconnect_grace_s,
                )
                self.reconnecting = False
                self.connection_lost = True
                get_interaction_logger().log_event(
                    "serial",
                    self._interaction_cid(),
                    "event",
                    f"connection_lost grace_expired={self._reconnect_grace_s}s",
                )
                break

    @staticmethod
    def _port_present(port: str) -> bool:
        wanted = os.path.normcase(port)
        return any(
            os.path.normcase(p.device) == wanted
            for p in serial.tools.list_ports.comports()
        )

    def _run_with_op_lock(self, fn, *args, **kwargs):
        """Run a blocking serial operation serialized by ``_op_lock``."""
        with self._op_lock:
            return fn(*args, **kwargs)

    async def execute(self, command: str, timeout: float) -> ExecuteResult:
        """Send *command*, wait for the prompt, return the text in between."""
        async with self._lock:
            self._op_cancel.clear()
            task = asyncio.ensure_future(
                asyncio.to_thread(
                    self._run_with_op_lock, self._execute_sync, command, timeout
                )
            )
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                self._op_cancel.set()
                try:
                    await asyncio.wait_for(task, timeout=1.0)
                except (asyncio.TimeoutError, Exception):
                    pass
                raise

    def _execute_sync(self, command: str, timeout: float) -> ExecuteResult:
        self._assert_connected()
        started = time.monotonic()
        prompt = self._config.prompt_pattern if self._config else r".*[#$>]\s*$"
        prompt_re = re.compile(prompt.encode(ENCODING))

        self.send_text(command + _line_ending(self._config))
        consumed, matched = self._expect_raw(
            prompt_re, timeout, consume_lines=False
        )

        if matched:
            consumed = consumed[: len(consumed) - len(matched)]

        # Strip the echoed command when it appears as the first line.  A
        # stray leading space is common: the prompt's trailing whitespace can
        # arrive after the prompt match, so it lands in front of the next
        # echo.  Comparing stripped (rather than exact) keeps the echo removal
        # working in that race — observed ~7% of calls at 9600 baud.
        # The offset stays in byte space: decoding first would shift it for
        # multi-byte characters.
        sent_cmd = _expand_escapes(command)
        end = _first_line_end(consumed)
        if end != -1:
            first_line = consumed[:end].decode(ENCODING, errors="replace").strip("\r\n")
            if first_line.strip() == sent_cmd.strip():
                consumed = consumed[end:]
        raw = consumed.decode(ENCODING, errors="replace")

        return ExecuteResult(
            output=_normalize_newlines(raw.strip("\r\n")),
            timed_out=matched is None,
            duration_ms=round((time.monotonic() - started) * 1000, 2),
        )
    # ------------------------------------------------------------------ #
    #  Blocking primitives — call via asyncio.to_thread from the tools
    # ------------------------------------------------------------------ #

    def expect_one(self, pattern: object, timeout: float = 10.0) -> str | None:
        """Wait for *pattern* in the RX stream, return the matched text.

        Complete lines are consumed while waiting (the trailing partial line
        is kept) so a chatty device cannot grow the buffer unbounded.  On a
        hit everything up to and including the match is consumed.  Returns
        ``None`` on timeout, stop or ``connection_lost``.

        Line breaks are normalised to ``\n``: devices that end a line with a
        bare CR (common on embedded consoles) would otherwise deliver one
        giant string with no usable line structure.
        """
        _, matched = self._expect_raw(
            _compile_pattern(pattern), timeout, consume_lines=True
        )
        if matched is None:
            return None
        return _normalize_newlines(matched.decode(ENCODING, errors="replace"))

    def _expect_raw(
        self,
        pattern: re.Pattern[bytes],
        timeout: float,
        consume_lines: bool,
        *,
        _tail_limit: int = 0,
    ) -> tuple[bytes, bytes | None]:
        """Return ``(consumed_bytes, matched_bytes | None)``.

        Snapshot, match and consume all happen under the same ``_rx_lock``
        hold.  When ``consume_lines=True``, completed lines removed from
        ``_rx_buffer`` keep a small bounded overlap window locally so cross-line
        patterns still match without rescanning large history buffers.
        """
        deadline = time.monotonic() + timeout
        consumed = bytearray()
        self._last_consumed_truncated = False
        overlap = bytearray()
        overlap_cap = min(MAX_MULTILINE_OVERLAP, self._rx_max)

        def _append_consumed(chunk: bytes) -> None:
            if not chunk:
                return
            consumed.extend(chunk)
            if _tail_limit > 0 and len(consumed) > _tail_limit:
                del consumed[: len(consumed) - _tail_limit]
                self._last_consumed_truncated = True

        while time.monotonic() < deadline:
            if (
                self._stop_event.is_set()
                or self._op_cancel.is_set()
                or self.connection_lost
                or self.reconnecting
            ):
                break

            progressed = False
            with self._rx_lock:
                data = bytes(self._rx_buffer)
                if data:
                    search_buf = bytes(overlap) + data if overlap else data
                    hit = pattern.search(search_buf)
                    if hit:
                        consume_in_data = max(0, hit.end() - len(overlap))
                        _append_consumed(data[:consume_in_data])
                        del self._rx_buffer[:consume_in_data]
                        return bytes(consumed), hit.group(0)

                    if consume_lines:
                        newline = _last_line_end(data)
                        if newline != -1:
                            chunk = data[: newline + 1]
                            _append_consumed(chunk)
                            del self._rx_buffer[: newline + 1]
                            overlap.extend(chunk)
                            if len(overlap) > overlap_cap:
                                del overlap[: len(overlap) - overlap_cap]
                            progressed = True

            if not progressed:
                time.sleep(POLL_INTERVAL)

        return bytes(consumed), None

    def read_all(self, timeout: float = 5.0) -> bytes:
        """Take and clear the whole buffer; wait up to *timeout* for data."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._op_cancel.is_set() or self._stop_event.is_set():
                return b""
            if self.reconnecting:
                port = self._config.host if self._config else "?"
                raise RuntimeError(f"Serial: {port} reconnecting")
            with self._rx_lock:
                if self._rx_buffer:
                    data = bytes(self._rx_buffer)
                    self._rx_buffer.clear()
                    return data
            if self.connection_lost:
                raise RuntimeError(
                    f"Serial: {self._config.host if self._config else '?'} disconnected"
                )
            time.sleep(POLL_INTERVAL)
        return b""

    def send_text(self, data: str, timeout: float | None = None) -> int:
        """Expand ``\\xNN`` escapes and write; returns bytes written."""
        self._assert_connected()
        payload = _expand_escapes(data).encode(ENCODING, errors="replace")
        with self._io_lock:
            self._assert_connected()
            if timeout is not None:
                prev_timeout = getattr(self._ser, "write_timeout", None)
                self._ser.write_timeout = timeout
                try:
                    self._ser.write(payload)
                finally:
                    self._ser.write_timeout = prev_timeout
            else:
                self._ser.write(payload)
        get_interaction_logger().log_event(
            "serial",
            self._interaction_cid(),
            "tx",
            repr(payload.decode(ENCODING, errors="replace")),
        )
        return len(payload)

    def set_baud(self, baudrate: int) -> None:
        """Change the baud rate on the open port — no reconnect.

        pyserial reconfigures the port in place (``SetCommState`` on
        Windows), so the reader thread and the capture handle keep running
        and the capture timeline has no gap.
        """
        with self._io_lock:
            self._assert_connected()
            self._ser.baudrate = baudrate
            if self._config is not None:
                self._config.baudrate = baudrate
        port = self._config.host if self._config else "?"
        logger.info("Serial: %s now at %d baud", port, baudrate)
        get_interaction_logger().log_event(
            "serial", self._interaction_cid(), "event", f"baud={baudrate}"
        )

    def expect_send(
        self,
        pre_pattern: str,
        send_data: str,
        post_pattern: str,
        timeout: float,
        legacy_match: bool = False,
        append_line_ending: bool = False,
    ) -> dict:
        """The U-Boot primitive: wait → send → wait.

        Empty patterns are treated as "nothing to match" and report ``True``.
        ``timed_out`` is only set when a *requested* pattern was not seen —
        a pre-pattern timeout skips the send entirely.

        Unless *legacy_match* is set, the post phase only considers data
        arriving **after** ``send_data`` is written: the leftover backlog is
        dropped (counted in ``ignored_stale_bytes``) and the echoed command
        lines are absorbed first (``ignored_echo_bytes``).  Text consumed
        after echo absorption during the ``post_pattern`` wait (including on
        timeout) is returned in ``output`` (tail-bounded to 64 KB with
        ``output_truncated``).
        """
        self._raise_if_disconnected()
        result = {
            "pre_matched": not pre_pattern,
            "post_matched": not post_pattern,
            "matched_text": "",
            "pre_matched_text": "",
            "post_matched_text": "",
            "output": "",
            "output_truncated": False,
            "timed_out": False,
            "ignored_stale_bytes": 0,
            "ignored_echo_bytes": 0,
            "matched_after_send": False,
        }

        if pre_pattern:
            text = self.expect_one(pre_pattern, timeout)
            if text is None:
                if self._op_cancel.is_set():
                    result["timed_out"] = True
                    return result
                self._raise_if_disconnected()
                result["timed_out"] = True
                return result
            result["pre_matched"] = True
            result["pre_matched_text"] = text
            result["matched_text"] = text

        if self._op_cancel.is_set():
            return result

        effective_send = send_data
        if append_line_ending and effective_send:
            if not _expand_escapes(effective_send).endswith(("\r", "\n")):
                effective_send = effective_send + _line_ending(self._config)

        strict_post = bool(effective_send) and not legacy_match
        if effective_send:
            if strict_post:
                result["ignored_stale_bytes"] = self._flush_rx()
            self.send_text(effective_send)

        if post_pattern:
            if strict_post:
                result["ignored_echo_bytes"] = self._skip_echo(effective_send)
            consumed, matched = self._expect_raw(
                _compile_pattern(post_pattern),
                timeout,
                consume_lines=True,
                _tail_limit=OUTPUT_MAX_BYTES,
            )
            truncated = self._last_consumed_truncated
            if matched is None:
                self._raise_if_disconnected()
                with self._rx_lock:
                    tail_partial = bytes(self._rx_buffer)
                full_raw = consumed + tail_partial
                if len(full_raw) > OUTPUT_MAX_BYTES:
                    full_raw = full_raw[-OUTPUT_MAX_BYTES:]
                    truncated = True
                result["output"] = _normalize_newlines(
                    full_raw.decode(ENCODING, errors="replace")
                )
                result["output_truncated"] = truncated
                result["timed_out"] = True
                return result
            match_str = _normalize_newlines(matched.decode(ENCODING, errors="replace"))
            result["post_matched"] = True
            result["post_matched_text"] = match_str
            result["matched_text"] = match_str
            result["output"] = _normalize_newlines(
                consumed.decode(ENCODING, errors="replace")
            )
            result["output_truncated"] = truncated
            result["matched_after_send"] = strict_post

        return result

    def _flush_rx(self) -> int:
        """Drop and count everything buffered so far (send-time leftover)."""
        with self._rx_lock:
            stale = len(self._rx_buffer)
            self._rx_buffer.clear()
            return stale

    def _line_matches_echo(
        self, line_clean: bytes, want: bytes, prompt_re: re.Pattern[bytes] | None
    ) -> bool:
        """Match an echoed command line, allowing late whitespace or prompt prefix."""
        want_stripped = want.strip()
        if line_clean.lstrip() == want.lstrip():
            return True
        if not want_stripped:
            return False
        trimmed = line_clean.rstrip()
        if trimmed.endswith(want_stripped):
            prefix = trimmed[: len(trimmed) - len(want_stripped)]
            if not prefix.strip():
                return True
            if prompt_re is not None and prompt_re.search(prefix):
                return True
        return False

    def _skip_echo(self, send_data: str) -> int:
        """Absorb the echoed command lines that follow a write.

        A complete line is consumed when it matches the echoed command (with
        tolerance for late leading prompt whitespace or an inline prompt
        prefix such as ``=> cmd``).  Non-matching output is left untouched.
        """
        echoed = _expand_escapes(send_data)
        lines = [
            ln.strip("\r")
            for ln in re.split(r"\r\n|\n|\r", echoed)
            if ln.strip("\r")
        ]
        if not lines:
            return 0

        prompt_pat = (
            self._config.prompt_pattern if self._config else r".*[#$>]\s*$"
        )
        prompt_re = re.compile(prompt_pat.encode(ENCODING)) if prompt_pat else None

        ignored = 0
        deadline = time.monotonic() + ECHO_PROBE_S
        cr_grace_end = 0.0  # set when a trailing CR may still gain its LF
        for want_text in lines:
            want = want_text.encode(ENCODING)
            want_lstrip = want.lstrip()
            while True:
                if (
                    self._stop_event.is_set()
                    or self._op_cancel.is_set()
                    or self.connection_lost
                    or self.reconnecting
                ):
                    return ignored
                with self._rx_lock:
                    data = bytes(self._rx_buffer)
                if not data:
                    if time.monotonic() >= deadline:
                        return ignored
                    time.sleep(POLL_INTERVAL)
                    continue
                line_end = _first_line_end(data)
                if line_end == -1:
                    # Partial line: wait while it may still be the echo (possibly
                    # preceded by whitespace or a short prompt prefix like "=> ").
                    stripped = data.lstrip()
                    maybe_echo = (
                        stripped == want_lstrip[: len(stripped)]
                        or want_lstrip == stripped[: len(want_lstrip)]
                        or (len(data) <= len(want) + 64 and want_lstrip[:1] in data)
                    )
                    if maybe_echo:
                        if time.monotonic() >= deadline:
                            return ignored
                        time.sleep(POLL_INTERVAL)
                        continue
                    return ignored
                line_clean = data[:line_end].rstrip(b"\r\n")
                if not self._line_matches_echo(line_clean, want, prompt_re):
                    return ignored  # not the echo: leave it for the pattern
                # A lone CR at the buffer tail may still be the first half of
                # a CRLF in flight.  Give the LF a short grace window so the
                # pair is consumed as one terminator.
                if line_end == len(data) and data[-1:] == b"\r":
                    now = time.monotonic()
                    if cr_grace_end == 0.0:
                        cr_grace_end = now + CRLF_GRACE_S
                    if now < min(cr_grace_end, deadline):
                        time.sleep(POLL_INTERVAL)
                        continue
                with self._rx_lock:
                    del self._rx_buffer[:line_end]
                ignored += line_end
                cr_grace_end = 0.0
                deadline = time.monotonic() + ECHO_PROBE_S  # echo is flowing
                break
        return ignored

    def _raise_if_disconnected(self) -> None:
        """Turn a wait failure into an explicit error when unplugged or reconnecting."""
        port = self._config.host if self._config else "?"
        if self.reconnecting:
            raise RuntimeError(f"Serial: {port} reconnecting")
        if self.connection_lost or self._stop_event.is_set():
            raise RuntimeError(f"Serial: {port} disconnected")

    async def upload(self, local: str, remote: str) -> TransferResult:
        """Serial file upload has been removed (use TFTP or SSH instead)."""
        self._assert_connected()
        raise NotImplementedError(
            "Serial base64 file transfer has been removed; use tftp_control or ssh_upload"
        )

    async def download(self, remote: str, local: str) -> TransferResult:
        """Serial file download has been removed (use TFTP or SSH instead)."""
        self._assert_connected()
        raise NotImplementedError(
            "Serial base64 file transfer has been removed; use tftp_control or ssh_download"
        )

    async def send(self, data: bytes) -> None:
        with self._io_lock:
            self._assert_connected()
            self._ser.write(data)
        get_interaction_logger().log_event(
            "serial",
            self._interaction_cid(),
            "tx",
            repr(data.decode(ENCODING, errors="replace")),
        )

    async def recv(self, timeout: float) -> bytes:
        """Take whatever the reader thread has collected (take-and-clear)."""
        self._assert_connected()
        return await asyncio.to_thread(self.read_all, timeout)

    def _assert_connected(self) -> None:
        if self.reconnecting:
            port = self._config.host if self._config else "?"
            raise RuntimeError(f"Serial: {port} reconnecting")
        if self._ser is None or not self._ser.is_open:
            raise RuntimeError("Serial: not connected")

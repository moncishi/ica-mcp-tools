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

from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    ExecuteResult,
    ProtocolConnection,
    TransferResult,
)

logger = logging.getLogger(__name__)

ENCODING = "utf-8"
DEFAULT_RX_MAX_BYTES = 1024 * 1024
POLL_INTERVAL = 0.01  # seconds
ECHO_PROBE_S = 0.25  # a device silent this long is assumed not to echo


def _expand_escapes(s: str) -> str:
    """Decode ``\\xNN`` escape sequences into actual control characters.

    Example: ``"\\x03"`` (4 chars) → ``"\\x03"`` (1 char, Ctrl+C).
    Only ``\\x`` hex escapes are expanded; other backslash sequences are kept
    as-is so paths like ``C:\\Users`` are not corrupted.
    """
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), s)


def _compile_pattern(pattern: object) -> re.Pattern[bytes]:
    """Normalise a user pattern into a bytes-mode regex.

    * ``"re:<expr>"`` → compiled from ``<expr>`` as-is
    * other ``str`` → literal match (escaped)
    * compiled pattern with a str body → recompiled in bytes mode
    * bytes / bytes-compiled pattern → compiled as-is
    """
    if isinstance(pattern, str):
        if pattern.startswith("re:"):
            return re.compile(pattern[3:].strip().encode(ENCODING))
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
        # RX pipeline
        self._rx_buffer = bytearray()
        self._rx_lock = threading.Lock()
        self._rx_max = DEFAULT_RX_MAX_BYTES
        self._stop_event = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self._monitor_thread: threading.Thread | None = None
        self._capture_fh = None  # binary file handle for full RX history
        self.connection_lost = False

    async def connect(self, config: ConnectionConfig) -> None:
        self._config = config
        self._rx_max = int(
            config.extra.get("rx_max_bytes", DEFAULT_RX_MAX_BYTES)
        )
        self.connection_lost = False
        self._stop_event.clear()

        def _open() -> serial.Serial:
            ser = serial.Serial(
                port=config.host,
                baudrate=config.baudrate,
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

            if config.capture_file:
                capture = Path(config.capture_file)
                try:
                    capture.parent.mkdir(parents=True, exist_ok=True)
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

    async def disconnect(self) -> None:
        async with self._lock:
            self._stop_event.set()
            for thread in (self._reader_thread, self._monitor_thread):
                if thread is not None and thread.is_alive():
                    await asyncio.to_thread(thread.join, 1.0)
            self._reader_thread = None
            self._monitor_thread = None

            if self._ser and self._ser.is_open:
                try:
                    self._ser.close()
                except (serial.SerialException, OSError):
                    logger.warning("Serial: error while closing port", exc_info=True)
                logger.info("Serial: disconnected")
            self._ser = None

            if self._capture_fh is not None:
                try:
                    self._capture_fh.close()
                finally:
                    self._capture_fh = None

    # ------------------------------------------------------------------ #
    #  Background threads
    # ------------------------------------------------------------------ #

    def _reader_loop(self) -> None:
        """Drain the port into ``_rx_buffer`` (bounded) and the capture file."""
        while not self._stop_event.is_set():
            try:
                if self._ser is None or not self._ser.is_open:
                    break
                waiting = self._ser.in_waiting
                if waiting > 0:
                    data = self._ser.read(min(waiting, 4096))
                    if not data:
                        time.sleep(POLL_INTERVAL)
                        continue
                    with self._rx_lock:
                        self._rx_buffer.extend(data)
                        overflow = len(self._rx_buffer) - self._rx_max
                        if overflow > 0:
                            del self._rx_buffer[:overflow]  # drop oldest
                    if self._capture_fh is not None:
                        self._capture_fh.write(data)
                        self._capture_fh.flush()
                else:
                    time.sleep(POLL_INTERVAL)
            except (serial.SerialException, OSError):
                if not self.connection_lost:
                    logger.error(
                        "Serial: %s raised, device likely unplugged",
                        self._config.host if self._config else "?",
                    )
                    self.connection_lost = True
                break
            except Exception:  # reader must never die silently
                logger.warning("Serial: reader error", exc_info=True)
                time.sleep(POLL_INTERVAL)

    def _monitor_loop(self) -> None:
        """Poll port presence once per second until stopped or lost."""
        port = self._config.host if self._config else ""
        while not self._stop_event.wait(1.0):
            if not self._port_present(port):
                logger.error("Serial: %s disconnected", port)
                self.connection_lost = True
                break

    @staticmethod
    def _port_present(port: str) -> bool:
        wanted = os.path.normcase(port)
        return any(
            os.path.normcase(p.device) == wanted
            for p in serial.tools.list_ports.comports()
        )

    async def execute(self, command: str, timeout: float) -> ExecuteResult:
        """Send *command*, wait for the prompt, return the text in between."""
        return await asyncio.to_thread(self._execute_sync, command, timeout)

    def _execute_sync(self, command: str, timeout: float) -> ExecuteResult:
        self._assert_connected()
        prompt = self._config.prompt_pattern if self._config else r".*[#$>]\s*$"
        prompt_re = re.compile(prompt.encode(ENCODING))

        self.send_text(command + "\n")
        consumed, matched = self._expect_raw(
            prompt_re, timeout, consume_lines=False
        )

        if matched:
            consumed = consumed[: len(consumed) - len(matched)]
        raw = consumed.decode(ENCODING, errors="replace")

        # Strip the echoed command when it appears as the first line.  A
        # stray leading space is common: the prompt's trailing whitespace can
        # arrive after the prompt match, so it lands in front of the next
        # echo.  Comparing stripped (rather than exact) keeps the echo removal
        # working in that race — observed ~7% of calls at 9600 baud.
        if raw:
            sent_cmd = _expand_escapes(command)
            idx = raw.find("\n")
            if idx != -1:
                first_line = raw[:idx].strip("\r")
                if first_line.strip() == sent_cmd.strip():
                    raw = raw[idx + 1 :]

        return ExecuteResult(
            output=raw.strip("\r\n"),
            timed_out=matched is None,
            duration_ms=0.0,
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
        """
        _, matched = self._expect_raw(
            _compile_pattern(pattern), timeout, consume_lines=True
        )
        if matched is None:
            return None
        return matched.decode(ENCODING, errors="replace")

    def _expect_raw(
        self,
        pattern: re.Pattern[bytes],
        timeout: float,
        consume_lines: bool,
    ) -> tuple[bytes, bytes | None]:
        """Return ``(consumed_bytes, matched_bytes | None)``.

        Snapshot, match and consume all happen under the same ``_rx_lock``
        hold.  Splitting them (snapshot, release, match, re-acquire, consume)
        raced with the reader thread's overflow trim: bytes dropped from the
        front between the two acquisitions shifted the offsets, so the
        consume step silently deleted live data after the match.
        """
        deadline = time.monotonic() + timeout
        consumed = bytearray()

        while time.monotonic() < deadline:
            if self._stop_event.is_set() or self.connection_lost:
                break

            progressed = False
            with self._rx_lock:
                data = bytes(self._rx_buffer)
                if data:
                    hit = pattern.search(data)
                    if hit:
                        consumed.extend(data[: hit.end()])
                        del self._rx_buffer[: hit.end()]
                        return bytes(consumed), hit.group(0)

                    if consume_lines:
                        newline = data.rfind(b"\n")
                        if newline != -1:
                            consumed.extend(data[: newline + 1])
                            del self._rx_buffer[: newline + 1]
                            progressed = True

            if not progressed:
                time.sleep(POLL_INTERVAL)

        return bytes(consumed), None

    def read_all(self, timeout: float = 5.0) -> bytes:
        """Take and clear the whole buffer; wait up to *timeout* for data."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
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

    def send_text(self, data: str) -> int:
        """Expand ``\\xNN`` escapes and write; returns bytes written."""
        self._assert_connected()
        payload = _expand_escapes(data).encode(ENCODING, errors="replace")
        self._ser.write(payload)
        return len(payload)

    def set_baud(self, baudrate: int) -> None:
        """Change the baud rate on the open port — no reconnect.

        pyserial reconfigures the port in place (``SetCommState`` on
        Windows), so the reader thread and the capture handle keep running
        and the capture timeline has no gap.
        """
        self._assert_connected()
        self._ser.baudrate = baudrate
        if self._config is not None:
            self._config.baudrate = baudrate
        port = self._config.host if self._config else "?"
        logger.info("Serial: %s now at %d baud", port, baudrate)

    def expect_send(
        self,
        pre_pattern: str,
        send_data: str,
        post_pattern: str,
        timeout: float,
        legacy_match: bool = False,
    ) -> dict:
        """The U-Boot primitive: wait → send → wait.

        Empty patterns are treated as "nothing to match" and report ``True``.
        ``timed_out`` is only set when a *requested* pattern was not seen —
        a pre-pattern timeout skips the send entirely.

        Unless *legacy_match* is set, the post phase only considers data
        arriving **after** ``send_data`` is written: the leftover backlog is
        dropped (counted in ``ignored_stale_bytes``) and the echoed command
        lines are absorbed first (``ignored_echo_bytes``).  Together they
        prevent the classic false "done" — a stale ``=>`` or an echoed
        ``=> run upgrade_all`` satisfying ``post_pattern`` while the device
        has only just started working.  ``legacy_match=True`` restores the
        old whole-buffer matching.  Nothing is lost: the capture file still
        holds every received byte.  A call with empty ``send_data``
        (wait-only) keeps the old whole-buffer semantics on purpose.
        """
        result = {
            "pre_matched": not pre_pattern,
            "post_matched": not post_pattern,
            "matched_text": "",
            "timed_out": False,
            "ignored_stale_bytes": 0,
            "ignored_echo_bytes": 0,
            "matched_after_send": False,
        }

        if pre_pattern:
            text = self.expect_one(pre_pattern, timeout)
            if text is None:
                self._raise_if_disconnected()
                result["timed_out"] = True
                return result
            result["pre_matched"] = True
            result["matched_text"] = text

        strict_post = bool(send_data) and not legacy_match
        if send_data:
            if strict_post:
                result["ignored_stale_bytes"] = self._flush_rx()
            self.send_text(send_data)

        if post_pattern:
            if strict_post:
                result["ignored_echo_bytes"] = self._skip_echo(send_data)
            text = self.expect_one(post_pattern, timeout)
            if text is None:
                self._raise_if_disconnected()
                result["timed_out"] = True
                return result
            result["post_matched"] = True
            result["matched_text"] = text
            result["matched_after_send"] = strict_post

        return result

    def _flush_rx(self) -> int:
        """Drop and count everything buffered so far (send-time leftover)."""
        with self._rx_lock:
            stale = len(self._rx_buffer)
            self._rx_buffer.clear()
            return stale

    def _skip_echo(self, send_data: str) -> int:
        """Absorb the echoed command lines that follow a write.

        A complete line is consumed only when it equals the corresponding
        echoed line of *send_data* (escapes expanded); the first line that
        differs is left in the buffer for the caller's pattern, so a device
        that does not echo loses nothing.  A device silent for
        ``ECHO_PROBE_S`` is treated as non-echoing and matching proceeds.
        """
        echoed = _expand_escapes(send_data)
        lines = [
            ln.strip("\r")
            for ln in re.split(r"\r\n|\n|\r", echoed)
            if ln.strip("\r")
        ]
        if not lines:
            return 0

        ignored = 0
        deadline = time.monotonic() + ECHO_PROBE_S
        for want_text in lines:
            want = want_text.encode(ENCODING)
            while True:
                if self._stop_event.is_set() or self.connection_lost:
                    return ignored
                with self._rx_lock:
                    data = bytes(self._rx_buffer)
                if not data:
                    if time.monotonic() >= deadline:
                        return ignored
                    time.sleep(POLL_INTERVAL)
                    continue
                newline = data.find(b"\n")
                if newline == -1:
                    # Partial line: keep waiting only while it still looks
                    # like the echo arriving byte by byte.
                    if data == want[: len(data)] or want == data[: len(want)]:
                        if time.monotonic() >= deadline:
                            return ignored
                        time.sleep(POLL_INTERVAL)
                        continue
                    return ignored
                if data[:newline].rstrip(b"\r") != want:
                    return ignored  # not the echo: leave it for the pattern
                with self._rx_lock:
                    del self._rx_buffer[: newline + 1]
                ignored += newline + 1
                deadline = time.monotonic() + ECHO_PROBE_S  # echo is flowing
                break
        return ignored

    def _raise_if_disconnected(self) -> None:
        """Turn a silent wait failure into an explicit error when unplugged."""
        if self.connection_lost or self._stop_event.is_set():
            port = self._config.host if self._config else "?"
            raise RuntimeError(f"Serial: {port} disconnected")

    async def upload(self, local: str, remote: str) -> TransferResult:
        """Upload via serial (chunked base64)."""
        from mcp_tools.tools.remote_board.file_transfer import upload_base64

        async with self._lock:
            self._assert_connected()
            return await upload_base64(self, local, remote)

    async def download(self, remote: str, local: str) -> TransferResult:
        """Download via serial (chunked base64)."""
        from mcp_tools.tools.remote_board.file_transfer import download_base64

        async with self._lock:
            self._assert_connected()
            return await download_base64(self, remote, local)

    async def send(self, data: bytes) -> None:
        self._assert_connected()
        self._ser.write(data)

    async def recv(self, timeout: float) -> bytes:
        """Take whatever the reader thread has collected (take-and-clear)."""
        self._assert_connected()
        return await asyncio.to_thread(self.read_all, timeout)

    def _assert_connected(self) -> None:
        if self._ser is None or not self._ser.is_open:
            raise RuntimeError("Serial: not connected")

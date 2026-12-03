"""Mock 115200-baud UART device and stress test for SerialConnection.

Simulates a realistic 115200 bps (8N1 => 11,520 bytes/s) embedded Linux /
U-Boot serial console with FIFO-chunked TX pacing, command echo, ANSI colored
prompts, occasional async kernel noise, multi-branch boot outcomes, and
long burst dumps.

Usage:
  # Fast unit/smoke test (pytest):
  pytest tests/remote_board/test_serial_mock_stress.py

  # Full 10-minute 115200-baud soak / stress test:
  PYTHONPATH=src python3 tests/remote_board/test_serial_mock_stress.py --duration 600
"""

from __future__ import annotations

import argparse
import asyncio
import os
import queue
import random
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

# Allow running standalone in environments without optional runtime packages
if __name__ == "__main__":
    import types
    from unittest.mock import MagicMock

    repo_src = str(Path(__file__).resolve().parents[2] / "src")
    if repo_src not in sys.path:
        sys.path.insert(0, repo_src)
    for _mod in ("fastmcp", "fastmcp.exceptions", "scp", "psutil", "paramiko"):
        if _mod not in sys.modules:
            _m = types.ModuleType(_mod)
            _m.FastMCP = MagicMock
            _m.ToolError = Exception
            _m.SCPClient = MagicMock
            sys.modules[_mod] = _m
    try:
        import serial as _serial  # noqa: F401
    except ImportError:
        _s = types.ModuleType("serial")

        class _SerialException(Exception):
            pass

        _s.SerialException = _SerialException
        _s.Serial = MagicMock
        _tools = types.ModuleType("serial.tools")
        _lp = types.ModuleType("serial.tools.list_ports")
        _lp.comports = MagicMock(return_value=[])
        _tools.list_ports = _lp
        _s.tools = _tools
        sys.modules["serial"] = _s
        sys.modules["serial.tools"] = _tools
        sys.modules["serial.tools.list_ports"] = _lp

from mcp_tools.tools.remote_board.protocol import ConnectionConfig
from mcp_tools.tools.remote_board.serial import SerialConnection


class MockUart115200:
    """Thread-safe 115200 bps (8N1) mock pyserial.Serial implementation.

    Emits device responses at true wire speed (``baudrate / 10`` bytes/s) in
    small UART FIFO chunks (16-64 bytes) so reader/Condition/idle-timeout/echo
    code paths experience realistic timing.
    """

    def __init__(
        self,
        port: str = "MOCK_COM3",
        baudrate: int = 115200,
        seed: int = 42,
    ) -> None:
        self.port = port
        self.baudrate = baudrate
        self.timeout = 0.2
        self.write_timeout = 30.0
        self.is_open = True

        self._rng = random.Random(seed)
        self._rx_lock = threading.Lock()
        self._rx_pipe = bytearray()  # bytes ready for host to read()
        self._tx_queue: queue.Queue[bytes | None] = queue.Queue()
        self._cmd_buf = bytearray()
        self._stop = threading.Event()
        self.total_tx_bytes = 0
        self.total_rx_bytes = 0

        self._emitter = threading.Thread(
            target=self._emit_loop, name="mock-uart-tx", daemon=True
        )
        self._emitter.start()

    @property
    def bytes_per_sec(self) -> float:
        return max(1.0, self.baudrate / 10.0)

    @property
    def in_waiting(self) -> int:
        with self._rx_lock:
            return len(self._rx_pipe)

    def read(self, size: int = 1) -> bytes:
        if not self.is_open:
            raise OSError("Mock port closed")
        with self._rx_lock:
            if not self._rx_pipe:
                return b""
            chunk = bytes(self._rx_pipe[:size])
            del self._rx_pipe[:size]
            return chunk

    def write(self, data: bytes) -> int:
        if not self.is_open:
            raise OSError("Mock port closed")
        self.total_tx_bytes += len(data)
        self._cmd_buf.extend(data)
        # Process complete lines terminated by \r or \n
        while True:
            idx_r = self._cmd_buf.find(b"\r")
            idx_n = self._cmd_buf.find(b"\n")
            ends = [i for i in (idx_r, idx_n) if i != -1]
            if not ends:
                break
            idx = min(ends)
            cmd_raw = bytes(self._cmd_buf[:idx])
            if self._cmd_buf[idx : idx + 2] == b"\r\n":
                del self._cmd_buf[: idx + 2]
            else:
                del self._cmd_buf[: idx + 1]
            self._handle_command(cmd_raw.decode("utf-8", errors="replace").strip())
        return len(data)

    def inject_async(self, payload: bytes) -> None:
        """Schedule asynchronous device output (e.g. boot banner or kernel log)."""
        if not self._stop.is_set():
            self._tx_queue.put(payload)

    def close(self) -> None:
        self.is_open = False
        self._stop.set()
        self._tx_queue.put(None)
        if self._emitter.is_alive():
            self._emitter.join(timeout=1.0)

    def _handle_command(self, cmd: str) -> None:
        prompt = b"\x1b[32mroot@board:~#\x1b[0m "
        echo = (cmd + "\r\n").encode("utf-8")

        if cmd == "uname":
            body = b"Linux board-arm64 6.6.18 #1 SMP PREEMPT aarch64 GNU/Linux\r\n"
            self._tx_queue.put(echo + body + prompt)
        elif cmd.startswith("burst "):
            try:
                lines = int(cmd.split()[1])
            except (IndexError, ValueError):
                lines = 40
            chunks = [echo]
            for i in range(lines):
                chunks.append(
                    f"[{i:04d}] 115200bps stress payload line abcdefghijklmnopqrstuvwxyz0123456789\r\n".encode(
                        "utf-8"
                    )
                )
            chunks.append(prompt)
            self._tx_queue.put(b"".join(chunks))
        elif cmd == "boot_branch":
            branch = self._rng.choice(
                [
                    b"U-Boot 2024.01\r\nU-Boot> ",
                    b"OpenWrt 23.05\r\nboard login: ",
                    b"Boot complete\r\nroot@board:~# ",
                    b"[ 1.234] Kernel panic - not syncing: VFS\r\n",
                ]
            )
            self._tx_queue.put(echo + branch)
        elif cmd == "slow_hang":
            self._tx_queue.put(echo + b"Waiting for link...\r\nStill waiting...\r\n")
        else:
            body = f"OK:{cmd}\r\n".encode("utf-8")
            self._tx_queue.put(echo + body + prompt)

    def _emit_loop(self) -> None:
        """Pace outgoing bytes at exact 115200 bps (11,520 B/s) in FIFO chunks."""
        bps = self.bytes_per_sec
        while not self._stop.is_set():
            try:
                payload = self._tx_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if payload is None:
                break
            offset = 0
            n = len(payload)
            while offset < n and not self._stop.is_set():
                # Realistic USB-UART FIFO chunk size (32..96 bytes)
                step = min(n - offset, self._rng.randint(32, 96))
                chunk = payload[offset : offset + step]
                offset += step
                time.sleep(step / bps)
                with self._rx_lock:
                    self._rx_pipe.extend(chunk)
                    self.total_rx_bytes += len(chunk)


def _get_rss_mb() -> float:
    """Return current process RSS in MB on Linux (/proc/self/statm)."""
    try:
        pages = int(Path("/proc/self/statm").read_text().split()[1])
        return round(pages * os.sysconf("SC_PAGE_SIZE") / (1024 * 1024), 2)
    except Exception:
        return 0.0


async def run_soak_stress(duration_s: float = 600.0, report_interval_s: float = 60.0) -> dict:
    """Run a realistic 115200-baud soak stress test against SerialConnection."""
    mock_uart = MockUart115200(port="MOCK_COM3", baudrate=115200)
    conn = SerialConnection()
    tmpdir = tempfile.TemporaryDirectory()
    capture_path = Path(tmpdir.name) / "soak_115200.log"

    cfg = ConnectionConfig(
        protocol="serial",
        host="MOCK_COM3",
        baudrate=115200,
        capture_file=str(capture_path),
        line_ending="\r\n",
        prompt_pattern=r"root@board:~#\s*$",
        extra={"rx_max_bytes": 1024 * 1024},
    )

    stats: dict[str, object] = {
        "duration_s": 0.0,
        "execute_ok": 0,
        "execute_fail": 0,
        "burst_ok": 0,
        "burst_fail": 0,
        "expect_any_ok": 0,
        "expect_any_fail": 0,
        "peek_then_expect_ok": 0,
        "peek_then_expect_fail": 0,
        "pre_timeout_ok": 0,
        "pre_timeout_fail": 0,
        "read_coalesce_ok": 0,
        "read_coalesce_fail": 0,
        "total_rx_bytes": 0,
        "total_tx_bytes": 0,
        "capture_bytes": 0,
        "latencies_ms": [],
        "rss_start_mb": _get_rss_mb(),
        "rss_end_mb": 0.0,
        "max_rx_buffer_bytes": 0,
        "errors": [],
    }

    with (
        patch.object(SerialConnection, "_open_serial_port", return_value=mock_uart),
        patch.object(SerialConnection, "_port_present", return_value=True),
    ):
        await conn.connect(cfg)
        start = time.monotonic()
        end_at = start + duration_s
        next_report = start + report_interval_s
        cycle = 0

        try:
            while time.monotonic() < end_at:
                cycle += 1
                latencies: list[float] = stats["latencies_ms"]  # type: ignore[assignment]
                errors: list[str] = stats["errors"]  # type: ignore[assignment]

                # 1. Inject stale kernel noise + prompt, then run serial_execute (ANSI prompt)
                mock_uart.inject_async(b"[noise] eth0: link up\r\nroot@board:~# ")
                await asyncio.sleep(0.02)
                t0 = time.monotonic()
                res = await conn.execute("uname", timeout=5.0, strip_ansi=True)
                latencies.append((time.monotonic() - t0) * 1000.0)
                if not res.timed_out and "Linux board-arm64 6.6.18" in res.output and "\x1b[" not in res.output:
                    stats["execute_ok"] = int(stats["execute_ok"]) + 1
                else:
                    stats["execute_fail"] = int(stats["execute_fail"]) + 1
                    errors.append(f"cycle={cycle} execute mismatch: timed_out={res.timed_out} out={res.output!r}")

                # 2. High-volume 115200bps burst (40 lines ~3.2KB => ~0.28s at 11520 B/s)
                t0 = time.monotonic()
                res_b = await conn.execute("burst 40", timeout=5.0, strip_ansi=True)
                latencies.append((time.monotonic() - t0) * 1000.0)
                if not res_b.timed_out and "[0000]" in res_b.output and "[0039]" in res_b.output:
                    stats["burst_ok"] = int(stats["burst_ok"]) + 1
                else:
                    stats["burst_fail"] = int(stats["burst_fail"]) + 1
                    errors.append(f"cycle={cycle} burst mismatch: timed_out={res_b.timed_out} len={len(res_b.output)}")

                # 3. expect_any multi-branch state machine
                branches = ["U-Boot>", "login:", "re:root@.*#", "Kernel panic"]
                res_any = await asyncio.to_thread(
                    conn.expect_send, "", "boot_branch\r\n", branches, 3.0
                )
                if res_any["post_matched"] and res_any["post_matched_index"] in (0, 1, 2, 3):
                    stats["expect_any_ok"] = int(stats["expect_any_ok"]) + 1
                else:
                    stats["expect_any_fail"] = int(stats["expect_any_fail"]) + 1
                    errors.append(f"cycle={cycle} expect_any failed: {res_any}")

                # 4. Non-destructive peek + idle_timeout coalescing, then expect_send match
                mock_uart.inject_async(b"READY-PROMPT> ")
                peeked = await asyncio.to_thread(conn.read_all, 2.0, 0.05, True)
                res_after = await asyncio.to_thread(
                    conn.expect_send, "READY-PROMPT>", "", "", 2.0
                )
                if b"READY-PROMPT>" in peeked and res_after["pre_matched"]:
                    stats["peek_then_expect_ok"] = int(stats["peek_then_expect_ok"]) + 1
                else:
                    stats["peek_then_expect_fail"] = int(stats["peek_then_expect_fail"]) + 1
                    errors.append(f"cycle={cycle} peek/expect failed: peeked={peeked!r} res={res_after}")

                # 5. Coalesced serial_read on multi-line async output
                mock_uart.inject_async(b"line-A\r\nline-B\r\nline-C\r\n")
                got = await asyncio.to_thread(conn.read_all, 2.0, 0.05, False)
                if b"line-A" in got and b"line-C" in got:
                    stats["read_coalesce_ok"] = int(stats["read_coalesce_ok"]) + 1
                else:
                    stats["read_coalesce_fail"] = int(stats["read_coalesce_fail"]) + 1
                    errors.append(f"cycle={cycle} read coalesce incomplete: {got!r}")

                # 6. Every 10 cycles test pre_pattern timeout capturing live output
                if cycle % 10 == 0:
                    mock_uart.inject_async(b"Booting stage 1...\r\nStuck at DDR init\r\n")
                    res_pre = await asyncio.to_thread(
                        conn.expect_send, "NEVER-ARRIVES>", "should-not-send\r\n", "", 0.15
                    )
                    if res_pre["timed_out"] and not res_pre["pre_matched"] and "DDR init" in res_pre["output"]:
                        stats["pre_timeout_ok"] = int(stats["pre_timeout_ok"]) + 1
                    else:
                        stats["pre_timeout_fail"] = int(stats["pre_timeout_fail"]) + 1
                        errors.append(f"cycle={cycle} pre_timeout failed: {res_pre}")

                with conn._rx_lock:
                    cur_buf = len(conn._rx_buffer)
                if cur_buf > int(stats["max_rx_buffer_bytes"]):
                    stats["max_rx_buffer_bytes"] = cur_buf

                now = time.monotonic()
                if now >= next_report:
                    elapsed = now - start
                    print(
                        f"[{elapsed:6.1f}s] cycles={cycle} rx={mock_uart.total_rx_bytes:,}B "
                        f"({mock_uart.total_rx_bytes / elapsed:.0f} B/s) "
                        f"exec={stats['execute_ok']}/{stats['execute_fail']} "
                        f"burst={stats['burst_ok']}/{stats['burst_fail']} "
                        f"any={stats['expect_any_ok']}/{stats['expect_any_fail']} "
                        f"peek={stats['peek_then_expect_ok']}/{stats['peek_then_expect_fail']} "
                        f"rss={_get_rss_mb():.1f}MB threads={threading.active_count()}",
                        flush=True,
                    )
                    next_report += report_interval_s
        finally:
            await conn.disconnect()
            mock_uart.close()

        stats["duration_s"] = round(time.monotonic() - start, 2)
        stats["total_rx_bytes"] = mock_uart.total_rx_bytes
        stats["total_tx_bytes"] = mock_uart.total_tx_bytes
        stats["capture_bytes"] = capture_path.stat().st_size if capture_path.exists() else 0
        stats["rss_end_mb"] = _get_rss_mb()
        tmpdir.cleanup()

    return stats


@pytest.mark.asyncio
async def test_mock_115200_short_stress():
    """Fast 3-second CI smoke run of the 115200-baud mock UART stress suite."""
    stats = await run_soak_stress(duration_s=3.0, report_interval_s=999.0)
    assert stats["execute_ok"] >= 2
    assert stats["burst_ok"] >= 2
    assert stats["expect_any_ok"] >= 2
    assert stats["peek_then_expect_ok"] >= 2
    assert stats["read_coalesce_ok"] >= 2
    assert stats["execute_fail"] == 0
    assert stats["burst_fail"] == 0
    assert stats["expect_any_fail"] == 0
    assert stats["peek_then_expect_fail"] == 0
    assert stats["read_coalesce_fail"] == 0
    assert stats["pre_timeout_fail"] == 0
    assert stats["capture_bytes"] == stats["total_rx_bytes"]
    assert not stats["errors"]


def _main() -> None:
    parser = argparse.ArgumentParser(description="115200-baud mock UART soak test")
    parser.add_argument("--duration", type=float, default=600.0, help="Duration in seconds")
    parser.add_argument("--report", type=float, default=60.0, help="Report interval in seconds")
    args = parser.parse_args()

    print(
        f"Starting 115200-baud mock UART soak test for {args.duration:.0f}s "
        f"(report every {args.report:.0f}s)...",
        flush=True,
    )
    stats = asyncio.run(run_soak_stress(duration_s=args.duration, report_interval_s=args.report))
    lats: list[float] = stats["latencies_ms"]  # type: ignore[assignment]
    p50 = statistics.median(lats) if lats else 0.0
    p95 = statistics.quantiles(lats, n=20)[18] if len(lats) >= 20 else (max(lats) if lats else 0.0)
    p99 = statistics.quantiles(lats, n=100)[98] if len(lats) >= 100 else (max(lats) if lats else 0.0)

    print("\n=== 115200-BAUD SOAK TEST SUMMARY ===", flush=True)
    print(f"Duration        : {stats['duration_s']}s", flush=True)
    print(f"Total RX / Cap  : {stats['total_rx_bytes']:,} B / {stats['capture_bytes']:,} B", flush=True)
    print(f"Total TX        : {stats['total_tx_bytes']:,} B", flush=True)
    print(f"Avg RX Rate     : {stats['total_rx_bytes'] / max(0.1, stats['duration_s']):.1f} B/s", flush=True)
    print(f"execute         : ok={stats['execute_ok']} fail={stats['execute_fail']}", flush=True)
    print(f"burst (40L)     : ok={stats['burst_ok']} fail={stats['burst_fail']}", flush=True)
    print(f"expect_any      : ok={stats['expect_any_ok']} fail={stats['expect_any_fail']}", flush=True)
    print(f"peek + expect   : ok={stats['peek_then_expect_ok']} fail={stats['peek_then_expect_fail']}", flush=True)
    print(f"read coalesce   : ok={stats['read_coalesce_ok']} fail={stats['read_coalesce_fail']}", flush=True)
    print(f"pre_timeout     : ok={stats['pre_timeout_ok']} fail={stats['pre_timeout_fail']}", flush=True)
    print(f"Latency (ms)    : p50={p50:.1f}  p95={p95:.1f}  p99={p99:.1f}", flush=True)
    print(f"RSS Memory (MB) : start={stats['rss_start_mb']} -> end={stats['rss_end_mb']}", flush=True)
    print(f"Max RX Buffer   : {stats['max_rx_buffer_bytes']} B", flush=True)
    print(f"Errors          : {len(stats['errors'])}", flush=True)
    for err in stats["errors"][:10]:
        print(f"  - {err}", flush=True)
    if stats["errors"] or stats["capture_bytes"] != stats["total_rx_bytes"]:
        sys.exit(1)


if __name__ == "__main__":
    _main()

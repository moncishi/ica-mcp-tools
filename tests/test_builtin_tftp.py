"""Tests for the pure-Python builtin TFTP server and dual-track tftp_control."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from pathlib import Path

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "extensions") not in sys.path:
    sys.path.insert(0, str(ROOT / "extensions"))

import sc_board  # noqa: E402
from sc_board.builtin_tftp import BuiltinTFTPServer  # noqa: E402
from sc_board.py3tftp.tftp_packet import (  # noqa: E402
    TFTPAckPacket,
    TFTPDatPacket,
    TFTPRequestPacket,
)

from mcp_tools.config import AppConfig, set_config  # noqa: E402


def _parse_server_packet(raw: bytes):
    opcode = raw[:2]
    if opcode == b"\x00\x03":
        block_no = int.from_bytes(raw[2:4], "big")
        return ("DAT", block_no, raw[4:])
    if opcode == b"\x00\x04":
        block_no = int.from_bytes(raw[2:4], "big")
        return ("ACK", block_no, b"")
    if opcode == b"\x00\x05":
        code = int.from_bytes(raw[2:4], "big")
        msg = raw[4:].rstrip(b"\x00").decode("ascii", errors="replace")
        return ("ERR", code, msg)
    if opcode == b"\x00\x06":
        parts = [p for p in raw[2:].split(b"\x00") if p]
        opts = {
            parts[i].decode("ascii").lower(): parts[i + 1].decode("ascii")
            for i in range(0, len(parts) - 1, 2)
        }
        return ("OCK", 0, opts)
    raise AssertionError(f"Unexpected opcode {opcode!r}")


def _udp_rrq_sync(
    port: int,
    filename: str,
    options: dict[str, str] | None = None,
) -> tuple[bytes, dict[str, str] | None]:
    """Minimal synchronous TFTP RRQ client intended for asyncio.to_thread()."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(3.0)
    try:
        rrq = TFTPRequestPacket("RRQ", fname=filename, mode=b"octet", r_opts=options or {})
        sock.sendto(rrq.to_bytes(), ("127.0.0.1", port))
        buf = bytearray()
        oack_opts = None
        expected_blk = 1
        blksize = int((options or {}).get("blksize", 512))
        peer = None

        while True:
            raw, addr = sock.recvfrom(65536)
            if peer is None:
                peer = addr
            kind, num, payload = _parse_server_packet(raw)
            if kind == "ERR":
                raise RuntimeError(f"TFTP ERR {num}: {payload}")
            if kind == "OCK":
                oack_opts = payload
                if "blksize" in payload:
                    blksize = int(payload["blksize"])
                sock.sendto(TFTPAckPacket(block_no=0).to_bytes(), peer)
                continue
            assert kind == "DAT"
            assert num == expected_blk
            buf.extend(payload)
            sock.sendto(TFTPAckPacket(block_no=num).to_bytes(), peer)
            expected_blk += 1
            if len(payload) < blksize:
                break
        return bytes(buf), oack_opts
    finally:
        sock.close()


def _udp_wrq_sync(
    port: int,
    filename: str,
    data: bytes,
    options: dict[str, str] | None = None,
) -> dict[str, str] | None:
    """Minimal synchronous TFTP WRQ client intended for asyncio.to_thread()."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(3.0)
    try:
        wrq = TFTPRequestPacket("WRQ", fname=filename, mode=b"octet", r_opts=options or {})
        sock.sendto(wrq.to_bytes(), ("127.0.0.1", port))
        raw, peer = sock.recvfrom(65536)
        kind, num, payload = _parse_server_packet(raw)
        if kind == "ERR":
            raise RuntimeError(f"TFTP ERR {num}: {payload}")
        oack_opts = None
        blksize = 512
        if kind == "OCK":
            oack_opts = payload
            if "blksize" in payload:
                blksize = int(payload["blksize"])
        else:
            assert (kind, num) == ("ACK", 0)

        offset = 0
        block_no = 1
        while True:
            chunk = data[offset : offset + blksize]
            pkt = TFTPDatPacket(block_no=block_no, data=chunk)
            sock.sendto(pkt.to_bytes(), peer)
            raw, _ = sock.recvfrom(65536)
            kind, ack_no, payload = _parse_server_packet(raw)
            if kind == "ERR":
                raise RuntimeError(f"TFTP ERR {ack_no}: {payload}")
            assert (kind, ack_no) == ("ACK", block_no)
            offset += len(chunk)
            block_no += 1
            if len(chunk) < blksize:
                break
        return oack_opts
    finally:
        sock.close()


@pytest.fixture
def builtin_env(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"SECRET_OUTSIDE_DATA")
    cfg = AppConfig(
        staging_dir=str(work),
        tftpd32_dir="",
        tftp_backend="builtin",
        tftp_port=0,
    )
    set_config(cfg)
    mcp = FastMCP("test-builtin-tftp")
    sc_board.register(mcp)
    yield mcp, cfg, work, outside
    sc_board.shutdown()


async def test_builtin_tftp_rrq_blksize_tsize_and_exact_block_eof(builtin_env):
    _, _, work, _ = builtin_env
    srv = BuiltinTFTPServer()
    # 2048 bytes = exact 2x 1024-byte blocks (tests empty terminal DAT EOF)
    payload = bytes(range(256)) * 8
    (work / "firmware.bin").write_bytes(payload)

    port = await srv.start(work, host="127.0.0.1", port=0)
    try:
        assert srv.is_running()
        assert port > 0
        received, opts = await asyncio.to_thread(
            _udp_rrq_sync,
            port,
            "firmware.bin",
            {"blksize": "1024", "tsize": "0"},
        )
        assert received == payload
        assert opts == {"blksize": "1024", "tsize": str(len(payload))}
    finally:
        await srv.stop()
    assert not srv.is_running()


async def test_builtin_tftp_wrq_eof_near_blksize_boundary(builtin_env):
    _, _, work, _ = builtin_env
    srv = BuiltinTFTPServer()
    # 510 bytes is specifically < default blksize (512) while raw DAT wire size is 514 >= 512.
    # Regression guard for py3tftp's packet.size vs len(packet.data) EOF bug.
    payload_510 = b"X" * 510
    payload_1200 = b"ABCDEFGH" * 150

    port = await srv.start(work, host="127.0.0.1", port=0)
    try:
        await asyncio.to_thread(_udp_wrq_sync, port, "edge510.bin", payload_510)
        assert (work / "edge510.bin").read_bytes() == payload_510

        opts = await asyncio.to_thread(
            _udp_wrq_sync,
            port,
            "upload1200.bin",
            payload_1200,
            {"blksize": "1024"},
        )
        assert opts == {"blksize": "1024"}
        assert (work / "upload1200.bin").read_bytes() == payload_1200
    finally:
        await srv.stop()


async def test_builtin_tftp_rejects_traversal_and_survives_garbage_datagram(builtin_env):
    _, _, work, outside = builtin_env
    srv = BuiltinTFTPServer()
    (work / "ok.txt").write_bytes(b"hello-world")

    port = await srv.start(work, host="127.0.0.1", port=0)
    try:
        # Malformed garbage / truncated bytes must not crash protocol loop
        def _send_garbage():
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.sendto(b"\xff\xff\x80\x81", ("127.0.0.1", port))
            finally:
                s.close()

        await asyncio.to_thread(_send_garbage)

        with pytest.raises(RuntimeError, match="TFTP ERR"):
            await asyncio.to_thread(_udp_rrq_sync, port, "../outside.txt")
        with pytest.raises(RuntimeError, match="TFTP ERR"):
            await asyncio.to_thread(_udp_wrq_sync, port, "../pwned.txt", b"evil")
        assert outside.read_bytes() == b"SECRET_OUTSIDE_DATA"
        assert not (work.parent / "pwned.txt").exists()

        # Server still serves valid files after bad packets and traversal errors
        data, _ = await asyncio.to_thread(_udp_rrq_sync, port, "ok.txt")
        assert data == b"hello-world"
    finally:
        await srv.stop()


async def test_tftp_control_builtin_lifecycle_and_dir_switch(builtin_env):
    mcp, cfg, work, _ = builtin_env
    sub = work / "images"
    sub.mkdir()
    (sub / "boot.img").write_bytes(b"uboot-image-data")

    tftp_tool = await mcp.get_tool("tftp_control")

    # start without tftpd32_dir configured succeeds on builtin backend
    res = await tftp_tool.run({"action": "start", "directory": ""})
    started = json.loads(res.content[0].text)
    assert started["running"] is True
    assert started["backend"] == "builtin"
    assert started["tftp_dir"] == str(work)
    assert started["port"] > 0
    assert started["owned_by_server"] is True
    assert "already_running" not in started

    # Calling start again with the same directory reports already_running=True
    res_again = await tftp_tool.run({"action": "start", "directory": ""})
    again = json.loads(res_again.content[0].text)
    assert again["already_running"] is True
    assert again["port"] == started["port"]

    # status reports active builtin server
    res_status = await tftp_tool.run({"action": "status"})
    status = json.loads(res_status.content[0].text)
    assert status["running"] is True
    assert status["backend"] == "builtin"
    assert status["port"] == started["port"]
    assert status["tftp_dir"] == str(work)

    # directory switch restarts server pointing at the new folder
    res_switch = await tftp_tool.run({"action": "start", "directory": "images"})
    switched = json.loads(res_switch.content[0].text)
    assert switched["running"] is True
    assert switched["tftp_dir"] == str(sub)

    data, _ = await asyncio.to_thread(_udp_rrq_sync, switched["port"], "boot.img")
    assert data == b"uboot-image-data"

    # outside staging_dir still blocked
    with pytest.raises(ToolError, match="staging_dir"):
        await tftp_tool.run({"action": "start", "directory": "../"})

    # stop tears down cleanly
    res_stop = await tftp_tool.run({"action": "stop"})
    stopped = json.loads(res_stop.content[0].text)
    assert stopped["running"] is False
    assert stopped["backend"] == "builtin"
    assert cfg.tftp_backend == "builtin"


async def test_switching_from_builtin_to_tftpd32_stops_builtin(builtin_env, monkeypatch):
    mcp, cfg, work, _ = builtin_env
    tftp_tool = await mcp.get_tool("tftp_control")

    res = await tftp_tool.run({"action": "start", "directory": ""})
    started = json.loads(res.content[0].text)
    assert started["running"] is True
    assert sc_board._builtin_tftp.is_running()

    class _DummyWrapper:
        pid = 1234

        def __init__(self, _dir):
            self.running = False

        def ensure_valid(self):
            pass

        def is_running(self):
            return self.running

        def stop(self):
            self.running = False

        def set_directory(self, _d):
            pass

        def start(self, _directory=""):
            self.running = True
            return True

    monkeypatch.setattr(sc_board, "TFTPD32Wrapper", _DummyWrapper)
    monkeypatch.setattr(
        sc_board,
        "_probe_udp_port",
        lambda wrapper=None, port=69: {"port_69_bound": False, "owned_by_server": False},
    )

    cfg.tftp_backend = "tftpd32"
    res2 = await tftp_tool.run({"action": "start", "directory": ""})
    switched = json.loads(res2.content[0].text)
    assert switched["backend"] == "tftpd32"
    assert not sc_board._builtin_tftp.is_running()

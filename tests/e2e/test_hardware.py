"""真机 E2E 测试 —— SSH 与串口（需硬件 + 环境变量）。

这些测试连接**真实设备**，默认跳过；设置环境变量后运行：

    set E2E_SSH_HOST=192.168.1.1
    set E2E_SSH_USER=admin
    set E2E_SSH_PASSWORD=<board-password>
    set E2E_SERIAL_PORT=COM20
    set E2E_SERIAL_BAUD=9600
    pytest tests/e2e/test_hardware.py -v -s

未设置 E2E_SSH_HOST / E2E_SERIAL_PORT 时，对应用例自动 skip。
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import time

import pytest

from mcp_tools.tools.remote_board.protocol import ConnectionConfig
from mcp_tools.tools.remote_board.serial import SerialConnection
from mcp_tools.tools.remote_board.ssh import SSHConnection

MARK = f"E2E{int(time.time()) % 100000}"

SSH_HOST = os.environ.get("E2E_SSH_HOST", "")
SSH_USER = os.environ.get("E2E_SSH_USER", "admin")
SSH_PASSWORD = os.environ.get("E2E_SSH_PASSWORD", "")
SSH_PORT = int(os.environ.get("E2E_SSH_PORT", "22"))

SERIAL_PORT = os.environ.get("E2E_SERIAL_PORT", "")
SERIAL_BAUD = int(os.environ.get("E2E_SERIAL_BAUD", "9600"))

pytestmark = [pytest.mark.asyncio, pytest.mark.hardware]


# ======================================================================
# SSH
# ======================================================================
@pytest.fixture
async def ssh_conn():
    if not SSH_HOST:
        pytest.skip("E2E_SSH_HOST not set")
    conn = SSHConnection()
    cfg = ConnectionConfig(
        protocol="ssh", host=SSH_HOST, port=SSH_PORT,
        username=SSH_USER, password=SSH_PASSWORD, timeout=20.0,
    )
    await conn.connect(cfg)
    try:
        yield conn
    finally:
        await conn.disconnect()


async def test_ssh_execute_echo(ssh_conn):
    r = await ssh_conn.execute(f"echo {MARK}_EXEC", timeout=15.0)
    assert MARK + "_EXEC" in r.output
    assert not r.timed_out


async def test_ssh_execute_architecture(ssh_conn):
    r = await ssh_conn.execute("uname -m", timeout=15.0)
    assert r.exit_code == 0
    assert r.output.strip()


async def test_ssh_execute_exit_code(ssh_conn):
    r = await ssh_conn.execute("exit 3", timeout=15.0)
    assert r.exit_code == 3


async def test_ssh_execute_stderr_merged(ssh_conn):
    r = await ssh_conn.execute("echo OUT_M; echo ERR_M 1>&2", timeout=15.0)
    assert "OUT_M" in r.output
    assert "ERR_M" in r.output
    assert "[stderr]" in r.output


async def test_ssh_execute_large_output_no_deadlock(ssh_conn):
    """Regression for the recv_exit_status deadlock (#5)."""
    r = await ssh_conn.execute(
        "cat /proc/version; for i in 1 2 3 4 5; do cat /proc/cpuinfo; done",
        timeout=25.0,
    )
    assert not r.timed_out
    assert len(r.output) > 100


async def test_ssh_upload_download_roundtrip(ssh_conn):
    payload = (MARK * 200).encode()
    remote = f"/tmp/{MARK}_rt.bin"
    with tempfile.TemporaryDirectory() as td:
        up_path = os.path.join(td, "up.bin")
        with open(up_path, "wb") as f:  # noqa: ASYNC230 - tiny local fixture
            f.write(payload)
        up = await ssh_conn.upload(up_path, remote)
        assert up.bytes_transferred == len(payload)

        r = await ssh_conn.execute(f"wc -c < {remote}", timeout=15.0)
        assert str(len(payload)) in r.output

        dn_path = os.path.join(td, "dn.bin")
        await ssh_conn.download(remote, dn_path)
        with open(dn_path, "rb") as f:  # noqa: ASYNC230 - tiny local fixture
            assert f.read() == payload

        await ssh_conn.execute(f"rm -f {remote}", timeout=10.0)


# ======================================================================
# 串口
# ======================================================================
@pytest.fixture
async def serial_conn():
    if not SERIAL_PORT:
        pytest.skip("E2E_SERIAL_PORT not set")
    conn = SerialConnection()
    cfg = ConnectionConfig(
        protocol="serial", host=SERIAL_PORT, baudrate=SERIAL_BAUD, timeout=10.0,
    )
    await conn.connect(cfg)
    try:
        await asyncio.to_thread(conn.read_all, 2.0)  # drain
        yield conn
    finally:
        await conn.disconnect()


async def _nudge_prompt(conn, wait=0.8):
    """Print a fresh prompt without consuming it (leave it for pre_pattern)."""
    await asyncio.to_thread(conn.send_text, "\r")
    await asyncio.sleep(wait)


async def test_serial_expect_one_prompt(serial_conn):
    await _nudge_prompt(serial_conn)
    matched = await asyncio.to_thread(serial_conn.expect_one, "#", 10.0)
    assert matched is not None


async def test_serial_expect_send_pre_post(serial_conn):
    await _nudge_prompt(serial_conn)
    res = await asyncio.to_thread(
        serial_conn.expect_send, "#", f"echo {MARK}_ES\r", f"{MARK}_ES\r", 15.0, False
    )
    assert res["pre_matched"]
    assert res["post_matched"]
    assert not res["timed_out"]


async def test_serial_expect_send_no_pre(serial_conn):
    await _nudge_prompt(serial_conn)
    await asyncio.to_thread(serial_conn.expect_one, "#", 10.0)
    res = await asyncio.to_thread(
        serial_conn.expect_send, "", f"echo {MARK}_NP\r", f"{MARK}_NP", 15.0, False
    )
    assert res["post_matched"]


async def test_serial_execute_output(serial_conn):
    r = await serial_conn.execute(f"echo {MARK}_EX", timeout=15.0)
    assert r.output.strip() == f"{MARK}_EX"
    assert not r.timed_out


async def test_serial_execute_command_not_in_output(serial_conn):
    """Echo stripping: the command itself must not appear in the output."""
    r = await serial_conn.execute(f"echo {MARK}_STRIP", timeout=15.0)
    assert f"echo {MARK}_STRIP" not in r.output
    assert r.output.strip() == f"{MARK}_STRIP"


async def test_serial_execute_stable_over_repeats(serial_conn):
    """Repeated calls stay clean (guards the late prompt-whitespace race)."""
    for i in range(5):
        r = await serial_conn.execute(f"echo {MARK}_R{i}", timeout=15.0)
        assert r.output.strip() == f"{MARK}_R{i}", f"iteration {i}: {r.output!r}"


async def test_serial_execute_error_command(serial_conn):
    r = await serial_conn.execute("this_cmd_does_not_exist_xyz", timeout=15.0)
    assert "not found" in r.output


async def test_serial_set_baud_roundtrip(serial_conn):
    await _nudge_prompt(serial_conn)
    await asyncio.to_thread(serial_conn.set_baud, 115200)
    await asyncio.sleep(0.5)
    await asyncio.to_thread(serial_conn.read_all, 1.0)
    await asyncio.to_thread(serial_conn.set_baud, SERIAL_BAUD)
    await asyncio.sleep(0.5)
    await asyncio.to_thread(serial_conn.send_text, "\r")
    matched = await asyncio.to_thread(serial_conn.expect_one, "#", 12.0)
    assert matched is not None

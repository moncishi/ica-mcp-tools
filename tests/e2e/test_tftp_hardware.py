"""真机 E2E —— TFTP（tftpd32）。

PC 侧启动 ``tftpd32.exe`` 服务 ``staging_dir``；目标板（OpenWrt/BusyBox）作
TFTP 客户端做 GET / PUT。默认跳过，设置环境变量后运行：

    set E2E_TFTP=1
    set E2E_SSH_HOST=192.168.1.1        # 客户端（目标板）
    set E2E_SSH_USER=admin
    set E2E_SSH_PASSWORD=<pw>
    set E2E_TFTP_SERVER_IP=192.168.1.10 # 可选；默认自动探测本机对端 IP
    pytest tests/e2e/test_tftp_hardware.py -v -s

标记 ``hardware``；``E2E_TFTP`` 未设时全部 skip。
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import sys
import time
from pathlib import Path

import pytest

from mcp_tools.tools.remote_board.protocol import ConnectionConfig
from mcp_tools.tools.remote_board.ssh import SSHConnection

# The sc_board extension is discovered via the plugin loader, which puts
# ``extensions/`` on sys.path.  Import it the same way here.
_EXTENSIONS = Path(__file__).resolve().parents[2] / "extensions"
if str(_EXTENSIONS) not in sys.path:
    sys.path.insert(0, str(_EXTENSIONS))

# ----- gating -----
E2E_TFTP = os.environ.get("E2E_TFTP", "")
SSH_HOST = os.environ.get("E2E_SSH_HOST", "")
SSH_USER = os.environ.get("E2E_SSH_USER", "admin")
SSH_PASSWORD = os.environ.get("E2E_SSH_PASSWORD", "")
SSH_PORT = int(os.environ.get("E2E_SSH_PORT", "22"))

pytestmark = pytest.mark.hardware

MARK = f"tftp{int(time.time()) % 100000}"


# ----------------------------------------------------------------------
#  helpers
# ----------------------------------------------------------------------
def _load_config() -> dict:
    cfg_path = Path(__file__).resolve().parents[2] / "config" / "mcp-server.config.json"
    return json.loads(cfg_path.read_text(encoding="utf-8-sig"))


def _local_ip_toward(host: str) -> str:
    """The local (PC) address used to reach *host* — the one the board must use."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, 1))  # UDP connect: no packets sent
        return s.getsockname()[0]
    finally:
        s.close()


def _udp_port_busy(port: int) -> bool:
    """True when *port* is already bound (someone is listening)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("0.0.0.0", port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


# ----------------------------------------------------------------------
#  fixtures
# ----------------------------------------------------------------------
@pytest.fixture(scope="module")
def tftp_env():
    if not E2E_TFTP:
        pytest.skip("E2E_TFTP not set")
    cfg = _load_config()
    tftpd_dir = Path(cfg["tftpd32_dir"])
    staging_dir = Path(cfg["staging_dir"])
    if not (tftpd_dir / "tftpd32.exe").exists():
        pytest.skip(f"tftpd32.exe not found at {tftpd_dir}")
    staging_dir.mkdir(parents=True, exist_ok=True)
    server_ip = os.environ.get("E2E_TFTP_SERVER_IP") or (
        _local_ip_toward(SSH_HOST) if SSH_HOST else ""
    )
    return {
        "tftpd_dir": tftpd_dir,
        "staging_dir": staging_dir,
        "server_ip": server_ip,
        "ini": tftpd_dir / "Tftpd32.ini",
    }


@pytest.fixture
def tftp_server(tftp_env):
    """Start tftpd32 on staging_dir; restore the original ini + stop on teardown."""
    from sc_board.tftp_wrapper import TFTPD32Wrapper

    ini = tftp_env["ini"]
    original_ini = ini.read_bytes()  # full backup of the real install's ini

    wrapper = TFTPD32Wrapper(tftp_env["tftpd_dir"])
    started = wrapper.start(str(tftp_env["staging_dir"]))
    assert started, "tftpd32 failed to start"
    assert wrapper.is_running()

    try:
        yield wrapper
    finally:
        wrapper.stop()
        time.sleep(0.5)
        ini.write_bytes(original_ini)  # never leave the user's ini modified


@pytest.fixture
async def router():
    """SSH to the board acting as the TFTP client."""
    if not SSH_HOST:
        pytest.skip("E2E_SSH_HOST not set")
    conn = SSHConnection()
    await conn.connect(
        ConnectionConfig(
            protocol="ssh", host=SSH_HOST, port=SSH_PORT,
            username=SSH_USER, password=SSH_PASSWORD, timeout=20.0,
        )
    )
    try:
        yield conn
    finally:
        await conn.disconnect()


# ----------------------------------------------------------------------
#  server lifecycle
# ----------------------------------------------------------------------
def test_tftpd_starts_and_binds_udp69(tftp_server):
    """Starting the wrapper actually puts a server on UDP/69."""
    assert tftp_server.is_running()
    assert _udp_port_busy(69), "nothing is listening on UDP/69 after start"


def test_tftpd_stop_releases_port(tftp_server):
    """Stopping the wrapper kills the process and frees UDP/69."""
    tftp_server.stop()
    time.sleep(1.0)
    assert not tftp_server.is_running()
    assert not _udp_port_busy(69), "UDP/69 still bound after stop"


def test_set_directory_writes_root(tftp_env, tftp_server):
    """set_directory persists the root without adding a BOM."""
    ini = tftp_env["ini"]
    ok = tftp_server.set_directory(str(tftp_env["staging_dir"]))
    assert ok
    raw = ini.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "ini must stay BOM-free"
    text = raw.decode("gbk", errors="replace")
    assert "[TFTPD32]" in text
    assert str(tftp_env["staging_dir"]).lower() in text.lower()


# ----------------------------------------------------------------------
#  GET: board downloads from the PC
# ----------------------------------------------------------------------
async def test_tftp_get_small_file_md5(tftp_env, tftp_server, router):
    payload = os.urandom(4096)
    name = f"{MARK}_get.bin"
    (tftp_env["staging_dir"] / name).write_bytes(payload)
    ip = tftp_env["server_ip"]
    try:
        out = await router.execute(
            f"cd /tmp && rm -f {name} && tftp -g -r {name} {ip} "
            f"&& md5sum /tmp/{name}",
            timeout=60.0,
        )
        assert _md5(payload) in out.output, f"md5 mismatch: {out.output!r}"
    finally:
        (tftp_env["staging_dir"] / name).unlink(missing_ok=True)


async def test_tftp_get_firmware_sized_md5(tftp_env, tftp_server, router):
    """A ~1 MiB image (TFTP's practical size) survives byte-for-byte."""
    payload = os.urandom(1024 * 1024)
    name = f"{MARK}_fw.bin"
    (tftp_env["staging_dir"] / name).write_bytes(payload)
    ip = tftp_env["server_ip"]
    try:
        out = await router.execute(
            f"cd /tmp && rm -f {name} && tftp -g -r {name} {ip} "
            f"&& wc -c < /tmp/{name} && md5sum /tmp/{name}",
            timeout=120.0,
        )
        assert str(len(payload)) in out.output
        assert _md5(payload) in out.output, f"md5 mismatch: {out.output!r}"
    finally:
        (tftp_env["staging_dir"] / name).unlink(missing_ok=True)


async def test_tftp_get_missing_file_fails(tftp_env, tftp_server, router):
    """Requesting an absent file reports failure (no silent success)."""
    ip = tftp_env["server_ip"]
    out = await router.execute(
        f"cd /tmp && rm -f {MARK}_nope.bin && tftp -g -r {MARK}_nope.bin {ip}; "
        f"echo EXIT=$?",
        timeout=60.0,
    )
    assert "EXIT=0" not in out.output, f"unexpected success: {out.output!r}"


# ----------------------------------------------------------------------
#  PUT: board uploads to the PC
# ----------------------------------------------------------------------
async def test_tftp_put_file(tftp_env, tftp_server, router):
    name = f"{MARK}_up.txt"
    content = f"UPLOAD_PAYLOAD_{MARK}\n"
    target = tftp_env["staging_dir"] / name
    target.unlink(missing_ok=True)
    ip = tftp_env["server_ip"]
    try:
        await router.execute(
            f"cd /tmp && printf '{content}' > {name} && "
            f"tftp -p -r {name} -l {name} {ip}",
            timeout=60.0,
        )
        assert target.is_file(), "uploaded file never reached staging_dir"
        assert target.read_text() == content
    finally:
        target.unlink(missing_ok=True)


async def test_tftp_get_then_put_roundtrip(tftp_env, tftp_server, router):
    """Download, modify, upload back — bytes match on both ends."""
    name = f"{MARK}_rt.bin"
    original = os.urandom(2048)
    (tftp_env["staging_dir"] / name).write_bytes(original)
    ip = tftp_env["server_ip"]
    try:
        # board pulls the file
        out = await router.execute(
            f"cd /tmp && rm -f {name} && tftp -g -r {name} {ip} && md5sum {name}",
            timeout=60.0,
        )
        assert _md5(original) in out.output
        # board sends it back under a new name
        back = f"{MARK}_back.bin"
        target = tftp_env["staging_dir"] / back
        target.unlink(missing_ok=True)
        await router.execute(
            f"cd /tmp && cp {name} {back} && tftp -p -r {back} -l {back} {ip}",
            timeout=60.0,
        )
        assert target.is_file()
        assert _md5(target.read_bytes()) == _md5(original)
        target.unlink(missing_ok=True)
    finally:
        (tftp_env["staging_dir"] / name).unlink(missing_ok=True)

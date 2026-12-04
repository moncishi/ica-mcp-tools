"""Tests for the sc_board extension (tftp_control / tunnel_control / file_pull / file_get)."""

from __future__ import annotations

import base64
import os
from pathlib import Path

import pytest
from fastmcp import FastMCP

from mcp_tools import config as config_module
from mcp_tools.config import AppConfig

EXTENSIONS_DIR = Path(__file__).resolve().parents[2] / "extensions"


@pytest.fixture
def cfg(tmp_path):
    """Point the active config at a throw-away work dir."""
    previous = config_module.get_config()
    active = AppConfig(
        staging_dir=str(tmp_path),
        tftp_backend="tftpd32",
        tftpd32_dir=str(tmp_path / "tftpd32"),
        server_host="10.0.0.1",
        server_user="builder",
    )
    config_module.set_config(active)
    yield active
    config_module.set_config(previous)


@pytest.fixture
def mcp(cfg):
    from mcp_tools.plugin import discover_user_plugins

    app = FastMCP("sc-test")
    discover_user_plugins(app, str(EXTENSIONS_DIR))
    return app


class _FakeWrapper:
    """TFTPD32 wrapper double — no real process is touched."""

    running = False
    started_dir = ""

    def __init__(self, exe_path) -> None:
        self.exe_path = exe_path

    def is_running(self) -> bool:
        return type(self).running

    def start(self, directory: str) -> bool:
        type(self).running = True
        type(self).started_dir = directory
        return True

    def stop(self) -> None:
        type(self).running = False


@pytest.fixture(autouse=True)
def _reset_fake_tftp():
    _FakeWrapper.running = False
    _FakeWrapper.started_dir = ""
    yield
    _FakeWrapper.running = False


# ---------- registration ----------

@pytest.mark.asyncio
async def test_plugin_registers_tools(mcp):
    names = sorted(t.name for t in await mcp.list_tools())
    assert names == [
        "file_get",
        "file_pull",
        "poe_control",
        "tftp_control",
        "tunnel_control",
    ]


# ---------- tunnel_control ----------

@pytest.mark.asyncio
async def test_tunnel_status_without_start(mcp):
    result = await mcp.call_tool("tunnel_control", {"action": "status"})
    payload = result.structured_content
    assert payload["transport_active"] is False
    assert payload["reconnect_count"] == 0


@pytest.mark.asyncio
async def test_tunnel_stop_without_start(mcp):
    result = await mcp.call_tool("tunnel_control", {"action": "stop"})
    payload = result.structured_content
    assert payload["transport_active"] is False


@pytest.mark.asyncio
async def test_tunnel_start_requires_password(mcp):
    from fastmcp.exceptions import ToolError

    with pytest.raises(ToolError, match="password"):
        await mcp.call_tool("tunnel_control", {"action": "start"})


@pytest.mark.asyncio
async def test_tunnel_unknown_action(mcp):
    from fastmcp.exceptions import ToolError

    with pytest.raises(ToolError, match="action"):
        await mcp.call_tool("tunnel_control", {"action": "restart"})


# ---------- file_get ----------

@pytest.mark.asyncio
async def test_file_get_returns_base64(mcp, cfg):
    target = Path(cfg.staging_dir) / "logs" / "flash.log"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"hello log")

    result = await mcp.call_tool("file_get", {"filename": "logs/flash.log"})

    payload = result.structured_content
    assert payload["size"] == 9
    assert base64.b64decode(payload["content_b64"]) == b"hello log"


@pytest.mark.asyncio
async def test_file_get_rejects_traversal(mcp, cfg, tmp_path):
    (tmp_path.parent / "secret.txt").write_text("top secret")

    with pytest.raises(Exception) as exc:
        await mcp.call_tool("file_get", {"filename": "../secret.txt"})
    assert "escapes staging_dir" in str(exc.value)


@pytest.mark.asyncio
async def test_file_get_missing_file(mcp, cfg):
    with pytest.raises(Exception) as exc:
        await mcp.call_tool("file_get", {"filename": "absent.log"})
    assert "not found" in str(exc.value).lower()


# ---------- file_pull ----------

@pytest.mark.asyncio
async def test_file_pull_lands_in_staging_dir(mcp, cfg, monkeypatch):
    def _fake_pull(**kwargs):
        Path(kwargs["local_path"]).write_bytes(b"FIRMWARE")
        return 8, "deadbeef", "cafebabe"

    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.relay.pull_from_source", _fake_pull
    )

    result = await mcp.call_tool(
        "file_pull",
        {"source_path": "/home/build/wa7220-g_nand.bin", "password": "pw"},
    )

    payload = result.structured_content
    assert payload["size"] == 8
    assert payload["md5"] == "deadbeef"
    assert payload["sha256"] == "cafebabe"
    assert os.path.normcase(payload["local_path"]).endswith(
        os.path.normcase("wa7220-g_nand.bin")
    )
    assert Path(payload["local_path"]).read_bytes() == b"FIRMWARE"


@pytest.mark.asyncio
async def test_file_pull_rejects_traversal(mcp, cfg, monkeypatch):
    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.relay.pull_from_source",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("must not run")),
    )

    with pytest.raises(Exception) as exc:
        await mcp.call_tool(
            "file_pull",
            {
                "source_path": "/home/build/fw.bin",
                "password": "pw",
                "local_name": "../evil.bin",
            },
        )
    assert "escapes staging_dir" in str(exc.value)


@pytest.mark.asyncio
async def test_file_pull_failure_leaves_no_partial_file(mcp, cfg, monkeypatch):
    """A failed transfer must not leave a half file in the TFTP root."""

    def _failing_pull(**kwargs):
        Path(kwargs["local_path"]).write_bytes(b"HALF")  # partial staging copy
        raise RuntimeError("scp connection reset")

    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.relay.pull_from_source", _failing_pull
    )

    with pytest.raises(Exception):
        await mcp.call_tool(
            "file_pull",
            {"source_path": "/home/build/wa7220-g_nand.bin", "password": "pw"},
        )

    assert not (Path(cfg.staging_dir) / "wa7220-g_nand.bin").exists()


# ---------- tftp_control ----------

@pytest.mark.asyncio
async def test_tftp_status_reports_not_running(mcp, cfg, monkeypatch):
    monkeypatch.setattr("sc_board.TFTPD32Wrapper", _FakeWrapper)

    result = await mcp.call_tool("tftp_control", {"action": "status"})

    payload = result.structured_content
    assert payload["running"] is False
    assert payload["tftp_dir"] == cfg.staging_dir


@pytest.mark.asyncio
async def test_tftp_start_uses_staging_dir_by_default(mcp, cfg, monkeypatch):
    monkeypatch.setattr("sc_board.TFTPD32Wrapper", _FakeWrapper)

    result = await mcp.call_tool("tftp_control", {"action": "start"})

    assert result.structured_content["running"] is True
    assert _FakeWrapper.started_dir == cfg.staging_dir

    result = await mcp.call_tool("tftp_control", {"action": "stop"})
    assert result.structured_content["running"] is False


@pytest.mark.asyncio
async def test_tftp_start_rejects_directory_escape(mcp, cfg, monkeypatch):
    monkeypatch.setattr("sc_board.TFTPD32Wrapper", _FakeWrapper)

    with pytest.raises(Exception) as exc:
        await mcp.call_tool(
            "tftp_control", {"action": "start", "directory": "../elsewhere"}
        )
    assert "escapes staging_dir" in str(exc.value)
    assert _FakeWrapper.started_dir == ""


@pytest.mark.asyncio
async def test_tftp_status_reports_actual_directory_and_restarts_on_mismatch(
    mcp, cfg, monkeypatch
):
    import sc_board

    sc_board._tftp_wrapper = None
    sc_board._tftp_dir = ""

    class _TrackingWrapper(_FakeWrapper):
        stop_calls = 0

        def stop(self) -> None:
            type(self).stop_calls += 1
            super().stop()

    monkeypatch.setattr("sc_board.TFTPD32Wrapper", _TrackingWrapper)
    monkeypatch.setattr(
        "sc_board.list_active_ipv4_interfaces",
        lambda: [{"name": "eth0", "ip": "192.168.10.2"}],
    )

    sub1 = str((Path(cfg.staging_dir) / "images").resolve())
    sub2 = str((Path(cfg.staging_dir) / "alt").resolve())

    r1 = await mcp.call_tool("tftp_control", {"action": "start", "directory": "images"})
    assert r1.structured_content["tftp_dir"] == sub1
    assert r1.structured_content["local_ips"] == ["192.168.10.2"]

    st = await mcp.call_tool("tftp_control", {"action": "status"})
    assert st.structured_content["running"] is True
    assert st.structured_content["tftp_dir"] == sub1

    r2 = await mcp.call_tool("tftp_control", {"action": "start", "directory": "alt"})
    assert r2.structured_content["tftp_dir"] == sub2
    assert _TrackingWrapper.stop_calls >= 1

    sc_board.shutdown()
    assert _TrackingWrapper.running is False


def test_tftp_wrapper_writes_bom_free_ini_with_chinese_path(tmp_path):
    from sc_board.tftp_wrapper import TFTPD32Wrapper

    tftp_dir = tmp_path / "tftp"
    tftp_dir.mkdir()
    with pytest.raises(FileNotFoundError):
        TFTPD32Wrapper(tftp_dir)

    (tftp_dir / "tftpd32.exe").write_bytes(b"MZ")
    (tftp_dir / "Tftpd32.ini").write_text("[TFTPD32]\nbasedirectory=C:\\old\n", encoding="utf-8")

    wrapper = TFTPD32Wrapper(tftp_dir)
    chinese_dir = tmp_path / "固件目录"
    assert wrapper.set_directory(str(chinese_dir)) is True
    raw = (tftp_dir / "Tftpd32.ini").read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert "固件目录" in raw.decode("gbk", errors="replace")


@pytest.mark.asyncio
async def test_file_pull_requires_server_user_and_uses_server_port(
    mcp, cfg, monkeypatch
):
    from fastmcp.exceptions import ToolError

    seen: dict = {}

    def _fake_pull(**kwargs):
        seen.update(kwargs)
        Path(kwargs["local_path"]).write_bytes(b"IMG")
        return 3, "m", "s"

    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.relay.pull_from_source", _fake_pull
    )
    cfg.server_port = 2222
    cfg.server_key_path = "/tmp/fake_key"
    await mcp.call_tool("file_pull", {"source_path": "/b/img.bin"})
    assert seen["port"] == 2222
    assert seen["key_filename"] == "/tmp/fake_key"

    cfg.server_user = ""
    with pytest.raises(ToolError, match="server_user"):
        await mcp.call_tool("file_pull", {"source_path": "/b/img.bin", "password": "pw"})


@pytest.mark.asyncio
async def test_file_get_offset_tail_and_reset(mcp, cfg):
    from fastmcp.exceptions import ToolError

    target = Path(cfg.staging_dir) / "logs" / "stream.log"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"0123456789")

    p1 = (
        await mcp.call_tool(
            "file_get", {"filename": "logs/stream.log", "offset": 2, "max_bytes": 4}
        )
    ).structured_content
    assert base64.b64decode(p1["content_b64"]) == b"2345"
    assert p1["next_offset"] == 6
    assert p1["truncated"] is True
    assert p1["reset"] is False

    tail = (
        await mcp.call_tool(
            "file_get", {"filename": "logs/stream.log", "tail_bytes": 4}
        )
    ).structured_content
    assert base64.b64decode(tail["content_b64"]) == b"6789"
    assert tail["offset"] == 6

    target.write_bytes(b"ABC")
    reset_res = (
        await mcp.call_tool(
            "file_get", {"filename": "logs/stream.log", "offset": 50}
        )
    ).structured_content
    assert reset_res["reset"] is True
    assert base64.b64decode(reset_res["content_b64"]) == b"ABC"
    assert reset_res["next_offset"] == 3

    with pytest.raises(ToolError, match="offset and tail_bytes"):
        await mcp.call_tool(
            "file_get",
            {"filename": "logs/stream.log", "offset": 1, "tail_bytes": 1},
        )


@pytest.mark.asyncio
async def test_tftp_unknown_action(mcp, cfg, monkeypatch):
    monkeypatch.setattr("sc_board.TFTPD32Wrapper", _FakeWrapper)

    with pytest.raises(Exception) as exc:
        await mcp.call_tool("tftp_control", {"action": "restart"})
    assert "Unknown action" in str(exc.value)

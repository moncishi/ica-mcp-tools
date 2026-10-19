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
        work_dir=str(tmp_path),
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
    assert names == ["file_get", "file_pull", "tftp_control", "tunnel_control"]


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
    target = Path(cfg.work_dir) / "logs" / "flash.log"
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
    assert "escapes work_dir" in str(exc.value)


@pytest.mark.asyncio
async def test_file_get_missing_file(mcp, cfg):
    with pytest.raises(Exception) as exc:
        await mcp.call_tool("file_get", {"filename": "absent.log"})
    assert "not found" in str(exc.value).lower()


# ---------- file_pull ----------

@pytest.mark.asyncio
async def test_file_pull_lands_in_work_dir(mcp, cfg, monkeypatch):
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
    assert "escapes work_dir" in str(exc.value)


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

    assert not (Path(cfg.work_dir) / "wa7220-g_nand.bin").exists()


# ---------- tftp_control ----------

@pytest.mark.asyncio
async def test_tftp_status_reports_not_running(mcp, cfg, monkeypatch):
    monkeypatch.setattr("sc_board.TFTPD32Wrapper", _FakeWrapper)

    result = await mcp.call_tool("tftp_control", {"action": "status"})

    payload = result.structured_content
    assert payload["running"] is False
    assert payload["tftp_dir"] == cfg.work_dir


@pytest.mark.asyncio
async def test_tftp_start_uses_work_dir_by_default(mcp, cfg, monkeypatch):
    monkeypatch.setattr("sc_board.TFTPD32Wrapper", _FakeWrapper)

    result = await mcp.call_tool("tftp_control", {"action": "start"})

    assert result.structured_content["running"] is True
    assert _FakeWrapper.started_dir == cfg.work_dir

    result = await mcp.call_tool("tftp_control", {"action": "stop"})
    assert result.structured_content["running"] is False


@pytest.mark.asyncio
async def test_tftp_start_rejects_directory_escape(mcp, cfg, monkeypatch):
    monkeypatch.setattr("sc_board.TFTPD32Wrapper", _FakeWrapper)

    with pytest.raises(Exception) as exc:
        await mcp.call_tool(
            "tftp_control", {"action": "start", "directory": "../elsewhere"}
        )
    assert "escapes work_dir" in str(exc.value)
    assert _FakeWrapper.started_dir == ""


@pytest.mark.asyncio
async def test_tftp_unknown_action(mcp, cfg, monkeypatch):
    monkeypatch.setattr("sc_board.TFTPD32Wrapper", _FakeWrapper)

    with pytest.raises(Exception) as exc:
        await mcp.call_tool("tftp_control", {"action": "restart"})
    assert "Unknown action" in str(exc.value)

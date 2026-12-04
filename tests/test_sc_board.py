"""Regression tests for sc_board file_pull atomic staging (R7)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastmcp import FastMCP

from mcp_tools import config as config_module
from mcp_tools.config import AppConfig

EXTENSIONS_DIR = Path(__file__).resolve().parents[1] / "extensions"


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


def _part_files(staging_dir: Path) -> list[Path]:
    return [p for p in staging_dir.rglob("*.part")]


def _fake_pull_factory(content: bytes, size: int, md5: str = "m", sha256: str = "s"):
    def _fake_pull(**kwargs):
        Path(kwargs["local_path"]).write_bytes(content)
        return size, md5, sha256

    return _fake_pull


@pytest.mark.asyncio
async def test_file_pull_atomic_success(mcp, cfg, monkeypatch):
    """Success: staged content lands under the final name, no .part left."""
    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.relay.pull_from_source",
        _fake_pull_factory(b"FIRMWARE-v2", 11, "md5-hex", "sha256-hex"),
    )

    result = await mcp.call_tool(
        "file_pull",
        {
            "source_path": "/home/build/fw.bin",
            "password": "pw",
            "local_name": "fw.bin",
        },
    )

    payload = result.structured_content
    assert payload["size"] == 11
    assert payload["md5"] == "md5-hex"
    assert payload["sha256"] == "sha256-hex"
    target = Path(payload["local_path"])
    assert target == (Path(cfg.staging_dir) / "fw.bin").resolve()
    assert target.read_bytes() == b"FIRMWARE-v2"
    assert _part_files(Path(cfg.staging_dir)) == []


@pytest.mark.asyncio
async def test_file_pull_failure_preserves_existing_target(mcp, cfg, monkeypatch):
    """Failure: the pre-existing target is untouched and no .part remains."""
    staging_dir = Path(cfg.staging_dir)
    target = staging_dir / "fw.bin"
    target.write_bytes(b"ORIGINAL")

    def _failing_pull(**kwargs):
        Path(kwargs["local_path"]).write_bytes(b"HALF")
        raise RuntimeError("scp connection reset")

    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.relay.pull_from_source", _failing_pull
    )

    with pytest.raises(Exception) as exc:
        await mcp.call_tool(
            "file_pull",
            {
                "source_path": "/home/build/fw.bin",
                "password": "pw",
                "local_name": "fw.bin",
            },
        )
    assert "file_pull failed" in str(exc.value)

    assert target.read_bytes() == b"ORIGINAL"
    assert _part_files(staging_dir) == []


@pytest.mark.asyncio
async def test_file_pull_nested_local_name(mcp, cfg, monkeypatch):
    """Nested relative local_name stages next to its target directory."""
    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.relay.pull_from_source",
        _fake_pull_factory(b"LOG-DATA", 8),
    )

    result = await mcp.call_tool(
        "file_pull",
        {
            "source_path": "/home/build/x.bin",
            "password": "pw",
            "local_name": "logs/x.bin",
        },
    )

    payload = result.structured_content
    target = Path(payload["local_path"])
    assert target == (Path(cfg.staging_dir) / "logs" / "x.bin").resolve()
    assert target.read_bytes() == b"LOG-DATA"
    assert _part_files(Path(cfg.staging_dir)) == []


@pytest.mark.asyncio
async def test_file_pull_absolute_local_name(mcp, cfg, monkeypatch):
    """Absolute local_name inside staging_dir stages next to its target."""
    monkeypatch.setattr(
        "mcp_tools.tools.remote_board.relay.pull_from_source",
        _fake_pull_factory(b"ABS-DATA", 8),
    )

    abs_name = str((Path(cfg.staging_dir) / "sub" / "abs.bin").resolve())
    result = await mcp.call_tool(
        "file_pull",
        {
            "source_path": "/home/build/x.bin",
            "password": "pw",
            "local_name": abs_name,
        },
    )

    payload = result.structured_content
    target = Path(payload["local_path"])
    assert target == Path(abs_name)
    assert target.read_bytes() == b"ABS-DATA"
    assert _part_files(Path(cfg.staging_dir)) == []
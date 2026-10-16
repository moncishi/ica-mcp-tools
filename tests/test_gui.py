"""Tests for GUI pure helpers (no Tk window needed)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from mcp_tools import gui


def test_base_dir_dev_is_repo_root():
    assert (gui.base_dir() / "pyproject.toml").exists()


def test_config_file_under_base_dir():
    assert gui.config_file() == gui.base_dir() / "config" / "mcp-server.config.json"


def test_server_command_dev_mode():
    assert gui.server_command() == [sys.executable, "-m", "mcp_tools.server"]


def test_build_config_parses_ints_and_forwards(tmp_path):
    data = gui.build_config(
        {"port": "8080", "server_host": "10.0.0.9",
         "serial_default_baud": "9600", "reconnect_interval_s": "30"},
        '[{"local_port": 10022, "target_host": "192.168.1.5", "target_port": 22}]',
    )
    assert data["port"] == 8080
    assert data["serial_default_baud"] == 9600
    assert data["reconnect_interval_s"] == 30
    assert data["server_host"] == "10.0.0.9"
    assert data["tunnel_forwards"][0]["local_port"] == 10022


def test_build_config_preserves_unknown_keys():
    data = gui.build_config({"port": "3456"}, "[]", base={"legacy_key": 1})
    assert data["legacy_key"] == 1


def test_build_config_rejects_bad_int():
    with pytest.raises(ValueError, match="port"):
        gui.build_config({"port": "abc"}, "[]")


def test_build_config_rejects_bad_tunnel_json():
    with pytest.raises(ValueError, match="JSON"):
        gui.build_config({}, "{not json")


def test_build_config_rejects_invalid_appconfig():
    # port out of range → AppConfig.__post_init__ raises ValueError
    with pytest.raises(ValueError):
        gui.build_config({"port": "70000"}, "[]")


def test_write_and_load_roundtrip(tmp_path):
    path = tmp_path / "cfg" / "mcp-server.config.json"
    payload = {"port": 9999, "server_user": "tester",
               "tunnel_forwards": [], "note": "保留在文件里的未知键"}
    gui.write_config(path, payload)
    assert gui.load_config_data(path) == payload
    # utf-8 no BOM, human readable
    raw = path.read_text(encoding="utf-8")
    assert "保留在文件里的未知键" in raw


def test_load_config_data_missing_file(tmp_path):
    assert gui.load_config_data(tmp_path / "absent.json") == {}


def test_parse_sse_extracts_json():
    text = (
        "event: message\n"
        'data: {"jsonrpc": "2.0", "id": 1, "result": {"ok": true}}\n'
        "\n"
    )
    assert gui.parse_sse(text)["result"]["ok"] is True


def test_parse_sse_returns_none_on_garbage():
    assert gui.parse_sse("data: not-json\n") is None


def test_extract_tool_result_structured():
    payload = {"result": {"structuredContent": {"running": True},
                          "content": []}}
    assert gui.extract_tool_result(payload) == {"running": True}


def test_extract_tool_result_text_content():
    payload = {"result": {"content": [{"type": "text",
                                       "text": '{"in_use": false}'}]}}
    assert gui.extract_tool_result(payload) == {"in_use": False}


def test_probe_port_closed_is_false(tmp_path):
    # Port 1 (tcpmux) is essentially never listening locally.
    assert gui.probe_port(1) is False


def test_about_info_shows_version_and_date():
    """Help tab facts come from the package metadata."""
    from mcp_tools import __release_date__, __version__

    info = dict(gui.about_info())
    assert info["版本号"] == __version__
    assert info["发布时间"] == __release_date__
    assert info["Python"]
    assert info["程序目录"]
    assert info["配置文件"].endswith("mcp-server.config.json")

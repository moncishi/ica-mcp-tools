"""Tests for config loading."""

from __future__ import annotations

import json
import os

import pytest

from mcp_tools.config import AppConfig, load_config


class TestAppConfig:
    def test_defaults(self):
        cfg = AppConfig()
        assert cfg.port == 3456
        assert cfg.plugin_scan_path == "./extensions/"

    def test_custom_port(self):
        cfg = AppConfig(port=8080)
        assert cfg.port == 8080

    def test_invalid_port(self):
        with pytest.raises(ValueError, match="Invalid port"):
            AppConfig(port=99999)

    def test_negative_port(self):
        with pytest.raises(ValueError, match="Invalid port"):
            AppConfig(port=-1)


class TestLoadConfig:
    def test_load_from_file(self, tmp_path):
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        config_file = config_dir / "mcp-server.config.json"
        config_file.write_text(json.dumps({
            "port": 8888,
            "plugin_scan_path": "/data/plugins/",
        }))

        cfg = load_config(str(config_file))
        assert cfg.port == 8888
        assert cfg.plugin_scan_path == "/data/plugins/"

    def test_load_file_not_found_returns_defaults(self):
        cfg = load_config("/nonexistent/path/config.json")
        assert cfg.port == 3456
        assert isinstance(cfg, AppConfig)

    def test_load_empty_config(self, tmp_path):
        """Partial JSON merges with defaults."""
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        config_file = config_dir / "mcp-server.config.json"
        config_file.write_text("{}")

        cfg = load_config(str(config_file))
        assert cfg.port == 3456
        assert cfg.plugin_scan_path == "./extensions/"

    def test_load_utf8_chinese_values(self, tmp_path):
        """Non-ASCII config values load (file is read as UTF-8)."""
        config_file = tmp_path / "cfg.json"
        config_file.write_text(
            json.dumps(
                {"tftpd32_dir": r"D:\004.software\tftpd客户服务端"},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        cfg = load_config(str(config_file))
        assert "tftpd" in cfg.tftpd32_dir

    def test_unknown_keys_ignored(self, tmp_path):
        config_file = tmp_path / "cfg.json"
        config_file.write_text(json.dumps({"port": 9000, "nope": 1}))

        cfg = load_config(str(config_file))
        assert cfg.port == 9000

    def test_frozen_uses_meipass_config(self, tmp_path, monkeypatch):
        """Frozen (PyInstaller) builds read the bundled _internal/config."""
        import sys

        meipass = tmp_path / "_internal"
        (meipass / "config").mkdir(parents=True)
        (meipass / "config" / "mcp-server.config.json").write_text(
            json.dumps({"port": 7777}), encoding="utf-8"
        )
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
        monkeypatch.chdir(tmp_path)  # cwd fallback must not interfere

        cfg = load_config()
        assert cfg.port == 7777


class TestNewFields:
    def test_defaults(self):
        cfg = AppConfig()
        assert cfg.token == ""
        assert cfg.work_dir == r"D:\ica-mcp"
        assert "tftpd" in cfg.tftpd32_dir
        assert cfg.server_host == "172.21.53.68"
        assert cfg.server_user == "gryphon"
        assert cfg.serial_rx_max_mb == 1
        assert cfg.serial_default_baud == 115200

    def test_invalid_rx_max(self):
        with pytest.raises(ValueError, match="serial_rx_max_mb"):
            AppConfig(serial_rx_max_mb=0)


class TestResolveInWorkDir:
    def test_relative_name_resolves_under_work_dir(self, tmp_path):
        cfg = AppConfig(work_dir=str(tmp_path))

        got = cfg.resolve_in_work_dir("logs/flash.log")

        expected = (tmp_path / "logs" / "flash.log").resolve()
        assert str(got).lower() == str(expected).lower()

    def test_absolute_inside_allowed(self, tmp_path):
        cfg = AppConfig(work_dir=str(tmp_path))
        inside = tmp_path / "fw.bin"

        got = cfg.resolve_in_work_dir(str(inside))

        assert str(got).lower() == str(inside.resolve()).lower()

    def test_parent_traversal_rejected(self, tmp_path):
        cfg = AppConfig(work_dir=str(tmp_path))

        with pytest.raises(ValueError, match="escapes work_dir"):
            cfg.resolve_in_work_dir("../evil.bin")

    def test_absolute_outside_rejected(self, tmp_path):
        cfg = AppConfig(work_dir=str(tmp_path))
        outside = tmp_path.parent / "elsewhere" / "evil.bin"

        with pytest.raises(ValueError, match="escapes work_dir"):
            cfg.resolve_in_work_dir(str(outside))

    @pytest.mark.skipif(os.name != "nt", reason="drive letters are Windows-only")
    def test_foreign_drive_rejected(self, tmp_path):
        cfg = AppConfig(work_dir=str(tmp_path))

        with pytest.raises(ValueError, match="escapes work_dir"):
            cfg.resolve_in_work_dir(r"Z:\other\evil.bin")

    @pytest.mark.skipif(os.name != "nt", reason="case-insensitive FS only")
    def test_case_insensitive_comparison(self, tmp_path):
        cfg = AppConfig(work_dir=str(tmp_path))
        upper = str(tmp_path).upper() + r"\LOGS\a.log"

        got = cfg.resolve_in_work_dir(upper)

        assert str(got).lower().startswith(str(tmp_path.resolve()).lower())
